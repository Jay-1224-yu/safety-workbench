"""真实本地图像算法；外部模型模拟；业务写入仅在独立测试库。"""

import io
import json
import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PIL import Image, PngImagePlugin
from pydantic import ValidationError

import backend.api.ai as ai
from tests import test_workflow
from backend.equipment.equipment_media import AnalysisError
from backend.inspection.rectification_verification import ModelVerdict, compare_images, decode, render_evidence
from backend.platform.workflow_access import transaction


def scene_pair():
    # 固定随机纹理用于可重复的真实特征匹配；中心色块模拟同一部位变化。
    rng = np.random.default_rng(372)
    pixels = rng.integers(35, 220, (480, 640, 3), dtype=np.uint8)
    pixels[110:245, 145:290] = [205, 60, 70]
    after = pixels.copy()
    after[110:245, 145:290] = [40, 175, 85]
    return Image.fromarray(pixels), Image.fromarray(after)


def data(image, **kwargs):
    out = io.BytesIO()
    image.save(out, "PNG", **kwargs)
    return out.getvalue()


def model_verdict(**updates):
    return ModelVerdict(**({"result": "pass", "reason": "原位置防护已补齐，前后关键部位清晰。",
                           "confidence": .94, "same_location": True, "target_visible": True,
                           "evidence": [{"before_box": [210, 200, 480, 550], "after_box": [210, 200, 480, 550],
                                         "finding": "同一位置的防护发生可见变化"}]} | updates))


class VerificationImages(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(ai, "UPLOAD_DIR", self.root))
        self.vision = self.enterContext(patch.object(ai, "request_vision", return_value=model_verdict()))
        self.before, self.after = scene_pair()
        self.entry = {"original_path": str(self.root / "before.png"), "after_image": str(self.root / "after.png"),
                      "camera_image": None, "rectification_route": "construction", "recheck_model": "qwen3.8-flash",
                      "bbox_pixels": [145, 110, 289, 244], "title": "防护缺失"}
        Path(self.entry["original_path"]).write_bytes(data(self.before))
        Path(self.entry["after_image"]).write_bytes(data(self.after))

    def compare(self):
        return compare_images(ai, self.entry)

    def test_original_reuse_and_metadata_changes_fail_without_quality_or_model(self):
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("comment", "新文件名和元数据仍是同一照片")
        for content in (data(self.before), data(self.before, pnginfo=metadata, compress_level=1)):
            Path(self.entry["after_image"]).write_bytes(content)
            with patch.object(ai.QualityGate, "inspect", side_effect=AssertionError("不需质量或模型服务")):
                checked = compare_images(ai, self.entry, capture=lambda: self.fail("重复图不应抓拍"))
            self.assertEqual(checked.result, "fail")
            self.assertEqual(checked.verification["confidence"], 1)
            self.assertTrue(checked.verification["approval_blocked"])
            self.vision.assert_not_called()

    def test_real_alignment_difference_confidence_and_render(self):
        checked = self.compare()
        self.assertEqual(checked.result, "pass", checked.reason)
        report = checked.verification
        self.assertEqual(report["alignment"]["status"], "matched")
        self.assertGreater(report["difference"]["changed_ratio"], .02)
        self.assertTrue(report["difference"]["boxes"])
        self.assertTrue(report["evidence_validated"])
        self.assertEqual(report["confidence"], .94)
        self.assertIs(self.vision.call_args.args[2], ModelVerdict)
        for kind in ("before_marked", "after_marked", "difference"):
            im = decode(render_evidence(ai, {**self.entry, "verification": report}, kind))
            self.assertEqual(im.size, self.before.size)
        Path(self.entry["after_image"]).write_bytes(data(self.before))
        with self.assertRaisesRegex(Exception, "409"):
            render_evidence(ai, {**self.entry, "verification": report}, "difference")

    def test_perspective_and_translation_match_same_target(self):
        import cv2
        matrix = np.float32([[1, .006, 13], [-.004, 1, 9], [.00001, .00002, 1]])
        transformed = Image.fromarray(cv2.warpPerspective(np.asarray(self.after), matrix, self.after.size))
        Path(self.entry["after_image"]).write_bytes(data(transformed))
        checked = self.compare()
        self.assertEqual(checked.verification["alignment"]["status"], "matched")
        self.assertEqual(checked.result, "pass", checked.reason)

    def test_unrelated_scene_and_missing_target_never_pass(self):
        unrelated = Image.fromarray(np.random.default_rng(541).integers(25, 230, (480, 640, 3), dtype=np.uint8))
        Path(self.entry["after_image"]).write_bytes(data(unrelated))
        self.assertEqual(self.compare().result, "uncertain")
        self.vision.assert_not_called()
        Path(self.entry["after_image"]).write_bytes(data(self.after))
        self.entry["bbox_pixels"] = None
        self.assertEqual(self.compare().result, "uncertain")
        self.vision.assert_not_called()

    def test_low_confidence_wrong_target_unseen_location_and_empty_evidence(self):
        for updates in ({"confidence": .79}, {"same_location": False}, {"target_visible": False}, {"evidence": []},
                        {"evidence": [{"before_box": [800, 800, 950, 950], "after_box": [800, 800, 950, 950], "finding": "别处"}]},
                        {"evidence": [{"before_box": [0, 0, 1000, 1000], "after_box": [0, 0, 1000, 1000], "finding": "整图"}]}):
            with self.subTest(updates=updates):
                self.vision.return_value = model_verdict(**updates)
                checked = self.compare()
                self.assertEqual(checked.result, "uncertain")
                if "confidence" in updates:
                    self.assertEqual(checked.verification["confidence"], .79)
                    self.assertIn("低于", checked.reason)
                else:
                    self.assertFalse(checked.verification["evidence"])
        self.vision.return_value = model_verdict(result="fail")
        self.assertEqual(self.compare().result, "fail")

    def test_only_background_changed_does_not_prove_target_eliminated(self):
        other = self.before.copy()
        other.paste((0, 190, 45), (455, 302, 580, 407))
        Path(self.entry["after_image"]).write_bytes(data(other))
        checked = self.compare()
        self.assertEqual(checked.result, "uncertain")
        self.assertIn("框内未检测到", checked.reason)
        self.assertGreater(checked.verification["difference"]["changed_ratio"], 0)
        self.assertEqual(checked.verification["difference"]["target_changed_ratio"], 0)

    def test_difference_mask_keeps_unchanged_holes_and_correct_target(self):
        after = self.after.copy()
        after.paste(self.before.crop((180, 154, 245, 208)), (180, 154))
        Path(self.entry["after_image"]).write_bytes(data(after))
        checked = self.compare()
        self.assertEqual(checked.result, "pass")
        diff = decode(render_evidence(ai, {**self.entry, "verification": checked.verification}, "difference"))
        self.assertEqual(diff.getpixel((204, 186)), after.getpixel((204, 186)))
        self.assertNotEqual(diff.getpixel((165, 138)), after.getpixel((165, 138)))
        # 即便背景为绿色，斜纹仍呈图例所示的橙色，且保留未覆盖斜纹的底图。
        colors = {diff.getpixel((x, 138)) for x in range(160, 180)}
        self.assertIn((255, 139, 0), colors)
        self.assertGreater(len(colors), 1)
        self.assertGreater(checked.verification["difference"]["target_changed_ratio"], .5)

    def test_out_of_scope_storage_path_is_not_read_as_evidence(self):
        self.entry["after_image"] = str(Path(__file__))
        self.assertEqual(self.compare().result, "uncertain")
        self.vision.assert_not_called()

    def test_unreadable_quality_service_error_and_legacy_capture(self):
        Path(self.entry["after_image"]).write_bytes(data(Image.new("RGB", (640, 480), "black")))
        self.assertEqual(self.compare().result, "uncertain")
        self.vision.assert_not_called()
        Path(self.entry["after_image"]).write_bytes(data(self.after))
        self.vision.side_effect = AnalysisError(503, "mock offline")
        checked = self.compare()
        self.assertEqual(checked.result, "uncertain")
        self.assertIsNone(checked.verification["confidence"])
        self.assertEqual(checked.verification["alignment"]["status"], "matched")
        self.entry["rectification_route"] = None
        self.vision.reset_mock()
        self.assertIn("抓拍", self.compare().reason)
        self.vision.assert_not_called()
        Path(self.entry["after_image"]).unlink()
        self.assertEqual(self.compare().result, "uncertain")

    def test_schema_rejects_invalid_evidence_and_confidence(self):
        for update in ({"confidence": float("nan")}, {"confidence": 1.1}, {"confidence": True}, {"confidence": "0.9"},
                       {"evidence": [{"before_box": [500, 200, 100, 800], "after_box": [0, 0, 2, 2], "finding": "错框"}]},
                       {"evidence": [{"before_box": [0, 0, 1100, 800], "after_box": [0, 0, 2, 2], "finding": "越界"}]}):
            with self.assertRaises(ValidationError):
                model_verdict(**update)

    def test_stale_or_duplicate_camera_is_not_independent_evidence(self):
        camera = self.root / "camera.png"
        self.entry["camera_image"] = str(camera)
        self.entry["rectification_route"] = None
        for image in (self.before, self.after):
            metadata = PngImagePlugin.PngInfo()
            metadata.add_text("camera", "人工补充")
            camera.write_bytes(data(image, pnginfo=metadata))
            self.assertEqual(self.compare().result, "uncertain")
        self.vision.assert_not_called()


@unittest.skipUnless(re.fullmatch(r"inspection_test_[a-z0-9_]+", os.getenv("INSPECTION_TEST_DB", "")), "需要独立测试库")
class VerificationWorkflow(unittest.TestCase):
    headers = test_workflow.Workflow.headers
    call = test_workflow.Workflow.call
    run_task = test_workflow.Workflow.run_task

    def setUp(self):
        test_workflow.Workflow.setUp(self)
        self.pair_analysis.stop()
        self.quality_gate.stop()
        before, self.after = scene_pair()
        (self.root / "image/demo.png").write_bytes(data(before))
        self.vision.return_value = model_verdict()
        self.model.return_value.hazards[0].bbox = [220, 220, 450, 510]

    def claim(self, count=1):
        self.model.return_value.hazards *= count
        url, status = self.run_task({"equipment_id": "same", "project_id": self.p}, "worker", legacy=False)
        lid = status["projects"][0]["list_id"]
        items = self.call("GET", f"/rectification-lists/{lid}", "safety")["items"]
        order = self.call("POST", f"/rectification-lists/{lid}/claim", "safety",
                          {"item_ids": [i["item_id"] for i in items]}, 201)
        return url, lid, order["details"]

    def submit(self, did, content):
        return self.call("POST", f"/rectification-details/{did}/feedback", "safety", status=201,
                         files={"after": ("after.png", content)}, data_form="现场已处理")

    def test_identical_reject_resubmit_history_permissions_and_notification_entries(self):
        task, lid, (item,) = self.claim()
        did = item["detail_id"]
        base = f"/rectification-details/{did}"
        old = self.call("GET", base, "safety")
        same = Path(old["original_path"]).read_bytes()
        submitted = self.submit(did, same)
        self.vision.assert_not_called()
        first = self.call("GET", base, "contractor")
        report = first["feedback"][0]["verification"]
        self.assertTrue(report["approval_blocked"])
        approval = {"feedback_id": submitted["feedback_id"], "node": "contractor", "approved": True, "opinion": "核对"}
        self.call("POST", base + "/approve", "contractor", approval, 409)
        for suffix in ("before_marked?round_no=1", "after_marked?round_no=1", "difference?round_no=1"):
            self.assertEqual(self.client.get(base + "/evidence/" + suffix, headers=self.headers(self.staff["contractor"])).status_code, 200)
            self.assertEqual(self.client.get(base + "/evidence/" + suffix).status_code, 401)
            self.call("GET", base + "/evidence/" + suffix, "manager", status=403)
        flow = self.call("GET", f"/rectification-flows/{lid}", "safety")
        self.assertEqual(flow["items"][0]["verification"], report)
        checklist = self.call("GET", f"/rectification-lists/{lid}", "safety")
        self.assertEqual(checklist["items"][0]["verification"], report)
        self.assertTrue(self.call("GET", "/notifications", "contractor"))
        self.call("POST", base + "/approve", "contractor", {**approval, "approved": False})
        self.submit(did, data(self.after))
        current = self.call("GET", base, "contractor")
        self.assertEqual([f["result"] for f in current["feedback"]], ["fail", "pass"])
        self.assertEqual(current["feedback"][0]["verification"], report)
        old_flow_image = f"/rectification-flows/{lid}/items/{item['item_id']}/evidence/difference?feedback_id={submitted['feedback_id']}"
        self.call("GET", old_flow_image, "safety", status=409)
        self.call("POST", base + "/approve", "contractor", approval, 409)
        self.call("POST", base + "/approve", "contractor", {**approval, "feedback_id": current["feedback_id"]})
        self.assertEqual(self.call("GET", base, "safety")["current_node"], "done")
        self.assertEqual(self.call("GET", task, "worker")["projects"][0]["rectification"]["state"], "done")

    def test_batch_upload_results_atomic_approval_gate_and_current_project_name(self):
        _, lid, items = self.claim(2)
        entries = [{"detail_id": i["detail_id"], "description": "整改", "round_no": 0} for i in items]
        source = self.call("GET", f"/rectification-details/{items[0]['detail_id']}", "safety")["original_path"]
        response = self.client.post("/rectification-feedback/batch", headers=self.headers(self.staff["safety"]),
                                    data={"entries": json.dumps(entries)}, files=[
                                        ("after", ("new.png", data(self.after))),
                                        ("after", ("same.png", Path(source).read_bytes()))])
        self.assertEqual(response.status_code, 201, response.text)
        reviews = self.call("GET", "/rectifications?view=reviews", "contractor")
        self.assertEqual({r["review_result"] for r in reviews}, {"fail", "pass"})
        body = {"approved": True, "opinion": "已核实", "items": [
            {"detail_id": r["detail_id"], "feedback_id": r["feedback_id"], "node": "contractor"} for r in reviews]}
        self.call("POST", "/rectification-reviews/batch", "contractor", body, 409)
        for item in items:
            history = self.call("GET", f"/rectification-details/{item['detail_id']}", "contractor")
            self.assertEqual(history["approvals"], [])
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='更名后的具体项目' WHERE project_id=%s", (self.p,))
        self.assertEqual({r["project_name"] for r in self.call("GET", "/rectifications?view=reviews", "contractor")}, {"更名后的具体项目"})
        self.call("POST", "/rectification-reviews/batch", "contractor", {**body, "approved": False})
        self.assertEqual(self.call("GET", "/rectifications?view=reviews", "contractor"), [])

    def test_model_outage_stays_uncertain_with_local_evidence_and_human_review(self):
        _, lid, (item,) = self.claim()
        did = item["detail_id"]
        self.vision.side_effect = AnalysisError(503, "mock unavailable")
        submitted = self.submit(did, data(self.after))
        base = f"/rectification-details/{did}"
        current = self.call("GET", base, "contractor")
        self.assertEqual(current["current_node"], "contractor")
        review = current["feedback"][0]
        self.assertEqual(review["result"], "uncertain")
        self.assertIsNone(review["verification"]["confidence"])
        self.assertEqual(review["verification"]["alignment"]["status"], "matched")
        image = self.client.get(base + "/evidence/difference?round_no=1", headers=self.headers(self.staff["contractor"]))
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.headers["cache-control"], "private, no-store")
        self.call("POST", base + "/approve", "safety", {"feedback_id": submitted["feedback_id"],
                  "node": "contractor", "approved": True, "opinion": "不能自审"}, 403)
        self.call("POST", base + "/approve", "contractor", {"feedback_id": submitted["feedback_id"],
                  "node": "contractor", "approved": True, "opinion": "模型离线，已现场核对并确认防护补齐。"})
        self.assertEqual(self.call("GET", base, "safety")["current_node"], "done")

    def test_legacy_review_has_no_invented_structured_evidence(self):
        _, lid, (item,) = self.claim()
        did = item["detail_id"]
        submitted = self.submit(did, data(self.after))
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE ai_recheck SET verification=NULL WHERE feedback_id=%s", (submitted["feedback_id"],))
        detail = self.call("GET", f"/rectification-details/{did}", "contractor")
        self.assertIsNone(detail["feedback"][0]["verification"])
        self.assertIsNone(self.call("GET", f"/rectification-flows/{lid}", "contractor")["items"][0]["verification"])
        self.call("GET", f"/rectification-details/{did}/evidence/difference?round_no=1", "contractor", status=404)


if __name__ == "__main__":
    unittest.main()
