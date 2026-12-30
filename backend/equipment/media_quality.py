"""巡检画面的质量门槛。指标只描述可见性，隐患仍须有原图证据。"""
import io
from math import atan2, degrees, hypot

from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field

from backend.equipment.equipment_media import AnalysisError

# 新报告把质量计数保存在原有 JSON 中，历史报告按零计，无需改写业务数据。
QUALITY_COUNT_SQL = ("(COALESCE(CAST(JSON_EXTRACT(d.result,'$.unjudgeable_count') AS UNSIGNED),0)"
                     "+COALESCE(CAST(JSON_EXTRACT(d.result,'$.limited_count') AS UNSIGNED),0))")


class FrameQuality(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brightness: float
    sharpness: float
    dark_fraction: float
    bright_fraction: float
    flat_fraction: float
    issues: list[str] = Field(default_factory=list)
    rejected: bool = False
    enhancements: list[str] = Field(default_factory=list)
    camera_shift: str = "未配置参考画面"
    fisheye: str = "未配置镜头标定参数，未校正"


def components():
    try:
        import cv2
        import numpy as np
    except ImportError:
        raise AnalysisError(503, "缺少画面质量检测组件，请安装 requirements-video.txt。") from None
    return cv2, np


class QualityGate:
    """每段录像独立持有首个清晰参考帧，避免跨设备或跨巡检复用视角。"""
    def __init__(self):
        self.reference = None

    def inspect(self, data):
        cv2, np = components()
        with Image.open(io.BytesIO(data)) as image:
            upright = ImageOps.exif_transpose(image).convert("RGB")
            width, height = upright.size
            upright.thumbnail((640, 640), Image.Resampling.LANCZOS)
            rgb = np.asarray(upright)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        brightness = float(gray.mean())
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        thumbnail = cv2.resize(gray, (320, 240), interpolation=cv2.INTER_AREA)
        tiles = thumbnail.reshape(6, 40, 8, 40).transpose(0, 2, 1, 3)
        quality = FrameQuality(
            brightness=round(brightness, 2), sharpness=round(sharpness, 2),
            dark_fraction=round(float((gray <= 12).mean()), 4),
            bright_fraction=round(float((gray >= 245).mean()), 4),
            flat_fraction=round(float((tiles.std(axis=(2, 3)) < 3).mean()), 4),
        )
        spread = float(np.percentile(gray, 95) - np.percentile(gray, 5))
        if min(width, height) < 64:
            quality.issues.append("画面分辨率过低，请提供原始高清画面。")
            quality.rejected = True
        if quality.dark_fraction >= 0.98:
            quality.issues.append("画面近乎全黑，请检查照明、镜头遮挡和摄像头状态。")
            quality.rejected = True
        elif quality.bright_fraction >= 0.98:
            quality.issues.append("画面大面积过曝，请调整曝光或检查镜头遮挡。")
            quality.rejected = True
        elif sharpness < 2 or (sharpness < 6 and spread < 12):
            quality.issues.append("画面缺少可辨细节，可能失焦、遮挡或浓雾，请重新取景。")
            quality.rejected = True
        else:
            if brightness < 65:
                quality.issues.append("画面亮度偏低，暗处细节需补光后核实。")
            if sharpness < 30:
                quality.issues.append("画面清晰度偏低，细小目标和连接部位需近景核实。")
            if quality.flat_fraction >= 0.5:
                quality.issues.append("画面大面积缺少纹理，请核实遮挡、失焦及有效监控范围。")
            if spread < 65 and brightness > 150 and float(np.percentile(gray, 10)) > 120:
                quality.issues.append("画面对比度低且有灰雾特征，已提供辅助去雾图，细节仍需原始清晰画面核实。")
            self.compare_view(gray, quality)
        enhanced = None
        # 严重不清的原图直接拒答。增强仅帮助阅读已有细节。
        if not quality.rejected:
            corrected = rgb.copy()
            if brightness < 65:
                lab = cv2.cvtColor(corrected, cv2.COLOR_RGB2LAB)
                lab[:, :, 0] = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lab[:, :, 0])
                corrected = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
                quality.enhancements.append("低照度增强")
            elif spread < 65 and brightness > 150 and float(np.percentile(gray, 10)) > 120:
                # 有限幅度的暗通道去雾，透射率下限避免放大噪点。
                pixels = corrected.astype(np.float32) / 255
                dark = cv2.erode(pixels.min(axis=2), np.ones((15, 15), np.uint8))
                atmosphere = max(0.5, float(np.percentile(pixels.max(axis=2), 99)))
                transmission = np.maximum(0.65, 1 - 0.65 * dark / atmosphere)
                corrected = np.clip((pixels - atmosphere) / transmission[:, :, None] + atmosphere, 0, 1)
                corrected = (corrected * 255).astype(np.uint8)
                quality.enhancements.append("保守去雾")
            if quality.enhancements:
                buffer = io.BytesIO()
                Image.fromarray(corrected).save(buffer, format="JPEG", quality=94)
                enhanced = buffer.getvalue()
        return quality, enhanced

    def compare_view(self, gray, quality):
        cv2, np = components()
        detector = cv2.ORB_create(nfeatures=800)
        points, descriptors = detector.detectAndCompute(gray, None)
        if descriptors is None or len(points) < 20:
            quality.camera_shift = "纹理不足，无法比对镜头偏移"
            return
        if self.reference is None:
            if quality.issues:
                quality.camera_shift = "画面质量不足，尚未建立参考"
                return
            self.reference = (gray.shape, points, descriptors)
            quality.camera_shift = "本段首个清晰参考画面"
            return
        shape, reference_points, reference_descriptors = self.reference
        quality.camera_shift = "参考匹配不足，无法确认镜头偏移"
        if shape != gray.shape:
            return
        candidates = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(reference_descriptors, descriptors, k=2)
        matches = [pair[0] for pair in candidates if len(pair) == 2 and pair[0].distance < 0.7 * pair[1].distance]
        if len(matches) < 20:
            return
        origin = np.float32([reference_points[m.queryIdx].pt for m in matches])
        current = np.float32([points[m.trainIdx].pt for m in matches])
        transform, inliers = cv2.estimateAffinePartial2D(origin, current, method=cv2.RANSAC, ransacReprojThreshold=3)
        if transform is None or inliers.sum() < 15 or float(inliers.mean()) < 0.6:
            return
        height, width = shape
        center = np.array([width / 2, height / 2, 1])
        displacement = hypot(*(transform @ center - center[:2])) / hypot(width, height)
        rotation = abs(degrees(atan2(transform[1, 0], transform[0, 0])))
        scale = hypot(transform[0, 0], transform[1, 0])
        quality.camera_shift = "与本段参考画面未见明显偏移"
        if displacement > 0.12 or rotation > 12 or abs(scale - 1) > 0.2:
            quality.camera_shift = "相对本段参考画面明显变化"
            quality.issues.append("镜头视角相对本段参考画面明显变化，请核实监控范围和摄像头位置。")
