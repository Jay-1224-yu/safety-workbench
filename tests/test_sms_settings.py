"""本机设置、短信试发、回复与人员的集成验证。只用模拟接口和指定的独立 MySQL 库。"""

import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

import backend.api.ai as ai
import main
import backend.sms.sms_aliyun as sms_aliyun
import backend.sms.sms_service as sms_service
import backend.sms.sms_settings as settings
from tests import test_workflow as workflow
from backend.platform.workflow_access import issue, transaction

BASE = "/notifications/sms"
CONFIG = dict(key_id="example-only", secret="NOT-A-REAL-CREDENTIAL", sign="模拟单位",
              templates={"project": "SMS_101", "list": "SMS_102", "trial": "SMS_103"},
              report_queue="Alicom-Queue-Example-SmsReport", up_queue="Alicom-Queue-Example-SmsUp",
              automatic=False, receive=True, version="environment")


class SettingsTests(unittest.TestCase):
    def test_profile_validation_and_safe_response(self):
        p = settings.parse(CONFIG, settings.Profile())
        self.assertNotIn(CONFIG["secret"], repr(p))
        self.assertNotIn(CONFIG["key_id"], json.dumps(p.public()))
        self.assertFalse(p.automatic)
        for change in (dict(secret=""), dict(sign="【签名】"), dict(templates={"list": "abc"}),
                       dict(templates={"other": "SMS_1"}), dict(automatic=True),
                       dict(up_queue=CONFIG["report_queue"]), dict(version="old"),
                       dict(receive="false"), dict(up_queue="https://example.invalid"),
                       dict(report_queue="", up_queue="")):
            with self.subTest(fields=list(change)), self.assertRaises(HTTPException):
                settings.parse(dict(CONFIG, **change), settings.Profile())
        cleared = settings.parse(dict(version=p.version, forget=True, receive=False), p)
        self.assertFalse(cleared.authorized)

    @unittest.skipUnless(os.name == "nt", "本机 Windows 配置文件")
    def test_windows_encrypted_persistence_and_write_failure(self):
        p = settings.parse(CONFIG, settings.Profile())
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.bin"
            settings.write_file(path, p)
            self.assertNotIn(CONFIG["secret"].encode(), path.read_bytes())
            self.assertEqual(settings.read_file(path), p)
            with patch("backend.sms.sms_settings.os.replace", side_effect=OSError("simulated")), self.assertRaises(OSError):
                settings.write_file(path, replace(p, sign="另一签名"))
            self.assertEqual(settings.read_file(path), p)
            self.assertEqual(len(list(path.parent.iterdir())), 1)
            with patch.object(settings, "PROFILE_PATH", path), patch.object(settings, "_local", None), \
                    patch.dict(os.environ, INSPECTION_TEST_DB="", SMS_ENABLED="1"):
                settings.load()
                self.assertEqual(settings.current(), p)
                path.write_bytes(b"not a profile")
                settings.load()
                self.assertFalse(settings.current().automatic)
                self.assertEqual(settings.current().version, "unreadable")

    def test_worker_profile_switch_and_isolation(self):
        p = settings.parse(CONFIG, settings.Profile())
        workers = sms_service.SmsWorkers(Mock())
        with patch("backend.sms.sms_service.Thread") as start, patch.dict(os.environ, SMS_WORKER="1", INSPECTION_TEST_DB=""):
            workers.restart(p)
            self.assertEqual([c.kwargs["name"] for c in start.call_args_list], ["SmsReport", "SmsUp"])
            before = workers.stop
            workers.restart(replace(p, automatic=True, receive=False))
            self.assertTrue(before.is_set())
            self.assertEqual(start.call_args.kwargs["name"], "sms-send")
            with patch.dict(os.environ, INSPECTION_TEST_DB="inspection_test_mock"):
                workers.restart(p)
                self.assertEqual(start.call_count, 3)
                with self.assertRaises(HTTPException):
                    sms_service.require_live()
                with self.assertRaises(HTTPException):
                    settings.persist(p)

    def test_check_uses_sdk_without_sending_or_reading_replies(self):
        from alibabacloud_dysmsapi20170525.client import Client
        p = settings.parse(CONFIG, settings.Profile())
        def result(**fields):
            return SimpleNamespace(body=SimpleNamespace(code="OK", **fields))

        source = Mock()
        with patch.object(Client, "get_sms_sign_with_options", return_value=result(sign_status=1)), \
                patch.object(Client, "get_sms_template_with_options", side_effect=[
                    result(template_status="1", template_type="1", template_content="项目 ${project}"),
                    result(template_status="1", template_type="1", template_content="漏填 ${count}"),
                    result(template_status="2"),
                ]), patch.object(sms_aliyun, "open_queue", side_effect=[(source, None), RuntimeError("private")]), \
                patch.object(sms_aliyun, "send") as send:
            checks = sms_aliyun.inspect_channel(p)
        self.assertEqual([c["ok"] for c in checks], [True, True, False, False, True, False])
        self.assertNotIn("private", repr(checks))
        send.assert_not_called()
        source.batch_receive_message.assert_not_called()


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", workflow.DB), "需要独立测试库")
class SmsSettingsIntegration(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SMS_ENABLED="0", SMS_RECEIVE_ENABLED="0"))
        self.enterContext(patch.object(settings, "_local", settings.Profile()))
        self.w = w = workflow.Workflow()
        self.addCleanup(w.doCleanups)
        w.setUp()
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT DATABASE() db")
            self.assertEqual(cur.fetchone()["db"], workflow.DB)
            cur.execute("UPDATE project SET project_name='安宁路改造项目' WHERE project_id=%s", (w.p,))
            cur.execute("UPDATE sms_outbox SET state='skipped' WHERE state='pending'")
            for index, person in enumerate(w.staff.values()):
                cur.execute("UPDATE workflow_user SET phone=%s WHERE id=%s",
                            (f"1390000000{index}", person["user_id"]))
        self.client = self.enterContext(TestClient(main.app, base_url="http://127.0.0.1",
                                                  client=("127.0.0.1", 9912)))
        self.client.headers.update(w.ops)
        self.send = self.enterContext(patch.object(sms_aliyun, "send", return_value=("OK", uuid4().hex)))
        self.probe = self.enterContext(patch.object(sms_aliyun, "inspect_channel", return_value=[{"ok": True}]))
        self.enterContext(patch.object(settings, "persist", side_effect=lambda p: setattr(settings, "_local", p)))
        self.config_url = BASE + "/settings"

    def test_local_only_and_platform_only(self):
        w = self.w
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (w.prefix+"监管",))
            bureau = issue(cur, w.prefix+"regulator", "监管", 1, cur.lastrowid)
        for method, url in (("GET", self.config_url), ("PUT", self.config_url),
                            ("POST", BASE + "/check"), ("POST", BASE + "/test"),
                            ("PUT", f'/users/{w.staff["safety"]["user_id"]}/notification-phone')):
            self.assertEqual(w.client.request(method, url, headers=w.ops).status_code, 403)
            self.assertEqual(self.client.request(method, url, headers={"Authorization": ""}).status_code, 401)
            for user in (w.owner, w.staff["safety"], bureau):
                self.assertEqual(self.client.request(method, url, headers=w.headers(user)).status_code, 403)
            self.assertEqual(self.client.request(method, url, headers={"origin": "https://wrong.invalid"}).status_code, 403)
        self.send.assert_not_called()
        self.probe.assert_not_called()

    def test_save_check_switch_and_mask(self):
        r = self.client.get(self.config_url)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["credentials"])
        self.assertIn("no-store", r.headers["cache-control"])
        for bad in ([CONFIG], dict(CONFIG, key_id=""), dict(CONFIG, unexpected=True)):
            response = self.client.put(self.config_url, json=bad)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn(CONFIG["secret"], response.text)
        response = self.client.put(self.config_url, json=CONFIG)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(CONFIG["secret"], response.text)
        self.assertTrue(response.json()["credentials"])
        self.assertEqual(self.client.put(self.config_url, json=CONFIG).status_code, 409)
        version = response.json()["version"]
        self.assertEqual(self.client.post(BASE+"/check", json={"version": version}).status_code, 403)
        with patch.object(sms_service, "require_live"):
            checked = self.client.post(BASE+"/check", json={"version": version})
            self.assertEqual(checked.json()["checks"], [{"ok": True}])
        updated = self.client.put(self.config_url, json=dict(version=version, automatic=True,
                                  confirm_automatic=True, key_id="", secret=""))
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(settings.current().secret, CONFIG["secret"])
        self.assertTrue(self.client.get(BASE).json()["channel"]["sending"])
        self.w.run_task({"project_ids": [self.w.p]}, "worker", legacy=False)
        self.assertTrue(sms_service.dispatch_one(ai.task_queue, self.send))
        self.assertEqual(self.send.call_args.kwargs["template"], "SMS_102")
        self.assertEqual(self.send.call_count, 1)
        off = self.client.put(self.config_url, json=dict(version=updated.json()["version"], automatic=False))
        self.assertEqual(off.status_code, 200)
        self.assertFalse(self.client.get(BASE).json()["channel"]["enabled"])

    def test_trial_dedupe_receipt_reply_and_cost_gate(self):
        response = self.client.put(self.config_url, json=CONFIG)
        version = response.json()["version"]
        url = BASE + "/test"
        data = dict(version=version, event="list", phone="13900000001", confirmed=True, request_id=uuid4().hex)
        self.assertEqual(self.client.post(url, json=data).status_code, 403)
        self.enterContext(patch.object(sms_service, "require_live"))
        for invalid in (dict(confirmed=False), dict(event="order"), dict(phone="10000000000"),
                        dict(phone="13900000001,13900000002"), dict(content="任意正文"), dict(request_id="x")):
            self.assertEqual(self.client.post(url, json=dict(data, **invalid)).status_code, 422)
        self.send.assert_not_called()
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda _: self.client.post(url, json=data), range(2)))
        self.assertTrue(all(r.status_code == 200 for r in responses), [r.text for r in responses])
        self.assertEqual(responses[0].json()["id"], responses[1].json()["id"])
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.kwargs["params"], sms_service.trial_params("list"))
        self.assertNotIn(data["phone"], responses[0].text)
        self.assertEqual(self.client.post(url, json=dict(data, request_id=uuid4().hex)).status_code, 429)
        history = self.client.get(BASE).json()
        self.assertFalse(history["channel"]["enabled"])
        self.assertEqual(history["items"][0]["state"], "accepted")
        self.assertEqual(history["items"][0]["event_type"], "test")
        self.assertEqual(history["items"][0]["project_name"], "短信试发")
        sms_service.save_message(ai.task_queue, "SmsReport", dict(success=True, phone_number=data["phone"],
                                 biz_id=self.send.return_value[1], report_time="2026-12-16 12:15:00"))
        self.assertEqual(self.client.get(BASE).json()["items"][0]["state"], "delivered")
        sms_service.save_message(ai.task_queue, "SmsUp", dict(content="收到", phone_number=data["phone"],
                                 sequence_id=uuid4().hex, send_time="2026-12-16 12:16:00"))
        self.assertEqual(self.client.get(BASE+"?view=replies").json()["items"][0]["content"], "收到")
        self.send.side_effect = TimeoutError("private")
        second = self.client.post(url, json=dict(data, request_id=uuid4().hex, event="trial", phone="13900000002"))
        self.assertEqual(second.json()["state"], "unknown")
        self.assertEqual(self.send.call_args.kwargs["params"], {})
        self.assertNotIn("private", second.text)

    def test_phone_update_preserves_login_and_invalidates_queued_target(self):
        w = self.w
        staff = w.staff["safety"]
        target = f'/users/{staff["user_id"]}/notification-phone'
        previous = w.call("GET", "/users/me", "safety")
        self.client.put(self.config_url, json=dict(CONFIG, automatic=True, confirm_automatic=True))
        w.run_task({"project_ids": [w.p]}, "worker", legacy=False)
        change = dict(previous=previous["phone"], phone="13900000009")
        self.assertEqual(self.client.put(target, json=dict(change, phone="10000000000")).status_code, 422)
        self.assertEqual(self.client.put(target, json=dict(change, phone="13900000000")).status_code, 409)
        self.assertEqual(self.client.put(target, json=change).status_code, 200)
        self.assertEqual(self.client.put(target, json=change).status_code, 409)
        current = w.call("GET", "/users/me", "safety")
        self.assertEqual((current["username"], current["phone"]), (previous["username"], change["phone"]))
        self.assertTrue(sms_service.dispatch_one(ai.task_queue, self.send))
        self.send.assert_not_called()
        self.assertEqual(self.client.get(BASE).json()["items"][0]["reason"], "手机号已变更")
        w.run_task({"project_ids": [w.p]}, "worker", legacy=False)
        self.assertTrue(sms_service.dispatch_one(ai.task_queue, self.send))
        self.assertEqual(self.send.call_args.kwargs["phone"], change["phone"])
