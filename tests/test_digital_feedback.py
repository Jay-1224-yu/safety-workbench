"""数字员工结果反馈的纯内存检查。"""
import unittest
from pydantic import ValidationError

from backend.digital.digital_employee import RunFeedback, feedback_rows


class MissingFeedbackTable:
    def execute(self, *args):
        raise RuntimeError("Table 'digital_run_feedback' doesn't exist")


class FeedbackRows(unittest.TestCase):
    def test_feedback_input_accepts_supported_types(self):
        body = RunFeedback(run_id=12, feedback_type="irrelevant", comment="依据和问题无关")
        self.assertEqual(body.feedback_type, "irrelevant")
        self.assertEqual(body.comment, "依据和问题无关")

    def test_feedback_input_rejects_unknown_type(self):
        with self.assertRaises(ValidationError):
            RunFeedback(run_id=12, feedback_type="approved")

    def test_missing_feedback_table_keeps_existing_result_reads_available(self):
        actor = {"id": 1, "org_id": 2}
        self.assertEqual(feedback_rows(MissingFeedbackTable(), actor, 12), [])


if __name__ == "__main__":
    unittest.main()
