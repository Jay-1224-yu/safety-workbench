"""现场监理记录接口回归：不连接业务数据库，不写入任何记录。"""

import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.platform.workflow_access import access_router


class ProjectNoteTests(unittest.TestCase):
    def setUp(self):
        self.actor = {"id": 25, "account_level": 2, "role_type": "监理单位", "org_id": 6}
        app = FastAPI()
        with patch("backend.platform.workflow_access.identity", return_value=lambda: self.actor):
            app.include_router(access_router(MagicMock()))
        self.client = self.enterContext(TestClient(app))
        self.transaction = self.enterContext(patch("backend.platform.workflow_access.transaction"))
        self.cur = self.transaction.return_value.__enter__.return_value
        self.authorize = self.enterContext(
            patch("backend.platform.workflow_access.authorize_page", return_value=("P1", "P2"))
        )

    def test_list_filters_searches_and_clamps_the_page(self):
        row = {
            "id": 9,
            "project_id": "P1",
            "project_name": "项目一",
            "content": "现场核查完成",
            "created_at": "2026-12-15T10:30:00",
            "real_name": "苏雅琴",
            "org_name": "监理单位",
        }
        self.cur.fetchone.return_value = {"total": 21}
        self.cur.fetchall.return_value = [row]

        response = self.client.get(
            "/project-notes",
            params={"kind": "opinions", "project_id": "P1", "q": "现场", "page": 99},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"items": [row], "page": 2, "total": 21, "size": 20})
        count_sql, count_params = self.cur.execute.call_args_list[0].args
        select_sql, select_params = self.cur.execute.call_args_list[1].args
        self.assertIn("COUNT(*)", count_sql)
        self.assertIn("n.project_id IN %s", count_sql)
        self.assertNotIn("现场", count_sql)
        self.assertEqual(count_params, ["opinions", ("P1", "P2"), "P1", "现场", "现场"])
        self.assertIn("ORDER BY n.id DESC LIMIT %s OFFSET %s", select_sql)
        self.assertEqual(select_params[-2:], (20, 20))
        self.authorize.assert_called_once_with(self.cur, self.actor, "opinions")

    def test_project_filter_cannot_leave_the_authorized_scope(self):
        response = self.client.get(
            "/project-notes", params={"kind": "logs", "project_id": "P3"}
        )

        self.assertEqual(response.status_code, 403)
        self.cur.execute.assert_not_called()

    def test_global_scope_does_not_add_a_project_scope(self):
        self.authorize.return_value = None
        self.cur.fetchone.return_value = {"total": 0}
        self.cur.fetchall.return_value = []

        response = self.client.get("/project-notes", params={"kind": "logs", "q": " 巡查 "})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 0)
        self.assertEqual(self.cur.execute.call_args_list[0].args[1], ["logs", "巡查", "巡查"])

    def test_create_checks_the_project_and_returns_the_saved_record(self):
        row = {
            "id": 7,
            "project_id": "P1",
            "project_name": "项目一",
            "content": "巡查完成",
            "created_at": "2026-12-15T10:30:00",
            "real_name": "许承安",
            "org_name": "监理单位",
        }
        self.authorize.return_value = ("P1",)
        self.cur.fetchone.side_effect = [{"project_id": "P1"}, row]
        self.cur.lastrowid = 7

        response = self.client.post(
            "/projects/P1/notes", json={"kind": "logs", "content": "巡查完成"}
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), row)
        calls = [call.args for call in self.cur.execute.call_args_list]
        self.assertEqual(calls[0][1], ("P1",))
        self.assertEqual(calls[1][1], ("P1", 25, "logs", "巡查完成"))
        self.assertEqual(calls[2][1], (7,))
        self.authorize.assert_called_once_with(self.cur, self.actor, "logs", "P1")

    def test_create_rejects_a_missing_project_and_blank_content(self):
        self.authorize.return_value = None
        self.cur.fetchone.return_value = None
        missing = self.client.post(
            "/projects/missing/notes", json={"kind": "logs", "content": "巡查完成"}
        )
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(self.cur.execute.call_count, 1)

        self.cur.reset_mock()
        self.transaction.reset_mock()
        self.authorize.reset_mock()
        for payload, message in (
            ({"kind": "logs", "content": " "}, "请填写巡查情况后再提交，内容不能只包含空格。"),
            ({"kind": "opinions", "content": "\n\t"}, "请填写核查意见后再提交，内容不能只包含空格。"),
            ({"kind": "logs"}, "请填写巡查情况后再提交，内容不能只包含空格。"),
        ):
            with self.subTest(payload=payload):
                blank = self.client.post("/projects/P1/notes", json=payload)
                self.assertEqual(blank.status_code, 422)
                self.assertEqual(blank.json()["detail"], message)
        self.cur.execute.assert_not_called()
        self.transaction.assert_not_called()
        self.authorize.assert_not_called()
        self.cur.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
