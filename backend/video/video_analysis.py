"""逐帧本地初筛。每秒保留基准画面和至多一个变化峰值，最后一帧总是纳入。"""
from functools import lru_cache
from pathlib import Path

from backend.equipment.equipment_media import AnalysisError, decoded_video, frame_image, frame_jpeg
from backend.video.video_events import Keyframe, TargetTracker

try:
    import cv2
    import numpy as np
except ImportError:
    raise AnalysisError(503, "缺少视频检测组件，请安装 requirements-video.txt。") from None

MODEL = Path(__file__).resolve().parents[2] / "models" / "object_detection_nanodet_2022nov.onnx"
# 限制内部并行，避免多路巡检争用 CPU。
cv2.setNumThreads(2)


@lru_cache(maxsize=1)
def compiled_model():
    """在支持 OpenVINO 的环境复用编译结果，推理请求由各次巡检单独持有。"""
    try:
        import openvino as ov
        return ov.Core().compile_model(str(MODEL), "CPU", {"INFERENCE_NUM_THREADS": 2, "NUM_STREAMS": 1})
    except (ImportError, RuntimeError):
        return None


class NanoDet:
    """OpenCV Zoo NanoDet-Plus 416，输出已去重的人员及常见车辆框。"""
    def __init__(self):
        if not MODEL.is_file():
            raise AnalysisError(503, "缺少本地视频检测模型，请检查 NanoDet 权重。")
        model = compiled_model()
        self.runner = model.create_infer_request() if model is not None else None
        if self.runner is None:
            try:
                self.net = cv2.dnn.readNetFromONNX(str(MODEL))
            except cv2.error:
                raise AnalysisError(503, "无法加载本地视频检测模型，请检查 NanoDet 权重。") from None
            self.outputs = self.net.getUnconnectedOutLayersNames()
        self.mean = np.array([103.53, 116.28, 123.675], np.float32)
        self.std = np.array([57.375, 57.12, 58.395], np.float32)
        self.bins = np.arange(8, dtype=np.float32)

    def detect(self, rgb):
        height, width = rgb.shape[:2]
        left, top = (416 - width) // 2, (416 - height) // 2
        canvas = np.zeros((416, 416, 3), np.float32)
        canvas[top:top + height, left:left + width] = rgb
        blob = cv2.dnn.blobFromImage((canvas - self.mean) / self.std)
        if self.runner is not None:
            outputs = self.runner.infer(blob, share_outputs=True).values()
        else:
            self.net.setInput(blob)
            outputs = self.net.forward(self.outputs)
        # 两个推理后端的输出顺序不同，以特征层尺寸关联分类和框回归。
        layers = {(o.shape[1], o.shape[2]): o[0] for o in outputs}
        boxes, scores, kinds = [], [], []
        for side in (52, 26, 13):
            classes = layers[side * side, 80]
            distances = layers[side * side, 32]
            labels = classes.argmax(axis=1)
            confidence = classes.max(axis=1)
            keep = np.flatnonzero((confidence >= 0.35) & np.isin(labels, [0, 1, 2, 3, 5, 7]))
            if not keep.size:
                continue
            stride = 416 // side
            logits = distances[keep].reshape(-1, 4, 8)
            weights = np.exp(logits - logits.max(axis=2, keepdims=True))
            offsets = (weights @ self.bins) * stride / weights.sum(axis=2)
            for i, (l, t, r, b) in zip(keep, offsets):
                x = (i % side + 0.5) * stride - 0.5 - left
                y = (i // side + 0.5) * stride - 0.5 - top
                x1, x2 = max(0, round(1000 * (x - l) / width)), min(1000, round(1000 * (x + r) / width))
                y1, y2 = max(0, round(1000 * (y - t) / height)), min(1000, round(1000 * (y + b) / height))
                if x2 > x1 and y2 > y1:
                    boxes.append([x1, y1, x2 - x1, y2 - y1])
                    scores.append(float(confidence[i]))
                    kinds.append(int(labels[i] != 0))
        detections = []
        if boxes:
            for i in cv2.dnn.NMSBoxesBatched(boxes, scores, kinds, 0.34, 0.55):
                x, y, w, h = boxes[i]
                detections.append((("人员", "车辆")[kinds[i]], [x, y, x + w, y + h]))
        return detections


def keyframes(source, summary=None):
    """边解码边检测。每秒变化候选只保留最强一帧，避免把长视频读入内存。"""
    detector, tracker = NanoDet(), TargetTracker()
    second = -1
    peak = last = None
    sent = -1
    try:
        for index, start, end, frame in decoded_video(source):
            with frame_image(frame, 416) as image:
                rgb = np.asarray(image)
            targets = tracker.update(start, detector.detect(rgb))
            if summary is not None:
                summary.decoded_count += 1
                summary.duration_ms = end
            current = (index, start, end, targets, frame)
            thumbnail = cv2.resize(rgb, (64, 48), interpolation=cv2.INTER_AREA)
            if start // 1000 != second:
                if peak:
                    yield Keyframe(*peak[:4], frame_jpeg(peak[4]))
                second, reference = start // 1000, thumbnail
                known = {t.id for t in targets}
                peak, best_score = None, 0
                yield Keyframe(*current[:4], frame_jpeg(frame))
                sent = index
            else:
                # 比较小块的最大变化，兼顾远处短暂出现的目标和大范围场景切换。
                delta = cv2.absdiff(thumbnail, reference).reshape(6, 8, 8, 8, 3)
                change = float(delta.mean(axis=(1, 3, 4)).max())
                entrants = len({t.id for t in targets} - known)
                score = entrants * 60 + change
                if score >= 35 and score > best_score:
                    peak, best_score = current, score
            last = current
        if peak and peak[0] != last[0]:
            yield Keyframe(*peak[:4], frame_jpeg(peak[4]))
        if last[0] != sent:
            yield Keyframe(*last[:4], frame_jpeg(last[4]))
    except (cv2.error, RuntimeError, KeyError):
        raise AnalysisError(500, "本地视频检测失败，未生成不完整的巡检报告。") from None
