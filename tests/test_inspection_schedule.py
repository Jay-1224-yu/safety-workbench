import json
import os
import re
import unittest
from datetime import datetime
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

import backend.api.ai as ai
from backend.equipment.equipment_media import AnalysisError, camera_url, capture_camera
from backend.inspection.inspection_schedule import Plan, dispatch_due
from main import app
from backend.platform.workflow_access import issue, transaction


class ScheduleTests(unittest.TestCase):
    def test_daily_beijing_time_rolls_over_at_the_execution_minute(self):
        daily = Plan(name="测试", project_ids=["P1"], frequency="daily", daily_at="08:30")
        self.assertEqual(daily.first_run(datetime(2026, 12, 15, 0, 29)), datetime(2026, 12, 15, 0, 30))
        self.assertEqual(daily.first_run(datetime(2026, 12, 15, 0, 30)), datetime(2026, 12, 16, 0, 30))

    def test_capture_uses_only_rtsp_tcp_and_does_not_expose_credentials(self):
        source = camera_url('["image.jpg","rtsp://user:secret@camera.test/live"]')
        self.assertIsNotNone(source)
        self.assertIsNone(camera_url("https://camera.test/playlist.m3u8"))
        with patch("backend.equipment.equipment_media.subprocess.run") as run:
            run.return_value.returncode = 1
            with self.assertRaises(AnalysisError) as error:
                capture_camera(source)
            self.assertNotIn("secret", str(error.exception))
            self.assertIn("tcp,rtsp", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs["timeout"], 15)


NETWORK_TEST_DB = os.getenv('INSPECTION_TEST_DB') or ('inspection_test_network' if os.getenv('INSPECTION_NETWORK_TEST_DB') == 'inspection_test_network' else '')


@unittest.skipUnless(re.fullmatch(r'inspection_test_[a-z0-9_]+', NETWORK_TEST_DB),
                     "需要独立的网络巡检测试库")
class ScheduleMySQLTests(unittest.TestCase):
    def retire_batch(self, task_id):
        # No worker runs in these tests. Ensure a later test cannot claim a network fixture.
        with self.connect() as db, db.cursor() as cur:
            cur.execute("UPDATE task SET status=4,end_time=NOW() WHERE task_id=%s AND status=1 "
                        "AND inspection_mode='network'", (task_id,))
            db.commit()

    def test_plan_permission_and_atomic_dispatch(self):
        with patch.dict(os.environ, INSPECTION_WORKER="0"), patch.object(ai.task_queue, "connect", self.connect), \
                TestClient(app) as client:
            pid = uuid4().hex
            with transaction(ai.task_queue) as cur:
                cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (pid,))
                bureau = issue(cur, pid + 'admin', '测试账号', 1, cur.lastrowid)
                cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'监理单位')", (pid + 'org',))
                member = issue(cur, pid + 'member', '测试账号', 1, cur.lastrowid)
                cur.execute("INSERT INTO project(project_id,project_name) VALUES(%s,'测试项目')", (pid,))
                cur.execute(
                    "INSERT INTO equipment(id,equipment_id,project_id,equipment_url,equipment_status) "
                    "VALUES(%s,'CAM-1',%s,'rtsp://camera.invalid/live','在线'),"
                    "(%s,'CAM-2',%s,'rtsp://camera.invalid/backup','离线'),"
                    "(%s,'OLD',%s,'old.jpg','在线')",
                    (int(pid[:6], 16), pid, int(pid[6:12], 16), pid, int(pid[12:18], 16), pid),
                )
            headers = {"Authorization": "Bearer " + bureau["access_token"]}
            other_headers = {"Authorization": "Bearer " + member["access_token"]}
            base = "/inspection/schedules"
            payload = {"name": "定时联调", "project_ids": [pid], "frequency": "once",
                       "run_at": "2099-12-15T09:00:00+08:00"}
            self.assertEqual(client.post(base, json=payload).status_code, 401)
            self.assertEqual(client.post(base, json=payload, headers=other_headers).status_code, 403)
            candidates = client.get(base + '/projects', headers=headers).json()
            self.assertEqual(next(row for row in candidates if row["project_id"] == pid)["camera_count"], 2)
            created = client.post(base, json=payload, headers=headers)
            self.assertEqual(created.status_code, 201, created.text)
            plan_id = created.json()["id"]
            self.assertEqual(client.patch(f"{base}/{plan_id}", json={"enabled": False}, headers=headers).status_code, 200)
            self.assertEqual(client.patch(f"{base}/{plan_id}", json={"enabled": True}, headers=headers).status_code, 200)
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE inspection_schedule SET next_run_at=UTC_TIMESTAMP(3) WHERE id=%s", (plan_id,))
            with self.connect() as db:
                dispatch_due(db)
                dispatch_due(db)
            row = next(row for row in client.get(base, headers=headers).json() if row["id"] == plan_id)
            self.addCleanup(self.retire_batch, row["last_task_id"])
            self.assertFalse(row["enabled"])
            self.assertIn("+08:00", row["next_run_at"])
            self.assertEqual(row["last_status"], 1)
            result = client.get('/inspection/tasks/' + row["last_task_id"], headers=headers)
            self.assertEqual(result.status_code, 200, result.text)
            task = result.json()
            self.assertEqual((task["inspection_mode"], task["total_count"], task["status"]), ("network", 2, 1))
            self.assertNotIn("camera.invalid", json.dumps(task))
            with transaction(ai.task_queue) as cur:
                cur.execute("SELECT COUNT(*) AS n FROM task WHERE creator_id=%s", (bureau["user_id"],))
                self.assertEqual(cur.fetchone()["n"], 1)

    def test_unit_plans_and_batches_stay_in_current_scope(self):
        with patch.dict(os.environ, INSPECTION_WORKER="0"), patch.object(ai.task_queue, "connect", self.connect), \
                TestClient(app) as client:
            pid, extra = uuid4().hex, uuid4().hex
            with transaction(ai.task_queue) as cur:
                cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'施工企业')", (pid,))
                org_id = cur.lastrowid
                primary = issue(cur, pid + 'primary', '施工主账号', 1, org_id)
                member = issue(cur, pid + 'member', '项目人员', 2, org_id, primary["user_id"])
                peer = issue(cur, pid + 'peer', '另一项目人员', 2, org_id, primary["user_id"])
                cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'建设单位')", (pid + 'owner',))
                owner = issue(cur, pid + 'owner', '建设主账号', 1, cur.lastrowid)
                cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (pid + 'bureau',))
                admin = issue(cur, pid + 'admin', '监管主账号', 1, cur.lastrowid)
                cur.executemany("INSERT INTO project(project_id,project_name) VALUES(%s,'测试项目')", [(pid,), (extra,)])
                cur.executemany(
                    "INSERT INTO equipment(id,equipment_id,project_id,equipment_url,equipment_status) "
                    "VALUES(%s,%s,%s,'rtsp://camera.invalid/live','在线')",
                    [(int(p[:7], 16), p, p) for p in (pid, extra)],
                )
                cur.executemany("INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,%s)", [
                    (pid, member["user_id"], "safety"), (pid, peer["user_id"], "safety"),
                    (extra, peer["user_id"], "safety"), (pid, owner["user_id"], "owner_lead"),
                ])

            def auth(account):
                return {"Authorization": "Bearer " + account["access_token"]}

            base = "/inspection/schedules"
            payload = {"name": "本单位晨巡", "project_ids": [pid], "frequency": "daily", "daily_at": "08:30"}
            for actor in (member, owner):
                candidates = client.get(base + '/projects', headers=auth(actor))
                self.assertEqual(candidates.status_code, 200, candidates.text)
                self.assertEqual([p["project_id"] for p in candidates.json()], [pid])
                self.assertEqual(client.post(base, json={**payload, "project_ids": [pid, extra]},
                                             headers=auth(actor)).status_code, 403)
            accepted = client.post(base, json=payload, headers=auth(member))
            self.assertEqual(accepted.status_code, 201, accepted.text)
            same_project = client.post(base, json=payload, headers=auth(owner))
            self.assertEqual(same_project.status_code, 201, same_project.text)
            mixed = client.post(base, json={**payload, "project_ids": [pid, extra]}, headers=auth(primary))
            self.assertEqual(mixed.status_code, 201, mixed.text)
            plan_id, owner_id, mixed_id = (r.json()["id"] for r in (accepted, same_project, mixed))

            def plan_ids(actor):
                return {row["id"] for row in client.get(base, headers=auth(actor)).json()}

            self.assertEqual(plan_ids(primary), {plan_id, mixed_id})
            self.assertEqual(plan_ids(member), {plan_id})
            self.assertEqual(plan_ids(peer), set())
            self.assertEqual(plan_ids(owner), {owner_id})
            for actor in (owner, peer):
                self.assertEqual(client.patch(f"{base}/{plan_id}", json={"enabled": False},
                                              headers=auth(actor)).status_code, 404)
            for enabled in (False, True):
                self.assertEqual(client.patch(f"{base}/{plan_id}", json={"enabled": enabled},
                                              headers=auth(primary)).status_code, 200)
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE project_member SET enabled=0 WHERE project_id=%s AND user_id=%s",
                            (extra, peer["user_id"]))
                cur.execute("UPDATE inspection_schedule SET next_run_at=UTC_TIMESTAMP(3) WHERE id IN %s",
                            ((plan_id, mixed_id),))
            with self.connect() as db:
                dispatch_due(db)
                dispatch_due(db)

            row, = client.get(base, headers=auth(primary)).json()
            self.addCleanup(self.retire_batch, row["last_task_id"])
            self.assertEqual((row["id"], row["last_status"]), (plan_id, 1))
            task_url = '/inspection/tasks/' + row["last_task_id"]
            for actor, status in ((primary, 200), (member, 200), (peer, 404), (owner, 404)):
                self.assertEqual(client.get(task_url, headers=auth(actor)).status_code, status)
            rejected = next(row for row in client.get(base, headers=auth(admin)).json() if row["id"] == mixed_id)
            self.assertEqual((rejected["enabled"], rejected["last_task_id"]), (False, None))
            self.assertIn("已失去", rejected["last_error"])
            with transaction(ai.task_queue) as cur:
                cur.execute("SELECT rectification_route FROM task WHERE task_id=%s", (row["last_task_id"],))
                self.assertEqual(cur.fetchone()["rectification_route"], "construction")
                cur.execute("UPDATE inspection_schedule SET enabled=0 WHERE id IN %s", ((plan_id, owner_id),))

    @staticmethod
    def connect():
        db = ai.open_hazard_db()
        db.select_db(NETWORK_TEST_DB)
        return db
