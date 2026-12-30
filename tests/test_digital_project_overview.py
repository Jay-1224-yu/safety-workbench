"""数字员工项目讲解的纯内存检查，不连接业务库。"""
import unittest

from backend.digital import digital_employee as employee
from backend.digital import digital_results as results
from backend.digital import digital_tools as tools


class OverviewCursor:
    def __init__(self):
        self.rows = []

    def execute(self, sql, args):
        if sql.startswith("SELECT project_name,project_address"):
            self.rows = [{
                "project_name": "滨江一期工程", "project_address": "滨江路 1 号",
                "project_type": "房建", "process_status": "主体施工", "project_status": "在建",
                "inspection_enabled": 1, "construction_permit": "许可",
                "is_az": 1, "start_date": "2026-01-01", "end_date": "2027-01-01",
            }]
        elif sql.startswith("SELECT COUNT(DISTINCT equipment_id)"):
            self.rows = [{"equipment_count": 3, "active_count": 2}]
        elif sql.startswith("SELECT COUNT(*) batches"):
            self.rows = [{"batches": 4, "hazards": 7, "last_inspection": "2026-12-18"}]
        else:
            self.rows = [{"pending": 2}]

    def fetchone(self):
        return self.rows[0]


class OverviewJob:
    def __init__(self):
        self.cur = OverviewCursor()
        self.params = type("Params", (), {"project_id": "P1"})()
        self.result = {}

    def project(self):
        return "滨江一期工程"

    def set_result(self, title, summary, items, **extra):
        self.result = {"title": title, "summary": summary, "items": items, **extra}
        return len(items)


class DigitalProjectOverview(unittest.TestCase):
    def test_project_overview_intent_is_distinct_from_norm_question(self):
        self.assertEqual(employee.classify_chat_message("讲解一下项目"), "DE-07")
        self.assertTrue(employee._is_project_overview("滨江一期工程项目概况"))
        self.assertFalse(employee._is_project_overview("安全帽怎么戴"))

    def test_project_overview_reads_authorized_summary_facts(self):
        job = OverviewJob()
        tools.project_overview(job)
        self.assertEqual(job.result["title"], "项目概览")
        self.assertEqual(job.result["mode"], "project_overview")
        self.assertEqual(len(job.result["items"]), 2)
        self.assertIn("设备共 3 台", job.result["items"][1]["text"])

    def test_project_overview_composes_without_norm_citations(self):
        data = {
            "mode": "project_overview",
            "items": [
                {"title": "项目档案", "text": "项目状态：在建"},
                {"title": "巡检与整改概况", "text": "设备共 3 台"},
            ],
        }
        blocks = results.compose("DE-07", data)
        self.assertEqual([block["heading"] for block in blocks], ["项目档案", "巡检与整改概况"])


if __name__ == "__main__":
    unittest.main()
