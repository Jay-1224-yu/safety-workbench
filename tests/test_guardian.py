"""Real local sqlite and isolated MySQL. External model, SMS and process control are simulated."""

import logging
import os
import re
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException
from fastapi.testclient import TestClient

import backend.api.ai as ai
import main
import backend.operations.guard_monitor as m
import backend.operations.guard_service as service
import backend.operations.guard_store as g
from tests import test_workflow as workflow
class LocalGuard(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(g, "PATH", self.root / "state.db"))
        self.enterContext(patch.dict(os.environ, SITE_GUARD_ACTIVE="1", DEEPSEEK_API_KEY="mock-test-key"))
        self.cfg = g.Policy()
        self.now = int(time.time())

    def sample(self, t, state="bad", key="cpu"):
        return g.save_sample({key: (state, "CPU 92%")}, (92, 55, 20, 90, 1, 1, 0), t, self.cfg)

    def test_streak_dedup_recovery_report_and_concurrency(self):
        n = g.midnight(self.now) - 300
        self.assertFalse(self.sample(n)[0])
        self.sample(n + 30)
        self.assertEqual(len(self.sample(n + 60)[0]), 1)
        self.assertFalse(self.sample(n + 90)[0])
        self.sample(n + 120, "unknown")
        with g.store() as db:
            self.assertIsNone(db.execute("SELECT closed FROM incidents").fetchone()[0])
        ids, day = self.sample(n + 310, "ok")
        self.assertTrue(day)
        with g.store() as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM incidents WHERE closed IS NOT NULL").fetchone()[0], 1
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reports").fetchone()[0], 1)
            self.assertEqual(g.stats(db, n, n + 311)["recoveries"], 1)
        with patch.object(g.time, "time", return_value=n + 61):
            self.assertEqual(g.parallelism(4), 4)
        for dt in (0, 30, 60):
            self.sample(self.now + dt)
        self.assertEqual(g.parallelism(4), 1)
        self.sample(self.now + 90, "ok")
        self.assertEqual(g.parallelism(4), 4)

    def test_restart_cap_and_child_boundary(self):
        for dt in (0, 10, 20):
            self.assertEqual(m.launch_delay(self.now + dt, True), 0)
        self.assertEqual(m.launch_delay(self.now + 30, True), 570)
        self.assertEqual(m.launch_delay(self.now + 601, True), 0)
        watch = m.Watchdog(8000, None)
        child = MagicMock()
        child.poll.return_value = None
        watch.attach(child)
        watch.launched -= 120
        with patch.object(m.psutil, "Process") as proc, patch.object(m, "web_alive", return_value=False):
            server = proc.return_value
            server.children.return_value = []
            server.cmdline.return_value = ["unrelated"]
            watch.stop_hung(child)
            server.terminate.assert_not_called()
            server.cmdline.return_value = [str(g.ROOT / "site_guard.py"), "serve", "--port", "8000"]
            watch.stop_hung(MagicMock())
            server.terminate.assert_not_called()
            watch.stop_hung(child)
            server.terminate.assert_called_once()

    def test_database_outage_no_unsafe_restart_and_model_fallback(self):
        with patch.object(m, "web_alive", return_value=False):

            def broken():
                raise RuntimeError("secret")

            g.record_vision("deepseek-flash", "limit")
            checks, metrics, idle = m.collect(8000, broken, self.cfg, self.now)
            self.assertFalse(idle)
            self.assertEqual(checks["mysql"][0], "bad")
            self.assertEqual(checks["schedule"][0], "unknown")
            self.assertNotIn("secret", str(checks))
            self.assertIn("限流 1 次", checks["model"][1])
        with patch.object(service, "request_advice") as llm, patch.object(m, "alert_sms") as sms:
            m.handle_events([1], None, broken)
            llm.assert_not_called()
            sms.assert_not_called()

    def test_service_logs_are_grouped_and_redacted(self):
        record = logging.LogRecord("inspection_tasks", logging.ERROR, "", 0, "rtsp://secret/user", (), None)
        handler = g.SafeErrors()
        handler.emit(record)
        handler.emit(record)
        with g.store() as db:
            data = g.stats(db, self.now - 10, self.now + 5)
            self.assertEqual(len(data["events"]), 1)
            self.assertNotIn("secret", str(data))
            self.assertIn("巡检调度", str(data))

    def test_model_budget_reservation_and_concurrent_requests(self):
        self.sample(self.now)
        with g.store(True) as db:
            g.put(db, "policy", g.Policy(budget_fen=10).model_dump())
        q = service.Question(question="CPU? 13800138000 sk-notasecret rtsp://foo/bar")

        def attempt(_):
            try:
                return service.advise(q, 1)["answer"]
            except HTTPException as exc:
                return exc.status_code

        with patch.object(service, "request_advice", return_value=("检查 CPU", 44)) as llm:
            with ThreadPoolExecutor(3) as pool:
                self.assertCountEqual(pool.map(attempt, range(3)), ["检查 CPU", 429, 429])
            llm.assert_called_once()
            for token in ("13800138000", "notasecret", "rtsp", "mock-test-key"):
                self.assertNotIn(token, str(llm.call_args))
        with g.store() as db:
            self.assertEqual(g.usage(db, self.now)["tokens"], 44)

    def test_model_automatic_and_failure_no_retries(self):
        now = g.midnight(self.now)
        for delta in (90, 60, 30):
            ids, _ = self.sample(now - delta)
        _, day = self.sample(now, "ok")
        with g.store(True) as db:
            g.put(db, "policy", g.Policy(auto_ai=True, daily_ai=True).model_dump())
        with patch.object(service, "request_advice", return_value=("诊断内容", 5)) as llm:
            m.handle_events(ids, day, None)
            self.assertEqual(llm.call_count, 2)
        with g.store() as db:
            self.assertEqual(db.execute("SELECT diagnosis FROM incidents").fetchone()[0], "诊断内容")
            self.assertEqual(db.execute("SELECT analysis FROM reports").fetchone()[0], "诊断内容")
        with patch.object(service, "request_advice", side_effect=TimeoutError("sensitive")) as llm:
            with self.assertRaises(HTTPException) as fail:
                service.advise(service.Question(question="状态"), 1)
            self.assertEqual(fail.exception.status_code, 502)
            self.assertNotIn("sensitive", fail.exception.detail)
            llm.assert_called_once()

    def test_stale_proxy_resolves_before_one_model_request(self):
        old, new = "http://127.0.0.1:7897", "http://127.0.0.1:10808"
        request = service.urllib.request
        with (
            patch.dict(os.environ, INSPECTION_TEST_DB="", DEEPSEEK_REQUIRE_PROXY="0"),
            patch.object(request, "getproxies", return_value={"https": old}),
            patch.object(request, "proxy_bypass", return_value=False),
            patch.object(request, "getproxies_registry", return_value={"https": new}, create=True),
            patch.object(ai.socket, "create_connection", side_effect=[ConnectionRefusedError(), MagicMock()]) as tcp,
            patch.object(ai, "DefaultHttpxClient") as http,
            patch.object(ai, "OpenAI") as sdk,
        ):
            create = sdk.return_value.__enter__.return_value.chat.completions.create
            create.return_value.choices[0].message.content = "正常"
            create.return_value.usage.total_tokens = 7
            self.assertEqual(service.request_advice(ai.DEEPSEEK_MODEL, {}), ("正常", 7))
            self.assertEqual([c.args[0][1] for c in tcp.call_args_list], [7897, 10808])
            http.assert_called_once_with(proxy=new, trust_env=False, follow_redirects=False)
            self.assertIs(sdk.call_args.kwargs["http_client"], http.return_value)
            self.assertEqual(sdk.call_args.kwargs["max_retries"], 0)
            create.assert_called_once()

    def test_direct_transport_is_narrowly_scoped(self):
        request = service.urllib.request
        with (
            patch.dict(os.environ, DEEPSEEK_REQUIRE_PROXY="0"),
            patch.object(request, "getproxies", return_value={"https": "http://127.0.0.1:7897"}) as proxies,
            patch.object(request, "proxy_bypass", return_value=False) as bypass,
            patch.object(request, "getproxies_registry", return_value={}, create=True),
            patch.object(ai.socket, "create_connection") as tcp,
        ):
            self.assertEqual(service.model_transport(ai.DEEPSEEK_BASE), {})
            tcp.side_effect = TimeoutError()
            self.assertEqual(service.model_transport(ai.DEEPSEEK_BASE), {})
            tcp.side_effect = ConnectionRefusedError()
            self.assertEqual(service.model_transport(ai.DEEPSEEK_BASE),
                             {"trust_env": False, "follow_redirects": False})
            with self.assertRaises(ConnectionRefusedError):
                service.model_transport(ai.DEFAULT_BASE)
            with patch.dict(os.environ, DEEPSEEK_REQUIRE_PROXY="1"), self.assertRaises(ConnectionRefusedError):
                service.model_transport(ai.DEEPSEEK_BASE)
            tcp.reset_mock()
            bypass.return_value = True
            self.assertEqual(service.model_transport(ai.DEEPSEEK_BASE), {})
            bypass.return_value = False
            proxies.return_value = {"https": "http://proxy.example.test:8080"}
            self.assertEqual(service.model_transport(ai.DEEPSEEK_BASE), {})
            tcp.assert_not_called()

    def test_failure_categories_and_empty_reply(self):
        for status, code, label in (
            (401, None, "密钥"), (402, None, "余额不足"), (403, None, "授权"),
            (429, None, "请求受限"), (429, "insufficient_quota", "额度已用尽"),
            (400, "insufficient_balance", "余额不足"), (404, None, "模型名称"),
            (502, None, "HTTP 502"), (503, None, "HTTP 503"), (504, None, "超时"),
        ):
            exc = Exception("private")
            exc.status_code, exc.code = status, code
            self.assertIn(label, service.failure_message(exc))
            self.assertNotIn("private", service.failure_message(exc))
        for exc, label in ((service.APIConnectionError(request=MagicMock()), "网络"),
                           (service.APITimeoutError(request=MagicMock()), "超时"),
                           (ConnectionRefusedError(), "本机代理"), (Exception(), "调用失败")):
            self.assertIn(label, service.failure_message(exc))
        with patch.object(service, "model_client") as sdk:
            create = sdk.return_value.__enter__.return_value.chat.completions.create
            create.return_value.choices = []
            with self.assertRaises(service.InvalidReply):
                service.request_advice(ai.DEEPSEEK_MODEL, {})

    def test_no_submission_for_missing_key_or_busy_guard(self):
        self.sample(self.now)
        question = service.Question(question="状态")
        with patch.object(service, "request_advice") as llm:
            with patch.dict(os.environ, DEEPSEEK_API_KEY=""), self.assertRaises(HTTPException) as err:
                service.advise(question, 1)
            self.assertIn("未配置密钥", err.exception.detail)
            with g.store(True) as db:
                self.assertEqual(g.usage(db, self.now)["calls"], 0)
                db.execute("INSERT INTO calls(at,status,reserve) VALUES(?,'running',10)", (self.now,))
            with self.assertRaises(HTTPException) as err:
                service.advise(question, 1)
            self.assertIn("正在进行", err.exception.detail)
            llm.assert_not_called()
        with g.store() as db:
            self.assertEqual(g.usage(db, self.now), dict(calls=1, failed=0, reserved=10, tokens=0))

    def test_switching_to_qwen_uses_its_own_settings(self):
        self.sample(self.now)
        with g.store(True) as db:
            g.put(db, "policy", g.Policy(model=ai.DEFAULT_MODEL).model_dump())
        with patch.dict(os.environ, DASHSCOPE_API_KEY="test-qwen"), patch.object(service, "model_client") as sdk:
            create = sdk.return_value.__enter__.return_value.chat.completions.create
            create.return_value.choices[0].message.content = "正常"
            create.return_value.usage = None
            response = service.advise(service.Question(question="状态"), 1)
            self.assertEqual(response["model"], ai.DEFAULT_MODEL)
            self.assertEqual(response["usage"]["tokens"], 0)
            self.assertEqual(sdk.call_args.kwargs["api_key"], "test-qwen")
            self.assertEqual(sdk.call_args.kwargs["base_url"], ai.DEFAULT_BASE)
            self.assertEqual(create.call_args.kwargs["extra_body"], {"enable_thinking": False})

    def test_automatic_failure_keeps_budget_and_history(self):
        start = g.midnight(self.now)
        for delta in (90, 60, 30):
            ids, _ = self.sample(start - delta)
        _, day = self.sample(start, "ok")
        with g.store(True) as db:
            g.put(db, "policy", g.Policy(auto_ai=True, daily_ai=True, daily_limit=2).model_dump())
        with patch.object(service, "request_advice", side_effect=TimeoutError("private")) as llm:
            m.handle_events(ids, day, None)
            m.handle_events(ids, None, None)
            self.assertEqual(llm.call_count, 2)
        with g.store() as db:
            self.assertEqual(g.usage(db, self.now), dict(calls=2, failed=2, reserved=20, tokens=0))
            self.assertEqual(g.usage(db, start + g.DAY)["calls"], 0)
            self.assertIsNone(db.execute("SELECT diagnosis FROM incidents").fetchone()[0])
            self.assertIsNone(db.execute("SELECT analysis FROM reports").fetchone()[0])
            messages = [r[0] for r in db.execute("SELECT message FROM journal WHERE kind='ai'")]
            self.assertEqual(sum("超时" in msg for msg in messages), 2)
            self.assertIn("上限", messages[-1])
            self.assertNotIn("private", str(messages))

    def test_sms_dedup_and_unknown_delivery(self):
        import backend.sms.sms_settings as sms_settings

        with g.store(True) as db:
            g.put(db, "policy", g.Policy(sms=True, sms_template="SMS_123").model_dump())
            g.put(db, "sms_owner", 1)
        db = MagicMock()
        db.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = (
            "13900000000",
        )
        p = sms_settings.Profile(key_id="fake", secret="fake", sign="测试")
        with (
            patch.object(sms_settings, "load"),
            patch("backend.sms.sms_service.require_live"),
            patch.object(sms_settings, "current", return_value=p),
            patch("backend.sms.sms_aliyun.send", side_effect=TimeoutError()) as send,
        ):
            m.handle_events([1, 2], None, db)
            m.handle_events([3], None, db)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[2], {"count": "2"})


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", workflow.DB), "独立测试库")
class GuardAPI(unittest.TestCase):
    def setUp(self):
        self.w = w = workflow.Workflow()
        self.addCleanup(w.doCleanups)
        w.setUp()
        self.enterContext(patch.object(g, "PATH", w.root / "guard.db"))
        self.enterContext(patch.dict(os.environ, DEEPSEEK_API_KEY="mock", DASHSCOPE_API_KEY="mock"))
        self.client = TestClient(main.app, base_url="http://localhost", client=("127.0.0.1", 8088))
        self.addCleanup(self.client.close)
        self.base = "/operations/guard"

    def test_failed_then_successful_question_usage_and_report(self):
        client, url = self.client, self.base
        client.headers.update(self.w.ops)
        body = {"question": "磁盘还够用多久？", "days": 7}
        with patch.object(service, "request_advice", side_effect=[ConnectionRefusedError("private"),
                          TimeoutError(), ConnectionError(), ("正常", 23)]) as llm:
            self.assertEqual(client.post(url + "/ask", json=body).status_code, 409)
            cfg = g.Policy(daily_limit=4)
            with g.store(True) as db:
                g.put(db, "policy", cfg.model_dump())
            g.save_sample({"cpu": ("ok", "正常")}, (12, 55, 20, 90, 1, 1, 0), int(time.time()), cfg)
            for n, label in enumerate(("代理", "超时", "网络"), 1):
                r = client.post(url + "/ask", json=body)
                self.assertEqual(r.status_code, 502)
                self.assertIn(label, r.json()["detail"])
                self.assertNotIn("private", r.text)
                self.assertEqual(client.get(url).json()["usage"],
                                 dict(calls=n, failed=n, reserved=10*n, tokens=0))
            result = client.post(url + "/ask", json=body)
            self.assertEqual(result.json()["usage"], dict(calls=4, failed=3, reserved=40, tokens=23))
            self.assertEqual(client.post(url + "/ask", json=body).status_code, 429)
            self.assertEqual(llm.call_count, 4)
        for days in (1, 7):
            summary = client.get(url + f"/reports?days={days}").json()["summary"]
            self.assertEqual((summary["ai_calls"], summary["ai_failed"]), (4, 3))
        self.assertNotIn("private", client.get(url + "/journal").text)

    def test_access_and_operations(self):
        client, url, w = self.client, self.base, self.w
        for path, method in [
            ("", "get"),
            ("/journal", "get"),
            ("/policy", "put"),
            ("/ask", "post"),
            ("/reports", "get"),
            ("/incidents", "get"),
            ("/ack", "post"),
        ]:
            self.assertEqual(client.request(method, url + path).status_code, 401)
            for headers in (w.admin, w.headers(w.owner), w.headers(w.staff["worker"])):
                self.assertEqual(client.request(method, url + path, headers=headers).status_code, 403)
            self.assertEqual(w.client.request(method, url + path, headers=w.ops).status_code, 403)
        client.headers.update(w.ops)
        self.assertEqual(client.get(url, headers={"Origin": "https://wrong.invalid"}).status_code, 403)
        self.assertTrue(client.get(url).json()["stale"])
        cfg = client.get(url).json()["policy"]
        self.assertFalse(cfg["auto_ai"] or cfg["daily_ai"] or cfg["sms"])
        self.assertEqual(cfg["model"], "deepseek-flash")
        self.assertEqual(client.put(url + "/policy", json={**cfg, "interval": 1}).status_code, 422)
        self.assertEqual(client.put(url + "/policy", json={**cfg, "sms": True}).status_code, 409)
        saved = client.put(url + "/policy", json={**cfg, "threshold": 1})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(client.put(url + "/policy", json=cfg).status_code, 409)
        cfg = g.Policy(**saved.json())
        now = int(time.time())
        with patch.object(m, "web_alive", return_value=True):
            checks, metrics, _ = m.collect(8000, ai.task_queue.connect, cfg, now)
        self.assertEqual(checks["mysql"][0], "ok")
        checks["cpu"] = checks["memory"] = ("bad", "资源不足")
        ids, _ = g.save_sample(checks, metrics, now, cfg)
        self.assertGreaterEqual(len(ids), 2)
        self.assertFalse(client.get(url).json()["stale"])
        self.assertEqual(client.post(url + "/ack", json={"ids": [ids[0], 9999]}).status_code, 409)
        self.assertEqual(client.get(url).json()["pending"], len(ids))
        self.assertEqual(client.post(url + "/ack", json={"ids": [ids[0]]}).status_code, 200)
        self.assertEqual(client.post(url + "/ack", json={"ids": ids[1:]}).status_code, 200)
        self.assertEqual(client.get(url).json()["pending"], 0)
        self.assertTrue(client.get(url + "/incidents").json()["items"])
        with patch.object(service, "model_client") as sdk:
            reply = sdk.return_value.__enter__.return_value.chat.completions.create.return_value
            reply.choices[0].message.content = "资源紧张，请复核。"
            reply.usage.total_tokens = 99
            result = client.post(url + "/ask", json={"question": "请解释", "incident": ids[0]})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["usage"]["tokens"], 99)
            self.assertNotIn(
                "tools", sdk.return_value.__enter__.return_value.chat.completions.create.call_args.kwargs
            )
        self.assertEqual(client.get(url + "/reports?days=7").json()["summary"]["samples"], 1)
        self.assertTrue(client.get(url + "/journal").json()["items"])
        self.assertEqual(
            client.post(url + "/ask", json={"question": "请重启服务", "command": "restart"}).status_code, 422
        )

    def test_assistant_conversation_history_and_new_chat(self):
        client, url, w = self.client, self.base, self.w
        client.headers.update(w.ops)
        cfg = g.Policy(daily_limit=10)
        with g.store(True) as db:
            g.put(db, "policy", cfg.model_dump())
        g.save_sample({"cpu": ("ok", "正常")}, (12, 55, 20, 90, 1, 1, 0), int(time.time()), cfg)
        created = client.post(url + "/conversations", json={"title": "运维问题一"})
        self.assertEqual(created.status_code, 200, created.text)
        conversation_id = created.json()["id"]
        with patch.object(service, "request_advice", return_value=("第一条回答", 12)):
            reply = client.post(url + f"/conversations/{conversation_id}/messages",
                                json={"question": "最近有哪些异常？", "days": 1})
        self.assertEqual(reply.status_code, 200, reply.text)
        listed = client.get(url + "/conversations")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["items"][0]["id"], conversation_id)
        messages = client.get(url + f"/conversations/{conversation_id}/messages")
        self.assertEqual([item["role"] for item in messages.json()["items"]], ["user", "assistant"])
        second = client.post(url + "/conversations", json={"title": "新会话"})
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(second.json()["id"], conversation_id)
