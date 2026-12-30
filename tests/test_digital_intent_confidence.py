"""统一数字员工入口的意图置信度和歧义确认。"""
import unittest

from backend.digital import digital_employee as employee


class DigitalIntentConfidence(unittest.TestCase):
    def test_clear_intent_has_confidence_and_legacy_code(self):
        intent = employee.classify_chat_intent("安全帽怎么佩戴")
        self.assertEqual(intent["code"], "DE-07")
        self.assertGreaterEqual(intent["confidence"], 0.7)
        self.assertEqual(employee.classify_chat_message("安全帽怎么佩戴"), "DE-07")
        self.assertEqual(employee.classify_chat_message("临时用电为什么要检查门锁"), "DE-07")

    def test_tied_intents_require_explicit_role_choice(self):
        intent = employee.classify_chat_intent("报告规范")
        self.assertIsNone(intent["code"])
        self.assertEqual({option["code"] for option in intent["options"]}, {"DE-06", "DE-07"})
        reply = employee.chat_employee(None, {}, {}, employee.Chat(message="报告规范"))
        self.assertTrue(reply["requires_input"])
        self.assertEqual(reply["intent_confidence"], 0.45)
        self.assertEqual({option["code"] for option in reply["intent_options"]}, {"DE-06", "DE-07"})


if __name__ == "__main__":
    unittest.main()
