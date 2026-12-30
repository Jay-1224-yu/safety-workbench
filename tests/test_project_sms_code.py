"""三方建档验证码，仅在独立测试库和模拟阿里云环境下运行。"""
import copy
import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

import backend.api.ai as ai
import backend.project.project_sms_code as project_sms_code
import backend.sms.sms_aliyun as sms_aliyun
import backend.sms.sms_pnvs as sms_pnvs
import backend.sms.sms_settings as sms_settings
from tests import test_workflow as workflow
from backend.platform.workflow_access import issue, transaction

URL = "/projects/phone-verification"
ROLES = ("owner", "contractor", "supervisor")


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", workflow.DB), "需要独立测试库")
class ProjectCodes(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SMS_ENABLED="0", SMS_RECEIVE_ENABLED="0"))
        self.profile = sms_settings.Profile(key_id="example", secret="mock-secret-only", sign="测试单位",
                                            verify_project=True, verify_template="SMS_234")
        self.enterContext(patch.object(sms_settings, "_local", self.profile))
        self.send = self.enterContext(patch.object(sms_aliyun, "send", side_effect=lambda **kw: ("OK", uuid4().hex)))
        self.enterContext(patch.object(project_sms_code, "require_live"))
        self.w = w = workflow.Workflow()
        self.addCleanup(w.doCleanups)
        w.setUp()
        self.actor = w.headers(w.staff["worker"])
        self.body = dict(project_id=w.prefix + "verify", construction_permit=w.prefix + "-permit",
                         project_name="三方联合示例工程", project_address="测试路")
        for i, role in enumerate(ROLES):
            self.body[role] = dict(name=w.prefix + "单位" + role, credit_code=workflow.sample_code(),
                                   phone=f"139{uuid4().int % 10**8:08d}")
        self.body["contractor"]["name"] = w.prefix
        self.image = workflow.image_bytes("#" + w.prefix[:6])
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT DATABASE() db")
            self.assertEqual(cur.fetchone()["db"], workflow.DB)

    def post(self, role, actor=None, **extra):
        data = {k: self.body[k] for k in ("project_id", "project_name", "construction_permit")}
        data.update(role=role, **self.body[role])
        for k in ("verification_id", "verification_code"):
            data.pop(k, None)
        data.update(extra)
        return self.w.client.post(URL, json=data, headers=self.actor if actor is None else actor)

    def request_code(self, role):
        response = self.post(role)
        self.assertEqual(response.status_code, 200, response.text)
        sent = self.send.call_args.kwargs
        self.assertEqual(sent["template"], "SMS_234")
        self.assertEqual(sent["phone"], self.body[role]["phone"])
        self.assertEqual(set(sent["params"]), {"code"})
        code = sent["params"]["code"]
        self.assertRegex(code, "^[0-9]{6}$")
        self.assertNotIn(self.body[role]["phone"], response.text)
        self.assertNotIn("verification_code", response.json())
        self.body[role].update(verification_id=response.json()["verification_id"], verification_code=code)
        return response.json()["verification_id"]

    def create(self, data=None, actor=None):
        return self.w.client.post("/projects", headers=actor or self.actor, data={"project": json.dumps(data or self.body)},
                                  files={"permit": ("permit.png", self.image, "image/png")})

    def pnvs(self):
        sms_settings._local = sms_settings.Profile(verify_provider="pnvs", key_id="test", secret="example-only",
                                                  sign="测试签名", verify_template="100005", verify_project=True)
        self.pnvs_send = self.enterContext(patch.object(sms_pnvs, "send", side_effect=lambda **kw: ("OK", uuid4().hex)))
        self.check = self.enterContext(patch.object(sms_pnvs, "check", side_effect=lambda **kw: kw["code"] == "003125"))

    def request_pnvs(self, role):
        response = self.post(role)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["state"], "submitted")
        self.assertNotIn("verification_code", result)
        self.body[role].update(verification_id=result["verification_id"], verification_code="003125")
        return result["verification_id"]

    def check_pnvs(self, role, actor=None, **changes):
        data = {k: self.body[k] for k in ("project_id", "project_name", "construction_permit")}
        data.update(role=role, **self.body[role])
        data.update(changes)
        return self.w.client.post(URL+"/check", json=data, headers=actor or self.actor)

    def test_cloud_three_roles_cache_retry_replay_and_binding(self):
        self.pnvs()
        self.assertEqual(self.w.call("GET", URL, self.actor)["provider"], "pnvs")
        for role in ROLES:
            self.request_pnvs(role)
        self.send.assert_not_called()
        for change in (dict(project_id="other"), dict(role="contractor"), dict(name="新单位"),
                       dict(construction_permit="OTHER"), dict(phone="13900000001")):
            original = change.pop("role", "owner")
            if original == "contractor":
                change["verification_id"] = self.body["owner"]["verification_id"]
            self.assertEqual(self.check_pnvs(original, **change).status_code, 422)
        self.assertEqual(self.check_pnvs("owner", self.w.headers(self.w.owner)).status_code, 422)
        self.check.assert_not_called()
        with ThreadPoolExecutor(2) as pool:
            checks = list(pool.map(lambda _: self.check_pnvs("owner"), range(2)))
        self.assertEqual([r.status_code for r in checks], [200, 200])
        self.assertEqual(self.check.call_count, 1)
        wrong = copy.deepcopy(self.body)
        wrong["supervisor"]["verification_code"] = "999999"
        result = self.create(wrong)
        self.assertEqual(result.status_code, 422)
        self.assertIn("监理单位", result.text)
        self.assertNotIn("999999", result.text)
        self.assertEqual(self.check.call_count, 3)
        self.assertEqual(self.create().status_code, 201)
        self.assertEqual(self.check.call_count, 4)
        self.assertEqual(self.create().status_code, 422)
        self.assertEqual(self.check.call_count, 4)
        rows = self.w.call("GET", "/notifications/sms", self.w.ops)["items"][:3]
        self.assertTrue(all(r["state"] == "verified" and r["event_type"] == "pnvs" for r in rows))
        self.assertEqual({r["node"] for r in rows}, set(ROLES))
        self.assertNotIn("003125", json.dumps(rows))

    def test_cloud_resend_expiry_wrong_and_timeout(self):
        from fastapi import HTTPException
        self.pnvs()
        first = self.request_pnvs("owner")
        self.assertEqual(self.post("owner").status_code, 429)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_sms_code SET created_at=NOW(3)-INTERVAL 90 SECOND WHERE out_id=%s", (first,))
        latest = self.request_pnvs("owner")
        self.assertEqual(self.check_pnvs("owner", verification_id=first).status_code, 422)
        self.check.assert_not_called()
        with patch.object(sms_pnvs, "check", side_effect=HTTPException(503, "模拟服务不可用")):
            self.assertEqual(self.check_pnvs("owner").status_code, 503)
        for remaining in range(4, -1, -1):
            result = self.check_pnvs("owner", verification_code="123123")
            self.assertEqual(result.status_code, 422)
            if remaining:
                self.assertIn(f"还可尝试 {remaining}", result.text)
        self.assertEqual(self.check_pnvs("owner").status_code, 422)
        self.assertEqual(self.check.call_count, 5)
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT attempts,code_digest FROM project_sms_code WHERE out_id=%s", (latest,))
            self.assertEqual(cur.fetchone(), {"attempts": 5, "code_digest": None})
        self.pnvs_send.side_effect = TimeoutError("模拟发送超时")
        result = self.post("contractor").json()
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(self.check_pnvs("contractor", verification_code="003125",
                                        verification_id=result["verification_id"]).status_code, 200)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_sms_code SET expires_at=NOW(3) WHERE out_id=%s", (result["verification_id"],))
        self.assertEqual(self.check_pnvs("contractor", verification_code="003125",
                                        verification_id=result["verification_id"]).status_code, 422)

    def test_send_denial_identifies_ram_action_without_disclosing_request(self):
        self.pnvs()
        denied = RuntimeError("sensitive provider exception")
        denied.status_code = 403
        denied.code = "Forbidden.NoPermission"
        self.pnvs_send.side_effect = denied
        response = self.post("owner")
        self.assertEqual(response.status_code, 502)
        self.assertIn("dypns:SendSmsVerifyCode", response.text)
        self.assertIn("Forbidden.NoPermission", response.text)
        self.assertNotIn("sensitive", response.text)
        self.assertNotIn(self.body["owner"]["phone"], response.text)
        record = self.w.call("GET", "/notifications/sms", self.w.ops)["items"][0]
        self.assertEqual((record["state"], record["reason"]), ("failed", "Forbidden.NoPermission"))
        self.assertIsNone(record["biz_id"])
        self.assertEqual(self.post("owner").status_code, 429)
        self.pnvs_send.assert_called_once()
        self.assertEqual(self.check_pnvs("owner", verification_code="003125",
                                       verification_id=self.pnvs_send.call_args.kwargs["out_id"]).status_code, 422)
        self.check.assert_not_called()

    def test_cloud_failed_creation_preserves_verified_challenge(self):
        self.pnvs()
        self.body["contractor"].pop("phone")
        self.body["supervisor"].pop("phone")
        self.request_pnvs("owner")
        conflict = copy.deepcopy(self.body)
        conflict["supervisor"]["name"] = self.w.prefix + "worker"
        self.assertEqual(self.create(conflict).status_code, 409)
        self.assertEqual(self.create().status_code, 201)
        self.assertEqual(self.check.call_count, 1)

    def test_trial_cannot_verify_a_project_and_one_phone_can_be_verified_for_two_roles(self):
        self.pnvs()
        phone = self.body["owner"]["phone"]
        uid = self.w.root_user["user_id"]  # 运维试发与建档人员分开
        profile = sms_settings.current()
        scope = project_sms_code.pnvs_scope(profile, ["trial", uid, phone])
        trial = project_sms_code.reserve_and_send(ai.task_queue, profile, uid, phone, scope)
        self.assertEqual(self.check_pnvs("owner", verification_id=trial["verification_id"],
                                       verification_code="003125").status_code, 422)
        self.check.assert_not_called()
        self.body["contractor"]["phone"] = phone
        self.body["supervisor"].pop("phone")
        for role in ("owner", "contractor"):
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE project_sms_code SET created_at=NOW(3)-INTERVAL 70 SECOND WHERE actor_id IN %s", ((uid, self.w.staff["worker"]["user_id"]),))
            self.request_pnvs(role)
            self.assertEqual(self.check_pnvs(role).status_code, 200)
        self.assertEqual(self.create().status_code, 201)
        self.assertEqual(self.check.call_count, 2)

    def test_all_roles_bound_and_atomic(self):
        self.assertTrue(self.w.call("GET", URL, self.actor)["ready"])
        self.assertEqual(self.create().status_code, 422)
        for role in ROLES:
            self.request_code(role)
        for change in ("project_id", "construction_permit", "name", "phone", "credit_code", "role"):
            changed = copy.deepcopy(self.body)
            if change in ("project_id", "construction_permit"):
                changed[change] += "B"
            elif change == "role":
                changed["owner"], changed["supervisor"] = changed["supervisor"], changed["owner"]
            else:
                changed["owner"][change] = dict(name="其他建设单位", phone="13800000000",
                                                credit_code=workflow.sample_code())[change]
            self.assertEqual(self.create(changed).status_code, 422, change)
        other = self.w.staff["manager"]
        self.assertEqual(self.create(actor=self.w.headers(other)).status_code, 422)
        bad = copy.deepcopy(self.body)
        code = bad["supervisor"]["verification_code"]
        bad["supervisor"]["verification_code"] = "000000" if code != "000000" else "999999"
        result = self.create(bad)
        self.assertEqual(result.status_code, 422)
        self.assertIn("监理单位", result.text)
        self.assertNotIn(code, result.text)
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT COUNT(*) n FROM project WHERE project_id=%s", (self.body["project_id"],))
            self.assertEqual(cur.fetchone()["n"], 0)
            cur.execute("SELECT attempts,code_digest,used_at FROM project_sms_code WHERE actor_id=%s",
                        (self.w.staff["worker"]["user_id"],))
            records = cur.fetchall()
            self.assertEqual(sum(row["attempts"] for row in records), 1)
            self.assertTrue(all(row["used_at"] is None and len(row["code_digest"]) == 32 for row in records))
        self.body["project_name"] = "变更后的联合工程"
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.create(), range(2)))
        self.assertCountEqual([r.status_code for r in results], [201, 422], [r.text for r in results])
        self.assertEqual(self.create().status_code, 422)
        self.assertEqual(self.post("owner").status_code, 409)
        self.assertEqual(self.send.call_count, 3)
        history = self.w.call("GET", "/notifications/sms", self.w.ops)["items"][:3]
        self.assertEqual({entry["node"] for entry in history}, set(ROLES))
        self.assertTrue(all(entry["project_name"] == "变更后的联合工程" for entry in history))
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT code_digest,used_at FROM project_sms_code WHERE actor_id=%s",
                        (self.w.staff["worker"]["user_id"],))
            self.assertTrue(all(not r["code_digest"] and r["used_at"] for r in cur.fetchall()))

    def test_optional_roles_rollback_and_no_existing_phone_overwrite(self):
        self.body["contractor"]["name"] = self.w.prefix
        self.body["owner"].pop("phone")
        self.body["supervisor"].pop("phone")
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE workflow_user SET phone='13800000008' WHERE id=%s", (self.w.owner["user_id"],))
        self.actor = self.w.headers(self.w.staff["worker"])
        self.request_code("contractor")
        other = copy.deepcopy(self.body)
        other["owner"]["name"] = self.w.prefix + "worker"
        self.assertEqual(self.create(other).status_code, 409)
        result = self.create()
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(self.w.call("GET", "/users/me", self.w.headers(self.w.owner))["phone"], "13800000008")
        self.assertEqual(self.send.call_count, 1)

    def test_throttle_expiry_wrong_codes_and_resend(self):
        for role in ("contractor", "supervisor"):
            self.body[role].pop("phone")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.post("owner"), range(2)))
        self.assertCountEqual([r.status_code for r in results], [200, 429])
        self.assertEqual(self.send.call_count, 1)
        first = next(r.json()["verification_id"] for r in results if r.status_code == 200)
        self.body["owner"].update(verification_id=first, verification_code=self.send.call_args.kwargs["params"]["code"])
        older = copy.deepcopy(self.body)

        def allow_resend():
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE project_sms_code SET created_at=NOW(3)-INTERVAL 70 SECOND WHERE actor_id=%s",
                            (self.w.staff["worker"]["user_id"],))
        allow_resend()
        second = self.request_code("owner")
        self.assertEqual(self.create(older).status_code, 422)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_sms_code SET expires_at=NOW(3)-INTERVAL 1 SECOND WHERE out_id=%s", (second,))
        self.assertEqual(self.create().status_code, 422)
        allow_resend()
        with patch("backend.project.project_sms_code.secrets.randbelow", return_value=42):
            self.request_code("owner")
        self.assertEqual(self.body["owner"]["verification_code"], "000042")
        wrong = copy.deepcopy(self.body)
        wrong["owner"]["verification_code"] = "100042"
        for _ in range(5):
            self.assertEqual(self.create(wrong).status_code, 422)
        self.assertEqual(self.create().status_code, 422)
        allow_resend()
        self.request_code("owner")
        self.assertEqual(self.create().status_code, 201)

    def test_forbidden_disabled_invalid_number_and_gateway_error(self):
        self.assertEqual(self.post("owner", {}).status_code, 401)
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (self.w.prefix+"住建",))
            bureau = issue(cur, self.w.prefix+"bureau", "监管", 1, cur.lastrowid)
        self.assertEqual(self.post("owner", self.w.headers(bureau)).status_code, 403)
        self.assertEqual(self.post("contractor", self.w.headers(self.w.owner), name="其他施工单位").status_code, 403)
        self.assertEqual(self.post("owner", phone="10000000001").status_code, 422)
        with patch.object(sms_settings, "_local", sms_settings.Profile()):
            self.assertFalse(self.w.call("GET", URL, self.actor)["required"])
            self.assertEqual(self.post("owner").status_code, 409)
        self.send.assert_not_called()
        self.send.side_effect = lambda **kw: ("isv.BUSINESS_LIMIT_CONTROL", None)
        self.assertEqual(self.post("owner").status_code, 502)
        self.assertEqual(self.w.call("GET", "/notifications/sms", self.w.ops)["items"][0]["state"], "failed")
        self.send.side_effect = TimeoutError("模拟超时")
        response = self.post("supervisor")
        self.assertEqual(response.json()["state"], "unknown")
        self.assertEqual(self.post("supervisor").status_code, 429)
