"""知识库只写独立测试库，识别、引用选择和整改复核均使用模拟模型。"""

import csv
import io
import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pymysql
from fastapi.testclient import TestClient
from pydantic import ValidationError

import backend.api.ai as ai
import main
from tests import test_workflow
from tests.knowledge_samples import docx_bytes, pdf_bytes, routing_documents
from backend.knowledge.knowledge import Citation, Choices, Chunk, Document, Trace, prepare_document, ranked, retrieve, validate_choices
from backend.knowledge.knowledge_install import DATA_DIR, verified_supplements
from backend.equipment.media_quality import FrameQuality
from backend.platform.workflow_access import transaction

ENDPOINT = "/ai/knowledge/documents"
ORIGINAL = "3.1.1 进入施工现场应正确佩戴安全帽。\n3.1.2 安全帽应系好下颏带。"


def document(**changes):
    value = dict(kind="national_standard", title="测试用安全标准", standard_code="TEST-2026",
                 version="测试版本", source_url="https://standards.example.test/original", source_text=ORIGINAL,
                 effective_from="2026-01-01", site_types=["房建施工"], verified=True,
                 hazard_codes=["PPE001", "PPE002"], verify="核实人员处于施工现场，检查安全帽佩戴状态。")
    return value | changes


def chunk(key="K1", text="进入施工现场应正确佩戴安全帽。", **changes):
    return Chunk(chunk_id=key, document_id=1, kind="国家标准", name="测试标准", standard_code="TEST-1",
                 version="测试版本", article="3.1.1", original_text=text,
                 source_url="https://standards.example.test/original", source_locator="第2页",
                 source_sha256="a" * 64, verify="现场核实适用条件", **changes)


def findings(code="PPE001", evidence="工人未戴安全帽。"):
    return ai.Findings(site_type="房建施工", scene="施工现场", visibility="clear", review_notes=[], hazards=[
        ai.ObservedHazard(hazard_code=code, title="安全帽缺失", severity="中", confidence=0.9,
                          location="画面左侧", evidence=evidence, consequence="存在头部受伤风险。",
                          recommendation="核实并佩戴安全帽。", bbox=[0, 0, 500, 500])])


class KnowledgeRules(unittest.TestCase):
    def test_clause_slicing_preserves_original_and_checks_category(self):
        clauses, fingerprint = prepare_document(Document(**document()), ai.CATEGORIES)
        self.assertEqual([c.article for c in clauses], ["3.1.1", "3.1.2"])
        self.assertTrue(all(c.original_text in ORIGINAL for c in clauses))
        self.assertEqual(len(fingerprint), 64)
        for changes in ({"hazard_codes": ["invented"]}, {"source_text": "没有独立条号"}):
            with self.assertRaises(ValueError):
                prepare_document(Document(**document(**changes)), ai.CATEGORIES)
        invented = [{"article": "99.99.99", "original_text": "编造条文", "locator": "第2页",
                     "hazard_codes": ["PPE001"], "verify": "现场核实"}]
        with self.assertRaises(ValueError):
            prepare_document(Document(**document(clauses=invented)), ai.CATEGORIES)

    def test_private_and_local_documents_require_scope_and_safe_sources(self):
        for changes in ({"kind": "case"}, {"kind": "checklist"}, {"kind": "local_standard"},
                        {"source_url": "javascript:alert(1)"}, {"source_url": "file:///secret"},
                        {"effective_to": "2025-01-01"}, {"site_types": ["未知"]}):
            with self.assertRaises(ValidationError):
                Document(**document(**changes))

    def test_bm25_limits_top_k_and_excludes_zero_matches(self):
        values = [chunk(f"K{i}") for i in range(12)] + [chunk("K99", "基坑排水设备维护要求")]
        selected = ranked(values, "安全帽佩戴", 100)
        self.assertEqual(len(selected), 8)
        self.assertNotIn("K99", [c.chunk_id for c in selected])
        self.assertEqual(ranked(values, "毫无关联词汇", 5), [])

    def test_rejected_id_and_wrong_article_downgrade_without_exposing_false_reference(self):
        for citations in ([Citation(chunk_id="K999", article="第99条")],
                          [Citation(chunk_id="K1", article="第99条")]):
            trace = Trace(candidates=[chunk()])
            self.assertEqual(validate_choices(trace, citations), [])
            self.assertEqual(trace.status, "待核实")
            self.assertEqual(len(trace.rejected_ids), 1)
        trace = Trace(candidates=[chunk()])
        valid = Citation(chunk_id="K1", article="3.1.1")
        self.assertEqual(len(validate_choices(trace, [valid, valid])), 1)
        self.assertEqual(trace.selected_ids, ["K1"])

    def test_provider_failure_empty_and_cross_hazard_reference_are_reviewable(self):
        trace = Trace(status="已检索", candidates=[chunk()])
        bad = Choices(selections=[{"hazard_index": 0, "citations": [{"chunk_id": "K2", "article": "3.1.1"}]}])
        for response in (bad, Choices(selections=[]), ai.AnalysisError(504, "模拟超时")):
            with patch.object(ai, "retrieve", return_value=trace.model_copy(deep=True)), \
                    patch.object(ai, "request_vision", side_effect=[findings(), response]):
                raw = ai.request_findings("mock-image", model="deepseek-flash")
            result = ai.assess_hazard("房建施工", raw.hazards[0], 48, 48)
            self.assertEqual(result.regulation_status, "待核实")
            self.assertEqual(result.regulations, [])
            self.assertEqual(len(result.knowledge.candidates), 1)
            self.assertTrue(result.review_required)
        with patch.object(ai, "retrieve", return_value=Trace()), patch.object(ai, "request_vision", return_value=findings()) as model:
            result = ai.request_findings("mock-image")
            self.assertEqual(result.hazards[0].knowledge.status, "待核实")
            model.assert_called_once()

    def test_database_failure_and_project_context_reset(self):
        def failed():
            raise pymysql.OperationalError(2003, "模拟数据库断线")
        trace = retrieve(failed, "房建施工", "PPE001", "安全帽")
        self.assertEqual(trace.status, "待核实")
        with patch.object(ai, "_build_equipment_report", side_effect=lambda *a, **kw: ai.KNOWLEDGE_PROJECT.get()):
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(lambda p: ai.build_equipment_report("e", p), ["project-a", "project-b"])),
                                 ["project-a", "project-b"])
        self.assertIsNone(ai.KNOWLEDGE_PROJECT.get())

    def test_demo_checklist_and_synthetic_context_examples(self):
        sample = Path(__file__).resolve().parents[1] / "demo/assets/checklist.json"
        doc = Document.model_validate_json(sample.read_bytes())
        clauses, _ = prepare_document(doc, ai.CATEGORIES)
        self.assertEqual(len(clauses), 3)
        self.assertEqual(doc.project_id, "DEMO-A")
        self.assertTrue(all(c.locator and c.verify for c in clauses))
        self.assertEqual(len({prepare_document(d, ai.CATEGORIES)[1] for d in routing_documents()}), 9)
        with self.assertRaises(ValueError):
            prepare_document(doc.model_copy(update={"source_text":"未包含原文"}), ai.CATEGORIES)

    @unittest.skipUnless(os.getenv("TEST_PRIVATE_STANDARDS") == "1", "需另行提供非公开的规范资料")
    def test_bundled_official_excerpts_have_traceable_sources(self):
        files = sorted(DATA_DIR.glob("*.json"))
        self.assertEqual(len(files), 4)
        total = 0
        for path in files:
            body = Document.model_validate_json(path.read_text(encoding="utf-8"))
            clauses, _ = prepare_document(body, ai.CATEGORIES)
            total += len(clauses)
            self.assertTrue(body.verified)
            self.assertTrue(all(c.locator and c.verify for c in clauses))
        self.assertEqual(total, 48)

    def test_major_hazard_clause_requires_retrieved_original(self):
        hazard = findings("LFT002", "塔吊主弦杆出现可见裂纹。").hazards[0]
        hazard.major_id = "M05"
        hazard.severity = "高"
        hazard.knowledge = Trace()
        result = ai.assess_hazard("房建施工", hazard, 48, 48)
        self.assertIsNone(result.major_hazard_basis)
        self.assertEqual(result.major_hazard_status, "待核实")
        candidate = chunk().model_copy(update={"name": "房屋市政工程生产安全重大事故隐患判定标准（2024版）",
                                             "article": "第八条第（五）项"})
        hazard.knowledge = Trace(status="已检索", candidates=[candidate], selected_ids=[candidate.chunk_id])
        result = ai.assess_hazard("房建施工", hazard, 48, 48)
        self.assertIn(candidate.original_text, result.major_hazard_basis)

    @unittest.skipUnless(os.getenv("TEST_PRIVATE_STANDARDS") == "1", "需另行提供非公开的补充资料")
    def test_verified_supplement_manifest_and_mapped_categories(self):
        supplements = verified_supplements(ai.CATEGORIES)
        self.assertEqual((len(supplements), sum(row[2] for row in supplements)), (10, 16))
        docs = [Document.model_validate_json(p.read_bytes()) for p in DATA_DIR.glob("*.json")]
        docs.extend(row[0] for row in supplements)
        mapped = {code for doc in docs if not doc.city for clause in doc.clauses for code in clause.hazard_codes}
        self.assertEqual(set(ai.CATEGORIES) - mapped, {"OTH001"})


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", os.getenv("INSPECTION_TEST_DB", "")), "需要独立测试库")
class KnowledgeWorkflow(unittest.TestCase):
    def setUp(self):
        self.w = test_workflow.Workflow()
        self.addCleanup(self.w.doCleanups)
        self.w.setUp()
        self.enterContext(patch.object(ai.QualityGate, "inspect", return_value=(FrameQuality(
            brightness=128, sharpness=100, dark_fraction=0, bright_fraction=0, flat_fraction=0), None)))
        self.local = self.enterContext(TestClient(main.app, base_url="http://localhost", client=("127.0.0.1", 19001)))
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='模拟知识库项目甲',city='测试市',district='甲区' WHERE project_id=%s", (self.w.p,))
            cur.execute("UPDATE project SET project_name='模拟知识库项目乙',city='测试市',district='乙区' WHERE project_id=%s", (self.w.q,))
            cur.execute("SELECT org_id FROM workflow_user WHERE id=%s", (self.w.staff["worker"]["user_id"],))
            self.org_id = cur.fetchone()["org_id"]
        self.addCleanup(self.remove_documents)

    def remove_documents(self):
        with transaction(ai.task_queue) as cur:
            cur.execute("DELETE c FROM knowledge_clause c JOIN knowledge_document d ON d.id=c.document_id "
                        "WHERE d.title LIKE %s OR d.project_id IN %s", (self.w.prefix + "%", (self.w.p, self.w.q)))
            cur.execute("DELETE FROM knowledge_document WHERE title LIKE %s OR project_id IN %s",
                        (self.w.prefix + "%", (self.w.p, self.w.q)))

    def import_doc(self, status=201, **changes):
        body = document(title=self.w.prefix + "测试标准", **changes)
        response = self.local.post(ENDPOINT, headers=self.w.ops, json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_import_permissions_atomicity_duplicate_and_availability(self):
        self.assertEqual(self.local.get(ENDPOINT).status_code, 401)
        self.assertEqual(self.w.client.get(ENDPOINT, headers=self.w.ops).status_code, 403)
        for actor in (self.w.staff["worker"], self.w.staff["safety"], self.w.owner):
            self.assertEqual(self.local.get(ENDPOINT, headers=self.w.headers(actor)).status_code, 403)
            self.assertEqual(self.local.post(ENDPOINT, headers=self.w.headers(actor), json=document()).status_code, 403)
        record = self.import_doc()
        self.import_doc(status=409)
        invalid = [{"article": "3.1.1", "original_text": ORIGINAL.splitlines()[0], "locator": "第1页",
                    "hazard_codes": ["PPE001"], "verify": "现场核实"},
                   {"article": "3.1.2", "original_text": "编造条文", "locator": "第1页",
                    "hazard_codes": ["PPE001"], "verify": "现场核实"}]
        self.import_doc(status=422, clauses=invalid)
        records = self.local.get(ENDPOINT, headers=self.w.ops).json()
        self.assertEqual(len([r for r in records if r["title"].startswith(self.w.prefix)]), 1)
        base = ENDPOINT + "/" + str(record["id"])
        for enabled in (False, False, True):
            self.assertEqual(self.local.patch(base, headers=self.w.ops, json={"enabled": enabled}).status_code, 200)
        self.assertEqual(self.local.patch(ENDPOINT + "/999999999", headers=self.w.ops, json={"enabled": False}).status_code, 404)

    def test_read_document_exposes_stored_clauses_source_and_current_scope(self):
        record = self.import_doc(project_id=self.w.p)
        url = ENDPOINT + "/" + str(record["id"])
        self.assertEqual(self.local.get(url).status_code, 401)
        self.assertEqual(self.w.client.get(url, headers=self.w.ops).status_code, 403)
        for actor in (self.w.staff["worker"], self.w.staff["safety"], self.w.owner):
            self.assertEqual(self.local.get(url, headers=self.w.headers(actor)).status_code, 403)
        response = self.local.get(url, headers=self.w.ops)
        self.assertEqual(response.status_code, 200, response.text)
        content = response.json()
        self.assertEqual(content["source_text"], ORIGINAL)
        self.assertEqual(content["site_types"], ["房建施工"])
        self.assertEqual(content["clause_count"], 2)
        self.assertEqual([c["article"] for c in content["clauses"]], ["3.1.1", "3.1.2"])
        self.assertEqual(content["clauses"][0]["hazard_codes"], ["PPE001", "PPE002"])
        self.assertTrue(all(c["chunk_id"].startswith("K") and c["locator"] and c["verify"] for c in content["clauses"]))
        self.assertIn(content["clauses"][0]["original_text"], ORIGINAL)
        self.assertNotIn("created_by", content)
        self.assertNotIn("import_sha256", content)
        self.local.patch(url, headers=self.w.ops, json={"enabled": False})
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='知识库查看项目改名' WHERE project_id=%s", (self.w.p,))
        content = self.local.get(url, headers=self.w.ops).json()
        self.assertFalse(content["enabled"])
        self.assertEqual(content["project_name"], "知识库查看项目改名")
        self.assertEqual(content["source_text"], ORIGINAL)
        missing = self.local.get(ENDPOINT + "/999999999", headers=self.w.ops)
        self.assertEqual(missing.status_code, 404)

    def test_scope_effective_dates_verification_and_cases(self):
        common = self.import_doc()
        local = self.import_doc(kind="local_standard", city="测试市", district="甲区")
        private = self.import_doc(kind="checklist", project_id=self.w.p)
        case = self.import_doc(kind="case", project_id=self.w.p)
        for changes in ({"verified": False, "version": "未核验版本"}, {"effective_to": "2026-02-01"}, {"effective_from": "2099-01-01"}):
            self.import_doc(**changes)
        for project, expected in ((self.w.p, {common["id"], local["id"], private["id"], case["id"]}),
                                  (self.w.q, {common["id"]}), (None, {common["id"]})):
            trace = retrieve(ai.task_queue.connect, "房建施工", "PPE001", "安全帽佩戴", project, top_k=8)
            self.assertEqual({c.document_id for c in trace.candidates}, expected)
        self.assertEqual(retrieve(ai.task_queue.connect, "市政施工", "PPE001", "安全帽", self.w.p).candidates, [])
        self.assertEqual(retrieve(ai.task_queue.connect, "房建施工", "PIT001", "安全帽", self.w.p).candidates, [])
        self.local.patch(ENDPOINT + "/" + str(common["id"]), headers=self.w.ops, json={"enabled": False})
        self.assertEqual(retrieve(ai.task_queue.connect, "房建施工", "PPE001", "安全帽", self.w.q).candidates, [])

    def test_library_places_laws_and_standards_before_cases(self):
        common = self.import_doc()
        standard = self.import_doc(kind="industry_standard")
        law = self.import_doc(kind="law")
        case = self.import_doc(kind="case", project_id=self.w.p)
        records = self.local.get(ENDPOINT, headers=self.w.ops).json()
        selected = [record["id"] for record in records
                    if record["id"] in {common["id"], standard["id"], law["id"], case["id"]}]
        self.assertEqual(selected, [law["id"], standard["id"], common["id"], case["id"]])

    def test_library_verification_search_and_state(self):
        record = self.import_doc(verified=False)
        self.import_doc(status=409, verified=True)
        url = ENDPOINT + "/" + str(record["id"])
        def search(q):
            r = self.local.get(ENDPOINT, params={"q": q}, headers=self.w.ops)
            self.assertEqual(r.status_code, 200, r.text)
            return [item for item in r.json() if item["id"] == record["id"]]
        for term in ("安全帽", "3.1.2", "未戴安全帽", "ppe001", self.w.prefix, "国家标准"):
            self.assertEqual(search(term)[0]["status"], "原文待核验")
        self.assertFalse(search("完全不匹配"))
        self.local.patch(url, headers=self.w.ops, json={"enabled": False})
        data = {"source_sha256": record["source_sha256"], "confirmed": True}
        for changes, code in (({"confirmed": False}, 422), ({"source_sha256": "0" * 64}, 409), ({}, 200), ({}, 409)):
            r = self.local.post(url + "/verify", headers=self.w.ops, json=data | changes)
            self.assertEqual(r.status_code, code, r.text)
        entry = search("安全帽")[0]
        self.assertEqual(entry["status"], "已停用")
        self.assertTrue(entry["verified_by_name"] and entry["verified_at"])
        self.local.patch(url, headers=self.w.ops, json={"enabled": True})
        self.assertEqual(search("安全帽")[0]["status"], "可检索")
        for changes, label in (({"effective_to":"2026-02-01"}, "已过期"), ({"effective_from":"2099-01-01"}, "未生效")):
            self.assertEqual(self.import_doc(**changes)["status"], label)

    def test_word_pdf_preview_and_errors(self):
        def preview(name, data, params=None):
            return self.local.post("/ai/knowledge/parse", files={"file":(name, data)}, params=params, headers=self.w.ops)
        response = preview("文件.docx", docx_bytes())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("第一条", response.json()["source_text"])
        for name in ("fake.docx", "bad.pdf", "not.doc"):
            self.assertEqual(preview(name,b"broken").status_code,422)
        pdf = pdf_bytes()
        self.assertEqual(preview("f.pdf",pdf,{"first":99}).status_code,422)
        with patch("backend.knowledge.knowledge_files.scan_pdf",return_value=["模拟测试 3.2.1 原文"]):
            response=preview("f.pdf",pdf,{"first":6,"last":6})
            self.assertEqual(response.status_code,200,response.text)
            self.assertTrue(response.json()["ocr"])
        self.assertEqual(self.local.get("/ai/knowledge/scopes",headers=self.w.ops).status_code,200)

    def test_specific_evidence_required_before_returning_conditional_supplements(self):
        for doc in routing_documents():
            body = doc.model_dump(mode="json")
            body["title"] = self.w.prefix + body["title"]
            res = self.local.post(ENDPOINT, headers=self.w.ops, json=body)
            self.assertEqual(res.status_code, 201, res.text)
        examples = [
            ("市政施工", "PPE004", "公路养护人员未穿安全标志服", "工地人员未穿反光衣"),
            ("市政施工", "TRF001", "开放交通道路人车混行", "封闭工地内部道路人车混行"),
            ("市政施工", "TRF002", "公共道路临时停车阻碍交通", "施工车辆在工地内部道路停放"),
            ("房建施工", "FIR003", "电焊现场有易燃物", "动火作业类型无法确认"),
            ("房建施工", "PIT005", "深基坑上下通道未见扶梯", "基坑上下通道不明确"),
            ("房建施工", "CIV005", "城市市区内施工围挡有缺口", "市区外施工围挡有缺口"),
        ]
        for site, code, positive, negative in examples:
            with self.subTest(code=code):
                query = ai.CATEGORIES[code][2] + " " + positive
                for evidence, expected in ((positive, True), (negative, False)):
                    trace = retrieve(ai.task_queue.connect, site, code, query, self.w.p, evidence=evidence)
                    self.assertEqual(any(c.name.startswith(self.w.prefix) for c in trace.candidates), expected)
        for code, text in [("ELE003", "配电箱通道堆物"), ("SCA004", "脚手架变形"), ("FIR002", "消火栓受阻")]:
            trace = retrieve(ai.task_queue.connect, "房建施工", code, text, self.w.p)
            self.assertTrue(any(c.name.startswith(self.w.prefix) for c in trace.candidates), code)
        self.assertFalse(retrieve(ai.task_queue.connect, "房建施工", "OTH001", "配电箱", self.w.p).candidates)

    def test_org_restricted_checklist_follows_inspection_origin(self):
        self.import_doc(kind="checklist", project_id=self.w.p, org_id=self.org_id)
        own = retrieve(ai.task_queue.connect, "房建施工", "PPE001", "安全帽佩戴", self.w.p,
                       organization_id=self.org_id)
        self.assertEqual(len(own.candidates), 2)
        for org_id in (None, self.org_id + 999999):
            self.assertEqual(retrieve(ai.task_queue.connect, "房建施工", "PPE001", "安全帽佩戴", self.w.p,
                                     organization_id=org_id).candidates, [])
        for actor, expected in (("worker", True), (self.w.admin, False)):
            with patch.object(ai, "request_findings", REAL_REQUEST_FINDINGS), \
                    patch.object(ai, "request_vision", side_effect=self.model_reply):
                task, state = self.w.run_task({"equipment_id": "same", "project_id": self.w.p}, actor, legacy=False)
            self.assertEqual(state["fail_count"], 0)
            stored = self.w.call("GET", task, actor)["details"][0]["result"]["results"][0]["report"]["hazards"][0]
            self.assertEqual(bool(stored["knowledge"]["candidates"]), expected)

    def test_real_retrieval_prompt_and_trace_survive_list_order_review_and_export(self):
        # Workflow 的 request_findings 模拟在这里恢复为真实两阶段适配器。
        with patch.object(ai, "request_findings", REAL_REQUEST_FINDINGS), \
                patch.object(ai, "request_vision", side_effect=self.model_reply):
            self.import_doc()
            self.import_doc(kind="case", project_id=self.w.p)
            task, state = self.w.run_task({"equipment_id": "same", "project_id": self.w.p}, "worker", legacy=False)
        stored = self.w.call("GET", task, "worker")["details"][0]["result"]["results"][0]["report"]["hazards"][0]
        self.assertEqual(stored["knowledge"]["status"], "已检索")
        self.assertTrue(stored["regulations"][0]["original_text"])
        self.assertIn("原文", stored["case_ref"])
        lid = state["projects"][0]["list_id"]
        listing, flow = f"/rectification-lists/{lid}", f"/rectification-flows/{lid}"
        raw = self.w.call("GET", task + "/rectification-list", "worker")["items"][0]
        official = self.w.call("GET", listing, "safety")["items"][0]
        shared = self.w.call("GET", flow, "safety")["items"][0]
        for item in (raw, official, shared):
            self.assertEqual(item["knowledge"], stored["knowledge"])
            self.assertIn("安全帽", item["regulation_quotes"])
            self.assertIn("standards.example.test", item["regulation_sources"])
            self.assertIn("原文", item["case_ref"])
        export = self.w.client.get(task + "/rectification-list?format=csv", headers=self.w.headers(self.w.staff["worker"]))
        row = next(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
        self.assertIn("安全帽", row["条款原文"])
        self.assertIn("SHA256", row["依据出处与版本"])
        self.assertTrue(row["检索候选编号"])
        order = self.w.call("POST", listing + "/claim", "safety", {"item_ids": [official["item_id"]]}, 201)
        url = "/rectification-details/" + str(order["details"][0]["detail_id"])
        detail_id = order["details"][0]["detail_id"]
        self.assertEqual(self.w.call("GET", url, "safety")["knowledge"], stored["knowledge"])
        self.w.call("POST", url + "/feedback", "safety", status=201, data_form="已处理",
                    files={"after": ("after.png", test_workflow.image_bytes("green"), "image/png")})
        review, = self.w.call("GET", "/rectifications?view=reviews", "contractor")
        self.assertEqual(review["knowledge"], stored["knowledge"])
        self.assertEqual(self.local.post("/ai/knowledge/closed-cases/import", headers=self.w.ops,
                         json={"detail_ids": [detail_id]}).status_code, 409)
        self.w.call("POST", url + "/approve", "contractor", {"feedback_id": review["feedback_id"],
                    "node": "contractor", "approved": True, "opinion": "现场核实安全帽佩戴符合要求。"})
        candidates = self.local.get("/ai/knowledge/closed-cases", headers=self.w.ops)
        self.assertEqual(candidates.status_code, 200, candidates.text)
        self.assertNotIn(detail_id, [c["id"] for c in candidates.json()])
        imported = self.local.post("/ai/knowledge/closed-cases/import", headers=self.w.ops,
                                   json={"detail_ids": [detail_id]})
        self.assertEqual(imported.status_code, 409, imported.text)
        cases = self.local.get(ENDPOINT, params={"q": f"RECT-{detail_id}"}, headers=self.w.ops).json()
        self.assertEqual(sum(c["standard_code"] == f"RECT-{detail_id}" and c["archived"] for c in cases), 1)
        snapshot = retrieve(ai.task_queue.connect, "房建施工", "PPE001", "安全帽佩戴", self.w.p,
                            top_k=8, organization_id=self.org_id)
        self.assertTrue(any(c.standard_code == f"RECT-{detail_id}" for c in snapshot.candidates))
        public = retrieve(ai.task_queue.connect, "房建施工", "PPE001", "安全帽佩戴", self.w.p, top_k=8)
        self.assertFalse(any(c.standard_code == f"RECT-{detail_id}" for c in public.candidates))
        archive = next(c for c in cases if c["standard_code"] == f"RECT-{detail_id}")
        archive_url = ENDPOINT + "/" + str(archive["id"])
        archived = self.local.get(archive_url, headers=self.w.ops).json()["source_text"]
        self.assertIn("建工单位负责人审核意见：现场核实安全帽佩戴符合要求。", archived)
        self.assertNotIn("contractor", archived)
        self.assertIn("整改要求：提交整改说明和整改后的现场照片。", archived)
        for pid, org in ((self.w.q, self.org_id), (self.w.p, self.org_id + 999999)):
            results = retrieve(ai.task_queue.connect, "房建施工", "PPE001", "安全帽", pid, organization_id=org)
            self.assertNotIn(archive["id"], [c.document_id for c in results.candidates])
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE rectification_list SET deleted_at=NOW(3) WHERE id=%s", (lid,))
        try:
            self.assertEqual(self.local.get(archive_url, headers=self.w.ops).status_code, 404)
            self.assertNotIn(archive["id"], [r["id"] for r in self.local.get(ENDPOINT, headers=self.w.ops).json()])
            hidden = retrieve(ai.task_queue.connect, "房建施工", "PPE001", "安全帽", self.w.p, organization_id=self.org_id)
            self.assertNotIn(archive["id"], [c.document_id for c in hidden.candidates])
        finally:
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE rectification_list SET deleted_at=NULL WHERE id=%s", (lid,))
        self.assertEqual(self.local.get(archive_url, headers=self.w.ops).status_code, 200)
        # 停用或项目改名后，原引用快照仍可复核，项目显示使用当前名称。
        for entry in self.local.get(ENDPOINT, headers=self.w.ops).json():
            self.local.patch(ENDPOINT + "/" + str(entry["id"]), headers=self.w.ops, json={"enabled": False})
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='知识库项目改名' WHERE project_id=%s", (self.w.p,))
        detail = self.w.call("GET", url, "safety")
        self.assertEqual(detail["knowledge"], stored["knowledge"])
        self.assertEqual(detail["project_name"], "知识库项目改名")
        self.w.call("GET", url, "manager", status=403)

    def test_no_match_and_fabricated_clause_persist_as_pending(self):
        def reply(urls, prompt, response_type, **kwargs):
            if response_type is ai.Findings:
                return findings()
            return Choices(selections=[{"hazard_index": 0, "citations": [
                {"chunk_id": "K999999999", "article": "编造的第99条"}]}])
        for has_source in (False, True):
            if has_source:
                self.import_doc()
            with patch.object(ai, "request_findings", REAL_REQUEST_FINDINGS), patch.object(ai, "request_vision", side_effect=reply):
                task, state = self.w.run_task({"equipment_id": "same", "project_id": self.w.p}, "worker", legacy=False)
            self.assertEqual(state["fail_count"], 0)
            stored = self.w.call("GET", task, "worker")["details"][0]["result"]["results"][0]["report"]["hazards"][0]
            self.assertEqual(stored["regulation_status"], "待核实")
            self.assertEqual(stored["regulations"], [])
            lid = state["projects"][0]["list_id"]
            row = self.w.call("GET", f"/rectification-lists/{lid}", "safety")["items"][0]
            self.assertEqual(row["regulation_status"], "待核实")
            self.assertNotIn("编造的第99条", row.get("regulation_basis", ""))
            self.assertEqual(bool(row["knowledge"]["rejected_ids"]), has_source)

    def model_reply(self, urls, prompt, response_type, **kwargs):
        if response_type is ai.Findings:
            self.assertNotIn("R011|", prompt)
            return findings()
        self.assertIs(response_type, Choices)
        inputs = json.loads(prompt[len(ai.RAG_SELECTOR_PROMPT):])
        self.assertFalse(urls)
        return Choices(selections=[{"hazard_index": h["hazard_index"], "citations": [
            {"chunk_id": c["chunk_id"], "article": c["article"]} for c in h["candidates"]]} for h in inputs])


REAL_REQUEST_FINDINGS = ai.request_findings
