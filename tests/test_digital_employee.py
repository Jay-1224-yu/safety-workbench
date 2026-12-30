"""数字员工实际 MySQL 流程。严禁使用业务库，外部模型沿用工作台测试替身。"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import re
import time
import unittest
from urllib.parse import quote
from unittest.mock import patch
from uuid import uuid4

import backend.api.ai as ai
import backend.digital.digital_conversation as dc
import backend.digital.digital_employee as de
from tests import test_workflow as flow
from backend.knowledge.knowledge import Document, store_document
from tests.test_draft_agents import setup_people, checklist, handoff, counts
from tests.test_knowledge import document
from backend.platform.workflow_access import transaction

BASE = "/ai/de"


def seed_work(w):
    setup_people(w)
    task, base, selection = checklist(w, multiple=True)
    ids = selection["item_ids"]
    first = handoff(w, base, ids[:2])
    second = handoff(w, base, ids[2:3])
    third = handoff(w, base, ids[3:])
    with transaction(ai.task_queue) as cur:
        cur.execute("UPDATE rectification SET deadline=NOW()-INTERVAL 76 HOUR WHERE id=%s", (first["order_id"],))
        cur.execute("UPDATE rectification SET deadline=NOW()+INTERVAL 8 HOUR WHERE id=%s", (second["order_id"],))
        store_document(cur, Document(**document(project_id=w.p, title=w.prefix+"测试用安全标准")),
                       w.root_user["user_id"], ai.CATEGORIES)
    w.call("POST", f"/rectification-details/{third['details'][0]['detail_id']}/feedback", "safety", status=201,
           data_form="已关闭电箱并检查门锁", files={"after": ("after.png", flow.image_bytes("green"), "image/png")})
    return task, selection, first, second, third


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", flow.DB), "需要独立测试库")
class Digital(unittest.TestCase):
    def setUp(self):
        self.w = w = flow.Workflow()
        self.addCleanup(w.doCleanups)
        w.setUp()
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT DATABASE() db")
            self.assertEqual(cur.fetchone()["db"], flow.DB)
            for table in ("digital_employee", "digital_run", "digital_inbox", "digital_conversation",
                          "digital_conversation_message", "digital_conversation_request",
                          "digital_conversation_action"):
                cur.execute("SELECT 1 FROM " + table + " LIMIT 1")
        self.owner = w.headers(w.owner)

    def run_as(self, code, params=None, actor=None, status=200):
        return self.w.call("POST", BASE+"/run", actor, dict(code=code, input=params or {}, use_model=False), status)

    def get(self, url, actor=None):
        return self.w.call("GET", BASE+url, actor)

    def chat(self, message, actor=None, status=200, **extra):
        actor = self.owner if actor is None else actor
        return self.w.call("POST", BASE+"/chat", actor,
                           {"message": message, "use_model": False, **extra}, status)

    def wait_task(self, task_id, actor=None):
        for _ in range(160):
            result = self.w.call("GET", f"/inspection/tasks/{task_id}/status", actor)
            if result["finished"]:
                return result
            time.sleep(.05)
        self.fail(f"巡检任务 {task_id} 未在预期时间内完成。")

    def decide(self, rid, action, actor=None, status=200, **extra):
        return self.w.call("POST", BASE+"/action", actor, dict(run_id=rid, action=action, **extra), status)

    def conversation(self, method, path, data=None, actor=None, status=200):
        actor = self.owner if actor is None else actor
        return self.w.call(method, BASE+path, actor, data=data, status=status)

    def wait_request(self, request_id, actor=None, timeout=40):
        actor = self.owner if actor is None else actor
        last = None
        for _ in range(int(timeout / .05)):
            last = self.conversation("GET", "/conversation-requests/" + request_id, actor=actor)
            if last["status"] in ("completed", "failed", "unconfirmed", "cancelled"):
                return last
            time.sleep(.05)
        self.fail(f"发送请求 {request_id} 未在预期时间内结束：{last}")

    def say(self, conversation_id, body, actor=None, status=202):
        actor = self.owner if actor is None else actor
        body.setdefault("use_model", False)
        request_id = body.setdefault("request_id", uuid4().hex)
        accepted = self.conversation("POST", f"/conversations/{conversation_id}/messages", body, actor, status)
        return request_id, accepted

    def open_conversation(self, message, actor=None, status=202, **extra):
        actor = self.owner if actor is None else actor
        request_id = uuid4().hex
        opened = self.conversation("POST", "/conversations", {"message": message, "request_id": request_id,
                                                             "use_model": False, **extra}, actor, status)
        return request_id, opened

    def test_seven_roles_sources_exports_and_inbox(self):
        w = self.w
        task, selection, first, second, third = seed_work(w)
        before = counts()
        w.model.reset_mock()
        w.vision.reset_mock()
        roster = self.get("/roster")
        self.assertEqual(len(roster), 7)
        self.assertTrue(all(r["today"] == 0 and r["adoption"] is None for r in roster))
        for code in de.ROLES:
            params = {"DE-05": dict(project_id=w.p, category="ELE001", location="东侧",
                         staff=[dict(user_id=w.staff["safety"]["user_id"], trade="电工", area="东侧")]),
                      "DE-07": dict(project_id=w.p, question="安全帽怎么戴？")}.get(code, {})
            if code in ("DE-02", "DE-03", "DE-04", "DE-06"):
                params["project_id"] = w.p
            run = self.run_as(code, params)
            self.assertEqual([s["tool"] for s in run["steps"]], list(de.ROLES[code].pipeline))
            self.assertNotIn("demo.png", str(run))
            self.assertEqual(run["output_type"], "text" if code in ("DE-06","DE-07") else "pending_confirm")
            if code == "DE-06":
                self.assertEqual(run["result"]["counts"]["found"], 4)
                ref = w.call("POST", "/agents/report", data={"project_id": w.p})
                self.assertEqual(ref["counts"],run["result"]["counts"])
                self.assertEqual(ref["counts"]["overdue"], 2)
                for fmt, prefix in (("pdf",b"%PDF"),("docx",b"PK")):
                    r = w.client.get(f"{BASE}/runs/{run['run_id']}/report/{fmt}", headers=w.admin)
                    self.assertEqual(r.status_code,200)
                    self.assertTrue(r.content.startswith(prefix))
                self.decide(run["run_id"],"采纳",status=409)
            elif code == "DE-07":
                self.assertIn("安全帽",run["output"])
                self.assertTrue(run["result"]["items"][0]["locator"])
            elif code == "DE-05":
                self.assertIn("李工",run["output"])
                self.assertIn("工种匹配",run["output"])
                self.assertNotIn("staff",run["input"])
            elif code == "DE-04":
                self.assertEqual([v["order_id"] for v in run["result"]["items"]],[first["order_id"],second["order_id"]])
                self.assertIn("建议督办",run["output"])
                self.assertIn("即将到期",run["output"])
                self.assertEqual(run["original"].count("明细 #"),3)
                self.assertEqual(run["output"].count("截止时间为"),2)
            elif code == "DE-03":
                self.assertEqual(len(run["result"]["items"]),3)
                self.assertIn("许可证",run["output"])
            elif code == "DE-02":
                self.assertEqual(run["result"]["items"][0]["order_id"],third["order_id"])
                self.assertIn("95%",run["original"])
                self.assertIn("初判已整改",run["output"])
            else:
                self.assertIn("高风险未销项",run["output"])
        self.assertEqual(len(self.get("/runs")["items"]),7)
        inbox = self.get("/inbox")["items"]
        self.assertEqual(len(inbox),5)
        rid = inbox[0]["run_id"]
        self.decide(rid,"modified",text="请再核实资质。",manual_seconds=400,review_seconds=25)
        self.decide(rid,"rejected",status=409)
        self.decide(inbox[1]["run_id"],"驳回",text="数据待核对")
        self.decide(inbox[2]["run_id"],"采纳")
        self.assertEqual(len(self.get("/inbox")["items"]),2)
        metrics = {r["code"]:r for r in self.get("/roster")}[inbox[0]["code"]]
        self.assertEqual((metrics["adoption"],metrics["rework"],metrics["pending"]),(100,100,0))
        self.assertGreater(metrics["saved_seconds"],370)
        self.assertEqual(before,counts())
        self.assertEqual((w.model.call_count,w.vision.call_count),(0,0))

    def test_permission_boundaries_empty_and_grant_revocation(self):
        w = self.w
        for headers, status in ((None,401),(w.ops,403),("safety",403)):
            for url in ("/roster","/inbox","/runs","/tools"):
                w.call("GET",BASE+url,headers,status=status)
            self.run_as("DE-06",actor=headers,status=status)
            self.decide(1,"采纳",headers,status)
            w.call("PATCH",BASE+"/roster/DE-06",headers,{"status":"rest"},status)
        for headers, flag in ((w.admin,True),(self.owner,True),(w.ops,False),("safety",False)):
            self.assertEqual("digital" in w.call("GET","/users/me",headers)["permissions"]["global"],flag)
        self.run_as("DE-03",dict(project_id=w.q),self.owner,403)
        self.run_as("DE-07",dict(project_id=w.q,question="施工"),self.owner,403)
        self.assertEqual(self.run_as("DE-04",dict(project_id=w.q))["output_type"],"text")
        job = self.run_as("DE-01",actor=self.owner)
        self.assertEqual([v["project_id"] for v in job["result"]["items"]],[w.p])
        self.decide(job["run_id"],"采纳",w.admin,404)
        self.assertEqual(len(self.get("/inbox")["items"]),0)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='名称变更测试' WHERE project_id=%s",(w.p,))
        self.assertIn("名称变更测试",self.get("/runs",self.owner)["items"][0]["output"])
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_member SET enabled=0 WHERE project_id=%s",(w.p,))
        self.assertEqual(self.get("/runs",self.owner)["items"],[])
        self.assertEqual(self.get("/inbox",self.owner)["items"],[])
        self.decide(job["run_id"],"采纳",self.owner,404)

    def test_private_flow_and_deleted_sources(self):
        w = self.w
        setup_people(w)
        task, base, choice = checklist(w,"worker")
        w.call("POST",base+"/claim","safety",dict(item_ids=choice["item_ids"]),201)
        for code in ("DE-03","DE-06"):
            result=self.run_as(code,dict(project_id=w.p))
            self.assertFalse(result["result"]["items"])
        self.assertEqual(self.run_as("DE-03",actor=self.owner)["output_type"],"pending_confirm")
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE rectification_list SET deleted_at=NOW() WHERE id=%s",(choice["list_id"],))
        self.assertFalse(self.get("/runs",self.owner)["items"])

    def test_status_and_idempotent_concurrency(self):
        w = self.w
        self.get("/roster")
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows=list(pool.map(lambda _:self.run_as("DE-01"),range(4)))
        self.assertEqual(sum(not row["duplicate"] for row in rows),1)
        rid=rows[0]["run_id"]
        self.assertEqual({row["run_id"] for row in rows},{rid})
        self.assertEqual(self.run_as("DE-01",dict(capacity=20,top=5))["run_id"],rid)
        self.assertEqual(len(self.get("/inbox?code=DE-01")["items"]),1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses=list(pool.map(lambda s:w.client.post(BASE+"/action",headers=w.admin,
                json=dict(run_id=rid,action=s)).status_code,["accepted","rejected"]))
        self.assertEqual(sorted(statuses),[200,409])
        self.assertEqual(self.get("/inbox")["items"],[])
        self.assertIsNotNone(self.run_as("DE-01")["human_action"])
        for status in ("rest","disabled","active"):
            w.call("PATCH",BASE+"/roster/DE-01",data={"status":status})
            self.run_as("DE-01",dict(top=1),status=200 if status=="active" else 409)
            self.assertEqual(next(r for r in self.get("/roster",self.owner) if r["code"]=="DE-01")["status"],"active")

    def test_guard_and_invalid_inputs(self):
        for role,body in (("DE-05",{}),("DE-07",{"question":" "}),("DE-06",{"days":0}),("DE-06",{"days":True}),
                          ("DE-01",{"tool":"delete"}),("DE-01",{"top":51}),("DE-04",{"level":"L2"})):
            self.run_as(role,body,status=422)
        self.run_as("DE-99",status=404)
        self.assertEqual(self.get("/runs")["items"],[])
        self.get("/roster")
        with patch.dict(de.ROLES,{"DE-01":replace(de.ROLES["DE-01"],pipeline=("risk_rank",)*4)}):
            self.run_as("DE-01",status=403)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE digital_employee SET tools_json=%s WHERE owner_id=%s AND code='DE-05'",
                        (json.dumps(["approve"]),self.w.regulator["user_id"]))
        self.run_as("DE-05",dict(project_id=self.w.p,category="ELE001"),status=403)
        for row in self.get("/roster"):
            if row["code"] in ("DE-05","DE-01"):
                self.assertEqual((row["blocked_count"],row["status"]),(1,"disabled"))
        self.assertFalse(self.get("/runs")["items"])
        self.assertNotIn("approve", [v["name"] for v in self.get("/tools")["tools"]])

    def test_detail_reauthorizes_every_role_and_download(self):
        w = self.w
        seed_work(w)
        before = counts()
        for code in de.ROLES:
            params = {'project_id': w.p} if code != 'DE-01' else {}
            if code == 'DE-05': params['category'] = 'ELE001'
            if code == 'DE-07': params['question'] = '安全帽'
            row = self.run_as(code, params)
            rid = row['run_id']
            self.assertEqual(self.get(f'/runs/{rid}')['run_id'], rid)
            for actor, expected in ((None,401),(w.ops,403),('safety',403),(self.owner,404)):
                w.call('GET',BASE+f'/runs/{rid}',actor,status=expected)
                response = w.client.get(BASE+f'/runs/{rid}/report/pdf',headers={} if actor is None else
                                        w.headers(w.staff[actor]) if isinstance(actor,str) else actor)
                self.assertEqual(response.status_code,expected)
        self.assertEqual(before,counts())

    def test_stale_workflow_recheck_and_decision_integrity(self):
        w = self.w
        _,_,first,_,_ = seed_work(w)
        for code in ('DE-02','DE-03','DE-04'):
            params={'project_id':w.p}
            old=self.run_as(code,params)
            with transaction(ai.task_queue) as cur:
                cur.execute('UPDATE rectification SET deadline=deadline-INTERVAL 1 HOUR WHERE project_id=%s',(w.p,))
            stale=self.get(f"/runs/{old['run_id']}")
            self.assertTrue(stale['stale'])
            self.decide(old['run_id'],'accepted',status=409)
            self.decide(old['run_id'],'modified',text='修改建议',status=409)
            body=dict(code=code,input=params,supersedes=old['run_id'],use_model=False)
            fresh=w.call('POST',BASE+'/run',data=body)
            self.assertFalse(fresh['stale'])
            self.assertNotEqual(fresh['run_id'],old['run_id'])
            self.assertEqual(w.call('POST',BASE+'/run',data=body)['run_id'],fresh['run_id'])
            with transaction(ai.task_queue) as cur:
                cur.execute('UPDATE rectification SET deadline=deadline-INTERVAL 1 HOUR WHERE project_id=%s',(w.p,))
            newest=w.call('POST',BASE+'/run',data=body)
            self.assertNotEqual(newest['run_id'],fresh['run_id'])
            self.assertFalse(newest['stale'])
            fresh=newest
            self.decide(old['run_id'],'rejected',text='工单已变化')
            self.decide(fresh['run_id'],'accepted',text='绕过修改统计',status=422)
            self.decide(fresh['run_id'],'modified',text=fresh['output'],status=422)
            self.decide(fresh['run_id'],'accepted',manual_seconds=50,review_seconds=0)

    def test_pagination_filters_and_export_invalidation(self):
        w = self.w
        seed_work(w)
        before=counts()
        runs=[self.run_as('DE-01',dict(top=n))['run_id'] for n in range(1,21)]
        more=self.run_as('DE-01',dict(top=1,capacity=1))['run_id']
        page=self.get('/runs?code=DE-01')
        self.assertEqual(len(page['items']),20)
        tail=self.get('/runs?code=DE-01&before='+str(page['next_before']))
        self.assertEqual({r['run_id'] for r in page['items']+tail['items']},set(runs+[more]))
        self.assertEqual(len(self.get('/inbox?code=DE-01')['items']),20)
        for fmt in ('pdf','docx'):
            result=w.client.get(BASE+f'/runs/{more}/report/{fmt}',headers=w.admin)
            self.assertEqual(result.status_code,404)
        report=self.run_as('DE-06',dict(project_id=w.p,days=7))
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='正式更名后的项目' WHERE project_id=%s",(w.p,))
        detail=self.get(f"/runs/{report['run_id']}")
        self.assertIn('正式更名后的项目',detail['output'])
        for fmt in ('pdf','docx'):
            self.assertEqual(w.client.get(BASE+f"/runs/{report['run_id']}/report/{fmt}",headers=w.admin).status_code,409)
        self.assertEqual(before,counts())

    def test_role_isolation_tools_failures_and_retired_staff(self):
        w=self.w
        seed_work(w)
        before=counts()
        for code in de.ROLES:
            params={'DE-05':dict(project_id=w.p,category='ELE001'),'DE-07':dict(question='安全帽')}.get(code,{})
            for actor,expected in ((w.ops,403),('safety',403)):
                self.run_as(code,params,actor,expected)
        with patch.dict(de.TOOL_IMPL,{'risk_rank':lambda job: (_ for _ in ()).throw(de.HTTPException(503,'模拟工具异常'))}):
            self.run_as('DE-01',status=503)
        self.assertFalse(self.get('/runs')['items'])
        job=self.run_as('DE-05',dict(project_id=w.p,category='ELE001'))
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_member SET enabled=0 WHERE user_id=%s AND project_id=%s",
                        (w.staff['safety']['user_id'],w.p))
        w.call('GET',BASE+f"/runs/{job['run_id']}",status=404)
        self.decide(job['run_id'],'accepted',status=404)
        self.assertEqual(before,counts())

    def test_chat_routes_all_roles_and_confirms_inspection(self):
        w = self.w
        seed_work(w)
        before = counts()
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_status='在建',inspection_enabled=1 WHERE project_id=%s",
                        (w.p,))
        for text, code in (
            ("出今天的简报", "DE-06"), ("哪些待复核", "DE-02"), ("哪些整改材料不齐", "DE-03"),
            ("谁还拖着没改", "DE-04"), ("安全帽怎么戴", "DE-07"),
        ):
            response = self.chat(text)
            self.assertEqual((response["code"], response["run"]["code"]), (code, code), text)
            self.assertIn("output", response["run"])
        dispatch = self.chat("给滨江一期工程的临时用电派个负责人")
        self.assertTrue(dispatch["requires_input"])
        self.assertEqual(dispatch["fields"], ["category"])
        self.assertEqual({option["group"] for option in dispatch["options"]}, {"施工用电"})
        self.assertEqual(dispatch["context"]["project_id"], w.p)
        dispatch = self.chat("ELE001", context=dispatch["context"])
        self.assertEqual(dispatch["code"], "DE-05")
        self.assertEqual(dispatch["run"]["output_type"], "pending_confirm")
        pending = self.chat("还有什么等我确认")
        self.assertGreaterEqual(pending["count"], 1)
        self.assertTrue(pending["items"])
        rank = self.chat("今晚先巡哪个项目")
        self.assertEqual(rank["code"], "DE-01")
        self.assertTrue(rank["run"]["result"]["items"])
        self.assertTrue(rank["requires_confirmation"])
        self.assertEqual(rank["context"]["mode"], "confirm")
        self.assertEqual(rank["context"]["action"], "start_inspection")
        self.assertEqual(counts(), before)
        started = self.chat("执行", context=rank["context"])
        self.assertTrue(started["started"])
        self.assertEqual(started["project_id"], w.p)
        self.assertEqual(started["task"]["status"], 1)
        self.assertIn("滨江一期工程", started["message"])
        self.wait_task(started["task"]["task_id"], self.owner)

    def test_chat_project_choices_and_scope(self):
        w = self.w
        seed_work(w)
        names = {w.p: w.prefix + "滨江花园一期", w.q: w.prefix + "滨江花园二期"}
        with transaction(ai.task_queue) as cur:
            for pid, name in names.items():
                cur.execute("UPDATE project SET project_name=%s,project_status='在建',inspection_enabled=1 "
                            "WHERE project_id=%s", (name, pid))
        before = counts()
        message = names[w.p] + "和" + names[w.q] + "有没有隐患"
        response = self.chat(message, actor=w.admin)
        self.assertTrue(response["requires_input"])
        self.assertEqual(response["fields"], ["project"])
        self.assertEqual({row["project_id"] for row in response["projects"]}, {w.p, w.q})
        self.assertEqual(counts(), before)
        choice = self.chat("选择项目", actor=w.admin, project_id=w.p, context=response["context"])
        self.assertTrue(choice["requires_confirmation"])
        self.assertEqual(choice["pending_action"]["project_id"], w.p)
        self.assertNotIn("task", choice)
        self.assertEqual(counts(), before)
        for actor, status in ((None, 401), (w.ops, 403), ("safety", 403)):
            self.w.call("POST", BASE + "/chat", actor,
                        {"message": "出今天的简报", "use_model": False}, status)
        self.chat("出今天的简报", actor=self.owner, project_id=w.q, status=404)
        fallback = self.chat("帮我看看天气", actor=self.owner)
        self.assertIn("没太听明白", fallback["message"])

    def test_chat_context_survives_project_choice_for_report_and_rules(self):
        w = self.w
        seed_work(w)
        names = {w.p: w.prefix + "滨江花园一期", w.q: w.prefix + "滨江花园二期"}
        with transaction(ai.task_queue) as cur:
            for pid, name in names.items():
                cur.execute("UPDATE project SET project_name=%s,project_status='在建',inspection_enabled=1 "
                            "WHERE project_id=%s", (name, pid))
        response = self.chat(w.prefix + "滨江花园 7天简报", actor=w.admin)
        self.assertTrue(response["requires_input"])
        self.assertEqual(response["fields"], ["project"])
        selected = self.chat("选择项目", actor=w.admin, project_id=w.p, context=response["context"])
        self.assertEqual(selected["code"], "DE-06")
        self.assertEqual(selected["run"]["input"]["days"], 7)
        self.assertEqual(selected["run"]["input"]["project_id"], w.p)
        response = self.chat(w.prefix + "滨江花园 安全帽怎么佩戴", actor=w.admin)
        self.assertTrue(response["requires_input"])
        self.assertEqual(response["fields"], ["project"])
        selected = self.chat("选择项目", actor=w.admin, project_id=w.p, context=response["context"])
        self.assertEqual(selected["code"], "DE-07")
        self.assertEqual(selected["run"]["input"]["project_id"], w.p)
        self.assertIn("安全帽", selected["run"]["input"]["question"])


    def test_conversation_save_reopen_search_rename_and_delete(self):
        w = self.w
        seed_work(w)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_status='在建',inspection_enabled=1 WHERE project_id=%s",
                        (w.p,))
        request_id, opened = self.open_conversation("今晚先巡哪个项目")
        self.assertFalse(opened["duplicate"])
        cid = opened["conversation_id"]
        done = self.wait_request(request_id)
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(done["conversation"]["title"], "今晚先巡哪个项目")
        self.assertEqual([m["sequence"] for m in done["messages"]], [1, 2])
        self.assertEqual([m["role"] for m in done["messages"]], ["user", "assistant"])
        self.assertIn("滨江一期工程", done["messages"][1]["content"])
        run_id = done["messages"][1]["run_id"]
        detail = self.conversation("GET", f"/conversations/{cid}")
        self.assertEqual(detail["id"], cid)
        self.assertEqual(detail["pending"]["state"], "pending")
        self.assertEqual(detail["pending"]["action_version"], 1)

        # 相同请求重发只返回既有会话，不再新建会话或重复执行。
        duplicate = self.conversation("POST", "/conversations",
                                      {"message": "今晚先巡哪个项目", "request_id": request_id,
                                       "use_model": False}, status=202)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["conversation_id"], cid)
        self.assertEqual(duplicate["status"], "completed")
        self.assertEqual(duplicate["user_message_id"], done["messages"][0]["id"])
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT COUNT(*) total FROM digital_conversation WHERE owner_id=%s AND org_id=%s",
                        (w.owner["user_id"], w.org))
            self.assertEqual(cur.fetchone()["total"], 1)

        # 新主题会关闭旧执行控件，旧动作不再可确认。
        second, accepted = self.say(cid, {"kind": "message", "message": "测试 100%_核查",
                                          "context_version": detail["context_version"]})
        self.assertEqual(accepted["status"], "received")
        second = self.wait_request(second)
        self.assertEqual(second["status"], "completed", second)
        detail = self.conversation("GET", f"/conversations/{cid}")
        self.assertIsNone(detail["pending"])
        self.assertEqual(detail["context_version"], 3)

        listed = self.conversation("GET", "/conversations")
        self.assertEqual([item["id"] for item in listed["items"]], [cid])
        for q in ("今晚", "风险", "100%", "100%_"):
            found = self.conversation("GET", "/conversations?q=" + quote(q, safe=""))
            self.assertEqual([item["id"] for item in found["items"]], [cid], q)
            self.assertTrue(found["items"][0].get("preview"))
        self.assertEqual(self.conversation("GET", "/conversations?q=" + quote("100%x", safe=""))["items"], [])
        hit = self.conversation("GET", "/conversations?q=" + quote("100%_", safe=""))["items"][0]
        self.assertEqual(hit["source"], "message")
        self.assertIsNotNone(hit["message_id"])
        around = self.conversation("GET", f"/conversations/{cid}/messages?around_message_id={hit['message_id']}")
        self.assertIn(hit["message_id"], [m["id"] for m in around["items"]])
        self.assertTrue(around["has_more_before"] is False and around["has_more_after"] is False)

        for bad in ("   ", "a\nb", "x" * 51):
            self.conversation("PATCH", f"/conversations/{cid}", {"title": bad, "revision": 1}, status=422)
        self.conversation("PATCH", f"/conversations/{cid}", {"title": "新标题", "revision": 8}, status=409)
        renamed = self.conversation("PATCH", f"/conversations/{cid}", {"title": "今日整改催办", "revision": 1})
        self.assertEqual((renamed["title"], renamed["title_source"], renamed["revision"]),
                         ("今日整改催办", "manual", 2))
        self.conversation("PATCH", f"/conversations/{cid}", {"title": "再次修改", "revision": 1}, status=409)
        self.assertEqual(self.conversation("GET", f"/conversations/{cid}")["title"], "今日整改催办")

        # 删除后历史和搜索都不可见，业务结果仍在原台账与运行详情。
        self.conversation("DELETE", f"/conversations/{cid}", {"revision": 1}, status=409)
        deleted = self.conversation("DELETE", f"/conversations/{cid}", {"revision": 2})
        self.assertEqual((deleted["deleted"], deleted["revision"]), (True, 3))
        self.assertEqual(self.conversation("GET", "/conversations")["items"], [])
        self.assertEqual(self.conversation("GET", "/conversations?q=" + quote("今晚", safe=""))["items"], [])
        self.conversation("GET", f"/conversations/{cid}", status=404)
        self.conversation("GET", f"/conversations/{cid}/messages", status=404)
        self.conversation("GET", f"/conversation-requests/{request_id}", status=404)
        self.conversation("DELETE", f"/conversations/{cid}", {"revision": 1})["deleted"]
        self.assertEqual(self.conversation("GET", f"/runs/{run_id}")["run_id"], int(run_id))

    def test_conversation_confirmation_context_version_and_idempotency(self):
        w = self.w
        seed_work(w)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_status='在建',inspection_enabled=1 WHERE project_id=%s",
                        (w.p,))
            cur.execute("SELECT COUNT(*) total FROM task")
            before = cur.fetchone()["total"]
        request_id, opened = self.open_conversation("今晚先巡哪个项目")
        cid = opened["conversation_id"]
        self.wait_request(request_id)
        detail = self.conversation("GET", f"/conversations/{cid}")
        pending = detail["pending"]
        version = detail["context_version"]
        self.assertEqual(pending["state"], "pending")
        before_messages = self.conversation("GET", f"/conversations/{cid}/messages")["items"]

        bad = {"request_id": uuid4().hex, "kind": "confirm", "message": "执行",
               "action_id": pending["action_id"], "action_version": pending["action_version"],
               "context_version": version - 1}
        self.conversation("POST", f"/conversations/{cid}/messages", bad, status=409)
        missing = {k: v for k, v in bad.items() if k != "context_version"}
        missing["request_id"] = uuid4().hex
        self.conversation("POST", f"/conversations/{cid}/messages", missing, status=422)
        self.assertEqual(self.conversation("GET", f"/conversations/{cid}/messages")["items"], before_messages)

        confirm_id, confirm = self.say(cid, {"kind": "confirm", "message": "执行",
                                              "action_id": pending["action_id"],
                                              "action_version": pending["action_version"],
                                              "context_version": version})
        done = self.wait_request(confirm_id)
        self.assertEqual(done["status"], "completed", done)
        self.assertTrue(done["task_id"])
        self.assertEqual(done["messages"][-1]["payload"]["started"], True)
        self.assertEqual(self.conversation("GET", f"/conversations/{cid}")["pending"], None)
        self.wait_task(done["task_id"], self.owner)
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT status,total_count,success_count,fail_count,hazard_count FROM task "
                        "WHERE task_id=%s", (done["task_id"],))
            task = cur.fetchone()
        reopened = self.conversation("GET", f"/conversations/{cid}/messages")["items"]
        current_task = next(message["payload"]["task"] for message in reopened
                            if message["payload"].get("task", {}).get("task_id") == done["task_id"])
        self.assertEqual((current_task["status"], current_task["success_count"], current_task["fail_count"],
                          current_task["hazard_count"]),
                         (task["status"], task["success_count"], task["fail_count"], task["hazard_count"]))
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT COUNT(*) total FROM task")
            self.assertEqual(cur.fetchone()["total"], before + 1)
        # 确认请求重发只返回原状态。
        again = self.conversation("POST", f"/conversations/{cid}/messages",
                                  {"request_id": confirm_id, "kind": "confirm", "message": "执行",
                                   "action_id": pending["action_id"],
                                   "action_version": pending["action_version"],
                                   "context_version": version}, status=202)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["status"], "completed")
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT COUNT(*) total FROM task")
            self.assertEqual(cur.fetchone()["total"], before + 1)
        # 旧动作在新版本下不能再次确认。
        self.conversation("POST", f"/conversations/{cid}/messages",
                          {"request_id": uuid4().hex, "kind": "confirm", "message": "执行",
                           "action_id": pending["action_id"], "action_version": 1,
                           "context_version": version}, status=409)

        # 文本“执行”同样绑定服务端上下文，不能脱离当前动作创建任务。
        request_id, opened = self.open_conversation("今晚先巡哪个项目")
        cid = opened["conversation_id"]
        self.wait_request(request_id)
        detail = self.conversation("GET", f"/conversations/{cid}")
        self.assertEqual(detail["pending"]["state"], "pending")
        text_id, accepted = self.say(cid, {"kind": "message", "message": "执行",
                                           "context_version": detail["context_version"]})
        self.assertEqual(accepted["kind"], "confirm")
        text_done = self.wait_request(text_id)
        self.assertEqual(text_done["status"], "completed", text_done)
        self.assertTrue(text_done["task_id"])
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT COUNT(*) total FROM task")
            self.assertEqual(cur.fetchone()["total"], before + 2)

    def test_conversation_isolation_and_source_permission_restriction(self):
        w = self.w
        seed_work(w)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_status='在建',inspection_enabled=1 WHERE project_id=%s",
                        (w.p,))
        request_id, opened = self.open_conversation("今晚先巡哪个项目")
        cid = opened["conversation_id"]
        self.wait_request(request_id)
        original = self.conversation("GET", f"/conversations/{cid}/messages")["items"]
        self.assertTrue(any(not msg["restricted"] for msg in original))
        self.assertEqual(self.conversation("GET", "/conversations", actor=w.admin)["items"], [])
        for path in ("", "/messages"):
            self.conversation("GET", f"/conversations/{cid}{path}", actor=w.admin, status=404)
        self.conversation("GET", f"/conversation-requests/{request_id}", actor=w.admin, status=404)
        self.conversation("PATCH", f"/conversations/{cid}", {"title": "越权", "revision": 1},
                          actor=w.admin, status=404)
        self.conversation("DELETE", f"/conversations/{cid}", {"revision": 1}, actor=w.admin, status=404)
        self.conversation("GET", "/conversations", actor=w.ops, status=403)
        self.conversation("GET", f"/conversations/{cid}", actor="safety", status=403)

        # 撤销本单位在该项目的岗位授权后，标题、正文和搜索结果均受限；恢复后可再次查看。
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_member SET enabled=0 WHERE project_id=%s AND user_id IN "
                        "(SELECT id FROM workflow_user WHERE org_id=%s)", (w.p, w.org))
        restricted = self.conversation("GET", f"/conversations/{cid}")
        self.assertEqual(restricted["title"], "受限会话")
        self.assertTrue(restricted["title_restricted"])
        messages = self.conversation("GET", f"/conversations/{cid}/messages")["items"]
        self.assertTrue(all(msg.get("restricted") for msg in messages))
        self.assertEqual(self.conversation("GET", "/conversations")["items"][0]["title"], "受限会话")
        self.assertEqual(self.conversation("GET", "/conversations?q=" + quote("今晚", safe=""))["items"], [])
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_member SET enabled=1 WHERE project_id=%s AND user_id IN "
                        "(SELECT id FROM workflow_user WHERE org_id=%s)", (w.p, w.org))
        restored = self.conversation("GET", f"/conversations/{cid}/messages")["items"]
        self.assertEqual([msg["id"] for msg in restored], [msg["id"] for msg in original])
        self.assertTrue(all(not msg["restricted"] for msg in restored))
        self.assertEqual(self.conversation("GET", f"/conversations/{cid}")["title"], "今晚先巡哪个项目")

    def test_conversation_auto_title_uses_current_project_name(self):
        w = self.w
        seed_work(w)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_status='在建',inspection_enabled=1 WHERE project_id=%s",
                        (w.p,))
        request_id, opened = self.open_conversation("滨江一期工程 7天简报")
        cid = opened["conversation_id"]
        self.wait_request(request_id)
        detail = self.conversation("GET", f"/conversations/{cid}")
        self.assertEqual(detail["title"], "滨江一期工程 7天简报")
        self.assertEqual(detail["title_source"], "auto")
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='滨江一期改建工程' WHERE project_id=%s", (w.p,))
        detail = self.conversation("GET", f"/conversations/{cid}")
        self.assertEqual(detail["title"], "滨江一期改建工程 7天简报")
        listed = self.conversation("GET", "/conversations")
        self.assertEqual(listed["items"][0]["title"], "滨江一期改建工程 7天简报")
        self.conversation("PATCH", f"/conversations/{cid}", {"title": "我起的标题", "revision": 1})
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='滨江一期工程' WHERE project_id=%s", (w.p,))
        self.assertEqual(self.conversation("GET", f"/conversations/{cid}")["title"], "我起的标题")


    def test_conversation_pending_action_cancel_expiry_recheck_and_rest(self):
        w = self.w
        seed_work(w)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_status='在建',inspection_enabled=1 WHERE project_id=%s",
                        (w.p,))
            cur.execute("SELECT COUNT(*) total FROM task")
            tasks = cur.fetchone()["total"]
        request_id, opened = self.open_conversation("今晚先巡哪个项目")
        cid = opened["conversation_id"]
        self.wait_request(request_id)
        detail = self.conversation("GET", f"/conversations/{cid}")
        action = detail["pending"]
        version = detail["context_version"]
        self.assertEqual(action["state"], "pending")
        cancel_id, accepted = self.say(cid, {"kind": "cancel", "action_id": action["action_id"],
                                             "action_version": action["action_version"],
                                             "context_version": version})
        cancelled = self.wait_request(cancel_id)
        self.assertEqual(cancelled["status"], "completed", cancelled)
        self.assertTrue(cancelled["messages"][-1]["payload"]["cancelled"])
        detail = self.conversation("GET", f"/conversations/{cid}")
        self.assertIsNone(detail["pending"])
        self.assertEqual(detail["context_version"], version + 1)
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT status FROM digital_conversation_action WHERE action_id=%s",
                        (action["action_id"],))
            self.assertEqual(cur.fetchone()["status"], "cancelled")
            cur.execute("SELECT COUNT(*) total FROM task")
            self.assertEqual(cur.fetchone()["total"], tasks)

        request_id, opened = self.open_conversation("今晚先巡哪个项目")
        cid = opened["conversation_id"]
        self.wait_request(request_id)
        detail = self.conversation("GET", f"/conversations/{cid}")
        action = detail["pending"]
        version = detail["context_version"]
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE digital_conversation_action SET expires_at=UTC_TIMESTAMP(3)-INTERVAL 1 MINUTE "
                        "WHERE action_id=%s", (action["action_id"],))
        expired = self.conversation("GET", f"/conversations/{cid}")
        self.assertEqual(expired["pending"]["state"], "expired")
        self.assertIn("recheck", expired["pending"]["controls"])
        self.conversation("POST", f"/conversations/{cid}/messages",
                          {"request_id": uuid4().hex, "kind": "confirm", "message": "执行",
                           "action_id": action["action_id"], "action_version": action["action_version"],
                           "context_version": version}, status=409)
        recheck_id, accepted = self.say(cid, {"kind": "recheck", "action_id": action["action_id"],
                                              "context_version": expired["context_version"]})
        rechecked = self.wait_request(recheck_id)
        self.assertEqual(rechecked["status"], "completed", rechecked)
        detail = self.conversation("GET", f"/conversations/{cid}")
        self.assertEqual(detail["pending"]["state"], "pending")
        self.assertNotEqual(detail["pending"]["action_id"], action["action_id"])
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT status FROM digital_conversation_action WHERE action_id=%s",
                        (action["action_id"],))
            self.assertEqual(cur.fetchone()["status"], "expired")
            cur.execute("UPDATE digital_employee SET status='rest' WHERE owner_id=%s AND org_id=%s AND code='DE-01'",
                        (w.owner["user_id"], w.org))
        paused = self.conversation("GET", f"/conversations/{cid}")
        self.assertEqual(paused["pending"]["state"], "paused")
        self.assertEqual(paused["pending"]["controls"], [])
        self.conversation("POST", f"/conversations/{cid}/messages",
                          {"request_id": uuid4().hex, "kind": "confirm", "message": "执行",
                           "action_id": detail["pending"]["action_id"],
                           "action_version": detail["pending"]["action_version"],
                           "context_version": detail["context_version"]}, status=409)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE digital_employee SET status='active' WHERE owner_id=%s AND org_id=%s AND code='DE-01'",
                        (w.owner["user_id"], w.org))
        self.assertEqual(self.conversation("GET", f"/conversations/{cid}")["pending"]["state"], "pending")

    def test_conversation_project_and_category_context_can_resume(self):
        w = self.w
        seed_work(w)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_status='在建',inspection_enabled=1 WHERE project_id=%s",
                        (w.p,))
        request_id, opened = self.open_conversation("给滨江一期工程的临时用电派个负责人")
        cid = opened["conversation_id"]
        self.wait_request(request_id)
        detail = self.conversation("GET", f"/conversations/{cid}")
        self.assertEqual(detail["pending"]["mode"], "category")
        self.assertIn("ELE001", [option["value"] for option in detail["pending"]["options"]])
        version = detail["context_version"]
        self.conversation("POST", f"/conversations/{cid}/messages",
                          {"request_id": uuid4().hex, "kind": "select_category", "category": "ELE001",
                           "context_version": version - 1}, status=409)
        request_id, accepted = self.say(cid, {"kind": "select_category", "category": "ELE001",
                                              "context_version": version})
        done = self.wait_request(request_id)
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(done["messages"][-1]["payload"]["run"]["code"], "DE-05")
        self.assertEqual(self.conversation("GET", f"/conversations/{cid}")["pending"], None)

        names = {w.p: w.prefix + "滨江花园一期", w.q: w.prefix + "滨江花园二期"}
        with transaction(ai.task_queue) as cur:
            for pid, name in names.items():
                cur.execute("UPDATE project SET project_name=%s,project_status='在建',inspection_enabled=1 "
                            "WHERE project_id=%s", (name, pid))
        request_id, opened = self.open_conversation(
            names[w.p] + "和" + names[w.q] + "有没有隐患", actor=w.admin)
        cid = opened["conversation_id"]
        self.wait_request(request_id, actor=w.admin)
        detail = self.conversation("GET", f"/conversations/{cid}", actor=w.admin)
        self.assertEqual(detail["pending"]["mode"], "project")
        self.assertEqual({row["project_id"] for row in detail["pending"]["projects"]}, {w.p, w.q})
        request_id, accepted = self.say(cid, {"kind": "select_project", "project_id": w.p,
                                              "context_version": detail["context_version"]},
                                        actor=w.admin)
        done = self.wait_request(request_id, actor=w.admin)
        self.assertEqual(done["status"], "completed", done)
        chosen = self.conversation("GET", f"/conversations/{cid}", actor=w.admin)
        self.assertEqual(chosen["pending"]["mode"], "confirm")
        self.assertEqual(chosen["pending"]["project_id"], w.p)
        self.assertEqual(chosen["pending"]["state"], "pending")
        self.conversation("GET", f"/conversations/{cid}", actor=self.owner, status=404)

    def test_conversation_recovery_and_unconfirmed_release(self):
        w = self.w
        seed_work(w)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_status='在建',inspection_enabled=1 WHERE project_id=%s",
                        (w.p,))
        with patch.object(dc, "_dispatch"):
            request_id, opened = self.open_conversation("今晚先巡哪个项目")
        cid = opened["conversation_id"]
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT status FROM digital_conversation_request WHERE owner_id=%s AND org_id=%s "
                        "AND request_id=%s", (w.owner["user_id"], w.org, request_id))
            self.assertEqual(cur.fetchone()["status"], "received")
        done = self.wait_request(request_id)
        self.assertEqual(done["status"], "completed", done)
        detail = self.conversation("GET", f"/conversations/{cid}")
        pending = detail["pending"]
        version = detail["context_version"]
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT COUNT(*) total FROM task")
            tasks = cur.fetchone()["total"]
        with patch.object(dc, "_dispatch"):
            confirm_id, accepted = self.say(cid, {"kind": "confirm", "message": "执行",
                                                  "action_id": pending["action_id"],
                                                  "action_version": pending["action_version"],
                                                  "context_version": version})
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE digital_conversation_request SET status='processing',attempt=1,"
                        "lease_until=UTC_TIMESTAMP(3)-INTERVAL 1 MINUTE,updated_at=UTC_TIMESTAMP(3) "
                        "WHERE owner_id=%s AND org_id=%s AND request_id=%s",
                        (w.owner["user_id"], w.org, confirm_id))
            cur.execute("UPDATE digital_conversation_action SET status='executing',updated_at=UTC_TIMESTAMP(3) "
                        "WHERE action_id=%s", (pending["action_id"],))
        recovered = self.wait_request(confirm_id)
        self.assertEqual(recovered["status"], "completed", recovered)
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT COUNT(*) total FROM task")
            self.assertEqual(cur.fetchone()["total"], tasks + 1)
            cur.execute("SELECT status FROM digital_conversation_action WHERE action_id=%s",
                        (pending["action_id"],))
            self.assertEqual(cur.fetchone()["status"], "executed")

        with patch.object(dc, "_dispatch"):
            first_id, opened = self.open_conversation("安全帽怎么戴")
        cid = opened["conversation_id"]
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE digital_conversation_request SET status='processing',attempt=1,"
                        "lease_until=UTC_TIMESTAMP(3)-INTERVAL 1 MINUTE,updated_at=UTC_TIMESTAMP(3) "
                        "WHERE owner_id=%s AND org_id=%s AND request_id=%s",
                        (w.owner["user_id"], w.org, first_id))
        self.assertEqual(self.conversation("GET", f"/conversation-requests/{first_id}")["status"],
                         "reconciling")
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE digital_conversation_request SET status='reconciling',lease_until=NULL,"
                        "updated_at=UTC_TIMESTAMP(3)-INTERVAL 10 MINUTE WHERE owner_id=%s AND org_id=%s "
                        "AND request_id=%s", (w.owner["user_id"], w.org, first_id))
        unconfirmed = self.conversation("GET", f"/conversation-requests/{first_id}")
        self.assertEqual(unconfirmed["status"], "unconfirmed")
        detail = self.conversation("GET", f"/conversations/{cid}")
        next_id, accepted = self.say(cid, {"kind": "message", "message": "安全帽怎么戴",
                                           "context_version": detail["context_version"]})
        self.assertEqual(accepted["status"], "received")
        completed = self.wait_request(next_id)
        self.assertEqual(completed["status"], "completed", completed)

    def test_conversation_failed_request_can_be_retried_with_a_new_identity(self):
        w = self.w
        seed_work(w)
        with patch.object(de, "chat_employee", side_effect=de.HTTPException(503, "模拟模型服务不可用")):
            first_id, opened = self.open_conversation("安全帽怎么戴")
            failed = self.wait_request(first_id)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("模拟模型服务不可用", failed["error_message"])
        cid = opened["conversation_id"]
        detail = self.conversation("GET", f"/conversations/{cid}")
        retry_id, accepted = self.say(cid, {"kind": "message", "message": "安全帽怎么戴",
                                            "retry_of": first_id,
                                            "context_version": detail["context_version"]})
        self.assertEqual(accepted["kind"], "message")
        retried = self.wait_request(retry_id)
        self.assertEqual(retried["status"], "completed", retried)
        self.assertEqual(self.conversation("GET", f"/conversation-requests/{first_id}")["status"], "failed")
        messages = self.conversation("GET", f"/conversations/{cid}/messages")["items"]
        self.assertTrue(any(message["payload"].get("error") for message in messages))
        self.assertTrue(any(message["payload"].get("run") for message in messages))

    def test_conversation_list_search_and_message_pagination(self):
        w = self.w
        seed_work(w)
        owner, org = w.owner["user_id"], w.org
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        normal = []
        with transaction(ai.task_queue) as cur:
            for i in range(25):
                moment = now - timedelta(minutes=30 + i)
                title = f"普通分页 {i} {w.prefix}"
                cur.execute(
                    "INSERT INTO digital_conversation(owner_id,org_id,title,title_source,title_template,"
                    "title_refs_json,visibility_scope_json,context_json,context_schema_version,context_version,"
                    "revision,last_message_at,create_date,updated_at) "
                    "VALUES(%s,%s,%s,'auto',%s,%s,%s,%s,1,1,1,%s,%s,%s)",
                    (owner, org, title, title, "[]", '{"mode":"public"}', "{}", moment, moment, moment))
                cid = cur.lastrowid
                normal.append(cid)
                cur.execute(
                    "INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                    "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                    "VALUES(%s,1,'user',NULL,%s,%s,1,%s,%s,NULL,NULL,%s)",
                    (cid, f"普通列表消息 {i}", "{}", '{"mode":"public"}', "normal-" + uuid4().hex, moment))
        first = self.conversation("GET", "/conversations?limit=20")
        self.assertEqual([int(item["id"]) for item in first["items"]], normal[:20])
        self.assertTrue(first["next_cursor"])
        with transaction(ai.task_queue) as cur:
            later = datetime.now(timezone.utc).replace(tzinfo=None)
            cur.execute(
                "INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                "VALUES(%s,2,'user',NULL,%s,%s,1,%s,%s,NULL,NULL,%s)",
                (normal[24], "旧会话新活动", "{}", '{"mode":"public"}', "normal-new-" + uuid4().hex, later))
            cur.execute("UPDATE digital_conversation SET last_message_at=%s,updated_at=%s WHERE id=%s",
                        (later, later, normal[24]))
            cur.execute(
                "INSERT INTO digital_conversation(owner_id,org_id,title,title_source,title_template,"
                "title_refs_json,visibility_scope_json,context_json,context_schema_version,context_version,"
                "revision,last_message_at,create_date,updated_at) "
                "VALUES(%s,%s,'新会话快照','auto','新会话快照',%s,%s,%s,1,1,1,%s,%s,%s)",
                (owner, org, "[]", '{"mode":"public"}', "{}", later, later, later))
            newest = cur.lastrowid
            cur.execute(
                "INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                "VALUES(%s,1,'user',NULL,'新会话快照',%s,1,%s,%s,NULL,NULL,%s)",
                (newest, "{}", '{"mode":"public"}', "new-" + uuid4().hex, later))
        second = self.conversation("GET", "/conversations?limit=20&cursor=" + quote(first["next_cursor"], safe=""))
        self.assertEqual([int(item["id"]) for item in second["items"]], normal[20:25])
        refreshed = self.conversation("GET", "/conversations?limit=20")
        self.assertEqual(int(refreshed["items"][0]["id"]), newest)
        self.assertEqual(int(refreshed["items"][1]["id"]), normal[24])

        search_convs = []
        old_messages = {}
        with transaction(ai.task_queue) as cur:
            for i in range(25):
                moment = now - timedelta(minutes=70 + i)
                title = f"搜索分页 {i} {w.prefix}"
                cur.execute(
                    "INSERT INTO digital_conversation(owner_id,org_id,title,title_source,title_template,"
                    "title_refs_json,visibility_scope_json,context_json,context_schema_version,context_version,"
                    "revision,last_message_at,create_date,updated_at) "
                    "VALUES(%s,%s,%s,'auto',%s,%s,%s,%s,1,1,1,%s,%s,%s)",
                    (owner, org, title, title, "[]", '{"mode":"public"}', "{}", moment, moment, moment))
                cid = cur.lastrowid
                search_convs.append(cid)
                cur.execute(
                    "INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                    "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                    "VALUES(%s,1,'user',NULL,%s,%s,1,%s,%s,NULL,NULL,%s)",
                    (cid, f"共同搜索词 旧 {i}", "{}", '{"mode":"public"}', "search-" + uuid4().hex, moment))
                old_messages[cid] = cur.lastrowid
        first = self.conversation("GET", "/conversations?q=" + quote("共同搜索词", safe="") + "&limit=20")
        self.assertEqual([int(item["id"]) for item in first["items"]], search_convs[:20])
        with transaction(ai.task_queue) as cur:
            later = datetime.now(timezone.utc).replace(tzinfo=None)
            cur.execute(
                "INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                "VALUES(%s,2,'user',NULL,'共同搜索词 新',%s,1,%s,%s,NULL,NULL,%s)",
                (search_convs[24], "{}", '{"mode":"public"}', "search-new-" + uuid4().hex, later))
            new_search_message = cur.lastrowid
            cur.execute("UPDATE digital_conversation SET last_message_at=%s,updated_at=%s WHERE id=%s",
                        (later, later, search_convs[24]))
            cur.execute(
                "INSERT INTO digital_conversation(owner_id,org_id,title,title_source,title_template,"
                "title_refs_json,visibility_scope_json,context_json,context_schema_version,context_version,"
                "revision,last_message_at,create_date,updated_at) "
                "VALUES(%s,%s,'搜索分页新会话','auto','搜索分页新会话',%s,%s,%s,1,1,1,%s,%s,%s)",
                (owner, org, "[]", '{"mode":"public"}', "{}", later, later, later))
            search_new = cur.lastrowid
            cur.execute(
                "INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                "VALUES(%s,1,'user',NULL,'共同搜索词 新会话',%s,1,%s,%s,NULL,NULL,%s)",
                (search_new, "{}", '{"mode":"public"}', "search-new-conv-" + uuid4().hex, later))
        second = self.conversation("GET", "/conversations?q=" + quote("共同搜索词", safe="") +
                                   "&limit=20&cursor=" + quote(first["next_cursor"], safe=""))
        self.assertEqual([int(item["id"]) for item in second["items"]], search_convs[20:25])
        self.assertNotIn(search_new, [int(item["id"]) for item in second["items"]])
        self.assertEqual(second["items"][-1]["message_id"], str(old_messages[search_convs[24]]))
        self.assertNotIn(str(new_search_message), [item["message_id"] for item in second["items"]])

        with transaction(ai.task_queue) as cur:
            moment = now - timedelta(hours=3)
            cur.execute(
                "INSERT INTO digital_conversation(owner_id,org_id,title,title_source,title_template,"
                "title_refs_json,visibility_scope_json,context_json,context_schema_version,context_version,"
                "revision,last_message_at,create_date,updated_at) "
                "VALUES(%s,%s,'消息分页','auto','消息分页',%s,%s,%s,1,1,1,%s,%s,%s)",
                (owner, org, "[]", '{"mode":"public"}', "{}", moment, moment, moment))
            message_cid = cur.lastrowid
            ids = []
            for sequence in range(1, 121):
                cur.execute(
                    "INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                    "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                    "VALUES(%s,%s,'user',NULL,%s,%s,1,%s,%s,NULL,NULL,%s)",
                    (message_cid, sequence, f"分页消息 {sequence}", "{}", '{"mode":"public"}',
                     f"page-{sequence}-{uuid4().hex}", moment + timedelta(seconds=sequence)))
                ids.append(cur.lastrowid)
        latest = self.conversation("GET", f"/conversations/{message_cid}/messages?limit=50")
        self.assertEqual([m["sequence"] for m in latest["items"]], list(range(71, 121)))
        self.assertEqual((latest["has_more_before"], latest["has_more_after"]), (True, False))
        older = self.conversation("GET", f"/conversations/{message_cid}/messages?before=71&limit=50")
        self.assertEqual([m["sequence"] for m in older["items"]], list(range(21, 71)))
        self.assertEqual((older["has_more_before"], older["has_more_after"]), (True, True))
        first_page = self.conversation("GET", f"/conversations/{message_cid}/messages?before=21&limit=50")
        self.assertEqual([m["sequence"] for m in first_page["items"]], list(range(1, 21)))
        self.assertEqual((first_page["has_more_before"], first_page["has_more_after"]), (False, True))
        self.assertEqual(self.conversation(
            "GET", f"/conversations/{message_cid}/messages?after=120&limit=50")["items"], [])
        around = self.conversation(
            "GET", f"/conversations/{message_cid}/messages?around_message_id={ids[59]}&limit=50")
        self.assertEqual([m["sequence"] for m in around["items"]], list(range(35, 85)))
        self.assertEqual((around["has_more_before"], around["has_more_after"]), (True, True))


class ChatRouting(unittest.TestCase):
    def test_chat_sentences_route_to_the_right_employee(self):
        for message, code in (
            ("今晚先巡哪个项目", "DE-01"), ("谁还拖着没改", "DE-04"),
            ("哪些整改材料不齐", "DE-03"), ("给体育馆项目的临时用电派个负责人", "DE-05"),
            ("出今天的简报", "DE-06"), ("还有什么等我确认", "INBOX"),
            ("哪些待复核", "DE-02"), ("安全帽怎么戴", "DE-07"),
            ("让报告员出简报", "DE-06"),
        ):
            self.assertEqual(de.classify_chat_message(message), code, message)

    def test_confirmation_and_category_are_not_business_actions(self):
        self.assertTrue(de._is_confirm("执行"))
        self.assertTrue(de._is_confirm("确认巡检。"))
        self.assertFalse(de._is_confirm("谁还拖着没改"))
        self.assertTrue(de._is_cancel("取消"))
        choices = de._chat_category("临时用电", ai.CATEGORIES)
        self.assertEqual((choices["state"], choices["group"]), ("many", "施工用电"))
        self.assertEqual(de._chat_category("ELE001", ai.CATEGORIES)["value"], "ELE001")
        self.assertEqual(de._kb_question("让讲解员讲讲安全帽怎么戴"), "安全帽怎么戴")
