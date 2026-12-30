"""单段录像内的目标关联与隐患事件。编号、遮挡容差和证据均限于本次分析。"""
from dataclasses import dataclass
from math import hypot
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.api.ai import MarkedHazard


@dataclass
class VideoSummary:
    media_path: str
    version: str = ""
    decoded_count: int = 0
    duration_ms: int = 0
    keyframe_count: int = 0
    model_calls: int = 0
    event_count: int = 0
    unjudgeable_count: int = 0
    limited_count: int = 0


@dataclass
class VideoEvent:
    start_ms: int
    end_ms: int
    start_frame: int
    end_frame: int
    observations: int
    target_id: int | None = None
    target_type: str | None = None
    last_seen_ms: int | None = None


@dataclass
class Target:
    id: int
    kind: str
    box: list[int]
    time_ms: int


@dataclass
class Keyframe:
    index: int
    time_ms: int
    end_ms: int
    targets: list[Target]
    jpeg: bytes


def area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def intersection(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def affinity(a, b):
    """同一 0~1000 坐标系内的交并比和相对位移，避免只按隐患类型合并。"""
    shared = intersection(a, b)
    iou = shared / (area(a) + area(b) - shared)
    distance = hypot(a[0] + a[2] - b[0] - b[2], a[1] + a[3] - b[1] - b[3]) / 2
    radius = max(40, min(160, (area(a) * area(b)) ** 0.25))
    return max(iou, 0.55 * (1 - distance / radius))


def pairs(scores):
    """高分优先，一对一分配。一个轨迹不能同时吸收画面中两个不同的人。"""
    used_left, used_right = set(), set()
    for score, left, right in sorted(scores, reverse=True):
        if score > 0 and left not in used_left and right not in used_right:
            used_left.add(left)
            used_right.add(right)
            yield left, right


class TargetTracker:
    """在相邻解码帧间关联同类目标，保留短时遮挡的轨迹。"""
    def __init__(self):
        self.active = {}
        self.next_id = 1

    def update(self, time_ms, detections):
        self.active = {k: t for k, t in self.active.items() if time_ms - t.time_ms <= 800}
        matches = dict(pairs(
            (affinity(box, track.box) - 0.15, i, key)
            for i, (kind, box) in enumerate(detections)
            for key, track in self.active.items() if kind == track.kind
        ))
        visible = []
        for i, (kind, box) in enumerate(detections):
            key = matches.get(i)
            if key is None:
                key = self.next_id
                self.next_id += 1
            track = Target(key, kind, box, time_ms)
            self.active[key] = track
            visible.append(track)
        return visible


def subject(hazard, targets):
    """头部、躯干等局部框按覆盖比例关联整个人。无法唯一确定时保留位置匹配。"""
    code = hazard.hazard_code
    if code.startswith("ACT") or code in {"PPE001", "PPE002", "PPE003", "PPE004", "PPE005", "LFT001"}:
        kind = "人员"
    elif code.startswith(("TRF", "LFT", "TOOL")) or code == "PIT006":
        kind = "车辆"
    else:
        return None
    if not hazard.bbox:
        return None
    matches = []
    for target in targets:
        if target.kind == kind:
            shared = intersection(target.box, hazard.bbox)
            coverage = shared / min(area(target.box), area(hazard.bbox))
            if coverage >= 0.45:
                matches.append((coverage + affinity(target.box, hazard.bbox), target))
    matches.sort(key=lambda item: -item[0])
    if matches and (len(matches) == 1 or matches[0][0] - matches[1][0] > 0.08):
        return matches[0][1]
    return None


def same_issue(a, b):
    return a.hazard_code == b.hazard_code and (a.hazard_code != "OTH001" or a.title == b.title)


def priority(hazard):
    return (bool(hazard.major_hazard_basis), ("低", "中", "高").index(hazard.severity),
            hazard.bbox is not None, hazard.confidence)


@dataclass
class Event:
    interval: VideoEvent
    first: "MarkedHazard"
    last: "MarkedHazard"
    best: "MarkedHazard"
    best_index: int
    highest_severity: str

    def score(self, hazard, target, visible_ids):
        if not same_issue(self.last, hazard):
            return 0
        if target and self.interval.target_id:
            if target.id == self.interval.target_id:
                return 2
            if self.interval.target_id in visible_ids:
                return 0
        if self.last.bbox and hazard.bbox:
            spatial = affinity(self.last.bbox, hazard.bbox)
            # 检测器偶尔丢失再重建轨迹时，只有重叠充分才重新关联。
            threshold = 0.45 if target and self.interval.target_id else 0.12
            return spatial if spatial >= threshold else 0
        return 0.1 if self.last.location == hazard.location and self.last.title == hazard.title else 0


class EventTracker:
    """短暂漏检不拆单。超过约两个采样周期未观察到，重新出现另起一段。"""
    def __init__(self):
        self.events: list[Event] = []
        self.active: list[Event] = []

    def observe(self, frame: Keyframe, hazards):
        expired = [e for e in self.active if frame.time_ms - e.interval.end_ms > 2100]
        self.active = [e for e in self.active if frame.time_ms - e.interval.end_ms <= 2100]
        unique = []
        for hazard in sorted(hazards, key=priority, reverse=True):
            if not any(same_issue(hazard, h) and (
                (hazard.bbox and h.bbox and affinity(hazard.bbox, h.bbox) >= 0.9)
                or (not hazard.bbox and not h.bbox and hazard.title == h.title
                    and hazard.location == h.location and hazard.evidence == h.evidence)
            ) for h in unique):
                unique.append(hazard)
        subjects = [subject(h, frame.targets) for h in unique]
        visible = {t.id for t in frame.targets}
        matches = dict(pairs(
            (event.score(h, subjects[i], visible), i, j)
            for i, h in enumerate(unique) for j, event in enumerate(self.active)
        ))
        for i, hazard in enumerate(unique):
            if i in matches:
                event = self.active[matches[i]]
                event.last = hazard
                if priority(hazard) > priority(event.best):
                    event.best, event.best_index = hazard, frame.index
            else:
                interval = VideoEvent(frame.time_ms, frame.end_ms, frame.index, frame.index, 0)
                event = Event(interval, hazard, hazard, hazard, frame.index, hazard.severity)
                self.active.append(event)
                self.events.append(event)
            event.interval.end_ms = frame.end_ms
            event.interval.last_seen_ms = frame.time_ms
            event.interval.end_frame = frame.index
            event.interval.observations += 1
            if ("低", "中", "高").index(hazard.severity) > ("低", "中", "高").index(event.highest_severity):
                event.highest_severity = hazard.severity
            if subjects[i]:
                event.interval.target_id = subjects[i].id
                event.interval.target_type = subjects[i].kind
        return expired
