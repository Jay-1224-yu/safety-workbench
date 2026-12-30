"""真实本地质量算法，云端视觉与短信模拟，数据库流程仅在独立测试库执行。"""
import base64
import csv
import io
import os
from pathlib import Path
import re
import time
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image
from fastapi.testclient import TestClient

import backend.api.ai as ai
import main
from backend.equipment.media_quality import QualityGate
from tests.test_video_events import issue
from tests import test_workflow
from backend.video.video_events import Keyframe, VideoSummary
from backend.platform.workflow_access import transaction


def picture(kind="clear"):
    rng = np.random.default_rng(42)
    image = cv2.GaussianBlur(rng.integers(30, 230, (360, 480, 3), np.uint8), (3, 3), 0)
    if kind == "dark":
        image = (image / 5).astype(np.uint8)
    elif kind == "fog":
        image = (image / 5 + 160).astype(np.uint8)
    elif kind == "blur":
        image = cv2.GaussianBlur(image, (61, 61), 16)
    elif kind == "shift":
        image = cv2.warpAffine(image, np.float32([[1, 0, 105], [0, 1, 0]]), (480, 360), borderMode=cv2.BORDER_REFLECT)
    elif kind in ("black", "white", "covered"):
        image[:] = {"black": 0, "white": 255, "covered": 100}[kind]
    buf = io.BytesIO()
    Image.fromarray(image).save(buf, format="PNG")
    return buf.getvalue()


def findings(visibility="clear", hazards=True):
    observed = ai.ObservedHazard(**issue().model_dump(include=set(ai.ObservedHazard.model_fields)))
    return ai.Findings(site_type="房建施工", scene="模拟现场", hazards=[observed] if hazards else [],
                       review_notes=[], visibility=visibility,
                       quality_notes=["现场被遮挡，请补拍。"] if visibility != "clear" else [])


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(ai, "UPLOAD_DIR", self.root / "uploads"))
        self.enterContext(patch.object(ai, "retrieve", return_value=ai.Trace()))

    def test_black_white_covered_and_blurred_refuse_before_model_and_keep_original(self):
        with patch.object(ai, "request_findings") as model:
            for kind in ("black", "white", "covered", "blur"):
                with self.subTest(kind=kind):
                    data = picture(kind)
                    report = ai.build_report(data)
                    self.assertEqual((report.status, report.visibility, report.hazard_count),
                                     ("unable_to_judge", "unjudgeable", 0))
                    self.assertTrue(report.quality.rejected)
                    self.assertEqual(report.rows(), [])
                    self.assertIsNone(report.annotated_path)
                    self.assertEqual(Path(report.original_path).read_bytes(), data)
            model.assert_not_called()

    def test_clear_frame_calls_chosen_model_and_remains_usable(self):
        with patch.object(ai, "request_findings", return_value=findings()) as model:
            report = ai.build_report(picture(), model="deepseek-flash")
        self.assertEqual((report.status, report.hazard_count), ("detected", 1))
        self.assertFalse(report.quality.rejected)
        self.assertEqual(model.call_args.kwargs, {"model": "deepseek-flash"})

    def test_low_light_and_fog_send_original_first_and_preserve_original_evidence(self):
        for kind, treatment in (("dark", "低照度增强"), ("fog", "保守去雾")):
            with self.subTest(kind=kind), patch.object(ai, "request_vision", return_value=findings()) as model:
                data = picture(kind)
                report = ai.build_report(data)
                urls = model.call_args.args[0]
                self.assertEqual(len(urls), 2)
                self.assertEqual(base64.b64decode(urls[0].split(",", 1)[1]), data)
                self.assertEqual(report.quality.enhancements, [treatment])
                self.assertEqual(report.visibility, "partial")
                self.assertNotEqual(report.quality.camera_shift, "本段首个清晰参考画面")
                self.assertEqual(Path(report.original_path).read_bytes(), data)

    def test_large_partial_occlusion_cannot_be_marked_clear_by_model(self):
        with Image.open(io.BytesIO(picture())) as image:
            pixels = np.array(image)
        pixels[:, pixels.shape[1] // 3:] = 100
        buffer = io.BytesIO()
        Image.fromarray(pixels).save(buffer, format="PNG")
        with patch.object(ai, "request_findings", return_value=findings(hazards=False)):
            report = ai.build_report(buffer.getvalue())
        self.assertEqual(report.visibility, "partial")
        self.assertTrue(any("缺少纹理" in note for note in report.review_notes))

    def test_semantic_refusal_clears_hallucinated_hazards_and_predictions(self):
        raw = findings("unjudgeable")
        with patch.object(ai, "request_findings", return_value=raw):
            image = ai.equipment_image(picture(), "camera.jpg", model=None, camera="rtsp://mock/live")
        self.assertEqual((image.report.status, image.report.hazard_count, image.predictions),
                         ("unable_to_judge", 0, []))
        ai.aggregate_images([image])
        self.assertEqual(image.report.status, "unable_to_judge")
        self.assertEqual(len(raw.hazards), 1)

    def test_partial_view_keeps_visible_hazard_and_drops_uncertain_evidence(self):
        raw = findings("partial")
        unknown = raw.hazards[0].model_copy(update={"evidence": "看不清头部，疑似未戴安全帽", "location": "后方"})
        raw.hazards.append(unknown)
        value, hazards = ai.evaluate_frame(raw, 480, 360)
        self.assertEqual(len(hazards), 1)
        self.assertTrue(any("后方" in note for note in value.review_notes))
        partial = findings("partial", hazards=False).model_copy(update={"quality_notes": [], "review_notes": []})
        value, hazards = ai.evaluate_frame(partial, 480, 360)
        self.assertFalse(hazards)
        self.assertTrue(value.review_notes)

    def test_missing_model_visibility_refuses_conservatively(self):
        legacy = findings().model_dump(exclude={"visibility", "quality_notes"})
        with patch.object(ai, "request_vision", return_value=ai.Findings(**legacy)):
            raw = ai.request_findings("mock")
        report, hazards = ai.evaluate_frame(raw, 480, 360)
        self.assertEqual(report.visibility, "unjudgeable")
        self.assertFalse(hazards)

    def test_unseen_lanyard_connection_is_reviewed_without_asserting_missing_attachment(self):
        raw = findings()
        raw.hazards = [raw.hazards[0].model_copy(update={
            "hazard_code": "PPE003", "title": "安全带未见可靠系挂点",
            "evidence": "作业人员背部安全带未见与结构可靠挂点的连接。",
        })]
        result, hazards = ai.evaluate_frame(raw, 480, 360)
        self.assertFalse(hazards)
        self.assertEqual(result.visibility, "partial")
        self.assertTrue(result.review_notes)
        raw.hazards[0].evidence = "作业人员安全带挂钩清晰可见，脱开并垂落在腰侧，未与锚点连接。"
        _, hazards = ai.evaluate_frame(raw, 480, 360)
        self.assertEqual(len(hazards), 1)

    def test_reference_shift_and_independent_gate_do_not_mix_devices(self):
        gate = QualityGate()
        self.assertIn("参考画面", gate.inspect(picture())[0].camera_shift)
        moved = gate.inspect(picture("shift"))[0]
        self.assertEqual(moved.camera_shift, "相对本段参考画面明显变化")
        self.assertTrue(any("镜头视角" in note for note in moved.issues))
        self.assertEqual(QualityGate().inspect(picture("shift"))[0].camera_shift, "本段首个清晰参考画面")

    def test_video_mixed_quality_counts_all_keyframes_and_retains_refusal_evidence(self):
        source = self.root / "clip.mp4"
        source.write_bytes(b"isolated-video-identity")
        frames = [Keyframe(i, i * 1000, i * 1000 + 40, [], picture(kind))
                  for i, kind in enumerate(("black", "black", "clear", "covered", "clear"))]
        summary = VideoSummary(str(source))
        with patch("backend.video.video_analysis.keyframes", return_value=iter(frames)), patch.object(
                ai, "request_findings", return_value=findings()):
            reports = list(ai.video_reports(source, summary))
        self.assertEqual((summary.keyframe_count, summary.model_calls, summary.unjudgeable_count), (5, 2, 3))
        self.assertTrue(any(r.report.status == "unable_to_judge" for r in reports))
        self.assertTrue(all(not r.predictions for r in reports if r.report.status == "unable_to_judge"))
        self.assertEqual(summary.event_count, 1)

    def test_rectification_refuses_unclear_after_photo_before_model(self):
        from backend.inspection.remediation import compare_images
        ai.UPLOAD_DIR.mkdir(exist_ok=True)
        before, after = ai.UPLOAD_DIR / "before.png", ai.UPLOAD_DIR / "after.png"
        before.write_bytes(picture())
        after.write_bytes(picture("black"))
        entry = {"original_path": str(before), "after_image": str(after), "camera_image": None,
                 "rectification_route": "contractor"}
        with patch.object(ai, "request_vision") as model:
            verdict = compare_images(ai, entry)
        self.assertEqual(verdict.result, "uncertain")
        self.assertIn("整改照片画面不清", verdict.reason)
        model.assert_not_called()


@unittest.skipUnless(re.fullmatch(r"inspection_test_[a-z0-9_]+", os.getenv("INSPECTION_TEST_DB", "")), "独立测试库")
class QualityWorkflowTests(unittest.TestCase):
    headers = test_workflow.Workflow.headers
    call = test_workflow.Workflow.call

    def setUp(self):
        # 报告文件须位于服务已允许的 uploads 根目录内，才能验证真实取证接口。
        evidence_root = ai.UPLOAD_DIR
        evidence_root.mkdir(parents=True, exist_ok=True)
        with patch.object(test_workflow, "TemporaryDirectory", side_effect=lambda: TemporaryDirectory(
                dir=evidence_root, prefix="quality-test-")):
            test_workflow.Workflow.setUp(self)
        self.quality_gate.stop()
        self.client = TestClient(main.app, base_url="http://localhost", client=("127.0.0.1", 7200))
        self.addCleanup(self.client.close)
        (self.root / "image/demo.png").write_bytes(picture("black"))
        (self.root / "image/clear.png").write_bytes(picture())
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='城北教学楼扩建工程（质量测试）' WHERE project_id=%s", (self.p,))
            cur.execute("UPDATE project SET project_name='河滨道路改造工程（质量测试）' WHERE project_id=%s", (self.q,))
            cur.execute("UPDATE equipment SET equipment_url='clear.png' WHERE project_id=%s AND equipment_id='another'", (self.p,))

    def finish(self, items):
        created = self.call("POST", "/inspection/tasks", "worker", {"equipment_ids": items, "project_id": self.p}, 201)
        url = "/inspection/tasks/" + created["task_id"]
        self.call("POST", url + "/start", "worker", {}, 202)
        for _ in range(200):
            value = self.call("GET", url, "worker")
            if value["finished"]:
                return url, value
            time.sleep(0.05)
        self.fail("质量巡检未结束")

    def test_refusal_has_no_dispatch_or_notifications_and_survives_list_history_export_and_permissions(self):
        self.model.return_value = findings()
        url, result = self.finish(["same"])
        self.assertEqual((result["success_count"], result["hazard_count"], result["quality_review_count"]), (1, 0, 1))
        self.model.assert_not_called()
        detail, = result["details"]
        self.assertEqual(detail["result"]["results"][0]["report"]["status"], "unable_to_judge")
        evidence = self.client.get(url + f"/images/{detail['id']}/0", headers=self.headers(self.staff["worker"]))
        self.assertEqual((evidence.status_code, evidence.content), (200, picture("black")))
        self.assertIsNone(result["projects"][0]["list_id"])
        raw = self.call("GET", url + "/rectification-list", "worker")
        self.assertEqual((raw["item_count"], len(raw["review_frames"])), (0, 1))
        response = self.client.get(url + "/rectification-list?format=csv", headers=self.headers(self.staff["worker"]))
        row, = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        self.assertIn("无法判定", row["复核说明或失败原因"])
        listed = self.call("GET", "/inspection/tasks", "worker")
        self.assertEqual(next(t for t in listed["items"] if t["task_id"] == result["task_id"])["quality_review_count"], 1)
        history = self.call("GET", "/monitor/history", self.headers(self.owner), params={"project_id": self.p})
        self.assertEqual(history["items"][0]["quality_review_count"], 1)
        feedback = {"image_index": 0, "label": "clear", "note": "模拟复核"}
        self.call("POST", url + "/detection-feedback/" + str(detail["id"]), "contractor", feedback, 422)
        self.call("GET", url, self.ops, status=403)
        self.assertEqual(self.call("GET", "/notifications", "safety"), [])
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT COUNT(*) n FROM ai_hazard WHERE task_id=%s", (result["task_id"],))
            self.assertEqual(cur.fetchone()["n"], 0)

    def test_batch_retains_clear_device_hazard_and_refusal_device_without_false_clear(self):
        self.model.return_value = findings()
        url, result = self.finish(["same", "another"])
        self.assertEqual((result["success_count"], result["hazard_count"], result["quality_review_count"]), (2, 1, 1))
        by_device = {d["equipment_id"]: d for d in result["details"]}
        self.assertEqual(by_device["same"]["result"]["unjudgeable_count"], 1)
        self.assertEqual(by_device["another"]["hazard_count"], 1)
        raw = self.call("GET", url + "/rectification-list", "worker")
        self.assertEqual((len(raw["items"]), len(raw["review_frames"])), (1, 1))
        self.assertEqual(self.model.call_count, 1)

    def test_scheduled_rtsp_capture_refuses_before_model_and_produces_review_only(self):
        from backend.inspection.inspection_schedule import dispatch_due
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE equipment SET equipment_url='rtsp://quality.invalid/live' "
                        "WHERE project_id=%s AND equipment_id='same'", (self.p,))
        plan = self.call("POST", "/inspection/schedules", self.headers(self.owner), {
            "name": "质量门槛模拟计划", "project_ids": [self.p], "frequency": "once",
            "run_at": "2099-12-17T09:00:00+08:00",
        }, 201)
        with patch.object(ai, "capture_camera", return_value=picture("black")) as capture:
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE inspection_schedule SET next_run_at=UTC_TIMESTAMP(3) WHERE id=%s", (plan["id"],))
            with ai.task_queue.connect() as db:
                dispatch_due(db)
            state = next(p for p in self.call("GET", "/inspection/schedules", self.headers(self.owner)) if p["id"] == plan["id"])
            url = "/inspection/tasks/" + state["last_task_id"]
            for _ in range(200):
                result = self.call("GET", url, self.headers(self.owner))
                if result["finished"]:
                    break
                time.sleep(0.05)
            self.assertTrue(result["finished"])
            self.assertEqual((result["inspection_mode"], result["success_count"], result["hazard_count"],
                              result["quality_review_count"]), ("network", 1, 0, 1))
            capture.assert_called_once()
            self.model.assert_not_called()
            self.assertIsNone(result["projects"][0]["list_id"])


if __name__ == "__main__":
    unittest.main()
