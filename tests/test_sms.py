"""不调用真实模型或阿里云。MySQL 用例仅在已应用 sms.sql 的独立库执行。"""
import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from importlib.util import find_spec
from threading import Event, Timer
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import backend.api.ai as ai
import backend.sms.sms_aliyun as sms_aliyun
import backend.sms.sms_service as sms_service
from tests import test_workflow as workflow
from backend.sms.sms_outbox import EVENTS, enqueue
from backend.sms.sms_service import dispatch_one, save_message
from backend.platform.workflow_access import issue, transaction


class Adapter(unittest.TestCase):
    def test_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            enqueue(None, "project", "project", 0, [1])
            status = sms_service.channel_status()
            self.assertFalse(any(status[k] for k in ("enabled", "sending", "SmsUp", "SmsReport")))

    @unittest.skipUnless(find_spec("alibabacloud_dysmsapi20170525"), "需安装 requirements-sms.txt")
    def test_real_sdk_with_mock_http_and_ack_after_save(self):
        from requests import Response
        from mns.mns_http import ResponseInternal
        from base64 import b64encode

        self.enterContext(patch.dict(os.environ, ALIBABA_CLOUD_ACCESS_KEY_ID="mock",
                                     ALIBABA_CLOUD_ACCESS_KEY_SECRET="mock", SMS_SIGN_NAME="测试签名"))
        def reply(data):
            r = Response()
            r.status_code = 200
            r._content = json.dumps(data).encode()
            r.headers["Content-Type"] = "application/json"
            return r

        token = dict(AccessKeyId="mock", AccessKeySecret="mock", SecurityToken="temporary",
                     ExpireTime="2099-01-01 10:00:00")
        with patch("requests.Session.send", side_effect=[reply({"Code": "OK", "BizId": "111"}),
                                                        reply({"Code": "OK", "MessageTokenDTO": token})]) as http:
            params = {"project": "测试项目"}
            self.assertEqual(sms_aliyun.send("13900000001", "SMS_123", params, "demo"), ("OK", "111"))
            req = http.call_args.args[0]
            self.assertEqual(req.method, "POST")
            self.assertEqual(urlsplit(req.url).hostname, "dysmsapi.aliyuncs.com")
            data = parse_qs(urlsplit(req.url).query)
            self.assertEqual(json.loads(data["TemplateParam"][0]), params)
            self.assertEqual(data["OutId"], ["demo"])
            source, _ = sms_aliyun.open_queue("SmsUp", "Alicom-Queue-Test-SmsUp")
            self.assertEqual(urlsplit(http.call_args.args[0].url).hostname, "dybaseapi.aliyuncs.com")
        content = b64encode(json.dumps({"content": "已收到"}).encode()).decode()
        xml = (f"<Messages><Message><MessageBody>{content}</MessageBody><MessageId>1</MessageId>"
               "<ReceiptHandle>demo</ReceiptHandle><DequeueCount>1</DequeueCount><EnqueueTime>1</EnqueueTime>"
               "<FirstDequeueTime>1</FirstDequeueTime><MessageBodyMD5>1</MessageBodyMD5><Priority>1</Priority>"
               "<NextVisibleTime>1</NextVisibleTime></Message></Messages>")
        stop, saved, methods = Event(), [], []
        def transport(request):
            methods.append(request.method)
            if len(methods) > 2:
                stop.set()
                raise RuntimeError("unexpected request")
            if request.method == "GET" and not stop.is_set():
                return ResponseInternal(200, {}, xml)
            stop.set()
            return ResponseInternal(204, {}, "")

        with patch.object(sms_aliyun, "open_queue", return_value=(source, datetime.now(sms_aliyun.CHINA) +
                                                                 timedelta(hours=1))), \
                patch.object(source.mns_client.http, "send_request", side_effect=transport) as mns:
            def store(kind, payload):
                saved.append((kind, payload))
                if len(saved) > 1:
                    stop.set()
                    raise RuntimeError("test stop")

            sms_aliyun.consume("SmsUp", "test", stop, store, Mock())
            self.assertEqual(mns.call_count, 2)
            self.assertEqual(methods, ["GET", "DELETE"])
            self.assertTrue(stop.is_set())
            self.assertEqual(saved, [("SmsUp", {"content": "已收到"})])

    @unittest.skipUnless(find_spec("mns"), "需安装 requirements-sms.txt")
    def test_queue_storage_error_leaves_message_unacknowledged(self):
        stop, source = Event(), Mock()
        source.batch_receive_message.return_value = [Mock(message_body=b'{}')]
        def fail(*args):
            stop.set()
            raise RuntimeError("database unavailable")
        with patch.object(sms_aliyun, "open_queue", return_value=(source, datetime.now(sms_aliyun.CHINA))):
            sms_aliyun.consume("SmsReport", "test", stop, fail, Mock())
        source.delete_message.assert_not_called()


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", workflow.DB), "需要独立测试库")
class SmsWorkflow(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SMS_ENABLED="0", SMS_RECEIVE_ENABLED="0"))
        self.enterContext(patch.object(sms_aliyun, "send", side_effect=AssertionError("禁止真实短信")))
        self.w = w = workflow.Workflow()
        self.addCleanup(w.doCleanups)
        w.setUp()
        self.queue = ai.task_queue
        self.call = w.call
        self.pid = w.p
        self.sent = []
        self.enterContext(patch.dict(os.environ, SMS_ENABLED="1",
                                     **{"SMS_TEMPLATE_" + e.upper(): "SMS_" + e for e in EVENTS}))
        with transaction(self.queue) as cur:
            cur.execute("SELECT DATABASE() db")
            self.assertEqual(cur.fetchone()["db"], workflow.DB)
            cur.execute("UPDATE project SET project_name='南区测试工程' WHERE project_id=%s", (w.p,))
            for index, user in enumerate(w.staff.values()):
                cur.execute("UPDATE workflow_user SET phone=%s WHERE id=%s",
                            ("1390000000" + str(index), user["user_id"]))
            cur.execute("UPDATE sms_outbox SET state='skipped' WHERE state='pending'")

    def send(self, **params):
        self.sent.append(params)
        return "OK", "test_" + params["out_id"]

    def drain(self, sender=None):
        with transaction(self.queue) as cur:
            cur.execute("UPDATE sms_outbox SET ready_at=NOW(3) WHERE state='pending'")
        for _ in range(40):
            if not dispatch_one(self.queue, sender or self.send):
                return
        self.fail("短信队列没有清空")

    def history(self):
        return self.call("GET", "/notifications/sms", self.w.ops)["items"]

    def create(self, data, image):
        return self.w.client.post("/projects", headers=self.w.headers(self.w.owner), data={"project": json.dumps(data)},
                                  files={"permit": ("permit.png", image, "image/png")})

    def test_onboarding_existing_new_missing_and_atomic(self):
        w = self.w
        with transaction(self.queue) as cur:
            cur.execute("UPDATE workflow_user SET phone='13900000008' WHERE id=%s", (w.owner["user_id"],))
        body = dict(project_id=w.prefix + "new", project_name="海棠区测试工程", project_address="测试路",
                    construction_permit=w.prefix, owner=dict(name=w.prefix + "建设", credit_code=workflow.sample_code(),
                                                            phone="13900000006"),
                    contractor=dict(name=w.prefix, credit_code=workflow.sample_code(), phone="13900000007"),
                    supervisor=dict(name=w.prefix + "监理", credit_code=workflow.sample_code()))
        image = workflow.image_bytes("#" + w.prefix[:6])
        invalid = dict(body, supervisor=dict(body["supervisor"], phone="10000000000"))
        self.assertEqual(self.create(invalid, image).status_code, 422)
        self.assertEqual(self.create(body, image).status_code, 201)
        self.assertEqual(self.create(body, image).status_code, 409)
        with transaction(self.queue) as cur:
            cur.execute("SELECT u.id FROM workflow_user u JOIN project_party p ON p.org_id=u.owner_org_id "
                        "WHERE p.project_id=%s", (body["project_id"],))
            users = [u["id"] for u in cur.fetchall()]
            self.assertEqual(len(users), 3)
            enqueue(cur, body["project_id"], "project", 0, users)
        self.drain()
        self.assertCountEqual([r["phone"] for r in self.sent], ["13900000006", "13900000008"])
        self.assertTrue(all(s["params"] == {"project": "海棠区测试工程"} for s in self.sent))
        history = self.history()
        self.assertEqual(sum(r["project_name"] == "海棠区测试工程" for r in history[:3]), 3)
        self.assertEqual(sum(r["state"] == "skipped" for r in history[:3]), 1)
        self.assertNotIn("13900000008", json.dumps(history))
        self.assertNotIn("phone_hash", history[0])
        self.call("GET", "/notifications/sms", status=401)
        self.call("GET", "/notifications/sms?page=0", status=422)
        self.call("GET", "/notifications/sms?view=other", status=422)
        with transaction(self.queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (w.prefix + "住建局",))
            bureau = issue(cur, w.prefix + "bureau", "住建局", 1, cur.lastrowid)
        self.call("GET", "/notifications/sms", w.headers(bureau), status=403)
        for actor in ("safety", "manager", w.headers(w.owner)):
            self.call("GET", "/notifications/sms", actor, status=403)
            self.call("GET", "/notifications/sms?view=replies", actor, status=403)

    def test_no_backfill_rollback_and_expired_work(self):
        uid = self.w.staff["safety"]["user_id"]
        with patch.dict(os.environ, SMS_ENABLED="0"):
            self.inspect()
            self.assertEqual(len(self.call("GET", "/notifications", "safety")), 1)
        with self.assertRaises(RuntimeError):
            with transaction(self.queue) as cur:
                enqueue(cur, self.pid, "list", self.lid, [uid])
                raise RuntimeError("模拟业务回滚")
        self.drain()
        self.assertEqual(self.sent, [])
        self.inspect()
        items = self.call("GET", self.base, "safety")["items"]
        self.call("POST", self.base + "/claim", "safety", {"item_ids": [i["item_id"] for i in items]}, 201)
        self.drain()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.history()[0]["state"], "skipped")
        self.inspect()
        with transaction(self.queue) as cur:
            cur.execute("UPDATE project SET project_name=project_id WHERE project_id=%s", (self.pid,))
        self.drain()
        self.assertEqual(self.history()[0]["project_name"], "项目名称未登记")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.call("GET", "/notifications", "safety")[0]["project_name"], "项目名称未登记")

    def test_legacy_list_and_early_receipt(self):
        self.w.run_task({"project_ids": [self.pid]}, self.w.admin, legacy=True)
        stop = Event()

        def delivered(**job):
            code, biz = self.send(**job)
            save_message(self.queue, "SmsReport", dict(success=True, out_id=job["out_id"], biz_id=biz,
                         phone_number=job["phone"], report_time="2026-12-16 08:30:00"))
            if len(self.sent) == 2:
                stop.set()
            return code, biz

        timer = Timer(8, stop.set)
        timer.start()
        try:
            with patch.object(sms_aliyun, "send", delivered):
                sms_service.dispatch(self.queue, stop)
        finally:
            timer.cancel()
        self.assertCountEqual([r["phone"][-1] for r in self.sent], ["2", "4"])
        self.assertTrue(all(row["state"] == "delivered" for row in self.history()[:2]))

    def inspect(self, actor="worker"):
        url, result = self.w.run_task({"project_ids": [self.pid]}, actor, legacy=False)
        self.task_id = url.rsplit("/", 1)[-1]
        self.lid = result["projects"][0]["list_id"]
        self.base = f"/rectification-lists/{self.lid}"
        self.assertTrue(self.lid)

    def test_self_check_single_return_second_round_and_replies(self):
        w = self.w
        with transaction(self.queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'施工企业')", (w.prefix + "外部",))
            other = issue(cur, w.prefix + "external", "其他施工单位", 2, cur.lastrowid, phone="13900000009")
            cur.execute("INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,'safety')",
                        (self.pid, other["user_id"]))
        self.inspect()
        with transaction(self.queue) as cur:
            cur.execute("UPDATE project SET project_name='南区项目现名' WHERE project_id=%s", (self.pid,))
        self.call("POST", "/notifications/read", "safety", {})
        self.call("DELETE", "/notifications/read", "safety")
        self.drain()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["params"], dict(project="南区项目现名", count="2", number=str(self.lid)))
        first = self.sent[0]
        report = dict(success=True, out_id=first["out_id"], biz_id="test_" + first["out_id"],
                      phone_number="13900000009", report_time="2026-12-16 08:15:00")
        save_message(self.queue, "SmsReport", report)
        self.assertEqual(self.history()[0]["state"], "accepted")
        report["phone_number"] = "+86" + first["phone"]
        save_message(self.queue, "SmsReport", dict(report, biz_id="wrong"))
        self.assertEqual(self.history()[0]["state"], "accepted")
        save_message(self.queue, "SmsReport", report)
        save_message(self.queue, "SmsReport", dict(report, success=False))
        self.assertEqual(self.history()[0]["state"], "delivered")
        items = self.call("GET", self.base, "safety")["items"]
        order = self.call("POST", self.base + "/claim", "safety", {"item_ids": [items[0]["item_id"]]}, 201)
        did = order["details"][0]["detail_id"]
        detail = f"/rectification-details/{did}"
        for approve in (False, True):
            self.call("POST", detail + "/feedback", "safety", status=201, data_form="整改",
                      files={"after": ("photo.png", workflow.image_bytes("blue"), "image/png")})
            self.drain()
            row = self.call("GET", detail, "contractor")
            reply = dict(sequence_id=uuid4().int, phone_number=first["phone"], content="通过", send_time="2026-12-16 08:16:00")
            for _ in range(2):
                save_message(self.queue, "SmsUp", reply)
            history = self.call("GET", "/notifications/sms?view=replies", self.w.ops)["items"]
            self.assertEqual(history[0]["content"], "通过")
            self.assertNotIn(first["phone"], json.dumps(history))
            with transaction(self.queue) as cur:
                cur.execute("SELECT COUNT(*) n FROM sms_reply WHERE sequence_id=%s", (str(reply["sequence_id"]),))
                self.assertEqual(cur.fetchone()["n"], 1)
            self.assertEqual(self.call("GET", detail, "contractor")["current_node"], "contractor")
            decision = dict(feedback_id=row["feedback_id"], node="contractor", approved=approve, opinion="现场核验")
            self.call("POST", detail + "/approve", "manager", decision, 403)
            self.call("POST", detail + "/approve", "contractor", decision)
            self.drain()
        self.assertEqual([s["template"] for s in self.sent],
                         ["SMS_list", "SMS_review", "SMS_rejected", "SMS_review", "SMS_done"])
        self.assertEqual([s["phone"][-1] for s in self.sent], list("13131"))
        self.assertTrue(all(s["params"]["number"] == str(order["order_id"]) for s in self.sent[1:]))

    def test_handoff_two_orders_batch_reviews_and_receipts(self):
        w = self.w
        with transaction(self.queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'监理单位')", (w.prefix + "监理",))
            monitor = issue(cur, w.prefix + "monitor", "总监", 2, cur.lastrowid, phone="13900000009")
        self.call("PUT", f"/projects/{self.pid}/members", w.admin,
                  {"user_id": monitor["user_id"], "role": "chief_supervisor"})
        w.model.return_value.hazards *= 2
        self.inspect(w.admin)
        auth = w.headers(monitor)
        self.drain()
        self.assertEqual([s["phone"] for s in self.sent], ["13900000009"])
        rows = self.call("GET", self.base, auth)["items"]
        orders, entries = [], []
        for items in (rows[:2], rows[2:]):
            request = dict(responsible_id=w.staff["safety"]["user_id"], item_ids=[r["item_id"] for r in items],
                           requirement="测试", deadline="2099-01-01T00:00:00")
            result = self.call("POST", self.base + "/orders", auth, request, 201)
            self.call("POST", self.base + "/orders", auth, request, 409)
            orders.append(str(result["order_id"]))
            entries.extend(dict(detail_id=r["detail_id"], description="已完成") for r in result["details"])
        self.drain()
        self.assertEqual([s["template"] for s in self.sent], ["SMS_list", "SMS_order", "SMS_order"])
        reply = w.client.post("/rectification-feedback/batch", headers=w.headers(w.staff["safety"]),
                              data={"entries": json.dumps(entries)},
                              files=[("after", ("after.png", workflow.image_bytes("blue"), "image/png"))]*4)
        self.assertEqual(reply.status_code, 201, reply.text)
        self.drain()
        self.assertCountEqual([(s["params"]["number"], s["params"]["count"]) for s in self.sent[3:]],
                              [(oid, "2") for oid in orders])
        self.assertEqual([s["template"] for s in self.sent[3:]], ["SMS_review"]*2)
        reviews = self.call("GET", "/rectifications?view=reviews&task_id=" + self.task_id, auth)
        self.assertEqual(len(reviews), 4)
        decisions = dict(items=[dict(detail_id=r["detail_id"], feedback_id=r["feedback_id"],
                                     node="supervisor") for r in reviews], approved=True, opinion="逐项核验")
        self.call("POST", "/rectification-reviews/batch", auth, decisions)
        self.call("POST", "/rectification-reviews/batch", auth, decisions, 409)
        self.drain()
        self.assertEqual([s["template"] for s in self.sent[5:]], ["SMS_done"]*4)
        self.assertCountEqual([(s["phone"][-1], s["params"]["number"]) for s in self.sent[5:]],
                              [(suffix, oid) for suffix in "19" for oid in orders])
        last = self.sent[-1]
        save_message(self.queue, "SmsReport", dict(success=False, phone_number=last["phone"], err_code="TEST_FAIL",
                     report_time="2026-12-16 08:30:00", biz_id="test_" + last["out_id"]))
        self.assertTrue(any(r["reason"] == "TEST_FAIL" and r["state"] == "failed" for r in self.history()))

    def test_opt_out_revocation_delete_duplicate_missing_and_timeouts(self):
        w = self.w
        uid = w.staff["safety"]["user_id"]
        for change in ("optout", "disabled", "deleted", "phone", "template", "unknown", "rejected"):
            self.inspect()
            with transaction(self.queue) as cur:
                if change == "optout":
                    cur.execute("UPDATE project_member SET receive_notice=0 WHERE user_id=%s", (uid,))
                elif change == "disabled":
                    cur.execute("UPDATE project_member SET enabled=0 WHERE user_id=%s", (uid,))
                elif change == "deleted":
                    cur.execute("UPDATE rectification_list SET deleted_at=NOW(3) WHERE id=%s", (self.lid,))
                elif change == "phone":
                    cur.execute("UPDATE workflow_user SET phone='13900000008' WHERE id=%s", (uid,))
            if change == "template":
                with patch.dict(os.environ, SMS_TEMPLATE_LIST=""):
                    self.drain()
            elif change == "unknown":
                def timeout(**job):
                    self.sent.append(job)
                    raise TimeoutError("模拟服务中断")

                with ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(lambda _: dispatch_one(self.queue, timeout), range(2)))
                self.assertCountEqual(results, [True, False])
                self.drain()
                self.assertEqual(len(self.sent), 1)
                self.assertEqual(self.history()[0]["state"], "unknown")
                job = self.sent[0]
                save_message(self.queue, "SmsReport", dict(success=True, out_id=job["out_id"], biz_id=uuid4().hex,
                             phone_number=job["phone"], report_time="2026-12-16 08:50:00"))
                self.assertEqual(self.history()[0]["state"], "delivered")
            elif change == "rejected":
                self.drain(lambda **kw: ("isv.BUSINESS_LIMIT_CONTROL", None))
                self.assertEqual(self.history()[0]["state"], "failed")
            else:
                self.drain()
            if change not in ("unknown", "rejected"):
                self.assertEqual(self.history()[0]["state"], "skipped", change)
                self.assertEqual(self.sent, [])
            with transaction(self.queue) as cur:
                cur.execute("UPDATE project_member SET enabled=1,receive_notice=1 WHERE user_id=%s", (uid,))
                cur.execute("UPDATE workflow_user SET phone='13900000001' WHERE id=%s", (uid,))
