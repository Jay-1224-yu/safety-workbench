"""双模型选择。仅在独立测试库中写数据，模型接口全部模拟。"""

import csv
import io
import json
import os
import re
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

import backend.api.ai as ai
import main
from tests import test_workflow
from backend.platform.ai_models import DEFAULT_MODEL as QWEN, DEEPSEEK_MODEL as DEEPSEEK
from backend.inspection.inspection_schedule import dispatch_due
from backend.inspection.remediation import Verdict
from backend.platform.workflow_access import issue, transaction

SETTINGS = "/ai/models/settings"
TASKS = "/inspection/tasks"


class ModelAdapter(unittest.TestCase):
    def test_provider_keys_endpoints_image_blocks_and_json(self):
        with patch.dict(os.environ, DASHSCOPE_API_KEY="mock-q", DEEPSEEK_API_KEY="mock-d",
                        DASHSCOPE_BASE_URL="https://mock.invalid", DASHSCOPE_MODEL=QWEN), patch.object(ai, "OpenAI") as sdk:
            create = sdk.return_value.__enter__.return_value.chat.completions.create
            for model, key, endpoint, extra in (
                (QWEN, "mock-q", "https://mock.invalid", {"enable_thinking": False}),
                (DEEPSEEK, "mock-d", "https://api.deepseek.com", {"thinking": {"type": "disabled"}}),
            ):
                message = SimpleNamespace(content='{"result":"pass","reason":"模拟"}')
                create.return_value = SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=message)])
                self.assertEqual(ai.request_vision(["a", "b", "c"], "JSON", Verdict, model=model).result, "pass")
                self.assertEqual(sdk.call_args.kwargs["api_key"], key)
                self.assertEqual(sdk.call_args.kwargs["base_url"], endpoint)
                kwargs = create.call_args.kwargs
                self.assertEqual((kwargs["model"], kwargs["extra_body"]), (model, extra))
                self.assertEqual(kwargs["response_format"], {"type": "json_object"})
                self.assertEqual([v["image_url"]["url"] for v in kwargs["messages"][0]["content"][:-1]], ["a","b","c"])
                message.content = "  "
                with self.assertRaises(ai.AnalysisError):
                    ai.request_findings("a", model=model)
            self.assertEqual(create.call_count, 4)

    def test_missing_key_and_unknown_model_never_fall_back(self):
        with patch.dict(os.environ, DASHSCOPE_API_KEY="mock-q", DEEPSEEK_API_KEY=""), patch.object(ai, "OpenAI") as sdk:
            for model in (DEEPSEEK, "unknown"):
                with self.assertRaises(ai.AnalysisError):
                    ai.request_findings("x", model=model)
            sdk.assert_not_called()


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", os.getenv("INSPECTION_TEST_DB", "")), "独立测试库")
class ModelWorkflow(unittest.TestCase):
    headers = test_workflow.Workflow.headers
    call = test_workflow.Workflow.call

    def setUp(self):
        self.enterContext(patch.dict(os.environ, DASHSCOPE_API_KEY="mock-q", DEEPSEEK_API_KEY="mock-d", DASHSCOPE_MODEL=QWEN))
        test_workflow.Workflow.setUp(self)
        self.local = TestClient(main.app, base_url="http://localhost", client=("127.0.0.1", 9000))
        self.addCleanup(self.local.close)
        self.reset_settings()
        self.addCleanup(self.reset_settings)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='同名项目' WHERE project_id IN %s", ((self.p, self.q),))
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (self.prefix + "监管",))
            self.bureau = self.headers(issue(cur, self.prefix + "bureau", "监管", 1, cur.lastrowid))

    def reset_settings(self):
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT DATABASE() AS db")
            self.assertEqual(cur.fetchone()["db"], test_workflow.DB)
            cur.execute("DELETE FROM ai_model_settings WHERE id=1")

    def settings(self, model=DEEPSEEK, review=None, revision=0):
        return self.local.put(SETTINGS, headers=self.ops, json={
            "inspection_model": model, "recheck_model": review, "revision": revision,
        })

    def batch(self, model, project=False):
        data = {"project_ids": [self.p]} if project else {"equipment_id": "same", "project_id": self.p}
        tid = self.call("POST", TASKS, "worker", data, 201)["task_id"]
        url = TASKS + "/" + tid
        self.call("POST", url + "/start", "worker", {"model": model}, 202)
        return self.wait_task(url)

    def wait_task(self, url, actor="worker"):
        for _ in range(200):
            result = self.call("GET", url, actor)
            if result["finished"]:
                return result
            time.sleep(0.05)
        self.fail("巡检队列超时")

    def test_configuration_is_local_admin_only_versioned_and_secret_free(self):
        self.assertEqual(self.local.get(SETTINGS).status_code, 401)
        self.assertEqual(self.client.get(SETTINGS, headers=self.ops).status_code, 403)
        before = self.local.get(SETTINGS, headers=self.ops).json()
        self.assertEqual((before["inspection_model"], before["recheck_model"], before["revision"]), (QWEN, None, 0))
        self.assertNotIn("mock-", str(before))
        self.assertEqual(before["key_configured"], {QWEN: True, DEEPSEEK: True})
        self.assertIn("ai-models", self.call("GET", "/users/me", self.ops)["permissions"]["global"])
        for actor in (self.bureau, self.headers(self.owner), self.headers(self.staff["worker"])):
            self.assertNotIn("ai-models", self.call("GET", "/users/me", actor)["permissions"]["global"])
            self.assertEqual(self.local.get(SETTINGS, headers=actor).status_code, 403)
            self.assertEqual(self.local.put(SETTINGS, headers=actor, json={
                "inspection_model": DEEPSEEK, "recheck_model": None, "revision": 0}).status_code, 403)
        self.assertEqual(self.settings("invalid").status_code, 422)
        self.assertEqual(self.settings(review="invalid").status_code, 422)
        self.assertEqual(self.settings(review=QWEN).status_code, 200)
        self.assertEqual(self.settings().status_code, 409)
        self.assertEqual(self.local.get(SETTINGS, headers=self.ops).json()["revision"], 1)
        data = self.call("GET", "/ai/models", "safety")
        self.assertEqual(data, {"models": [QWEN, DEEPSEEK], "inspection_model": DEEPSEEK, "recheck_model": QWEN})
        self.call("GET", "/ai/models", status=401)
        self.model.assert_not_called()
        self.vision.assert_not_called()

    def test_racing_start_immutable_choice_and_report_export(self):
        tid = self.call("POST", TASKS, "worker", {"project_ids": [self.p]}, 201)["task_id"]
        url = TASKS + "/" + tid
        self.call("POST", url + "/start", "worker", {"model": "another"}, 422)
        self.assertIsNone(self.call("GET", url, "worker")["ai_model"])
        def start(model):
            return self.client.post(url + "/start", json={"model": model}, headers=self.headers(self.staff["worker"]))
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(start, (QWEN, DEEPSEEK)*2))
        self.assertEqual(sorted(r.status_code for r in responses), [200, 200, 200, 202])
        chosen = responses[0].json()["ai_model"]
        self.assertTrue(all(r.json()["ai_model"] == chosen for r in responses))
        result = self.wait_task(url)
        self.assertEqual((result["ai_model"], result["success_count"]), (chosen, 2))
        self.assertEqual([c.kwargs["model"] for c in self.model.call_args_list], [chosen, chosen])
        listing = self.local.get(TASKS, headers=self.headers(self.staff["worker"])).json()
        self.assertEqual(listing["items"][0]["ai_model"], chosen)
        csv_file = self.client.get(url+"/rectification-list?format=csv", headers=self.headers(self.staff["worker"]))
        rows = list(csv.DictReader(io.StringIO(csv_file.content.decode("utf-8-sig"))))
        self.assertEqual([r["巡检模型"] for r in rows], [chosen, chosen])
        self.call("GET", url, self.bureau, status=404)

    def test_default_sampling_and_concurrent_mixed_models(self):
        self.assertEqual(self.settings().status_code, 200)
        rule = self.call("POST", "/inspection/configs", self.admin,
                         {"config_name": "抽检", "project_count": 2, "exclude_recent_days": 0}, 201)
        url = TASKS + "/" + self.call("POST", TASKS, self.admin, rule, 201)["task_id"]
        self.call("POST", url + "/start", self.admin, status=202)
        self.assertEqual(self.settings(QWEN, revision=1).status_code, 200)
        result = self.wait_task(url, self.admin)
        self.assertEqual((result["ai_model"], result["success_count"], result["fail_count"]), (DEEPSEEK, 3, 1))
        self.assertEqual({c.kwargs["model"] for c in self.model.call_args_list}, {DEEPSEEK})
        self.model.reset_mock()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.batch, [QWEN, DEEPSEEK]))
        self.assertEqual([r["ai_model"] for r in results], [QWEN, DEEPSEEK])
        self.assertCountEqual([c.kwargs["model"] for c in self.model.call_args_list], [QWEN, DEEPSEEK])

    def test_network_fixed_and_follow_default(self):
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE equipment SET equipment_url='rtsp://camera.invalid/live',equipment_status='在线' "
                        "WHERE equipment_id='same' AND project_id=%s", (self.p,))
        base = "/inspection/schedules"
        plan = {"name": "定时巡检", "project_ids": [self.p], "frequency": "daily", "daily_at": "18:00"}
        self.call("POST", base, "worker", {**plan, "model": "bad"}, 422)
        ids = [self.call("POST", base, "worker", {**plan, "model": m}, 201)["id"] for m in (QWEN, None)]
        self.assertEqual(self.settings().status_code, 200)
        with patch.object(ai, "capture_camera", return_value=test_workflow.image_bytes("red")):
            for pid, expected in zip(ids, (QWEN, DEEPSEEK)):
                with transaction(ai.task_queue) as cur:
                    cur.execute("UPDATE inspection_schedule SET next_run_at=UTC_TIMESTAMP(3) WHERE id=%s", (pid,))
                with ai.task_queue.connect() as db:
                    dispatch_due(db)
                plan = next(r for r in self.call("GET", base, "worker") if r["id"] == pid)
                self.assertEqual(self.wait_task(TASKS + "/" + plan["last_task_id"])["ai_model"], expected)
                self.assertEqual(self.model.call_args.kwargs["model"], expected)
                self.call("PATCH", base + "/" + str(pid), "worker", {"enabled": False})

    def claim(self, model, project=False):
        result = self.batch(model, project)
        lid = result["projects"][0]["list_id"]
        base = "/rectification-lists/" + str(lid)
        items = self.call("GET", base, "safety")["items"]
        order = self.call("POST", base + "/claim", "safety", {"item_ids": [r["item_id"] for r in items]}, 201)
        return lid, order["details"]

    def test_single_feedback_selection_auto_review_and_idempotence(self):
        lid, (item,) = self.claim(QWEN)
        url = "/rectification-details/" + str(item["detail_id"])
        def send(model, actor="safety"):
            return self.client.post(url+"/feedback", headers=self.headers(self.staff[actor]),
                                    data={"description": "处理完成", "model": model},
                                    files={"after": ("done.png", test_workflow.image_bytes("blue"))})
        self.assertEqual(send(DEEPSEEK, "manager").status_code, 403)
        self.assertEqual(send("bad").status_code, 422)
        self.vision.assert_not_called()
        response = send(DEEPSEEK)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.vision.call_args.kwargs["model"], DEEPSEEK)
        version = response.json()["feedback_id"]
        saved = self.call("POST", url + "/recheck?feedback_id=" + str(version), "safety", {"model": QWEN})
        self.assertEqual(saved["recheck_model"], DEEPSEEK)
        self.vision.assert_called_once()
        detail = self.call("GET", url, "contractor")
        self.assertEqual((detail["ai_model"], detail["feedback"][0]["recheck_model"]), (QWEN, DEEPSEEK))
        flow = self.call("GET", "/rectification-flows/" + str(lid), "safety")
        self.assertEqual(flow["items"][0]["recheck_model"], DEEPSEEK)

    def test_batch_review_across_orders_and_explicit_override(self):
        self.assertEqual(self.settings(QWEN, DEEPSEEK).status_code, 200)
        for option, expected in [("inspection", [QWEN, DEEPSEEK]), (QWEN, [QWEN, QWEN]), (None, [DEEPSEEK]*2)]:
            items = [self.claim(m)[1][0] for m in (QWEN, DEEPSEEK)]
            entries = [{"detail_id": i["detail_id"], "description": "完成", "round_no": 0} for i in items]
            fields = {"entries": json.dumps(entries)}
            if option:
                fields["model"] = option
            def submit(model_data):
                return self.client.post("/rectification-feedback/batch", data=model_data,
                                        headers=self.headers(self.staff["safety"]),
                                        files=[("after", ("done.png", test_workflow.image_bytes(color)))
                                               for color in ("blue","green")])
            self.assertEqual(submit({**fields, "model": "other"}).status_code, 422)
            self.vision.reset_mock()
            response = submit(fields)
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual([r["recheck_model"] for r in response.json()["items"]], expected)
            self.assertCountEqual([c.kwargs["model"] for c in self.vision.call_args_list], expected)
            reviews = self.call("GET", "/rectifications?view=reviews", "contractor")
            mapping = {r["detail_id"]: r["recheck_model"] for r in reviews}
            self.assertEqual([mapping[i["detail_id"]] for i in items], expected)
