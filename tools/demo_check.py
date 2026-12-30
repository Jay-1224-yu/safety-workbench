"""End-to-end local HTTP checks for the disposable walkthrough, without live providers."""
import json
import time
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.demo.adapter import ASSETS
from backend.demo.fixtures import PROJECTS


def ensure(condition, message):
    if not condition:
        raise AssertionError(message)


def verify(app, port):
    origin = f"http://127.0.0.1:{port}"
    with TestClient(app, base_url=origin, client=("127.0.0.1", 39001)) as client:
        def call(method, url, role=None, status=200, **kw):
            headers = {"Authorization": "Bearer " + role} if role else {}
            r = client.request(method, url, headers={**headers, **kw.pop("headers", {})}, **kw)
            ensure(r.status_code == status, f"{method} {url} returned {r.status_code}, expected {status}")
            return r.json() if "application/json" in r.headers.get("content-type", "") else r.content

        def select(entry):
            return call("POST", "/demo/session", json={"entry":entry}, headers={
                "Origin": origin, "X-Safety-Demo":"local"})

        ensure(b"/demo/entry.js" in call("GET", "/"), "missing demo entry")
        for asset in ("/demo/style.css", "/demo/entry.js", "/demo/sample/before", "/demo/sample/after",
                      "/demo/sample/opening", "/demo/sample/cover"):
            ensure(len(call("GET", asset)) > 100, asset)
        call("POST", "/demo/session", json={"entry":"digital"}, status=403)
        call("POST", "/demo/session", json={"entry":"digital"}, status=403,
             headers={"X-Safety-Demo":"local", "Origin":"https://other.example"})
        call("GET", "/demo/catalog", headers={"Host":"other.example"}, status=403)
        call("GET", "/demo/sample/unknown", status=404)
        call("GET", "/inspection/tasks", status=401)
        call("POST", "/auth/register", status=403)
        call("POST", "/notifications/sms/verification/send", status=403)
        catalog = call("GET", "/demo/catalog")
        ensure(catalog["project"] == PROJECTS[0][1] and catalog["count"] == 2, "catalog")
        original = catalog["clause"]["original_text"]
        entry = select("vision")
        inspector = entry["access_token"]
        task_url = "/inspection/tasks/" + entry["destination"].split("/")[1]
        batch = call("GET", task_url, inspector)
        ensure((batch["success_count"],batch["hazard_count"]) == (2,2), "inspection")
        details = batch["details"]
        hazards = [d["result"]["results"][0]["report"]["hazards"][0] for d in details]
        ensure([h["hazard_code"] for h in hazards] == ["EDG001","EDG002"], "sample/box mapping")
        ensure(all(h["knowledge"]["selected_ids"] for h in hazards), "RAG returned no citations")
        ensure(original in hazards[0]["regulation_summary"], "wrong inspection reference")
        ensure(len(call("GET", task_url + "/rectification-list?format=csv", inspector)) > 100, "CSV")
        for item in details:
            image = f"{task_url}/images/{item['id']}/0"
            ensure(call("GET", image, inspector) != call("GET", image+"?marked=true", inspector), "annotation")
        call("GET", "/ai/knowledge/documents", inspector, 403)
        admin = select("knowledge")["access_token"]
        call("GET", "/inspection/tasks", admin, 403)
        docs = call("GET", "/ai/knowledge/documents?q=护栏", admin)
        ensure(len(docs)==1 and docs[0]["clause_count"]==3, "checklist contents")
        ensure(original in call("GET", "/demo/source").decode(), "source link")
        body = dict(query="临边防护护栏中断", hazard_code="EDG001", method="keyword",
                    model="bge-m3:latest", site="房建施工", project_id="DEMO-A")
        ensure(call("POST", "/ai/knowledge/search", admin, json=body)["candidates"], "knowledge trial")
        body["project_id"] = "DEMO-C"
        ensure(not call("POST", "/ai/knowledge/search", admin, json=body)["candidates"], "project boundary")
        print("✓ 标注、两类隐患、引用与出处、批次导出和知识库项目边界", flush=True)

        actor = select("digital")["access_token"]
        request = {"request_id":str(uuid4()), "message":PROJECTS[0][1]+"的临边防护有哪些规范要求？"}
        accepted = call("POST", "/ai/de/conversations", actor, 202, json=request)
        for _ in range(100):
            pending = call("GET", "/ai/de/conversation-requests/"+request["request_id"], actor)
            if pending["status"] in ("completed", "failed"):
                break
            time.sleep(.15)
        ensure(pending["status"]=="completed", "digital conversation")
        messages = call("GET", f"/ai/de/conversations/{accepted['conversation_id']}/messages", actor)
        reply = messages["items"][-1]["content"]
        ensure(original in reply and "预留洞口" not in reply, "digital response not grounded")
        run = call("POST", "/ai/de/chat", actor, json={"message":"今天应该优先巡检哪个项目？","use_model":False})
        ensure(run.get("code")=="DE-01", "inspection intent")
        print("✓ 数字员工问题路由、项目条款、对话保存与巡检建议", flush=True)

        lead = select("lead")["access_token"]
        safety = select("safety")["access_token"]
        call("GET", "/ai/de/roster", safety, 403)
        ensure({p["project_id"] for p in call("GET","/projects",lead)}=={"DEMO-A","DEMO-B"}, "role grants")
        inbox = call("GET", "/notifications", lead)
        listing = call("GET", "/rectification-lists", lead)[0]
        ensure(inbox[0]["object_id"] == listing["id"] and inbox[0]["project_name"] == PROJECTS[0][1], "inbox")
        url = f"/rectification-lists/{listing['id']}"
        work = call("GET", url, lead)
        person = call("GET", url+"/assignees", lead)[0]
        issued = []
        for item in work["items"]:
            form = dict(item_ids=[item["item_id"]], responsible_id=person["user_id"],
                        requirement="演示整改", deadline="2099-01-01T00:00:00")
            issued.append(call("POST", url+"/orders", lead, 201, json=form))
        tasks = call("GET","/rectifications?view=assigned",safety)
        ensure(len(tasks)==2 and len({row["order_id"] for row in tasks})==2, "orders were merged")
        ids = [row["details"][0]["detail_id"] for row in issued]
        photos = [("after", (name,(ASSETS/name).read_bytes(),"image/png"))
                  for name in ["edge-after.png", "opening-after.png"]]
        rows = [dict(detail_id=i, description="按原位置补齐防护", round_no=0) for i in ids]
        call("POST", "/rectification-feedback/batch", safety, 422,
             data={"entries":json.dumps(rows)}, files=photos[:1])
        result = call("POST", "/rectification-feedback/batch", safety, 201,
                      data={"entries":json.dumps(rows)}, files=photos)
        ensure(len(result["items"])==2, "batch feedback")
        reviews = call("GET", "/rectifications?view=reviews", lead)
        ensure(len(reviews)==2, "review routing")
        for i in ids:
            detail = call("GET", f"/rectification-details/{i}", lead)
            ensure(detail["feedback"][-1]["result"]=="pass", "paired sample check")
        def approve(idx, version, ok=True, by=lead, status=200):
            return call("POST", f"/rectification-details/{ids[idx]}/approve", by, status,
                        json=dict(feedback_id=version, node="supervisor", approved=ok, opinion="演示核实"))
        first, second = [row["feedback_id"] for row in result["items"]]
        approve(0, first, by=safety, status=403)
        approve(0, first)
        approve(1, second, False)
        ensure(call("GET", "/rectification-lists", lead)[0]["completed_count"]==1, "cross-order state leak")
        more = call("POST", f"/rectification-details/{ids[1]}/feedback", safety, 201,
                    data={"description":"重新核实盖板固定情况"}, files=[photos[1]])
        ensure(more["round_no"]==2, "wrong round")
        approve(1, second, status=409)
        ensure(approve(1,more["feedback_id"])["finished"], "second review")
        ensure(call("GET", "/rectification-lists", lead)[0]["completed_count"]==2, "unfinished")
        print("✓ 两张独立工单、批量反馈、错配拦截、驳回补证、旧轮次保护、销项及站内消息")
