"""总览统计口径与关联流程；集成测试只在独立 MySQL 测试库执行。"""
import csv
import io
import os
import re
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.api.ai as ai
from tests import test_workflow
from backend.api.data_overview import overview_csv, overview_router, summarize, window
from backend.platform.workflow_access import issue, transaction


class OverviewUnitTests(unittest.TestCase):
    def test_entity_boundaries_and_cohort_trend(self):
        now = datetime(2026, 12, 16, 12)
        projects = [dict(project_id=p, project_name="同名项目", project_status="在建", is_az=None,
                         city="甲市" if p == "A" else "乙市", district="同名区") for p in ("A", "B")]
        devices = [dict(project_id=p, equipment_id="同名设备", state=s) for p, s in (("A", 0), ("B", 1))]
        hazards = [dict(project_id="A", task_id="batch", list_id=1, order_id=order,
                        discovered_at=now - timedelta(days=1), completed_at=closed,
                        assigned_at=now - timedelta(days=1), deadline=now - timedelta(hours=1), hazards=2)
                   for order, closed in ((1, None), (2, now))]
        hazards.append(dict(hazards[0], order_id=3, discovered_at=datetime(2026, 11, 30), completed_at=now))
        result = summarize(projects, devices, hazards, [], "month", now)
        for key, expected in dict(hazards=4, overdue=2, completed=2, average_days=1,
                                  unknown=1, risk_projects=1, insurance_unknown=2).items():
            self.assertEqual(result["summary"][key], expected, key)
        self.assertEqual(len(result["districts"]), 2)
        self.assertEqual({r["order_id"] for r in result["orders"]}, {1, 2})
        self.assertEqual(sum(r["completed"] for r in result["trend"]), 4)
        self.assertEqual(sum(r["discovered"] for r in result["trend"]), 4)
        blank = summarize([], [], [], [], "year", now)
        self.assertIsNone(blank["summary"]["online_rate"])
        self.assertIsNone(blank["summary"]["completion_rate"])
        self.assertEqual(len(blank["trend"]), 12)

    def test_periods_and_formula_safe_csv(self):
        now = datetime(2026, 12, 16, 12)
        self.assertEqual(window("day", now), (datetime(2026, 12, 16), datetime(2026, 12, 17)))
        self.assertEqual(window("month", now)[0], datetime(2026, 12, 1))
        self.assertEqual(window("year", now)[0], datetime(2026, 1, 1))
        self.assertIsNone(window("all", now)[0])
        data = dict(period="all", city="", district="", generated_at=now.isoformat(),
                    projects=[dict(project_id="id", project_name=" =HYPERLINK(1)")])
        rows = list(csv.reader(io.StringIO(overview_csv(data, "risks").lstrip("\ufeff"))))
        self.assertEqual(rows[2][1], "' =HYPERLINK(1)")

    def test_validation_and_authentication(self):
        actor = {"account_level": 2, "role_type": "住建局", "org_id": 1}
        app = FastAPI()
        with patch("backend.api.data_overview.identity", return_value=lambda: actor):
            app.include_router(overview_router(MagicMock()))
        with TestClient(app) as client, patch("backend.api.data_overview.transaction") as tx:
            for url in ("/data-overview", "/data-overview/export"):
                self.assertEqual(client.get(url).status_code, 403)
            for params in ({"period": "invalid"}, {"q": "a" * 256}, {"city": "a" * 101}):
                self.assertEqual(client.get("/data-overview", params=params).status_code, 422)
            self.assertEqual(client.get("/data-overview/export?view=invalid").status_code, 422)
            tx.assert_not_called()
        app = FastAPI()
        app.include_router(overview_router(MagicMock()))
        with TestClient(app) as client:
            self.assertEqual(client.get("/data-overview").status_code, 401)
            self.assertEqual(client.get("/data-overview/export").status_code, 401)


@unittest.skipUnless(re.fullmatch(r"inspection_test_[a-z0-9_]+", os.getenv("INSPECTION_TEST_DB", "")), "需要独立测试库")
class OverviewIntegrationTests(unittest.TestCase):
    setUp = test_workflow.Workflow.setUp
    headers = test_workflow.Workflow.headers
    call = test_workflow.Workflow.call
    run_task = test_workflow.Workflow.run_task

    def bureau(self):
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (self.prefix + "住建局",))
            return self.headers(issue(cur, self.prefix + "bureau", "监管人员", 1, cur.lastrowid))

    def test_scope_filters_export_devices_and_revocation(self):
        bureau = self.bureau()
        with transaction(ai.task_queue) as cur:
            for pid, city in ((self.p, "甲市"), (self.q, "乙市")):
                cur.execute("UPDATE project SET project_name='同名项目',city=%s,district='同名区' WHERE project_id=%s",
                            (self.prefix + city, pid))
            cur.execute("INSERT INTO equipment(id,equipment_id,project_id,equipment_status) VALUES(%s,'same',%s,NULL)",
                        (int(self.prefix[:7], 16), self.p))
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'监理单位')", (self.prefix + "empty",))
            empty_unit = self.headers(issue(cur, self.prefix + "empty", "无项目单位", 1, cur.lastrowid))
        all_data = self.call("GET", "/data-overview?period=all", bureau)
        self.assertTrue({self.p, self.q} <= {p["project_id"] for p in all_data["projects"]})
        self.assertEqual(all_data["scope"], "all")
        unit = self.call("GET", "/data-overview?period=all", self.headers(self.owner))
        self.assertEqual({p["project_id"] for p in unit["projects"]}, {self.p})
        self.assertEqual(unit["summary"]["devices"], 2)
        self.assertEqual(unit["summary"]["unknown"], 1)
        self.assertEqual(unit["summary"]["online"], 1)
        self.assertNotIn(self.prefix + "乙市", {r["city"] for r in unit["regions"]})
        outside = self.call("GET", "/data-overview", self.headers(self.owner), params={"q": self.q})
        self.assertEqual(outside["projects"], [])
        blank = self.call("GET", "/data-overview", empty_unit)
        self.assertEqual(blank["regions"], [])
        self.assertEqual(blank["summary"]["projects"], 0)
        for period in ("day", "month", "year", "all"):
            data = self.call("GET", "/data-overview", bureau, params={"city": self.prefix + "甲市", "period": period})
            self.assertEqual({p["project_id"] for p in data["projects"]}, {self.p})
        for view in ("safety", "risks", "devices"):
            response = self.client.get("/data-overview/export", params={"view": view, "period": "all"}, headers=self.headers(self.owner))
            self.assertEqual(response.status_code, 200, response.text[:150])
            self.assertIn(self.prefix + "甲市", response.text)
            self.assertNotIn(self.prefix + "乙市", response.text)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_member SET enabled=0 WHERE project_id=%s AND user_id IN "
                        "(SELECT id FROM workflow_user WHERE org_id=%s)", (self.p, self.org))
        self.assertEqual(self.call("GET", "/data-overview", self.headers(self.owner))["projects"], [])

    def test_lifecycle_private_aggregates_and_deletion(self):
        bureau = self.bureau()
        self.model.return_value.hazards *= 3
        task_url, task = self.run_task({"project_ids": [self.p]}, "worker", legacy=False)
        lid = task["projects"][0]["list_id"]
        items = self.call("GET", f"/rectification-lists/{lid}", "safety")["items"]
        order = self.call("POST", f"/rectification-lists/{lid}/claim", "safety",
                          {"item_ids": [items[0]["item_id"]]}, 201)
        second = self.call("POST", f"/rectification-lists/{lid}/claim", "safety",
                           {"item_ids": [items[1]["item_id"]]}, 201)
        params = {"q": self.p, "period": "all"}
        data = self.call("GET", "/data-overview", bureau, params=params)
        self.assertGreater(data["summary"]["hazards"], 0)
        self.assertEqual(data["orders"], [])
        self.call("GET", task_url, bureau, status=404)
        own = self.call("GET", "/data-overview", self.headers(self.owner), params=params)
        self.assertEqual(own["summary"]["hazards"], data["summary"]["hazards"])
        self.assertEqual({o["order_id"] for o in own["orders"]}, {order["order_id"], second["order_id"]})
        self.assertEqual([o["hazards"] for o in own["orders"]], [1, 1])
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'监理单位')", (self.prefix + "monitor",))
            monitor = issue(cur, self.prefix + "monitor", "监理", 1, cur.lastrowid)
            cur.execute("INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,'chief_supervisor')",
                        (self.p, monitor["user_id"]))
        other = self.call("GET", "/data-overview", self.headers(monitor), params=params)
        self.assertEqual(other["summary"]["hazards"], 0)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE rectification SET deadline=DATE_SUB(NOW(), INTERVAL 1 DAY) WHERE id=%s", (order["order_id"],))
        self.assertEqual(self.call("GET", "/data-overview", bureau, params=params)["summary"]["overdue"], 1)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE rectification_detail SET current_node='done',completed_at=NOW(3) WHERE id=%s",
                        (order["details"][0]["detail_id"],))
        closed = self.call("GET", "/data-overview", bureau, params=params)
        self.assertEqual(closed["summary"]["completed"], 1)
        self.assertEqual(closed["summary"]["overdue"], 0)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE rectification_list_item SET duplicate_of=%s WHERE id=%s",
                        (items[0]["item_id"], items[2]["item_id"]))
        merged = self.call("GET", "/data-overview", bureau, params=params)
        self.assertEqual(merged["summary"]["hazards"], closed["summary"]["hazards"] - 1)
        self.call("POST", "/inspection/tasks/delete", "contractor", {"ids": [task_url.rsplit('/', 1)[-1]]})
        deleted = self.call("GET", "/data-overview", bureau, params=params)
        self.assertEqual(deleted["summary"]["hazards"], 0)
        self.assertEqual(deleted["orders"], [])
        self.assertEqual(deleted["inspections"], [])
