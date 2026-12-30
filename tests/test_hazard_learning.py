"""Exercise feedback and event linking against an explicitly selected isolated MySQL schema."""
import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

import backend.api.ai as ai
import backend.equipment.equipment_media as equipment_media
import main
from backend.inspection.hazard_evaluation import combine_samples, metrics
from backend.equipment.media_quality import FrameQuality
from tests.test_workflow import image_bytes
from backend.platform.workflow_access import issue, transaction

DB = os.getenv("INSPECTION_TEST_DB", "")
URL = "/inspection/tasks"


@unittest.skipUnless(re.fullmatch(r"inspection_test_[a-z0-9_]+", DB), "需要独立测试库")
class HazardLearningTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(ai.QualityGate, "inspect", return_value=(FrameQuality(
            brightness=128, sharpness=100, dark_fraction=0, bright_fraction=0, flat_fraction=0), None)))
        self.queue = ai.task_queue

        def connect():
            db = ai.open_hazard_db()
            db.select_db(DB)
            return db

        self.enterContext(patch.object(self.queue, "connect", connect))
        self.enterContext(patch.dict(os.environ, INSPECTION_WORKER="0"))
        ai.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        temp = self.enterContext(TemporaryDirectory(dir=ai.UPLOAD_DIR, prefix="hazard-learning-test-"))
        self.enterContext(patch.object(ai, "UPLOAD_DIR", Path(temp) / "evidence"))
        self.enterContext(patch.object(equipment_media, "MEDIA_ROOT", Path(temp)))
        (Path(temp) / "image").mkdir()
        picture = image_bytes("red")
        (Path(temp) / "image/a.png").write_bytes(picture)
        (Path(temp) / "image/b.png").write_bytes(picture)
        (Path(temp) / "image/clear.png").write_bytes(image_bytes("green"))
        self.capture = self.enterContext(patch.object(ai, "capture_camera", return_value=picture))
        hazard = ai.ObservedHazard(
            title="基坑积水", hazard_code="PIT002", severity="中", confidence=0.8,
            location="基坑底部左侧", evidence="基坑底部左侧可见成片积水。", consequence="影响基坑施工。",
            recommendation="核实积水和排水设施。", bbox=[100, 200, 700, 800],
        )
        self.findings = ai.Findings(site_type="房建施工", scene="基坑现场", hazards=[hazard], review_notes=[])
        self.model = self.enterContext(patch.object(ai, "request_findings", return_value=self.findings))
        self.tag = uuid4().hex[:10]
        self.project, self.other = self.tag + "p", self.tag + "q"
        self.camera, self.photos, self.clean = self.tag + "cam", self.tag + "img", self.tag + "clear"
        with transaction(self.queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (self.tag + "监管",))
            self.bureau = issue(cur, self.tag + "bureau", "测试监管", 1, cur.lastrowid)
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'施工企业')", (self.tag + "施工",))
            org = cur.lastrowid
            self.unit = issue(cur, self.tag + "unit", "测试施工单位", 1, org)
            self.reviewer = issue(cur, self.tag + "review", "测试审核", 2, org, self.unit["user_id"])
            self.safety = issue(cur, self.tag + "safety", "测试安全员", 2, org, self.unit["user_id"])
            cur.executemany("INSERT INTO project(project_id,project_name) VALUES(%s,%s)",
                            [(self.project, "模拟一号基坑项目"), (self.other, "模拟二号基坑项目")])
            cur.executemany("INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,%s)",
                            [(self.project, self.reviewer["user_id"], "contractor"),
                             (self.project, self.safety["user_id"], "safety")])
            cur.executemany(
                "INSERT INTO equipment(id,equipment_id,project_id,equipment_url,equipment_status)"
                " VALUES(%s,%s,%s,%s,'1')",
                [(int(uuid4().hex[:7], 16), device, self.project, source) for device, source in (
                    (self.camera, "rtsp://127.0.0.1/fixture"),
                    (self.photos, '["a.png","b.png"]'), (self.clean, "clear.png"))],
            )
        self.client = self.enterContext(TestClient(main.app, base_url="http://127.0.0.1",
                                                 client=("127.0.0.1", 18000)))

    def call(self, method, url, *, actor=None, data=None, status=200):
        response = self.client.request(method, url, json=data,
                                       headers={"Authorization": "Bearer " + (actor or self.bureau)["access_token"]})
        self.assertEqual(response.status_code, status, response.text[:600])
        return response.json()

    def run_task(self, equipment, actor=None):
        data = self.call("POST", URL, actor=actor, data={"equipment_ids": [equipment]}, status=201)
        base = URL + "/" + data["task_id"]
        self.call("POST", base + "/start", actor=actor, status=202)
        with self.queue.connect() as db:
            job = self.queue.claim(db)
        self.assertEqual(job.task_id, data["task_id"])
        self.queue.execute(job)
        report = self.call("GET", base, actor=actor)
        self.assertEqual(report["status"], 2, report)
        return base, report["details"][0]

    def test_feedback_pool_captures_positive_negative_and_no_hazard_samples(self):
        base, detail = self.run_task(self.photos)
        self.assertEqual(detail["hazard_count"], 1)
        frame, duplicate = detail["result"]["results"]
        entry, = frame["report"]["hazards"]
        self.assertEqual(entry["observation_count"], 2)
        self.assertTrue(duplicate["evidence_only"])
        self.assertEqual([ref["image_index"] for ref in entry["evidence_frames"]], [0, 1])
        endpoint = base + "/detection-feedback/" + str(detail["id"])
        data = {"image_index": 0, "hazard_index": 0, "label": "accepted"}
        mark = self.call("POST", endpoint, data=data)
        self.assertEqual(self.call("POST", endpoint, data=data)["id"], mark["id"])
        self.call("POST", endpoint, data=dict(data, image_index=99), status=404)
        self.call("POST", endpoint, data=dict(data, label="false_positive", note="积水为防尘布反光"))
        bad = {"image_index": 1, "label": "missed", "hazard_code": "PPE001", "bbox": [400, 5, 300, 800], "note": "未戴帽"}
        self.call("POST", endpoint, data=bad, status=422)
        missed = self.call("POST", endpoint, data=dict(bad, bbox=[30, 50, 300, 800]))
        self.call("POST", base + "/detection-feedback/withdraw/" + str(missed["id"]), data={})
        self.call("POST", endpoint, data=dict(bad, bbox=[30, 50, 300, 800]))
        self.model.return_value = self.findings.model_copy(update={"hazards": []})
        clean_base, clean = self.run_task(self.clean)
        self.call("POST", clean_base + "/detection-feedback/" + str(clean["id"]),
                  data={"image_index": 0, "label": "clear"})
        pool = self.call("POST", "/inspection/detection-feedback/export",
                         data={"task_ids": [base.split("/")[-1], clean_base.split("/")[-1]]})
        self.assertEqual({row["label"] for row in pool["samples"]}, {"false_positive", "missed", "clear"})
        self.assertTrue(all(row["snapshot"]["prompt_revision"] for row in pool["samples"]))
        self.assertTrue(all(row["snapshot"]["prediction_source"] == "original" for row in pool["samples"]))
        self.assertEqual(self.call("GET", base + "/rectification-list")["item_count"], 1)
        dataset = combine_samples([pool])
        summary = metrics(dataset["frames"])
        self.assertEqual(summary["verified_clear_frames"], 1)
        self.assertEqual(summary["by_category"]["PPE001"]["fn"], 1)
        self.assertEqual(summary["by_category"]["PIT002"]["fp"], 1)

    def test_link_keeps_work_orders_independent_and_respects_self_inspection(self):
        first, detail = self.run_task(self.camera)
        second, _ = self.run_task(self.camera)
        first_state = self.call("GET", first + "/detection-feedback")
        first_id, = first_state["event_index"]
        first_url = first + "/hazard-events/" + str(first_id["hazard_id"])
        private, private_detail = self.run_task(self.camera, self.safety)
        self.call("GET", private + "/detection-feedback", status=404)
        data = {"image_index": 0, "hazard_index": 0, "label": "accepted"}
        self.call("POST", private + "/detection-feedback/" + str(private_detail["id"]),
                  actor=self.safety, data=data, status=403)
        self.call("POST", private + "/detection-feedback/" + str(private_detail["id"]),
                  actor=self.reviewer, data=data)
        self.assertEqual(self.call("GET", private + "/detection-feedback", actor=self.reviewer)["feedback"][0]["label"], "accepted")
        peer, = self.call("GET", first_url)["candidates"]
        self.assertEqual(peer["task_id"], second.split("/")[-1])
        self.call("POST", first_url, data={"decision": "link", "peer_id": peer["hazard_id"]})
        self.assertEqual(len(self.call("GET", first_url)["linked"]), 1)
        overview = self.call("GET", "/data-overview?q=模拟一号基坑项目")
        card = next(p for p in overview["projects"] if p["project_id"] == self.project)
        self.assertEqual((card["events"], card["hazards"], card["observations"]), (2, 3, 3))
        states = [self.call("GET", base + "/status")["projects"][0]["list_id"] for base in (first, second)]
        self.assertEqual(len(set(states)), 2)
        self.call("POST", first_url, data={"decision": "unlink"})
        self.assertFalse(self.call("GET", first_url)["linked"])
        self.call("POST", first_url, data={"decision": "different", "peer_id": peer["hazard_id"]})
        self.assertFalse(self.call("GET", first_url)["candidates"])
        self.assertEqual(self.call("GET", first + "/rectification-list")["observation_count"], 1)
