"""智能体草稿。集成测试只允许使用独立库，沿用工作流测试的模拟模型和临时媒体。"""
from datetime import date
from io import BytesIO
import re
import unittest
from zipfile import ZipFile

from fastapi import HTTPException

import backend.api.ai as ai
from tests import test_workflow as flow
from backend.digital.draft_agents import Suggestion
from backend.digital.draft_inspection import allocate
from backend.digital.draft_rectification import escalation
from backend.digital.draft_reports import ReportScope, window
from backend.platform.workflow_access import issue, transaction


class DraftRules(unittest.TestCase):
    def test_window_and_escalation(self):
        now = date(2026, 12, 17)
        self.assertEqual(window(ReportScope(kind="week"), now), (date(2026, 12, 14), now))
        self.assertEqual(window(ReportScope(kind="week", day="2026-12-02"), now),
                         (date(2026, 11, 30), date(2026, 12, 6)))
        for scope in (ReportScope(kind="special"), ReportScope(day="2027-01-01"),
                      ReportScope(kind="special", start="2026-08-01", subject="电")):
            with self.assertRaises(HTTPException):
                window(scope, now)
        for hours, priority in [(-25, 0), (-24, 1), (0, 1), (.5, 2), (24, 3), (72, 4)]:
            self.assertEqual(escalation(hours)[0], priority)

    def test_budget(self):
        for limit, expected in [(1, [1, 0, 0]), (3, [1, 1, 1]), (5, [3, 1, 1]), (15, [4, 2, 1])]:
            rows = [dict(project_id=str(i), score=score, oldest=0, count=0, target=target,
                         devices=list(range(8))) for i, (score, target) in enumerate([(65, 4), (40, 2), (0, 1)])]
            self.assertEqual(allocate(rows, limit, date.today()), sum(expected))
            self.assertEqual([r["count"] for r in rows], expected)
            self.assertTrue(all(len(r["devices"]) == r["count"] for r in rows))


def setup_people(w):
    org = w.call("POST", "/organizations", w.admin,
                 {"name": w.prefix + "监理", "org_type": "监理单位"}, 201)["org_id"]
    with transaction(ai.task_queue) as cur:
        w.staff["supervisor"] = issue(cur, w.prefix + "monitor", "监理负责人", 2, org)
        w.staff["other"] = issue(cur, w.prefix + "other", "陈工", 2, w.org)
        cur.execute("UPDATE project SET project_name='滨江一期工程' WHERE project_id=%s", (w.p,))
        cur.execute("UPDATE project SET project_name='云河小学扩建工程' WHERE project_id=%s", (w.q,))
        cur.execute("UPDATE workflow_user SET real_name='李工' WHERE id=%s", (w.staff["safety"]["user_id"],))
    for key, role in (("supervisor", "chief_supervisor"), ("other", "safety")):
        w.call("PUT", f"/projects/{w.p}/members", w.admin, {"user_id": w.staff[key]["user_id"], "role": role})
    w.model.return_value.hazards[0] = w.model.return_value.hazards[0].model_copy(update={
        "hazard_code": "ELE001", "location": "东侧配电区", "severity": "高", "title": "配电箱箱门未关闭",
        "evidence": "配电箱门敞开，箱内元件可见。", "recommendation": "请持证电工核对箱锁并关闭箱门。"})


def checklist(w, actor=None, multiple=False):
    if multiple:
        w.model.return_value.hazards *= 2
    url, status = w.run_task({"project_ids": [w.p]}, actor, legacy=False)
    lid = status["projects"][0]["list_id"]
    base = f"/rectification-lists/{lid}"
    handler = "safety" if actor else "supervisor"
    rows = w.call("GET", base, handler)["items"]
    return url.split("/")[-1], base, {"list_id": lid, "item_ids": [r["item_id"] for r in rows]}


def handoff(w, base, ids):
    return w.call("POST", base + "/orders", "supervisor", {
        "responsible_id": w.staff["safety"]["user_id"], "item_ids": ids,
        "requirement": "核实现场风险并提交整改证据。", "deadline": "2099-01-01T00:00:00",
    }, 201)


def counts():
    tables = ("task", "task_detail", "inspection_task", "ai_hazard", "rectification_list", "rectification_list_item",
              "rectification", "rectification_detail", "rectification_feedback", "ai_recheck", "approval_record",
              "notification", "sms_outbox")
    with transaction(ai.task_queue) as cur:
        cur.execute("SELECT " + ",".join(f"(SELECT COUNT(*) FROM {table}) AS {table}_total" for table in tables))
        total = cur.fetchone()
        cur.execute("SELECT id,round_no,current_node,completed_at FROM rectification_detail ORDER BY id")
        return total, cur.fetchall()


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", flow.DB), "需要独立测试库")
class DraftAgents(unittest.TestCase):
    def setUp(self):
        self.w = w = flow.Workflow()
        self.addCleanup(w.doCleanups)
        w.setUp()
        setup_people(w)

    def post(self, kind, actor, data, status=200):
        return self.w.call("POST", "/agents/" + kind, actor, data, status)

    def test_scope_and_readonly(self):
        w = self.w
        for kind in ("report", "inspection", "reminder", "dispatch"):
            self.post(kind, None, {}, 401)
            self.post(kind, w.ops, {}, 403)
        self.post("inspection", "safety", {}, 403)
        self.post("report", "worker", {"project_id": w.q}, 403)
        self.post("report", w.admin, {"kind": "special"}, 422)
        self.post("inspection", w.admin, {"capacity": 0}, 422)
        self.post("inspection", w.admin, {"config_id": 999999}, 409)
        self.post("reminder", "safety", {"detail_ids": [1, 1]}, 422)
        self.post("reminder", "safety", {"detail_ids": list(range(1, 22))}, 422)
        self.post("report", w.admin, {"kind": "day", "subject": "错位"}, 422)
        self.post("report?model=other", w.admin, {}, 422)
        self.post("inspection", w.admin, {"execute": True}, 422)
        w.vision.assert_not_called()

    def test_plan_sampling_and_private_history(self):
        w = self.w
        task, _, private = checklist(w, "worker")
        self.post("dispatch", "supervisor", private, 404)
        self.post("reminder", "supervisor", private, 404)
        self.post("report", w.admin, {"kind": "special", "task_id": task}, 404)
        self.assertEqual(self.post("report", "worker", {})["counts"]["found"], 2)
        self.assertEqual(self.post("report", "other", {})["counts"]["found"], 0)
        before = counts()
        plan = self.post("inspection", w.admin, {"capacity": 1})
        self.assertEqual([p["score"] for p in plan["projects"]], [15, 15])
        self.assertEqual(plan["total"], 1)
        self.assertEqual(plan, self.post("inspection", w.admin, {"capacity": 1}))
        self.assertEqual(before, counts())
        config = w.call("POST", "/inspection/configs", w.admin, {
            "config_name": "全量", "project_count": 2, "exclude_recent_days": 1}, 201)
        _, status = w.run_task(config)
        self.assertEqual(status["fail_count"], 1)
        filtered = self.post("inspection", w.admin, config)
        self.assertEqual(len(filtered["excluded"]), 2)
        self.assertEqual(filtered["total"], 0)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name=project_id WHERE project_id=%s", (w.p,))
            cur.execute("UPDATE equipment SET equipment_status='离线' WHERE project_id=%s AND equipment_id='broken'", (w.q,))
        plan = self.post("inspection", w.admin, {})
        self.assertEqual({p["score"] for p in plan["projects"]}, {40})
        self.assertIn("滨江一期工程", [p["project_name"] for p in plan["projects"]])
        self.assertNotIn("broken", str(plan))

    def test_dispatch_handoff_scope_and_stale_selection(self):
        w = self.w
        _, base, selection = checklist(w)
        before = counts()
        self.post("dispatch", "safety", selection, 403)
        self.post("dispatch", w.admin, selection, 403)
        self.post("dispatch", "supervisor", dict(selection, item_ids=[selection["item_ids"][0]] * 2), 409)
        dispatch = self.post("dispatch", "supervisor", selection)
        self.assertIsNone(dispatch["items"][0]["suggested_id"])
        self.assertEqual(len(dispatch["items"][0]["candidates"]), 2)
        self.assertEqual(self.post("reminder", "supervisor", selection)["groups"][0]["label"], "待交接")
        preferred = w.staff["other"]["user_id"]
        staff = [{"user_id": preferred, "trade": "电工", "area": "东侧"}]
        result = self.post("dispatch", "supervisor", dict(selection, staff=staff))
        self.assertEqual(result["items"][0]["suggested_id"], preferred)
        self.assertEqual(len(result["items"][0]["candidates"][0]["reasons"]), 2)
        staff[0]["unavailable"] = True
        result = self.post("dispatch", "supervisor", dict(selection, staff=staff))
        self.assertEqual(result["items"][0]["suggested_id"], w.staff["safety"]["user_id"])
        self.post("dispatch", "supervisor", dict(selection, staff=[{"user_id": w.staff["worker"]["user_id"]}]), 409)
        self.assertEqual(before, counts())
        handoff(w, base, selection["item_ids"][:1])
        self.post("dispatch", "supervisor", selection, 409)
        self.post("reminder", "supervisor", selection, 409)

    def test_reminder_grouping_and_permissions(self):
        w = self.w
        _, base, selection = checklist(w, multiple=True)
        a = handoff(w, base, selection["item_ids"][:2])
        b = handoff(w, base, selection["item_ids"][2:])
        body = {"detail_ids": [i["detail_id"] for i in a["details"] + b["details"]]}
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE rectification SET deadline=NOW()-INTERVAL 73 HOUR WHERE id=%s", (a["order_id"],))
            cur.execute("UPDATE rectification SET deadline=NOW()-INTERVAL 2 HOUR WHERE id=%s", (b["order_id"],))
        before = counts()
        groups = self.post("reminder", "supervisor", body)["groups"]
        self.assertEqual([g["priority"] for g in groups], [4, 2])
        self.assertTrue(all("有 2 项" in g["text"] for g in groups))
        self.assertNotEqual(groups[0]["title"], groups[1]["title"])
        self.post("reminder", "other", body, 403)
        self.post("reminder", w.admin, body, 403)
        self.assertEqual(before, counts())
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_member SET enabled=0 WHERE user_id=%s", (w.staff["safety"]["user_id"],))
        self.post("reminder", "safety", body, 403)
        self.assertIn("岗位已失效", self.post("reminder", "supervisor", body)["groups"][0]["target"])

    def test_claim_review_return_done_and_evidence(self):
        w = self.w
        task, base, selection = checklist(w, "safety")
        self.assertTrue(self.post("dispatch", "safety", selection)["claim"])
        self.assertEqual(self.post("reminder", "safety", selection)["groups"][0]["label"], "待领取")
        order = w.call("POST", base + "/claim", "safety", {"item_ids": selection["item_ids"]}, 201)
        ids = [i["detail_id"] for i in order["details"]]
        row = f"/rectification-details/{ids[0]}"
        body = {"detail_ids": ids}
        self.assertEqual(self.post("reminder", "safety", body)["groups"][0]["label"], "未设期限")
        for approved in (False, True):
            submission = w.call("POST", row + "/feedback", "safety", status=201, data_form="现场已核实",
                                files={"after": ("a.png", flow.image_bytes("green" if approved else "blue"), "image/png")})
            groups = self.post("reminder", "contractor", body)["groups"]
            self.assertEqual(len(groups), 2)
            self.assertTrue(any(g["target"] == "建工单位负责人" for g in groups))
            w.call("POST", row + "/approve", "contractor", {"feedback_id": submission["feedback_id"],
                   "node": "contractor", "approved": approved, "opinion": "核验完成" if approved else "补拍位置"})
            draft = self.post("reminder", "safety", body)
            if not approved:
                self.assertIn("补拍位置", str(draft))
        self.assertEqual(draft["skipped"], 1)
        self.assertEqual(self.post("reminder", "safety", {"detail_ids": ids[:1]})["groups"], [])
        report = self.post("report", "safety", {"kind": "special", "task_id": task})
        self.assertEqual(report["counts"]["done"], 1)
        self.assertIn("补拍位置", str(report["evidence"]))
        self.assertIn("核验完成", str(report["evidence"]))
        self.post("report", "supervisor", {"kind": "special", "task_id": task}, 404)

    def test_report_export_revision_and_merge(self):
        from pypdf import PdfReader
        w = self.w
        w.model.return_value.hazards *= 2
        url, status = w.run_task({"project_ids": [w.p]})
        lid = status["projects"][0]["list_id"]
        base = f"/rectification-lists/{lid}"
        items = w.call("GET", base, "manager")["items"]
        w.call("POST", base + "/merge", "manager", {"keep_item_id": items[0]["item_id"],
               "duplicate_item_id": items[1]["item_id"], "reason": "同点位同问题"})
        self.post("dispatch", "manager", {"item_ids": [items[1]["item_id"]], "list_id": lid}, 409)
        scope = {"kind": "special", "task_id": url.split("/")[-1], "subject": "施工用电"}
        before = counts()
        report = self.post("report", w.admin, scope)
        self.assertEqual((report["counts"]["found"], report["counts"]["hits"]), (3, 4))
        self.assertEqual(report["top"], [{"name": "施工用电", "count": 3}])
        self.assertEqual(len(report["evidence"]), 3)
        self.assertEqual(len(self.post("report", w.admin, {"kind": "day"})["trend"]), 7)
        self.assertLessEqual(len(self.post("report", w.admin, {"kind": "week"})["trend"]), 7)
        empty = self.post("report", w.admin, dict(scope, subject="不匹配"))
        self.assertEqual(empty["counts"]["found"], 0)
        self.assertFalse(empty["top"])
        body = {"scope": scope, "revision": report["revision"], "note": "值班员 <现场> & 核验"}
        self.post("report/pdf", w.admin, dict(body, counts={}), 422)
        for fmt in ("pdf", "docx"):
            response = w.client.post("/agents/report/" + fmt, headers=w.admin, json=body)
            self.assertEqual(response.status_code, 200, response.text[:100] if response.status_code != 200 else "")
            self.assertIn("no-store", response.headers["cache-control"])
            if fmt == "pdf":
                document = PdfReader(BytesIO(response.content))
                self.assertTrue(document.pages[0].images)
                text = "".join(page.extract_text() for page in document.pages)
            else:
                with ZipFile(BytesIO(response.content)) as doc:
                    self.assertIn("word/media/image1.png", doc.namelist())
                    text = doc.read("word/document.xml").decode()
            for expected in ("滨江一期工程", "值班员", "巡检专报", "证据链", "配电箱箱门未关闭"):
                self.assertIn(expected, text)
        self.assertEqual(before, counts())
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='滨江新名称' WHERE project_id=%s", (w.p,))
        self.post("report/pdf", w.admin, body, 409)
        self.assertIn("滨江新名称", str(self.post("report", w.admin, scope)))
        self.post("report/pdf", "safety", body, 404)

    def test_model_choice_minimization_and_fallback(self):
        w = self.w
        task, _, selection = checklist(w)
        w.vision.reset_mock()
        self.post("dispatch", "supervisor", selection)
        w.vision.assert_not_called()
        w.vision.return_value = Suggestion(note="建议核实作业资质。")
        body = dict(selection, staff=[{"user_id": w.staff["other"]["user_id"], "area": "东侧"}])
        result = self.post("dispatch?model=qwen3.8-flash", "supervisor", body)
        self.assertEqual(result["note"], w.vision.return_value.note)
        prompt = w.vision.call_args.args[1]
        self.assertEqual(w.vision.call_args.args[0], [])
        for private in ("东侧", "陈工", task, w.p, "滨江一期工程", "配电箱箱门"):
            self.assertNotIn(private, prompt)
        w.vision.side_effect = ai.AnalysisError(503, "模拟不可用")
        fallback = self.post("report?model=deepseek-flash", w.admin, {"kind": "special", "task_id": task})
        self.assertIn("warning", fallback)
        self.assertNotIn("note", fallback)
        self.assertEqual(fallback["counts"]["found"], 2)

    def test_no_result_after_model_session_revocation(self):
        w = self.w
        _, _, selection = checklist(w)
        def revoke(*args, **kwargs):
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE workflow_user SET enabled=0 WHERE id=%s", (w.staff["supervisor"]["user_id"],))
            return Suggestion(note="只供核对。")
        w.vision.side_effect = revoke
        self.post("dispatch?model=deepseek-flash", "supervisor", selection, 401)

    def test_mixed_batch_and_deleted_task(self):
        w = self.w
        url, _ = w.run_task({"project_ids": [w.p, w.q]})
        scope = {"kind": "special", "task_id": url.split("/")[-1]}
        self.post("report", w.headers(w.owner), scope, 404)
        self.assertEqual(self.post("report", w.headers(w.owner), {"project_id": w.p})["counts"]["found"], 0)
        report = self.post("report", w.admin, scope)
        self.assertEqual(report["counts"]["failed"], 1)
        self.assertEqual(len(report["projects"]), 2)
        w.call("POST", "/inspection/tasks/delete", w.admin, {"ids": [scope["task_id"]]})
        self.post("report/docx", w.admin, dict(scope=scope, revision=report["revision"]), 404)
        self.assertEqual(self.post("report", w.admin, {"project_id": w.p})["counts"]["found"], 0)

    def test_legacy_dispatch_and_same_name(self):
        w = self.w
        _, status = w.run_task({"project_ids": [w.p]})
        lid = status["projects"][0]["list_id"]
        items = w.call("GET", f"/rectification-lists/{lid}", "manager")["items"]
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE workflow_user SET real_name='李工' WHERE id=%s", (w.staff["other"]["user_id"],))
        selection = {"list_id": lid, "item_ids": [i["item_id"] for i in items]}
        data = self.post("dispatch", "manager", selection)
        self.assertEqual(len(data["staff"]), 3)
        self.assertIn(f"李工（#{w.staff['safety']['user_id']}）", data["items"][0]["text"])
        self.assertIn("箱锁", data["items"][0]["text"])
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_member SET enabled=0 WHERE user_id=%s", (w.staff["supervisor"]["user_id"],))
        blocked = self.post("dispatch", "manager", selection)
        self.assertFalse(blocked["items"][0]["candidates"])
        self.assertTrue(all(p.get("blocked") for p in blocked["staff"]))
