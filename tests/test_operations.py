"""Platform isolation using only the independent inspection_test_* fixture."""
import json
import re
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import backend.api.ai as ai
import main
from tests import test_workflow as workflow
from backend.inspection.inspection_schedule import dispatch_due
from backend.inspection.project_inspection import notify
from backend.video.video_monitor import play_proof
from backend.platform.workflow_access import digest, transaction


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", workflow.DB), "独立测试库")
class Operations(unittest.TestCase):
    def setUp(self):
        self.w = w = workflow.Workflow()
        self.addCleanup(w.doCleanups)
        # Only the explicit scheduler test should pick up the old operations plan.
        self.enterContext(patch.object(ai.task_queue, "dispatch_due", None))
        w.setUp()
        self.local = TestClient(main.app, base_url="http://localhost", client=("127.0.0.1", 9010))
        self.addCleanup(self.local.close)
        self.local.headers.update(w.ops)
        self.uid = w.root_user["user_id"]

    def test_guard_and_operational_projections(self):
        w = self.w
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,'dispatcher')",
                        (w.p, self.uid))
            cur.execute("UPDATE project SET project_name=%s WHERE project_id IN %s", (w.prefix+"学校", (w.p, w.q)))
            cur.execute("UPDATE equipment SET equipment_status='离线' WHERE project_id=%s AND equipment_id='broken'", (w.q,))
            notify(cur, w.p, "list", 0, "测试消息", user=self.uid)
            cur.execute("SELECT COUNT(*) n FROM notification WHERE user_id=%s", (self.uid,))
            self.assertEqual(cur.fetchone()["n"], 0)
        me = w.call("GET", "/users/me", w.ops)
        self.assertEqual(me["roles"], [])
        self.assertEqual(me["permissions"]["projects"], {})
        self.assertEqual(set(me["permissions"]["global"]),
                         {"ai-models", "knowledge", "operations", "ops-devices", "ops-tasks", "people", "sms"})
        for path in ("/operations", "/operations/devices", "/operations/tasks"):
            self.assertEqual(w.client.get(path).status_code, 401)
            for headers in (w.admin, w.headers(w.owner), w.headers(w.staff["safety"])):
                self.assertEqual(self.local.get(path, headers=headers).status_code, 403)
        for path in ("/users", "/organizations", "/auth/requests", "/notifications/sms", "/ai/models/settings"):
            self.assertEqual(self.local.get(path).status_code, 200, path)
        self.assertEqual(self.local.get("/operations/devices?page=0").status_code, 422)
        self.assertEqual(self.local.get("/operations/tasks?state=invalid").status_code, 422)
        rows = self.local.get("/operations/devices", params={"q": w.prefix}).json()["items"]
        self.assertEqual({r["project_id"] for r in rows}, {w.p,w.q})
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(set(r)=={"project_id","project_name","city","district","equipment_id","device_state"}
                            for r in rows))
        offline = self.local.get("/operations/devices", params={"q": w.prefix, "offline": True}).json()["items"]
        self.assertEqual([r["equipment_id"] for r in offline], ["broken"])
        url, result = w.run_task({"project_ids":[w.p]})
        self.assertTrue(result["finished"])
        summary = self.local.get("/operations").json()
        self.assertGreaterEqual(summary["devices"], 4)
        self.assertTrue(summary["models"])
        self.assertNotIn("hazard", str(summary))
        row = self.local.get("/operations/tasks").json()["items"][0]
        self.assertEqual(set(row), {"created_at", "ai_model", "status", "status_name",
                                    "total_count", "success_count", "fail_count"})
        self.assertEqual(row["success_count"], 2)
        for path in (url, url+"/status", url+"/rectification-list?format=csv",
                     "/rectification-lists/"+str(result["projects"][0]["list_id"])):
            self.assertEqual(self.local.get(path).status_code,403)
        self.assertEqual(self.local.post("/inspection/tasks/delete",json={"ids":[url.split("/")[-1]]}).status_code,403)
        self.assertEqual(self.local.get(url,headers=w.admin).status_code,200)

    def test_all_business_routes_reject_platform_including_old_video_cookie(self):
        w = self.w
        channel = "old"
        expiry = int(time.time()) + 90
        proof = play_proof(self.uid, channel, expiry, digest(w.root_user["access_token"]))
        self.local.cookies.set("monitor_play", f"{self.uid}.{expiry}.{proof}")
        paths = main.app.openapi()["paths"]
        for path, methods in paths.items():
            if path.startswith("/ai/knowledge/"):
                target = path.replace("{document_id}", "1")
                for method in methods:
                    with self.subTest(path=path, method=method):
                        # 本机管理员专用，业务账号和异地主机上的平台账号都不能操作。
                        self.assertEqual(self.local.request(method, target, headers=w.admin).status_code, 403)
                        self.assertEqual(w.client.request(method, target, headers=w.ops).status_code, 403)
                continue
            if path.startswith(("/auth/", "/operations", "/notifications/sms")) or path in {
                "/users/me", "/organizations", "/users/{user_id}/notification-phone", "/ai/models/settings"
            }:
                continue
            for method in methods:
                if path == "/users" and method == "get":
                    continue
                target = re.sub(r"\{\w+\}", "1", path.replace("{channel}",channel).replace("{project_id}",w.p))
                with self.subTest(path=path, method=method):
                    params = {"project_id":w.p,"equipment_id":"same","source":0,"kind":"logs"}
                    kwargs = {"json":{"project_ids":[w.p]}} if path=="/inspection/tasks" and method=="post" else {}
                    res = self.local.request(method,target,params=params,**kwargs)
                    self.assertEqual(res.status_code,403, res.text[:120])
        w.model.assert_not_called()
        w.vision.assert_not_called()

    def test_old_schedule_cannot_create_a_batch(self):
        w = self.w
        with patch("backend.inspection.inspection_schedule.write_batch") as create:
            with transaction(ai.task_queue) as cur:
                cur.execute("INSERT INTO inspection_schedule(name,project_ids,creator_id,frequency,next_run_at) "
                            "VALUES('历史计划',%s,%s,'daily','2002-01-01')",(json.dumps([w.p]),self.uid))
                plan = cur.lastrowid
            with ai.task_queue.connect() as db:
                dispatch_due(db)
            with transaction(ai.task_queue) as cur:
                cur.execute("SELECT enabled,last_error,last_task_id FROM inspection_schedule WHERE id=%s",(plan,))
                row = cur.fetchone()
            self.assertFalse(row["enabled"])
            self.assertIn("权限",row["last_error"])
            self.assertIsNone(row["last_task_id"])
            create.assert_not_called()
