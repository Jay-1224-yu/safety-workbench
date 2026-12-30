"""Conservative matching for fixed hazards or an identical source image."""

from difflib import SequenceMatcher

from backend.video.video_events import affinity, same_issue

# Only issues tied to a fixed part of a known view qualify across captures.
FIXED_HAZARDS = frozenset({"PIT001", "PIT002", "EDG001", "EDG002", "EDG004"})


def fixed_match(box, location, evidence, other_box, other_location, other_evidence):
    if not box or not other_box or affinity(box, other_box) < 0.52:
        return False
    if location == other_location and location not in ("不确定", "未知", "现场", "画面中"):
        return True
    return SequenceMatcher(None, evidence, other_evidence, autojunk=False).ratio() >= 0.72


def image_matches(a, b, left, right):
    if not same_issue(left, right) or not left.bbox or not right.bbox:
        return 0
    if (a.view_key or b.view_key) and a.view_key != b.view_key:
        return 0
    if a.content_sha == b.content_sha and a.content_sha:
        score = affinity(left.bbox, right.bbox)
        return score if score >= 0.75 else 0
    if left.hazard_code not in FIXED_HAZARDS:
        return 0
    same_view = (a.view_key and a.view_key == b.view_key) or (
        a.scene_hash is not None and b.scene_hash is not None and
        0 < a.scene_hash < (1 << 64) - 1 and 0 < b.scene_hash < (1 << 64) - 1 and
        (a.scene_hash ^ b.scene_hash).bit_count() <= 4
    )
    if same_view and fixed_match(left.bbox, left.location, left.evidence,
                                 right.bbox, right.location, right.evidence):
        return affinity(left.bbox, right.bbox)
    return 0
