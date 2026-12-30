"""运行 python -m unittest -v test_equipment，无需 MySQL 或模型密钥。"""
import io
import base64
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from pydantic import ValidationError
from PIL import Image

import backend.api.ai as ai
import backend.equipment.equipment_media as media
from backend.equipment.media_quality import FrameQuality


class EquipmentTests(unittest.TestCase):
    def setUp(self):
        # 固定色块只用于文件、去重及事件流程，真实质量门槛在 test_video_quality 验证。
        self.enterContext(patch.object(ai.QualityGate, "inspect", return_value=(FrameQuality(
            brightness=128, sharpness=100, dark_fraction=0, bright_fraction=0, flat_fraction=0), None)))
        self.enterContext(patch.dict(os.environ, INSPECTION_WORKER="0"))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(media, "MEDIA_ROOT", self.root))
        self.enterContext(patch.object(ai, "UPLOAD_DIR", self.root / "uploads"))
        self.photo = self.root / "image" / "图片1.jpg"
        self.photo.parent.mkdir()
        Image.new("RGB", (64, 48), "gray").save(self.photo)
        self.video = self.root / "video" / "视频1.mp4"
        self.video.parent.mkdir()
        self.db = MagicMock()
        self.db.__enter__.return_value = self.db
        self.cursor = self.db.cursor.return_value.__enter__.return_value
        self.cursor.fetchall.return_value = [("[图片1.jpg]",)]
        self.cursor.executemany.side_effect = lambda sql, values: len(values)
        self.enterContext(patch.object(ai, "open_hazard_db", return_value=self.db))
        self.findings = ai.Findings(
            site_type="房建施工", scene="测试", review_notes=[],
            hazards=[ai.ObservedHazard(
                title="测试", severity="中", confidence=0.8, location="测试", evidence="测试",
                consequence="测试", recommendation="测试", bbox=[0, 0, 500, 500],
            )],
        )
        self.model = self.enterContext(patch.object(ai, "request_findings", return_value=self.findings))

    def make_video(self, count, fps=25, values=None):
        if not shutil.which("ffmpeg"):
            self.skipTest("本机未安装 FFmpeg")
        pixels = b"".join(bytes([n]) * (64 * 48 * 3) for n in (values or [i * 50 for i in range(count)]))
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", "64x48", "-r", str(fps), "-i", "pipe:0", "-c:v", "mpeg4", str(self.video),
        ], input=pixels, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_mixed_media_deduplicates_and_saves_once(self):
        self.make_video(5)
        self.cursor.fetchall.return_value = [
            ('["图片1.jpg","video/视频1.mp4"]',), (str(self.photo),),
        ]
        data = ai.inspect_equipment(ai.EquipmentRequest(equipment_id=" E1 ").equipment_id).model_dump()
        self.assertEqual(self.cursor.execute.call_args.args[1], ("E1",))
        self.assertEqual((data["media_count"], data["analyzed_count"], data["hazard_count"]), (2, 3, 2))
        self.assertEqual([item["frame_index"] for item in data["results"]], [None, 0, 4])
        self.assertTrue(data["results"][2]["evidence_only"])
        self.assertEqual(self.model.call_count, 3)
        self.assertEqual(len(self.cursor.executemany.call_args.args[1]), 2)
        self.cursor.executemany.assert_called_once()
        self.db.commit.assert_called_once()
        for item, gray in zip(data["results"], [128, 0]):
            report = item["report"]
            with Image.open(report["original_path"]) as frame:
                self.assertAlmostEqual(frame.convert("L").getpixel((20, 20)), gray, delta=5)
            self.assertTrue(Path(report["annotated_path"]).is_file())
            self.assertEqual(Path(report["annotated_path"]).parent, ai.UPLOAD_DIR)

    def test_equipment_annotations_keep_original_and_history(self):
        original = self.photo.read_bytes()
        paths = []
        for _ in range(2):
            report = ai.inspect_equipment("E1")
            row, = report.results[0].report.rows()
            row = row.model_dump()
            self.assertEqual(row["original_path"], str(self.photo))
            target = Path(row["annotated_path"])
            self.assertEqual(target.parent, ai.UPLOAD_DIR)
            saved, = self.cursor.executemany.call_args.args[1]
            self.assertEqual(saved[ai.DB_COLUMNS.index("annotated_path")], str(target))
            paths.append(target)
        self.assertNotEqual(*paths)
        self.assertTrue(all(path.is_file() for path in paths))
        self.assertEqual(self.photo.read_bytes(), original)
        self.assertEqual(list(self.photo.parent.iterdir()), [self.photo])

    def test_short_clips_do_not_duplicate_frames(self):
        for count in (1, 2):
            self.make_video(count)
            self.assertEqual([i for i, _ in media.extract_frames(self.video)], list(range(count)))

    def test_internal_rows_and_image_analysis(self):
        report = ai.inspect_equipment("E1")
        frame, = report.results
        self.assertEqual(report.equipment_id, "E1")
        self.assertEqual(frame.media_path, str(self.photo))
        self.assertIsNone(frame.frame_index)
        row, = frame.report.rows()
        self.assertEqual(row.x2, 31)
        upload = ai.analyze_image(self.photo.read_bytes())
        self.assertEqual(upload.hazard_count, 1)
        self.assertEqual(self.db.commit.call_count, 2)

    def test_equipment_identifier_validation(self):
        self.assertEqual(ai.EquipmentRequest(equipment_id=" E1 ").equipment_id, "E1")
        for value in ("", " ", None):
            with self.assertRaises(ValidationError):
                ai.EquipmentRequest(equipment_id=value)
        self.cursor.execute.assert_not_called()
        self.model.assert_not_called()

    def test_no_hazards(self):
        self.model.return_value = ai.Findings(scene="测试", hazards=[], review_notes=["模糊"])
        report = ai.inspect_equipment("E1")
        self.assertEqual(report.results[0].report.status, "needs_review")
        self.assertEqual(report.hazard_count, 0)
        self.cursor.executemany.assert_not_called()

    def test_invalid_device_and_media(self):
        for records, code in [([], 404), ([(None,)], 422), ([("不存在.jpg",)], 422),
                              ([("../图片1.jpg",)], 422), ([("文档.txt",)], 415),
                              ([("[图片1.jpg,不存在.jpg]",)], 422)]:
            self.cursor.fetchall.return_value = records
            with self.assertRaises(ai.AnalysisError) as error:
                ai.inspect_equipment("E1")
            self.assertEqual(error.exception.status, code)
        self.model.assert_not_called()
        self.db.commit.assert_not_called()

    def test_later_model_failure_prevents_partial_insert(self):
        shutil.copyfile(self.photo, self.photo.with_name("图片2.jpg"))
        ai.UPLOAD_DIR.mkdir()
        previous = ai.UPLOAD_DIR / "图片1_标注.png"
        previous.write_bytes(b"previous")
        before = set(self.photo.parent.iterdir())
        self.cursor.fetchall.return_value = [("[图片1.jpg,图片2.jpg]",)]
        self.model.side_effect = [self.findings, ai.AnalysisError(502, "模拟错误")]
        with self.assertRaises(ai.AnalysisError) as error:
            ai.inspect_equipment("E1")
        self.assertEqual(error.exception.status, 502)
        self.assertIn("图片2.jpg", str(error.exception))
        self.assertEqual(set(self.photo.parent.iterdir()), before)
        self.assertEqual(list(ai.UPLOAD_DIR.iterdir()), [previous])
        self.assertEqual(previous.read_bytes(), b"previous")
        self.cursor.executemany.assert_not_called()
        self.db.commit.assert_not_called()

    def test_video_rows_include_frame_numbers(self):
        self.make_video(4)
        self.cursor.fetchall.return_value = [(self.video.name,)]
        report = ai.inspect_equipment("E2")
        self.assertEqual([frame.frame_index for frame in report.results], [0, 3])
        self.assertEqual(report.hazard_count, 1)
        event = report.results[0].report.hazards[0].video_event
        self.assertEqual((event.start_frame, event.end_frame, event.start_ms, event.end_ms), (0, 3, 0, 160))
        self.assertEqual([f.image_index for f in report.results[0].report.hazards[0].evidence_frames], [0, 1])
        for frame in report.results:
            self.assertEqual(frame.media_path, str(self.video))
            self.assertEqual(frame.media_type, "video")
            self.assertTrue(Path(frame.report.original_path).is_file())
        self.db.commit.assert_called_once()

    def test_video_continuous_missing_helmet_and_separate_files(self):
        self.make_video(13, 2, [70] * 13)
        shutil.copyfile(self.video, self.video.with_name("独立录像.mp4"))
        self.findings.hazards[0].hazard_code = "PPE001"
        self.findings.hazards[0].title = "未戴安全帽"
        report = ai.build_equipment_report("E2", "P1", ["[视频1.mp4,独立录像.mp4,视频1.mp4]"])
        self.assertEqual((report.media_count, report.analyzed_count, report.hazard_count), (2, 14, 2))
        self.assertEqual([v.decoded_count for v in report.videos], [13, 13])
        self.assertEqual(len(report.results), 4)
        for index, frame in enumerate(report.results):
            if frame.evidence_only:
                self.assertFalse(frame.report.rows())
                continue
            h, = frame.report.hazards
            self.assertEqual((h.video_event.start_ms, h.video_event.end_ms, h.video_event.observations), (0, 6500, 7))
            self.assertEqual([f.image_index for f in h.evidence_frames], [index, index + 1])
            self.assertEqual((frame.report.marked_count, len(frame.report.rows())), (1, 1))
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(len(list(ai.UPLOAD_DIR.iterdir())), 6)

    def test_video_finds_subsecond_change_between_old_samples(self):
        self.make_video(24, 4, [20] * 5 + [220] + [20] * 18)
        clear = ai.Findings(site_type="房建施工", scene="正常", hazards=[], review_notes=[])
        def detect(url, *, model):
            self.assertEqual(model, "qwen3.8-flash")
            with Image.open(io.BytesIO(base64.b64decode(url.split(",")[1]))) as im:
                return self.findings if im.getpixel((32, 24))[0] > 180 else clear
        self.model.side_effect = detect
        report = ai.build_equipment_report("E2", "P1", [self.video.name], model="qwen3.8-flash")
        self.assertEqual((report.videos[0].decoded_count, report.videos[0].duration_ms), (24, 6000))
        self.assertEqual((report.analyzed_count, report.hazard_count), (8, 1))
        record, = (frame for frame in report.results if frame.report.hazards)
        self.assertEqual(sum(frame.audit_sample for frame in report.results), 3)
        self.assertEqual((record.frame_index, record.frame_time_ms), (5, 1250))
        event = record.report.hazards[0].video_event
        self.assertEqual((event.start_ms, event.end_ms, event.observations), (1250, 1500, 1))

    def test_best_frame_boxes_and_independent_times_on_shared_evidence(self):
        self.make_video(5, 1)
        original = self.findings.hazards[0]
        def observation(*items):
            return self.findings.model_copy(update={"hazards": list(items)})
        def head(x, certainty):
            return original.model_copy(update={"hazard_code": "PPE001", "title": "未戴安全帽",
                                               "bbox": [x, 100, x + 120, 200], "confidence": certainty})
        self.model.side_effect = [
            observation(head(50, .6)), observation(head(70, .8), head(650, .6)),
            observation(head(85, .95), head(640, .92)), observation(head(90, .8)), observation(),
        ]
        result = ai.build_equipment_report("E2", "P1", [self.video.name])
        self.assertEqual((result.hazard_count, result.analyzed_count), (2, 5))
        frame, = (record for record in result.results if record.report.hazards)
        self.assertEqual((frame.frame_index, frame.frame_time_ms, frame.report.marked_count), (2, 2000, 2))
        self.assertEqual([(h.video_event.start_ms, h.video_event.end_ms, h.video_event.observations)
                          for h in frame.report.hazards], [(0, 4000, 4), (1000, 3000, 2)])
        with Image.open(frame.report.annotated_path) as annotated:
            for row in frame.report.rows():
                r, g, b = annotated.getpixel((row.x1, row.y1))
                self.assertTrue(r > 200 and g < 90 and b < 90)
        self.assertEqual([[result.results[e.image_index].frame_index for e in h.evidence_frames]
                          for h in frame.report.hazards], [[0, 2, 3], [1, 2]])
        self.assertEqual(len(list(ai.UPLOAD_DIR.iterdir())), 6)

    def test_video_replaced_during_analysis_fails_without_committing(self):
        self.make_video(3, 1)
        def changed(url, *, model=None):
            data = self.video.stat()
            os.utime(self.video, ns=(data.st_atime_ns, data.st_mtime_ns + 1000000000))
            return self.findings
        self.model.side_effect = changed
        self.cursor.fetchall.return_value = [(self.video.name,)]
        with self.assertRaisesRegex(ai.AnalysisError, "录像已更新"):
            ai.inspect_equipment("E2")
        self.cursor.executemany.assert_not_called()
        self.assertFalse(ai.UPLOAD_DIR.exists())

    def test_video_notes_without_alerts_and_unreadable_source(self):
        self.make_video(4, 1)
        self.model.return_value = ai.Findings(scene="待复核", hazards=[], review_notes=["模糊"])
        report = ai.build_equipment_report("E2", "P1", [self.video.name])
        self.assertEqual((report.analyzed_count, report.hazard_count, len(report.results)), (4, 0, 1))
        self.assertEqual(report.results[0].report.status, "needs_review")
        self.assertEqual(report.results[0].report.review_notes, ["模糊"])
        before = list(ai.UPLOAD_DIR.iterdir())
        self.video.write_bytes(b"invalid")
        with self.assertRaises(ai.AnalysisError) as error:
            ai.build_equipment_report("E2", "P1", ["[图片1.jpg,视频1.mp4]"])
        self.assertEqual(error.exception.status, 422)
        self.assertEqual(list(ai.UPLOAD_DIR.iterdir()), before)

    def test_video_failure_preserves_original_and_no_partial_rows(self):
        self.make_video(4, 1)
        self.cursor.fetchall.return_value = [("[图片1.jpg,视频1.mp4]",)]
        self.model.side_effect = [self.findings, self.findings, ai.AnalysisError(502, "模拟错误")]
        with self.assertRaisesRegex(ai.AnalysisError, "视频1.mp4"):
            ai.inspect_equipment("E2")
        self.assertTrue(self.video.exists() and self.photo.exists())
        self.assertEqual(list(ai.UPLOAD_DIR.iterdir()), [])
        self.cursor.executemany.assert_not_called()

    def test_latest_capture_only_decodes_last_frame(self):
        self.make_video(4, 1)
        with patch("backend.video.video_analysis.NanoDet") as detector:
            with Image.open(io.BytesIO(media.last_video_frame(self.video))) as image:
                self.assertAlmostEqual(image.getpixel((20, 20))[0], 150, delta=5)
            detector.assert_not_called()
            self.model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
