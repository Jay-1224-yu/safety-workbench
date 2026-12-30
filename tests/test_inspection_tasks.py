"""普通单元测试不访问数据库。集成测试只允许使用独立的 inspection_test_* 测试库。"""
import csv
import io
import os
import re
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

import backend.api.ai as ai
import backend.equipment.equipment_media as media
import main
from backend.inspection.inspection_tasks import InspectionRequest, final_status
from backend.platform.workflow_access import issue

URL = "/inspection/tasks"
TEST_DB = os.getenv("INSPECTION_TEST_DB", "")


class InspectionTests(unittest.TestCase):
    def test_status(self):
        self.assertEqual(final_status(3, 1, 1), 1)
        self.assertEqual(final_status(3, 3, 0), 2)
        self.assertEqual(final_status(3, 2, 1), 3)
        self.assertEqual(final_status(3, 0, 3), 4)

    def test_polling_progress_text(self):
        with patch.dict(os.environ, INSPECTION_WORKER="0"), TestClient(main.app) as client, \
                patch.object(ai.task_queue, "connect") as connect, \
                patch("backend.platform.workflow_access.authorize_task"), \
                patch("backend.platform.workflow_access.authorize_page", return_value=None):
            main.app.dependency_overrides[ai.current_identity] = lambda: {"id": 1, "account_level": 1, "role_type": "住建局", "org_id": 1}
            self.addCleanup(main.app.dependency_overrides.pop, ai.current_identity, None)
            cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            for passed, failed, number, display in [
                (0, 0, 0, "0%"), (1, 0, 33.33, "33.33%"),
                (1, 1, 66.67, "66.67%"), (2, 1, 100, "100%"),
            ]:
                with self.subTest(display=display):
                    cursor.fetchone.return_value = dict(
                        total_count=3, success_count=passed, fail_count=failed, running_count=0,
                        status=final_status(3, passed, failed) if passed + failed else 0)
                    response = client.get(f"{URL}/test/status")
                    self.assertEqual(response.status_code, 200, response.text)
                    data = response.json()
                    self.assertEqual(data["progress"], number)
                    self.assertEqual(data["progress_text"], display)

    def test_endpoints(self):
        with patch.dict(os.environ, INSPECTION_WORKER="0"), TestClient(main.app) as client, \
                patch.object(ai.task_queue, "connect") as connect, \
                patch("backend.platform.workflow_access.authorize_task"), \
                patch("backend.platform.workflow_access.authorize_page", return_value=None):
            main.app.dependency_overrides[ai.current_identity] = lambda: {"id": 1, "account_level": 1, "role_type": "住建局", "org_id": 1}
            self.addCleanup(main.app.dependency_overrides.pop, ai.current_identity, None)
            for invalid in ({}, {"equipment_ids": []}, {"equipment_ids": [" "]},
                            {"equipment_ids": ["E1"], "equipment_id": "E2"}, {"equipment_id": 1}):
                self.assertEqual(client.post(URL, json=invalid).status_code, 422)
            connect.assert_not_called()
            for body in ({"equipment_ids": [" E1 ", "E1", "e1"]}, {"equipment_id": "E1"},
                         {"equipment_id": ["E1"]}):
                response = client.post(URL, json=body)
                self.assertEqual(response.status_code, 201, response.text)
                self.assertEqual(response.json()["status_name"], "待发起")
                self.assertEqual(response.json()["total_count"], 1)
            response = client.post(URL, files=[("equipment_id", (None, "E1")), ("equipment_id", (None, "E2"))])
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.json()["total_count"], 2)
            with TestClient(ai.app) as standalone:
                self.assertIn(URL, standalone.get("/openapi.json").json()["paths"])


@unittest.skipUnless(re.fullmatch(r"inspection_test_[a-z0-9_]+", TEST_DB), "未指定独立的 MySQL 测试库")
class MySQLInspectionTests(unittest.TestCase):
    def setUp(self):
        from backend.equipment.media_quality import FrameQuality
        self.enterContext(patch.object(ai.QualityGate, "inspect", return_value=(FrameQuality(
            brightness=128, sharpness=100, dark_fraction=0, bright_fraction=0, flat_fraction=0), None)))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "image").mkdir()
        Image.new("RGB", (48, 48), "gray").save(self.root / "image" / "test.jpg")
        self.enterContext(patch.object(media, "MEDIA_ROOT", self.root))
        self.enterContext(patch.object(ai, "UPLOAD_DIR", self.root / "uploads"))
        connect = ai.open_hazard_db

        def isolated():
            db = connect()
            db.select_db(TEST_DB)
            return db

        self.queue = ai.task_queue
        self.enterContext(patch.object(self.queue, "connect", isolated))
        self.enterContext(patch.object(ai, "open_hazard_db", isolated))
        self.enterContext(patch.dict(os.environ, INSPECTION_WORKER="1", INSPECTION_CONCURRENCY="2"))
        self.prefix = uuid4().hex
        self.ids = [self.prefix + str(i) for i in range(4)]
        with isolated() as db, db.cursor() as cursor:
            cursor.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (self.prefix,))
            self.actor = issue(cursor, self.prefix + 'admin', '巡检回归监管账号', 1, cursor.lastrowid)
            cursor.execute("INSERT IGNORE INTO project(project_id,project_name) VALUES('P1','巡检测试项目')")
            cursor.executemany("INSERT INTO equipment (id,equipment_id,project_id,equipment_url) "
                               "VALUES (%s,%s,'P1','test.jpg')",
                               [(int(uuid4().hex[:7], 16), item) for item in self.ids])
            db.commit()
        self.findings = ai.Findings(
            site_type="房建施工", scene="测试", review_notes=[],
            hazards=[ai.ObservedHazard(
                title="测试", severity="中", confidence=0.8, location="测试", evidence="测试",
                consequence="测试", recommendation="测试", bbox=[0, 0, 500, 500])])
        self.model = self.enterContext(patch.object(ai, "request_findings", return_value=self.findings))

    def client(self, app=main.app):
        return TestClient(app, headers={'Authorization': 'Bearer ' + self.actor['access_token']})

    def wait_for_end(self, client, task_id):
        url = f"{URL}/{task_id}"
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            response = client.get(url + "/status")
            self.assertEqual(response.status_code, 200, response.text)
            status = response.json()
            self.assertNotIn("details", status)
            if status["finished"]:
                self.assertEqual(status["progress"], 100)
                return client.get(url).json()
            time.sleep(0.05)
        self.fail(str(status))

    def test_explicit_start_and_rectification(self):
        with self.client() as client:
            self.assertEqual(client.post(URL + "/missing/start").status_code, 404)
            self.assertEqual(client.get(URL + "/missing/rectification-list").status_code, 404)
            created = client.post(URL, json={"equipment_ids": self.ids[:2]})
            self.assertEqual(created.status_code, 201, created.text)
            task_id = created.json()["task_id"]
            url = f"{URL}/{task_id}"
            with self.queue.connect() as db:
                self.assertIsNone(self.queue.claim(db))
            before = client.get(url + "/status").json()
            self.assertEqual((before["status"], before["progress_text"], before["start_time"]), (0, "0%", None))
            self.assertEqual(client.get(url + "/rectification-list").status_code, 409)
            self.model.assert_not_called()
            with ThreadPoolExecutor(max_workers=6) as pool:
                responses = list(pool.map(lambda _: client.post(url + "/start"), range(6)))
            self.assertEqual(sorted(r.status_code for r in responses), [200] * 5 + [202])
            self.assertEqual(sum(r.json()["started_now"] for r in responses), 1)
            self.assertEqual(len({r.json()["start_time"] for r in responses}), 1)
            result = self.wait_for_end(client, task_id)
            self.assertEqual(result["status"], 2)
            self.assertTrue(client.post(url + "/start").json()["finished"])
            checklist = client.get(url + "/rectification-list").json()
            self.assertEqual(checklist["item_count"], 2)
            self.assertEqual([item["equipment_id"] for item in checklist["items"]], self.ids[:2])
            self.assertEqual(checklist, client.get(url + "/rectification-list").json())
            download = client.get(url + "/rectification-list?format=csv")
            rows = list(csv.DictReader(io.StringIO(download.content.decode("utf-8-sig"))))
            self.assertEqual([r["设备"] for r in rows], self.ids[:2])
            self.assertEqual(self.model.call_count, 2)

    def test_concurrent_and_partial(self):
        release, both = Event(), Event()
        active = peak = 0
        lock = Lock()

        def delayed(url, *, model):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                if active == 2:
                    both.set()
            try:
                self.assertTrue(release.wait(8))
                return self.findings
            finally:
                with lock:
                    active -= 1

        self.model.side_effect = delayed
        with self.client() as client:
            self.assertEqual(client.get(URL + "/missing/status").status_code, 404)
            try:
                created = client.post(URL, json={"equipment_ids": self.ids + [self.ids[0], "missing"]})
                self.assertEqual(created.status_code, 201, created.text)
                task_id = created.json()["task_id"]
                self.assertEqual(client.post(f"{URL}/{task_id}/start").status_code, 202)
                self.assertTrue(both.wait(5))
                status = client.get(f"{URL}/{task_id}/status").json()
                self.assertEqual((status["status"], status["running_count"], status["pending_count"]), (1, 2, 3))
                self.assertFalse(status["finished"])
                self.assertEqual(client.get(f"{URL}/{task_id}/rectification-list").status_code, 409)
            finally:
                release.set()
            detail = self.wait_for_end(client, task_id)
            self.assertEqual((detail["status"], detail["success_count"], detail["fail_count"]), (3, 4, 1))
            self.assertEqual(detail["hazard_count"], 4)
            checklist = client.get(f"{URL}/{task_id}/rectification-list").json()
            self.assertEqual(checklist["item_count"], 4)
            self.assertEqual(checklist["failed_devices"][0]["equipment_id"], "missing")
            self.assertTrue(detail["details"][-1]["error_message"])
            self.assertEqual(detail["details"][0]["result"]["equipment_id"], self.ids[0])
            self.assertEqual(peak, 2)
            self.assertEqual(self.model.call_count, 4)
            with self.queue.connect() as db, db.cursor() as cursor:
                cursor.execute("SELECT COUNT(*),COUNT(DISTINCT task_detail_id) FROM ai_hazard WHERE task_id=%s",
                               (task_id,))
                self.assertEqual(cursor.fetchone(), (4, 4))

    def test_concurrent_batches(self):
        with self.client() as client, ThreadPoolExecutor(max_workers=8) as submitters:
            def submit(_):
                result = client.post(URL, json={"equipment_ids": self.ids[:2]})
                self.assertEqual(result.status_code, 201, result.text)
                task_id = result.json()["task_id"]
                self.assertEqual(client.post(f"{URL}/{task_id}/start").status_code, 202)
                return task_id

            ids = list(submitters.map(submit, range(12)))
            self.assertEqual(len(set(ids)), 12)
            for task_id in ids:
                task = self.wait_for_end(client, task_id)
                self.assertEqual((task["status"], task["success_count"], task["hazard_count"]), (2, 2, 2))
            self.assertEqual(self.model.call_count, 24)

    def test_project_and_zero_hazards(self):
        self.model.return_value = ai.Findings(scene="测试", hazards=[], review_notes=["模糊"])
        with self.client(ai.app) as client:
            for project, expected in [("P2", 4), ("P1", 2)]:
                created = client.post(URL, json={"equipment_id": self.ids[0], "project_id": project})
                task_id = created.json()["task_id"]
                self.assertEqual(client.post(f"{URL}/{task_id}/start").status_code, 202)
                result = self.wait_for_end(client, task_id)
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["hazard_count"], 0)
                checklist = client.get(f"{URL}/{task_id}/rectification-list")
                if expected == 4:
                    self.assertEqual(checklist.status_code, 409)
                else:
                    self.assertEqual(checklist.json()["items"], [])
                    self.assertEqual(checklist.json()["review_frames"][0]["review_notes"], ["模糊"])
            self.assertEqual(result["details"][0]["result"]["results"][0]["report"]["review_notes"], ["模糊"])
            self.assertEqual(self.model.call_count, 1)

    def test_restart_and_late_worker(self):
        task_id = self.queue.create(InspectionRequest(equipment_id=self.ids[0]))["task_id"]
        self.queue.start(task_id, model="deepseek-flash")
        with self.queue.connect() as db:
            abandoned = self.queue.claim(db)
        with self.client() as client:
            result = self.wait_for_end(client, task_id)
            self.assertEqual(result["details"][0]["attempts"], 2)
            self.assertEqual(abandoned.ai_model, "deepseek-flash")
            self.assertEqual(self.model.call_args.kwargs["model"], "deepseek-flash")
            self.assertEqual(result["status"], 2)
            self.assertFalse(self.queue.finish(abandoned, None, "迟到的错误"))
            self.assertEqual(self.queue.read(task_id)["success_count"], 1)

    def test_transaction_and_duplicate_finish(self):
        task_id = self.queue.create(InspectionRequest(equipment_id=self.ids[0]))["task_id"]
        self.queue.start(task_id)
        with self.queue.connect() as db:
            job = self.queue.claim(db)
        report = self.queue.analyze(job.equipment_id, None)

        def fail_after_insert(*args, **kwargs):
            ai.insert_hazards(*args, **kwargs)
            raise ai.AnalysisError(500, "模拟写入中断")

        with patch.object(self.queue, "insert", fail_after_insert), self.assertRaises(ai.AnalysisError):
            self.queue.finish(job, report)
        self.assertEqual(self.queue.read(task_id)["running_count"], 1)
        self.assertTrue(self.queue.finish(job, report))
        self.assertFalse(self.queue.finish(job, report))
        with self.queue.connect() as db, db.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM ai_hazard WHERE task_id=%s", (task_id,))
            self.assertEqual(cursor.fetchone()[0], 1)
        self.assertEqual(self.queue.read(task_id)["hazard_count"], 1)
