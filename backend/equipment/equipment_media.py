"""解析设备来源，按显示顺序解码本地录像，独立处理摄像头抓拍。"""
import hashlib
import io
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

MEDIA_ROOT = Path(os.getenv("EQUIPMENT_MEDIA_ROOT") or Path(__file__).resolve().parents[2]).resolve()
IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
VIDEOS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".flv", ".ts", ".wmv"}


class AnalysisError(Exception):
    def __init__(self, status: int, detail: str):
        self.status = status
        super().__init__(detail)


def parse_paths(value: str | None) -> list[str]:
    """支持单个路径、JSON 数组和设备表已有的 [图片1.jpg,图片2.jpg] 写法。"""
    raw = (value or "").strip()
    if raw.startswith("[") and raw.endswith("]"):
        try:
            items = json.loads(raw)
        except json.JSONDecodeError:
            items = [item.strip().strip("'\"") for item in re.split(r"[,，]", raw[1:-1])]
    else:
        items = [raw]
    if not items or any(not isinstance(item, str) or not item.strip() for item in items):
        raise AnalysisError(422, "设备的 equipment_url 为空或路径列表格式错误。")
    return [item.strip() for item in items]


def camera_url(value: str | None) -> str | None:
    """Return the first usable RTSP source registered against a camera point."""
    try:
        paths = parse_paths(value)
    except AnalysisError:
        return None
    for path in paths:
        if any(char.isspace() or ord(char) < 32 for char in path):
            continue
        try:
            source = urlsplit(path)
            if source.scheme == "rtsp" and source.hostname and (source.port or 554) > 0:
                return source.geturl()
        except ValueError:
            continue
    return None


def capture_camera(url: str) -> bytes:
    """Grab one current frame over RTSP/TCP without logging camera addresses."""
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "tcp,rtsp",
             "-rtsp_transport", "tcp", "-timeout", "8000000", "-f", "rtsp", "-i", url,
             "-map", "0:V:0", "-frames:v", "1", "-vf", "scale='min(1920,iw)':-2",
             "-q:v", "3", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise AnalysisError(504, "摄像头抓帧超时。") from None
    except OSError:
        raise AnalysisError(503, "无法运行 FFmpeg，请检查服务环境。") from None
    if result.returncode or not result.stdout.startswith(b"\xff\xd8"):
        raise AnalysisError(422, "无法获取摄像头画面，请检查设备和网络连接。")
    return result.stdout


def resolve_media(value: str) -> Path:
    path = Path(value.replace("\\", "/"))
    suffix = path.suffix.lower()
    if suffix not in IMAGES | VIDEOS:
        raise AnalysisError(415, f"不支持的设备媒体格式：{path.name}")
    if (".." in path.parts or "\0" in value or value.startswith(("\\\\", "//"))
            or ":" in str(path)[len(path.drive):] or (path.anchor and not path.is_absolute())):
        raise AnalysisError(422, "设备路径必须指向本机媒体目录，不能包含目录跳转。")
    if not path.is_absolute():
        if len(path.parts) == 1:
            path = ("image" if suffix in IMAGES else "video") / path
        path = MEDIA_ROOT / path
    if not path.is_relative_to(MEDIA_ROOT):
        raise AnalysisError(422, "设备路径超出 EQUIPMENT_MEDIA_ROOT 目录。")
    try:
        source = path.resolve(strict=True)
        if not source.is_relative_to(MEDIA_ROOT) or not source.is_file():
            raise AnalysisError(422, "设备路径必须指向媒体目录内的普通文件。")
        return source
    except (OSError, ValueError):
        raise AnalysisError(422, f"设备文件不存在或不可读取：{path.name}") from None


def video_version(source: Path) -> str:
    """用于防止报告回放误用同名新录像，不额外复制整段视频。"""
    stat = source.stat()
    version = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    return hashlib.sha256(repr(version).encode()).hexdigest()


def decoded_video(source: Path):
    """逐帧返回原帧号、相对毫秒、帧结束毫秒和画面。只缓存相邻两帧以支持可变帧率。"""
    try:
        import av
    except ImportError:
        raise AnalysisError(503, "缺少视频解码组件，请安装 requirements-video.txt。") from None
    options = {"protocol_whitelist": "file", "err_detect": "explode",
               "format_whitelist": "mov,matroska,webm,avi,flv,mpegts,mpeg,asf"}
    try:
        with av.open(source, options=options, timeout=(15, 30)) as media:
            stream = next((s for s in media.streams.video if not s.disposition & av.stream.Disposition.attached_pic), None)
            if not stream:
                raise AnalysisError(422, "视频中没有可读取的画面。")
            stream.cctx.thread_count = 2
            rate = stream.average_rate or stream.guessed_rate
            origin = previous = None
            for index, frame in enumerate(media.decode(stream)):
                if frame.is_corrupt:
                    raise AnalysisError(422, "录像包含损坏的画面，无法完成全段分析。")
                timestamp = frame.time
                if timestamp is None:
                    timestamp = (origin or 0) + (previous[2] / 1000 if previous else 0)
                if origin is None:
                    origin = timestamp
                start = round((timestamp - origin) * 1000)
                if previous:
                    if start < previous[1]:
                        raise AnalysisError(422, "视频时间戳异常，请检查录像。")
                    yield previous[0], previous[1], max(previous[1] + 1, start), previous[3]
                duration = frame.duration * frame.time_base if frame.duration else (1 / rate if rate else 0)
                previous = (index, start, start + max(1, round(duration * 1000)), frame)
            if previous is None:
                raise AnalysisError(422, "视频中没有可读取的画面。")
            if stream.frames and previous[0] + 1 < stream.frames:
                raise AnalysisError(422, "视频未完整解码，请检查录像是否损坏。")
            yield previous
    except (TimeoutError, av.error.ExitError):
        raise AnalysisError(504, "视频读取超时。") from None
    except (av.FFmpegError, ValueError, OSError, OverflowError):
        raise AnalysisError(422, "视频无法解码，请检查文件内容和编码格式。") from None


def frame_image(frame, long_edge: int) -> Image.Image:
    ratio = min(1, long_edge / max(frame.width, frame.height))
    image = frame.to_image(width=max(1, round(frame.width * ratio)), height=max(1, round(frame.height * ratio)))
    if frame.rotation:
        image = image.rotate(frame.rotation, expand=True)
    return image


def frame_jpeg(frame) -> bytes:
    output = io.BytesIO()
    with frame_image(frame, 2560) as image:
        image.save(output, format="JPEG", quality=93)
    return output.getvalue()


def last_video_frame(source: Path) -> bytes:
    """整改复核只需更新后的最后一帧，不运行视频巡检和隐患模型。"""
    for _, _, _, frame in decoded_video(source):
        last = frame
    return frame_jpeg(last)


def extract_frames(source: Path):
    """按原视频帧号返回按秒及变化筛选的关键帧，兼容只需要图像的调用方。"""
    from backend.video.video_analysis import keyframes
    for sample in keyframes(source):
        yield sample.index, sample.jpeg
