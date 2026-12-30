"""阿里云号码认证使用模拟传输，集成用例仅运行在明确指定的独立测试库。"""

import json
import os
import re
import unittest
from importlib.util import find_spec
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

import main
import backend.project.project_sms_code as project_sms_code
import backend.sms.sms_pnvs as sms_pnvs
import backend.sms.sms_settings as settings
from tests import test_workflow as workflow
class NumberService(unittest.TestCase):
    @unittest.skipUnless(find_spec("alibabacloud_dypnsapi20170525"), "需要号码认证 SDK")
    def test_check_denial_from_exception_or_service_response(self):
        from types import SimpleNamespace
        denied = RuntimeError("private details")
        denied.code = "Forbidden.NoPermission"
        response = SimpleNamespace(body=SimpleNamespace(code="isv.RAM_PERMISSION_DENY"))
        with patch.dict(os.environ, INSPECTION_TEST_DB=""), patch.object(sms_pnvs, "client_for") as client:
            client.return_value.check_sms_verify_code_with_options.side_effect = [denied, response]
            for code in ("Forbidden.NoPermission", "isv.RAM_PERMISSION_DENY"):
                with self.assertRaises(HTTPException) as raised:
                    sms_pnvs.check(phone="13900000001", out_id=uuid4().hex, code="003125", profile=settings.Profile())
                self.assertIn("dypns:CheckSmsVerifyCode", raised.exception.detail)
                self.assertIn(code, raised.exception.detail)
                for value in ("private details", "13900000001", "003125"):
                    self.assertNotIn(value, raised.exception.detail)

    def test_numeric_template_and_saved_profile(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(settings, "_local", None):
            p = settings.current()
            self.assertTrue(p.pnvs)
            self.assertFalse(p.verify_project)
            self.assertFalse(p.automatic or p.receive)
            self.assertEqual(p.verify_template, "100005")
            data = dict(version=p.version, key_id="example", secret="example-secret", sign="赠送签名",
                        verify_template="100004", verify_project=True, scheme="建档")
            saved = settings.parse(data, p)
            self.assertTrue(saved.can_verify)
            self.assertNotIn("example", json.dumps(saved.public()))
            self.assertNotIn("templates", saved.public())
            self.assertFalse(saved.automatic or saved.receive)
            self.assertEqual(settings.Profile(**vars(saved)), saved)
            for change in ({"sign": ""}, {"secret": ""}, {"verify_template": "SMS_234"},
                           {"scheme": "a"*21}, {"automatic": True}, {"verify_provider": "sms"}):
                with self.assertRaises(HTTPException):
                    settings.parse(dict(data, **change), p)
            os.environ["SMS_TEMPLATE_VERIFY"] = "SMS_234"
            self.assertFalse(settings.current().pnvs)

    @unittest.skipUnless(find_spec("alibabacloud_dypnsapi20170525"), "需要号码认证 SDK")
    def test_sdk_requests_and_only_matching_pass_accepted(self):
        from requests import Response
        profile = settings.Profile(key_id="mock", secret="mock-secret", sign="赠送签名", verify_provider="pnvs",
                                   verify_template="100005", scheme="演示方案")
        oid = uuid4().hex
        phone = "13900000001"

        def response(model, success=True, code="OK"):
            result = Response()
            result.status_code = 200
            result._content = json.dumps(dict(Model=model, Code=code, Success=success)).encode()
            result.headers["Content-Type"] = "application/json"
            return result

        ok = dict(VerifyResult="PASS", OutId=oid)
        replies = [
            response(dict(OutId=oid, BizId="mock-biz")),
            response(ok), response(dict(VerifyResult="UNKNOWN")),
            response(dict(VerifyResult="PASS", OutId="other")), response(ok, False),
            response(dict(VerifyResult="PASS")), response({}), response({}, False, "DENIED"),
        ]
        with patch.dict(os.environ, INSPECTION_TEST_DB=""), patch("requests.Session.send", side_effect=replies) as http:
            self.assertEqual(sms_pnvs.send(phone=phone, out_id=oid, profile=profile), ("OK", "mock-biz"))
            sent = http.call_args.args[0]
            self.assertEqual(urlsplit(sent.url).hostname, "dypnsapi.aliyuncs.com")
            self.assertEqual(sent.headers["x-acs-action"], "SendSmsVerifyCode")
            args = parse_qs(urlsplit(sent.url).query)
            self.assertEqual(json.loads(args["TemplateParam"][0]), {"code":"##code##","min":"5"})
            for name, value in dict(PhoneNumber=phone, SchemeName="演示方案", SignName=profile.sign,
                                    TemplateCode="100005", CodeLength="6", CodeType="1", ValidTime="300",
                                    Interval="60", DuplicatePolicy="1", AutoRetry="0", OutId=oid).items():
                self.assertEqual(args[name], [value])
            self.assertEqual(args["ReturnVerifyCode"][0].lower(), "false")
            def check():
                return sms_pnvs.check(phone=phone, out_id=oid, code="003125", profile=profile)
            self.assertTrue(check())
            checked = http.call_args.args[0]
            self.assertEqual(checked.headers["x-acs-action"], "CheckSmsVerifyCode")
            args = parse_qs(urlsplit(checked.url).query)
            self.assertEqual(args["VerifyCode"], ["003125"])
            self.assertEqual(args["SchemeName"], ["演示方案"])
            self.assertEqual(args["PhoneNumber"], [phone])
            self.assertEqual(args["OutId"], [oid])
            self.assertFalse(check())
            for _ in range(5):
                with self.assertRaises(HTTPException):
                    check()
            self.assertEqual(http.call_count, 8)
        with patch.dict(os.environ, INSPECTION_TEST_DB="inspection_test_mock"):
            with self.assertRaises(RuntimeError):
                sms_pnvs.send(phone=phone, out_id=oid, profile=profile)
            with self.assertRaises(HTTPException):
                check()


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", workflow.DB), "需要独立测试库")
class NumberApi(unittest.TestCase):
    def test_admin_trial_no_project_no_real_messages(self):
        p = settings.Profile(verify_provider="pnvs", sign=settings.PNVS_SIGN, verify_template="100005")
        self.enterContext(patch.object(settings, "_local", p))
        self.enterContext(patch.object(settings, "persist", side_effect=lambda updated: setattr(settings, "_local", updated)))
        w = workflow.Workflow()
        self.addCleanup(w.doCleanups)
        w.setUp()
        client = self.enterContext(TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 8010)))
        client.headers.update(w.ops)
        base = "/notifications/sms"
        cfg = client.put(base+"/settings", json=dict(version=p.version, key_id="mock", secret="example-secret"))
        self.assertEqual(cfg.status_code, 200, cfg.text)
        self.assertNotIn("example-secret", cfg.text)
        version = cfg.json()["version"]
        start, check = base+"/verification/send", base+"/verification/check"
        request = dict(phone=f"139{uuid4().int%10**8:08d}", version=version, confirmed=True)
        self.assertEqual(client.post(start, json=request).status_code, 403)
        self.enterContext(patch.object(project_sms_code, "require_live"))
        send = self.enterContext(patch.object(sms_pnvs, "send", return_value=("OK", uuid4().hex)))
        verify = self.enterContext(patch.object(sms_pnvs, "check", return_value=True))
        for url in (start, check):
            self.assertEqual(w.client.post(url, json=request, headers=w.ops).status_code, 403)
            self.assertEqual(client.post(url, json=request, headers=w.headers(w.owner)).status_code, 403)
            self.assertEqual(client.post(url, headers={"Authorization":""}).status_code, 401)
        self.assertEqual(client.post(start, json=dict(request, confirmed=False)).status_code, 422)
        self.assertEqual(client.post(start, json=dict(request, version="stale")).status_code, 409)
        send.assert_not_called()
        response = client.post(start, json=request)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(request["phone"], response.text)
        self.assertEqual(client.post(start, json=request).status_code, 429)
        self.assertEqual(send.call_count, 1)
        verification = dict(version=version, verification_id=response.json()["verification_id"],
                            phone=request["phone"], code="003125")
        self.assertEqual(client.post(check, json=dict(verification, phone="13800000000")).status_code, 422)
        self.assertEqual(client.post(check, json=dict(verification, code="abc")).status_code, 422)
        verify.assert_not_called()
        self.assertEqual(client.post(check, json=verification).json(), {"verified": True})
        self.assertEqual(client.post(check, json=verification).status_code, 422)
        self.assertEqual(verify.call_count, 1)
        entry = client.get(base).json()["items"][0]
        self.assertEqual((entry["event_type"], entry["node"], entry["state"]), ("pnvs","trial","verified"))
        self.assertEqual(client.get("/projects/phone-verification").status_code, 403)
        self.assertFalse(client.get("/projects/phone-verification", headers=w.headers(w.owner)).json()["required"])
