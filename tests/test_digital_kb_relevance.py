"""数字讲解员主题相关性检查，避免安全帽问题召回无关条款。"""
import unittest
from types import SimpleNamespace

from backend.digital.digital_tools import _kb_relevant, _kb_topic, kb_plain_explanation
from backend.digital.digital_results import compose


class DigitalKbRelevance(unittest.TestCase):
    def test_topic_maps_safety_helmet_to_ppe_category(self):
        self.assertEqual(_kb_topic("房建施工现场安全帽怎么佩戴"), ("安全帽", "PPE001"))
        self.assertEqual(_kb_topic("安全带如何系挂"), ("安全带", "PPE003"))
        self.assertEqual(_kb_topic("临时用电有哪些要求"), ("临时用电", "ELE001"))

    def test_topic_filter_removes_unrelated_clauses(self):
        candidates = [
            SimpleNamespace(name="安全警示标识", original_text="施工现场应设置标识", verify="核查标识"),
            SimpleNamespace(name="安全帽佩戴", original_text="作业人员应正确佩戴安全帽", verify="核查安全帽"),
        ]
        filtered = _kb_relevant(candidates, "安全帽")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0].name, "安全帽佩戴")

    def test_foundation_pit_topic_accepts_equivalent_edge_terms(self):
        candidates = [
            SimpleNamespace(name="基坑边沿防护", original_text="坑、槽和边沿应采取连续可靠的安全防护措施", verify="核查临边防护"),
            SimpleNamespace(name="安全警示标识", original_text="施工现场应设置标识", verify="核查标识"),
        ]
        filtered = _kb_relevant(candidates, "基坑")
        self.assertEqual([candidate.name for candidate in filtered], ["基坑边沿防护"])

    def test_temporary_power_topic_accepts_distribution_box_term(self):
        candidates = [
            SimpleNamespace(name="配电箱门锁", original_text="配电箱箱门应配锁", verify="核查配电箱管理"),
            SimpleNamespace(name="道路验收", original_text="施工道路应平整", verify="核查道路"),
        ]
        filtered = _kb_relevant(candidates, "临时用电")
        self.assertEqual([candidate.name for candidate in filtered], ["配电箱门锁"])

    def test_floor_edge_question_does_not_mix_openings_or_excavations(self):
        self.assertEqual(_kb_topic("晴川科创中心二期的临边防护有哪些规范要求？"), ("临边", "EDG001"))
        self.assertEqual(_kb_topic("基坑临边防护要注意什么"), ("基坑", "PIT001"))
        rows = [SimpleNamespace(name="共同题名", original_text=t, verify="核对照片")
                for t in ("防护栏杆断开", "预留洞口未覆盖")]
        self.assertEqual(_kb_relevant(rows, "临边"), rows[:1])

    def test_plain_explanation_has_three_layers(self):
        self.assertIn("专人管理", kb_plain_explanation("临时用电"))
        self.assertIn("误送电", kb_plain_explanation("配电箱"))
        blocks = compose("DE-07", {"items": [{
            "plain_explanation": "配电箱上锁是为了减少误操作风险。",
            "check_text": "现场检查门锁和钥匙管理。",
            "check": "现场检查门锁和钥匙管理。",
            "text": "现场检查门锁和钥匙管理。\n条文原文：配电箱箱门应配锁。",
            "original_text": "配电箱箱门应配锁。",
        }], "analysis": []})
        self.assertEqual([block["heading"] for block in blocks], ["白话说明", "现场检查", "规范原文"])


if __name__ == "__main__":
    unittest.main()
