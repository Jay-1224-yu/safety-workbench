"""权限边界回归：不连接业务数据库，不调用模型。"""
import os
import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main
from backend.inspection.inspection_tasks import InspectionRequest, task_router
from backend.inspection.project_inspection import create_batch
from backend.platform.role_permissions import permissions
from backend.platform.workflow_access import authorize, authorize_task, memberships, organization_projects, task_scope


class DataScopeTests(unittest.TestCase):
    def setUp(self):
        self.actor = {"id": 8, "org_id": 2, "role_type": "监理单位", "account_level": 1}
        self.cur = MagicMock()

    def test_all_units_can_inspect_only_own_projects(self):
        for unit in ("监理单位", "建设单位", "施工企业"):
            access = permissions({**self.actor, "role_type": unit}, [], ["P1"])
            self.assertEqual(set(access["projects"]["P1"]) - {"network"}, {"inspect", "projects", "reports", "tasks"})
            self.assertEqual("network" in access["projects"]["P1"], unit != "监理单位")
            self.assertNotIn("network", access["global"])
            self.assertNotIn("random", access["global"])
            self.assertNotIn("configs", access["global"])
            self.assertNotIn("quick", access["global"])

    def test_only_bureau_has_global_inspection(self):
        actor = {**self.actor, "role_type": "住建局"}
        self.assertTrue({"tasks", "inspect", "network", "random", "reports"} <= set(permissions(actor, [])["global"]))
        platform = {**self.actor, "account_level": 0}
        access = permissions(platform, [{"project_id": "P", "role_code": "dispatcher"}], ["P"])
        self.assertEqual(access, {"global": ["ai-models", "knowledge", "operations", "ops-devices", "ops-tasks", "people", "sms"],
                                  "projects": {}})
        self.assertEqual(task_scope(self.cur, platform), (" AND FALSE", ()))

    def test_missing_identity_and_wrong_org_roles_fail_closed(self):
        self.assertEqual(memberships(self.cur, {**self.actor, "org_id": None}), [])
        self.cur.fetchall.return_value = [
            {"project_id": "P2", "role_code": "manager"},
            {"project_id": "P3", "role_code": "regulator"},
        ]
        self.assertEqual(memberships(self.cur, self.actor), [])
        with self.assertRaises(HTTPException):
            authorize(self.cur, self.actor, "P4", ("regulator",))

    def test_unit_scope_uses_enabled_members_and_correct_org_roles(self):
        self.cur.fetchall.return_value = [
            {"project_id": "P1", "role_code": "site_supervisor"},
            {"project_id": "P2", "role_code": "manager"},
        ]
        self.assertEqual(organization_projects(self.cur, self.actor), ("P1",))
        sql, params = self.cur.execute.call_args.args
        self.assertIn("u.enabled=1 AND m.enabled=1", sql)
        self.assertEqual(params, (2, "监理单位"))

    def test_batch_scope_denies_random_mixed_and_orphan_projects(self):
        with patch("backend.platform.workflow_access.project_access", return_value=("P1",)):
            sql, params = task_scope(self.cur, self.actor)
            self.assertIn("NOT EXISTS", sql)
            self.assertIn("sd.project_id IS NULL OR sd.project_id NOT IN %s", sql)
            self.assertIn("('project','equipment')", sql)
            self.assertEqual(params, (("P1",),))
            self.cur.fetchone.return_value = None
            with self.assertRaises(HTTPException) as error:
                authorize_task(self.cur, self.actor, "outside")
            self.assertEqual(error.exception.status_code, 404)
            self.assertEqual(self.cur.execute.call_args_list[-2].args[1], ("outside", ("P1",)))
        with patch("backend.platform.workflow_access.project_access", return_value=()):
            self.assertEqual(task_scope(self.cur, self.actor), (" AND FALSE", ()))

    def test_project_person_needs_personal_membership_and_task_ownership(self):
        actor = {**self.actor, "account_level": 2}
        access = permissions(actor, [{"project_id": "P1", "role_code": "site_supervisor"}], ["P1", "P2"])
        self.assertEqual(access["projects"], {
            "P1": ["inspect", "logs", "projects", "reports", "tasks"],
            "P2": ["projects"],
        })
        with patch("backend.platform.workflow_access.project_access", return_value=("P1",)):
            sql, params = task_scope(self.cur, actor)
            self.assertIn("t.creator_id=%s", sql)
            self.assertEqual(params, (("P1",), actor["id"]))

    def test_device_ownership_checked_before_any_batch_is_written(self):
        db = MagicMock()
        request = InspectionRequest(equipment_ids=["E1"])
        for groups in ({"P2": {"E1": []}}, {None: {"E1": []}}, {"P1": {}, "P2": {}}):
            with self.subTest(groups=groups), patch("backend.inspection.project_inspection.plan", return_value=(groups, {}, None)):
                with self.assertRaises(HTTPException) as error:
                    create_batch(db, request, "batch", 8, ("P1",))
                self.assertEqual(error.exception.status_code, 403)
        db.cursor.assert_not_called()
        db.commit.assert_not_called()


class PublicBoundaryTests(unittest.TestCase):
    def test_outside_batch_cannot_be_read_started_or_exported(self):
        queue = MagicMock()
        actor = {"id": 8, "org_id": 2, "role_type": "监理单位", "account_level": 1}
        app = FastAPI()
        app.include_router(task_router(queue, lambda: actor))
        client = TestClient(app)
        self.addCleanup(client.close)
        with patch("backend.platform.workflow_access.transaction") as tx, patch("backend.platform.workflow_access.project_access", return_value=("P1",)):
            tx.return_value.__enter__.return_value.fetchone.return_value = None
            for method, suffix in (("GET", ""), ("GET", "/status"), ("POST", "/start"),
                                   ("GET", "/rectification-list"), ("GET", "/rectification-list?format=csv")):
                with self.subTest(suffix=suffix):
                    self.assertEqual(client.request(method, "/inspection/tasks/other" + suffix).status_code, 404)
            queue.read.assert_not_called()
            queue.start.assert_not_called()

    def test_ordinary_unit_cannot_request_random_creation(self):
        queue = MagicMock()
        actor = {"id": 8, "org_id": 2, "role_type": "监理单位", "account_level": 1}
        app = FastAPI()
        app.include_router(task_router(queue, lambda: actor))
        client = TestClient(app)
        self.addCleanup(client.close)
        with patch("backend.platform.workflow_access.transaction"), patch("backend.platform.workflow_access.authorize_page") as check:
            check.side_effect = lambda cur, user, key: (_ for _ in ()).throw(HTTPException(403)) if key == "random" else ("P1",)
            self.assertEqual(client.post("/inspection/tasks", json={"config_id": 1}).status_code, 403)
            queue.create.assert_not_called()
            queue.create.return_value = {"task_id": "created"}
            self.assertEqual(client.post("/inspection/tasks", json={"project_ids": ["P1"]}).status_code, 201)
            self.assertEqual(queue.create.call_args.args[1:], (8, ("P1",)))

    def test_business_endpoints_require_login(self):
        with patch.dict(os.environ, INSPECTION_WORKER="0"), TestClient(main.app) as client:
            for method, url, body in (
                ("GET", "/projects", None),
                ("GET", "/projects/P/equipment", None),
                ("GET", "/inspection/configs", None),
                ("POST", "/inspection/tasks", {"project_ids": ["P"]}),
                ("POST", "/inspection/tasks/id/start", None),
                ("GET", "/inspection/tasks/id/status", None),
                ("GET", "/inspection/tasks/id", None),
                ("GET", "/inspection/tasks/id/rectification-list?format=csv", None),
                ("POST", "/inspection/tasks/id/rectification-list", None),
                ("GET", "/rectification-lists", None),
                ("GET", "/rectification-details/1/evidence/original", None),
                ("GET", "/users", None),
            ):
                with self.subTest(url=url):
                    self.assertEqual(client.request(method, url, json=body).status_code, 401)

    def test_quick_analysis_is_removed_from_api_and_navigation(self):
        with patch.dict(os.environ, INSPECTION_WORKER="0"), TestClient(main.app) as client:
            paths = client.get("/openapi.json").json()["paths"]
            for url in ("/analyze", "/analyze/rows", "/analyze/equipment", "/analyze/equipment/rows"):
                self.assertNotIn(url, paths)
                self.assertEqual(client.post(url).status_code, 404)
            self.assertNotIn("quick:", client.get("/web/app.js").text)
            self.assertNotIn("export function quick", client.get("/web/inspections.js").text)


if __name__ == "__main__":
    unittest.main()
