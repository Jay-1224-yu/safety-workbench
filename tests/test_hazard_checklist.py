"""同一画面的多个隐患必须分别定位，参考依据不可改变原始报告。"""
import csv
import io
import re
import unittest

import backend.api.ai as ai
from tests import test_workflow
EDGE = "作业人员在无遮挡的屋面板上作业，周边临空处未见设置防护栏杆或安全网。"


class ChecklistRules(unittest.TestCase):
    def test_candidates_require_site_category_and_visible_evidence(self):
        refs = ai.checklist_candidates("房建施工", "EDG001", EDGE)
        self.assertEqual([ref.article for ref in refs], ["第3.2.3条", "第3.13.3条第4款第1项"])
        self.assertEqual(len(ai.checklist_candidates("市政施工", "EDG001", EDGE)), 1)
        for site, code, text in (
            ("不确定", "EDG001", EDGE), ("房建施工", "UNK", EDGE), ("房建施工", "PPE001", EDGE),
            ("房建施工", "EDG001", "未发现临边防护缺失。"),
            ("房建施工", "EDG001", "有遮挡，无法确认临边是否缺少防护。"),
        ):
            self.assertEqual(ai.checklist_candidates(site, code, text), [])


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", test_workflow.DB), "独立测试库")
class ChecklistImages(unittest.TestCase):
    def test_same_photo_has_independent_boxes_and_requirements(self):
        w = test_workflow.Workflow()
        self.addCleanup(w.doCleanups)
        w.setUp()
        base = w.model.return_value.hazards[0]
        w.model.return_value.hazards = [
            base.model_copy(update=dict(title="临边", hazard_code="EDG001", evidence=EDGE,
                                        bbox=[500, 780, 1000, 820])),
            base.model_copy(update=dict(title="安全帽", hazard_code="PPE001", evidence="工人未戴安全帽。",
                                        regulation_ids=["R011"], bbox=[0, 0, 250, 250])),
            base.model_copy(update=dict(title="待定位", hazard_code="OTH001", bbox=None)),
        ]
        task, state = w.run_task({"project_ids": [w.p]}, "worker", legacy=False)
        lid = state["projects"][0]["list_id"]
        listing = f"/rectification-lists/{lid}"
        flow = f"/rectification-flows/{lid}"
        checklist = task + "/rectification-list"
        raw = w.call("GET", checklist, "worker")["items"]
        stored = w.call("GET", task, "worker")["details"][0]["result"]["results"][0]["report"]
        self.assertEqual(stored["hazards"][0]["regulations"], [])
        shared = w.call("GET", flow, "safety")["items"]
        rows = w.call("GET", listing, "safety")["items"]
        for records in (raw, shared, rows):
            edge, helmet, missing = records[:3]
            self.assertEqual(edge["bbox_pixels"], [24, 37, 47, 39])
            self.assertEqual(edge["regulation_status"], "未匹配")
            self.assertTrue(edge["reference_only"])
            self.assertIn("GB 55034-2022", edge["regulation_basis"])
            self.assertIn("核实临空关系", edge["regulation_check"])
            self.assertEqual(helmet["bbox_pixels"], [0, 0, 11, 11])
            self.assertIn("JGJ 59-2011", helmet["regulation_basis"])
            self.assertNotIn("reference_only", helmet)
            self.assertIsNone(missing["bbox_pixels"])
            self.assertFalse(missing.get("regulation_basis"))
        self.assertEqual([r["image_index"] for r in raw[:3]], [0, 0, 0])
        self.assertTrue(all("original_path" not in r and "_report_image" not in r for r in shared))
        before = f"{flow}/items/{rows[0]['item_id']}/evidence/before"
        self.assertEqual(w.client.get(before, headers=w.headers(w.staff["safety"])).content,
                         test_workflow.image_bytes("red"))
        w.call("GET", f"{flow}/items/99999999/evidence/before", "safety", status=404)
        report = w.client.get(checklist + "?format=csv", headers=w.headers(w.staff["worker"]))
        first = next(csv.DictReader(io.StringIO(report.content.decode("utf-8-sig"))))
        self.assertEqual(first["依据状态"], "补充参考，待核实")
        self.assertIn("第3.2.3条", first["条款依据"])
        order = w.call("POST", listing + "/claim", "safety",
                       {"item_ids": [r["item_id"] for r in rows[:3]]}, 201)
        url = "/rectification-details/" + str(order["details"][0]["detail_id"])
        detail = w.call("GET", url, "safety")
        self.assertEqual(detail["bbox_pixels"], shared[0]["bbox_pixels"])
        self.assertEqual(detail["regulation_basis"], shared[0]["regulation_basis"])
        w.call("POST", url + "/feedback", "safety", status=201, data_form="已处理",
               files={"after": ("after.png", test_workflow.image_bytes("green"), "image/png")})
        review, = w.call("GET", "/rectifications?view=reviews", "contractor")
        self.assertEqual(review["bbox_pixels"], detail["bbox_pixels"])
        self.assertEqual(w.vision.call_count, 1)
