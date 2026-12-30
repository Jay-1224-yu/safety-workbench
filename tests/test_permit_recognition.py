import unittest
from unittest.mock import patch

from backend.project.permit_recognition import extract_fields, recognize_permit


class PermitRecognitionTests(unittest.TestCase):
    def test_reads_project_fields_and_keeps_credit_codes_with_their_own_party(self):
        fields = extract_fields([
            ["许可证编号：TEST-001"],
            ["项 目 名 称", "样例项目"],
            ["建设地点", "联调区 88 号"],
            ["开工日期", "2026 年 12 月 20 日"],
            ["计划竣工日期：2026-02-30"],
            ["建设单位", "样例建设（联调）有限公司", "91000000AQJG26001D"],
            ["施工单位：样例施工有限公司"],
            ["统一社会信用代码", "91000000AQJG26002G"],
            ["监理单位", "样例监理有限公司", "91000000AQJG26003H"],
        ])
        self.assertEqual(fields, {
            "construction_permit": "TEST-001",
            "project_name": "样例项目",
            "project_address": "联调区 88 号",
            "start_date": "2026-12-20",
            "owner": {"name": "样例建设（联调）有限公司", "credit_code": "91000000AQJG26001D"},
            "contractor": {"name": "样例施工有限公司", "credit_code": "91000000AQJG26002G"},
            "supervisor": {"name": "样例监理有限公司"},
        })

    def test_scan_does_not_replace_pdf_text_or_merge_mismatched_unit(self):
        with (
            patch("backend.project.permit_recognition.pdf_rows", return_value=[
                ["项目名称", "文字原件"],
                ["建设单位", "原建设单位"],
            ]),
            patch("backend.project.permit_recognition.ocr_rows", return_value=[
                ["项目名称", "错误的 OCR 结果"],
                ["许可证编号", "TEST-001"],
                ["建设单位", "另一建设单位", "91000000AQJG26001D"],
            ]),
        ):
            self.assertEqual(recognize_permit(b"", "application/pdf"), {
                "project_name": "文字原件",
                "construction_permit": "TEST-001",
                "owner": {"name": "原建设单位"},
            })


if __name__ == "__main__":
    unittest.main()
