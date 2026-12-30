"""本机页面回归测试。使用模拟数据库，不会发起巡检或写入业务表。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.api.console_routes import ASSETS, console_router


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.uploads = root / "uploads"
        self.uploads.mkdir()
        app = FastAPI()
        self.actor = {"id": 1, "account_level": 0}
        with patch("backend.api.console_routes.identity", return_value=lambda: self.actor):
            app.include_router(console_router(MagicMock(), self.uploads))
        self.client = self.enterContext(
            TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 8080))
        )
        self.transaction = self.enterContext(patch("backend.api.console_routes.transaction"))
        self.cur = self.transaction.return_value.__enter__.return_value
        self.permissions = self.enterContext(patch("backend.api.console_routes.authorize_page"))
        self.task_permissions = self.enterContext(patch("backend.api.console_routes.authorize_task"))
        self.enterContext(patch("backend.api.console_routes.task_scope", return_value=("", ())))

    def test_static_files_are_allowlisted(self):
        response = self.client.get("/workbench")
        self.assertIn("/web/app.js", response.text)
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        for name in ASSETS:
            with self.subTest(name=name):
                self.assertEqual(self.client.get("/web/" + name).status_code, 200)
        for url in ("/web/ai.py", "/web/.env", "/uploads/a.jpg", "/web/..%2Fai.py"):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.transaction.assert_not_called()

    def test_account_pages_can_open_directly(self):
        for url in ("/", "/login", "/register"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn("/web/account.js", response.text)
                self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
                self.assertNotIn("/web/app.js", response.text)
        self.transaction.assert_not_called()

    def test_summary_and_parameters(self):
        self.cur.fetchone.side_effect = [{"tasks": 3, "devices": 9, "running": None},
                                        {"available": False}, {"total": 1}]
        self.cur.fetchall.side_effect = [
            [{"task_id": "batch", "status": 3}],
            [{"task_id": "batch", "equipment_id": "E3"}],
            [{"task_id": "batch", "project_id": "P3", "city": "明州市（模拟）", "district": "海棠区"}],
        ]
        query = "E3'_%"
        response = self.client.get("/inspection/tasks", params={
            "q": query, "page": 99, "state": "failed", "days": 7,
        })
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["overview"], {"tasks": 3, "devices": 9, "running": 0})
        self.assertEqual(data["page"], 1)
        self.assertEqual(data["items"][0]["devices"], ["E3"])
        self.assertEqual(data["items"][0]["status_name"], "部分成功")
        self.assertEqual(data["items"][0]["locations"], [
            {"project_id": "P3", "city": "明州市（模拟）", "district": "海棠区"},
        ])
        sql, params = self.cur.execute.call_args_list[3].args
        self.assertNotIn(query, sql)
        self.assertIn(query, params)
        self.assertIn("status IN (3,4)", sql)
        self.assertEqual(params[0], 6)

    def test_reject_invalid_or_remote_requests(self):
        for params in ({"page": 0}, {"size": 5000}, {"days": -1}, {"state": "invalid"}):
            self.assertEqual(self.client.get("/inspection/tasks", params=params).status_code, 422)
        for url in ("/inspection/tasks", "/inspection/tasks/b/images/1/0"):
            self.assertEqual(self.client.get(url, headers={"Host": "other.invalid"}).status_code, 403)
        self.transaction.assert_not_called()

    def test_images_bound_to_report_and_directory(self):
        image = self.uploads / "ok.jpg"
        image.write_bytes(b"original")
        outside = self.uploads.parent / "other.jpg"
        outside.write_bytes(b"unrelated")
        self.cur.fetchone.return_value = {"result": json.dumps({"results": [
            {"report": {"original_path": str(image), "annotated_path": str(outside)}}
        ]})}
        url = "/inspection/tasks/b/images/1/"
        self.assertEqual(self.client.get(url + "0").content, b"original")
        self.assertEqual(self.cur.execute.call_args.args[1], ("b", 1))
        self.task_permissions.assert_called_with(self.cur, self.actor, "b")
        for suffix in ("0?marked=true", "-1", "1"):
            self.assertEqual(self.client.get(url + suffix).status_code, 404)
        self.cur.fetchone.return_value = None
        self.assertEqual(self.client.get(url + "0").status_code, 404)

    def test_task_menu_permissions_also_apply_to_direct_image_and_list_requests(self):
        self.permissions.side_effect = HTTPException(403)
        self.task_permissions.side_effect = HTTPException(403)
        for url in ("/inspection/tasks", "/inspection/tasks/b/images/1/0"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
        self.cur.execute.assert_not_called()
