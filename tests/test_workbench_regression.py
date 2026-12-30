"""项目编辑、名称、OCR 和整改岗位提示的回归用例。集成测试仅在独立测试库运行。"""
import csv
import io
import re
import unittest

import backend.api.ai as ai
from tests import test_workflow as workflow
from backend.project.permit_recognition import extract_fields
from backend.platform.workflow_access import transaction


class PermitFields(unittest.TestCase):
    def test_spaced_ocr_labels_and_dot_separator(self):
        self.assertEqual(extract_fields([
            ["施 工 许 可 证 编 号 · QA20261216001"],
            ["项 目 编 号 · QA20260001"],
            ["建 设 地 点 明 州 市 海 棠 区 北 路 八 号"],
            ["项目名称：东城·一期"],
            ["施工单位名称变更记录"],
        ]), dict(construction_permit="QA20261216001", project_id="QA20260001",
                 project_address="明州市海棠区北路八号", project_name="东城·一期"))


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", workflow.DB), "独立测试库")
class WorkbenchRegression(unittest.TestCase):
    def setUp(self):
        self.w = w = workflow.Workflow()
        self.addCleanup(w.doCleanups)
        w.setUp()
        self.url = "/projects/" + w.p

    def test_project_status_and_partial_dates(self):
        w = self.w
        def put(status=200, **fields):
            w.call("PUT", self.url, w.admin, fields, status)
        def read():
            return next(p for p in w.call("GET", "/projects") if p["project_id"] == w.p)
        put(project_name="待开工学校", project_status="未开工",
            start_date="2026-12-01", end_date="2026-12-20")
        put(project_address="仅变更地址")
        self.assertEqual(read()["project_status"], "未开工")
        put(422, project_name="不应写入", start_date="2026-12-31")
        put(422, end_date="2026-11-30")
        put(422, project_name=None)
        self.assertEqual(read()["project_name"], "待开工学校")
        self.assertEqual(read()["end_date"], "2026-12-20")
        put(start_date="2026-12-20")
        put(end_date=None)
        put(start_date="2026-12-31")
        self.assertIsNone(read()["end_date"])
        rule = w.call("POST", "/inspection/configs", data={"config_name":"检查未开工", "project_count":2}, status=201)
        w.call("POST", "/inspection/tasks", data=rule, status=409)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_status='历史状态' WHERE project_id=%s", (w.p,))
        put(project_address="历史地址")
        self.assertEqual(read()["project_status"], "历史状态")

    def test_archive_snapshot_and_csv(self):
        w = self.w
        w.call("PUT", self.url, data={"project_name":"原学校"})
        task, result = w.run_task({"project_ids":[w.p]})
        lid = result["projects"][0]["list_id"]
        for archive, snapshot, expected in [
            ("现学校","原学校","现学校"), (w.p, "原学校","原学校"),
            ("  ","原学校","原学校"), ("  ","  ","项目名称未登记"),
            (w.p,w.p,"项目名称未登记"),
        ]:
            with self.subTest(archive=archive, snapshot=snapshot):
                with transaction(ai.task_queue) as cur:
                    cur.execute("UPDATE project SET project_name=%s WHERE project_id=%s", (archive,w.p))
                    cur.execute("UPDATE inspection_task SET project_name=%s WHERE project_id=%s",(snapshot,w.p))
                def download(url):
                    r = w.client.get(url, headers=w.admin)
                    self.assertEqual(r.status_code,200)
                    return list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
                self.assertEqual(w.call("GET",task)["details"][0]["project_name"],expected)
                self.assertEqual(w.call("GET",f"/rectification-lists/{lid}", "manager")["project_name"],expected)
                self.assertEqual(download(task+"/rectification-list?format=csv")[1][1],expected)
                rows = download("/data-overview/export?view=risks")[2:]
                self.assertEqual(next(r[1] for r in rows if r[0]==w.p),expected)

    def test_missing_independent_reviewer_before_start(self):
        w = self.w
        owner = w.headers(w.owner)
        def warnings():
            p = next(p for p in w.call("GET","/projects",owner) if p["project_id"]==w.p)
            return p["inspection_warnings"]
        def change(role, enabled):
            w.call("PUT",self.url+"/members",data={"user_id":w.staff[role]["user_id"],"role":role,"enabled":enabled})
        self.assertEqual(warnings(),[])
        change("contractor", False)
        w.call("PUT",self.url+"/members",data={"user_id":w.staff["safety"]["user_id"],"role":"contractor"})
        self.assertIn("建工单位负责人","".join(warnings()))
        task = w.call("POST","/inspection/tasks",owner,{"project_ids":[w.p]},201)
        url = "/inspection/tasks/"+task["task_id"]+"/status"
        self.assertEqual(w.call("GET",url,owner)["projects"][0]["inspection_warnings"],warnings())
        change("contractor", True)
        self.assertEqual(w.call("GET",url,owner)["projects"][0]["inspection_warnings"],[])
        change("safety",False)
        self.assertIn("安全员","".join(warnings()))
        self.assertEqual(w.model.call_count,0)
