"""数字员工单份结果。纯内存检查历史台账、分组、遗漏与重复。"""
import unittest

from backend.digital.digital_results import compose, plain


def suggestion(text, source=1, item=0, label=""):
    return dict(text=text, source=source, reference=dict(item_index=item, detail=label))


def final(code, items, *suggestions):
    result = dict(summary="本次核对。", items=items, analysis=suggestions)
    blocks = compose(code, result)
    return plain(blocks), [v for b in blocks for v in b["sources"]]


class Combined(unittest.TestCase):
    def test_projects_keep_identity_and_omit_wrong_scoring(self):
        items = [dict(title="65 分 · 4 台中抽 2 台", text="高风险未销项 +40。建议点位："+pid,
                      project_name="同名工程", project_id=pid) for pid in ("甲", "乙", "丙")]
        text, refs = final("DE-01", items, suggestion("请核实两条扣分理由。"),
                           suggestion("请查验乙区。",2,1))
        self.assertNotIn("扣分",text)
        self.assertEqual(text.count("风险分 65"),3)
        self.assertLess(text.index("建议点位：乙"),text.index("请查验乙区"))
        self.assertLess(text.index("请查验乙区"),text.index("建议点位：丙"))
        self.assertEqual(refs,[2])

    def test_review_same_order_one_heading_no_repeated_outcome(self):
        items = [dict(title="工单 #1",text="明细 #2　门锁缺失（中风险）。 初判已整改，置信度 95%\n"
                      "明细 #3　安全网破损（高风险）。 检测到复用巡检原图，请人工核实并要求重新拍摄")]
        text, refs = final("DE-02",items,suggestion("初判显示已整改，请对照照片。",label="明细 #2"),
                           suggestion("复用巡检原图，建议补拍。",2,0,"明细 #3"))
        for word in ("工单 #1","已整改","明细 #2","明细 #3","复用巡检原图","补拍"):
            self.assertEqual(text.count(word),1,word)
        self.assertEqual(refs,[1,2])

    def test_materials_deduplicate_only_within_group(self):
        items = [dict(title="工单 #1",text="明细 #1　甲（中风险）。待补核：整改说明\n明细 #2　乙（高风险）。待补核：整改说明"),
                 dict(title="工单 #2",text="明细 #3　丙（高风险）。待补核：整改说明")]
        text, refs = final("DE-03",items,suggestion("请对照现场记录。",label="明细 #1"),
                           suggestion("请对照现场记录。",2,0,"明细 #2"))
        self.assertEqual(text.count("请对照现场记录。"),1)
        self.assertEqual(text.count("待补核：整改说明"),2)
        self.assertIn("明细 #1、明细 #2",text)
        self.assertIn("明细 #3",text)
        self.assertEqual(refs,[1,2])

    def test_material_action_keeps_only_unmentioned_missing_items(self):
        items = [dict(title="工单 #1",text="明细 #1　甲（中风险）。待补核：整改后照片、整改说明、许可证原件")]
        text, refs = final("DE-03",items,suggestion("请补拍整改后照片并填写整改说明。",label="明细 #1"))
        for term in ("整改后照片","整改说明","许可证原件"):
            self.assertEqual(text.count(term),1)
        self.assertEqual(refs,[1])

    def test_reminder_preserves_person_deadline_and_one_request(self):
        items = [dict(title="工单 #1 · 已逾期",text="陈工，本单有 2 项待处理，截止时间 2026-12-17 17:00"
                      "（逾期 0 天 13 小时）。请反馈进展。\n明细 #1　甲\n明细 #2　乙")]
        text, refs = final("DE-04",items,suggestion("您好，该事项已逾期，请反馈进展。"),
                           suggestion("请反馈进展。",2))
        for term in ("陈工","已逾期","2026-12-17 17:00","请反馈进展"):
            self.assertEqual(text.count(term),1)
        self.assertEqual(refs,[1])

    def test_candidates_keep_uncovered_names_and_named_matches(self):
        items = [dict(title="电工协作",text="李工（人员 #1） · 工种匹配\n李工（人员 #2） · 当班区域匹配\n多人并列，请人工核对后选择。")]
        text, refs = final("DE-05",items,suggestion("当班区域与任务匹配，建议确认工种。",label="候选人 #2"))
        self.assertIn("候选人 #1",text)
        self.assertIn("候选人 #2",text)
        self.assertEqual(text.count("当班区域"),1)
        self.assertEqual(text.count("多人并列"),1)
        self.assertEqual(refs,[1])

    def test_report_collapses_same_source_sentences(self):
        text, refs = final("DE-06",[],suggestion("发现量上升。请复核。"),suggestion("请复核。"))
        self.assertEqual(text.count("请复核"),1)
        self.assertEqual(refs,[1])

    def test_explanation_preserves_unshared_material_and_duplicate_citations(self):
        items = [dict(text="作业前请核对：核对位置。\n条文原文：原文") for _ in range(2)]
        items.append(dict(text="作业前请核对：现场核实班组。\n条文原文：不外发"))
        text, refs = final("DE-07",items,suggestion("核对位置。"),suggestion("核对位置。",2,1))
        self.assertEqual(text.count("核对位置。"),1)
        self.assertEqual(text.count("现场核实班组。"),1)
        self.assertNotIn("条文原文",text)
        self.assertEqual(refs,[1,2])

    def test_empty_local_results_for_all_roles(self):
        for code in range(1,8):
            self.assertEqual(final(f"DE-{code:02}",[]),("本次核对。",[]))
