"""录像时序边界。外部模型的隐患观察全部由测试构造。"""
import unittest
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

import backend.api.ai as ai
from backend.equipment.equipment_media import decoded_video
from backend.video.video_events import EventTracker, Keyframe, Target, TargetTracker


def issue(left=100, code="PPE001", title="未戴安全帽", location="作业面", confidence=0.8):
    item = ai.ObservedHazard(
        title=title, hazard_code=code, location=location, evidence="模拟可见异常", severity="中",
        confidence=confidence, consequence="测试", recommendation="核实",
        bbox=None if left is None else [left, 100, left + 80, 200],
    )
    return ai.assess_hazard("房建施工", item, 640, 480)


def sample(second, *targets):
    return Keyframe(second * 25, second * 1000, second * 1000 + 40, list(targets), b"")


class VideoEventTests(unittest.TestCase):
    def test_people_keep_separate_when_order_changes_and_same_frame_duplicate(self):
        tracker = EventTracker()
        tracker.observe(sample(0), [issue(), issue(), issue(600)])
        tracker.observe(sample(1), [issue(590), issue(115, title="人员未佩戴安全帽", confidence=0.98)])
        tracker.observe(sample(2), [issue(130), issue(580), issue(130, "PPE003", "安全带系挂异常")])
        self.assertEqual([e.interval.observations for e in tracker.events], [3, 3, 1])
        self.assertEqual(tracker.events[0].best_index, 25)
        self.assertEqual(tracker.events[0].best.bbox, [115, 100, 195, 200])
        self.assertEqual(tracker.events[0].interval.end_frame, 50)

    def test_local_track_associates_moving_person_and_vehicle(self):
        objects, events = TargetTracker(), EventTracker()
        for step in range(31):
            x = 50 + 20 * step
            visible = objects.update(step * 40, [
                ("人员", [x, 60, x + 115, 550]), ("车辆", [x, 100, x + 190, 300]),
            ])
            if step in (0, 25):
                events.observe(sample(step // 25, *visible), [issue(x), issue(x, "PIT006", "坑边机械")])
        self.assertEqual([e.interval.observations for e in events.events], [2, 2])
        self.assertEqual([e.interval.target_type for e in events.events], ["人员", "车辆"])
        self.assertEqual([e.interval.target_id for e in events.events], [1, 2])
        self.assertEqual(objects.update(2500, [("人员", visible[0].box)])[0].id, 3)

    def test_different_visible_subjects_do_not_merge_even_when_boxes_overlap(self):
        tracker = EventTracker()
        left = Target(1, "人员", [100, 50, 200, 450], 0)
        right = Target(2, "人员", [150, 50, 250, 450], 0)
        tracker.observe(sample(0, left, right), [issue(100)])
        tracker.observe(sample(1, left, right), [issue(170)])
        self.assertEqual(len(tracker.events), 2)

    def test_gap_bridges_short_miss_then_reopens_after_absence(self):
        tracker = EventTracker()
        for second in range(8):
            tracker.observe(sample(second), [issue()] if second in (0, 2, 3, 6, 7) else [])
        self.assertEqual([(e.interval.start_ms, e.interval.end_ms, e.interval.observations)
                          for e in tracker.events], [(0, 3040, 3), (6000, 7040, 2)])

    def test_unlocalized_observations_require_title_and_location(self):
        tracker = EventTracker()
        for second in (0, 1):
            tracker.observe(sample(second), [issue(None, location="门口"), issue(None, location="楼梯口"),
                                              issue(100, "OTH001", "问题一"), issue(100, "OTH001", "问题二")])
        self.assertEqual([e.interval.observations for e in tracker.events], [2, 2, 2, 2])

    def test_variable_rate_relative_timestamps(self):
        import av
        from PIL import Image
        with TemporaryDirectory() as folder:
            path = Path(folder) / "不等间隔.mp4"
            with av.open(path, "w") as output:
                stream = output.add_stream("mpeg4", rate=25)
                stream.cctx.width, stream.cctx.height, stream.cctx.pix_fmt = 64, 48, "yuv420p"
                for pts in [10, 12, 35, 75]:
                    frame = av.VideoFrame.from_image(Image.new("RGB", (64, 48), "gray"))
                    frame.pts, frame.time_base = pts, Fraction(1, 25)
                    output.mux(stream.encode(frame))
                output.mux(stream.encode())
            timings = [(i, start, end) for i, start, end, _ in decoded_video(path)]
            self.assertEqual(timings[:3], [(0, 0, 80), (1, 80, 1000), (2, 1000, 2600)])
            self.assertEqual(timings[-1][:2], (3, 2600))
