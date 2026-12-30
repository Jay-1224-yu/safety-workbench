"""整本解析和本地检索。所有写入只运行在显式指定的独立测试库。"""
import hashlib
import json
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

import backend.api.ai as ai
import backend.knowledge.knowledge_jobs as jobs
import backend.knowledge.knowledge_vectors as vectors
import main
from tests import test_workflow
from backend.knowledge.knowledge import Choices, retrieve
from backend.knowledge.knowledge_sections import SplitRequest, split_source
from tests.test_knowledge import REAL_REQUEST_FINDINGS, document, findings
from backend.platform.workflow_access import transaction

API = "/ai/knowledge"
MODEL = "bge-m3:latest"


def digest(block):
    return hashlib.sha256(block).hexdigest()


class SplitRules(unittest.TestCase):
    def test_enumerated_items_retain_parent_and_scope(self):
        text = "第二章 消防\n第八条 应检查以下内容\n（一）灭火器位置\n（二）疏散通道\n第九条 其他要求"
        rows = split_source(SplitRequest(source_text=text))
        self.assertEqual([p["article"] for p in rows],["第二章","第八条","第八条（一）","第八条（二）","第九条"])
        self.assertIn("第八条 应检查以下内容",rows[3]["parent"])
        self.assertNotIn("第八条",rows[4]["parent"])
        self.assertEqual(rows[3]["original_text"],"（二）疏散通道")

    def test_scanned_number_keeps_verbatim_source_and_parent(self):
        text = "4 配电装置\n4 ． 1 配电装置的设置\n4 ． 1.5 配电箱周围\n1 应保持整洁\n2 应便于操作\n4 ， 1 · 6 应保持畅通"
        parts = split_source(SplitRequest(source_text=text))
        self.assertEqual([r["article"] for r in parts],["4","4.1","4.1.5","4.1.6"])
        self.assertIn("4 配电装置 / 4 ． 1 配电装置的设置",parts[2]["locator"])
        self.assertTrue(parts[2]["number_review"])
        self.assertIn("4 ． 1.5 配电箱周围\n1 应保持整洁\n2 应便于操作",parts[2]["original_text"])

    def test_outline_and_cross_page_provenance(self):
        text = "前言\n第三章 防护\n第一节 安全\n3.1.1 进入现场应\n\n佩戴安全帽。\n第二十一条 审核要求。"
        rows = split_source(SplitRequest(source_text=text, page_offsets=[0, text.index("佩戴")], first_page=8))
        self.assertEqual(rows[0]["original_text"], "前言")
        item = next(r for r in rows if r["article"] == "3.1.1")
        self.assertIn("第三章 防护 / 第一节 安全", item["locator"])
        self.assertIn("第 8 至 9 页", item["locator"])
        self.assertTrue(all(r["original_text"] == text[r["start"]:r["end"]] for r in rows))
        self.assertEqual(rows[-1]["article"], "第二十一条")

    def test_split_choices_delimiters_and_overlap(self):
        text = "3.1.1 规定\n续行\n第三条 检查\n3.1.2 下一项"
        self.assertEqual(len(split_source(SplitRequest(source_text=text, method="article"))), 3)
        self.assertEqual(len(split_source(SplitRequest(source_text=text, method="paragraph"))), 4)
        fixed = split_source(SplitRequest(source_text='一'*230, method="fixed", size=100, overlap=20))
        self.assertEqual([p["start"] for p in fixed], [0, 80, 160])
        self.assertEqual(fixed[-1]["end"], 230)
        for values in (dict(method="fixed",size=100,overlap=51),dict(method="structure",overlap=1),
                       dict(page_offsets=[1]),dict(size=6001)):
            with self.assertRaises(ValidationError):
                SplitRequest(source_text=text, **values)
        long = "3.1.1 " + "工程检查。" * 1300
        rows = split_source(SplitRequest(source_text=long, size=200))
        self.assertGreater(len(rows), 30)
        self.assertTrue(all(r['article']=="3.1.1" and len(r['original_text'])<=200 for r in rows))
        self.assertEqual(len(set(r["locator"] for r in rows)),len(rows))

    def test_malformed_embedding_rejected(self):
        for bad in ([], [0,0],["a"], [float("nan")]):
            with self.assertRaises(vectors.Offline):
                vectors.normalized(bad)
        with patch.object(vectors, "local", return_value={"embeddings": []}):
            with self.assertRaises(vectors.Offline):
                vectors.embed(MODEL, ["test"])


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", os.getenv("INSPECTION_TEST_DB", "")), "需要独立测试库")
class Pipeline(unittest.TestCase):
    def setUp(self):
        self.w = test_workflow.Workflow()
        self.w.setUp()
        self.addCleanup(self.w.doCleanups)
        self.local = TestClient(main.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 19501))
        self.other = TestClient(main.app, base_url="http://127.0.0.1:6688", client=("127.0.0.1", 19502))
        self.enterContext(patch.object(jobs, "kick"))
        self.enterContext(patch.object(vectors, "available", return_value={MODEL:"a", "nomic-embed-text:latest":"b"}))
        self.encode = self.enterContext(patch.object(vectors, "embed",
            side_effect=lambda model,texts,query=False: [[1.,0.] if query or "安全帽" in t else [0.,1.] for t in texts]))
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT DATABASE() db")
            self.assertEqual(cur.fetchone()["db"],os.environ["INSPECTION_TEST_DB"])
        self.clean()
        self.addCleanup(self.clean)

    def clean(self):
        with transaction(ai.task_queue) as cur:
            cur.execute("DELETE FROM knowledge_retrieval")
            cur.execute("DELETE FROM knowledge_upload")
            cur.execute("DELETE c FROM knowledge_clause c JOIN knowledge_document d ON d.id=c.document_id "
                        "WHERE d.title LIKE %s",(self.w.prefix+'%',))
            cur.execute("DELETE FROM knowledge_document WHERE title LIKE %s",(self.w.prefix+'%',))

    def request(self, verb, url, value=None, expected=200, client=None, **kwargs):
        response=(client or self.local).request(verb, API+url, headers=self.w.ops,json=value,**kwargs)
        self.assertEqual(response.status_code,expected,response.text[:250])
        return response.json()

    def begin(self, data, filename="测试.json", client=None):
        return self.request("POST","/uploads",dict(filename=filename,size=len(data),digest=digest(data)),client=client)

    def block(self, path, data, offset=0, status=200, **kwargs):
        return self.request("PUT",path+"/chunk",params={"offset":offset,"digest":digest(data)},
                            files={"file":("part",data)},expected=status,**kwargs)

    def test_resume_duplicate_out_of_order_checksum_owner_and_cleanup(self):
        data = b'{"title":"abc"}' + b" "*jobs.CHUNK
        row = self.begin(data)
        path = "/uploads/"+row["id"]
        self.assertEqual(self.local.get(API+path).status_code,401)
        self.block(path, data[jobs.CHUNK:], jobs.CHUNK,409)
        self.block(path, data[:22],status=422)
        self.request("PUT",path+"/chunk",params={"offset":0,"digest":"a"*64},files={"file":("p",b"bad")},expected=422)
        self.block(path,data[:jobs.CHUNK])
        self.block(path,data[:jobs.CHUNK])
        self.block(path,b'0'*jobs.CHUNK,status=409)
        self.request("POST",path+"/parse",{},409)
        self.assertEqual(self.begin(data, client=self.other)["received"],jobs.CHUNK)
        self.block(path,data[jobs.CHUNK:],jobs.CHUNK,client=self.other)
        self.request("POST",path+"/parse",{})
        jobs.process_pending(ai.task_queue.connect)
        self.assertEqual(self.request("GET",path+"/result")['document']['title'],'abc')
        self.assertEqual(len(self.request("GET","/uploads")),1)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE knowledge_upload SET owner_id=owner_id+100000")
        for method in ("GET","DELETE"):
            self.request(method,path,expected=404)
        self.request("GET",path+"/result",expected=404)
        self.assertFalse(self.request("GET","/uploads"))
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE knowledge_upload SET owner_id=owner_id-100000")
        self.request("DELETE",path)
        with transaction(ai.task_queue) as cur:
            for table in ("knowledge_upload_chunk","knowledge_upload_page"):
                cur.execute("SELECT COUNT(*) n FROM "+table)
                self.assertEqual(cur.fetchone()["n"],0)

    def test_parser_recovers_committed_pages_and_rejects_invalid_whole_file(self):
        data=b"sample"
        path="/uploads/"+self.begin(data,"样本.pdf")["id"]
        self.block(path,data)
        self.request("POST",path+"/parse",{"first":3,"last":1},422)
        self.request("POST",path+"/parse",{})
        def fake_batches(file,job):
            if job['processed']==0:
                yield 2, [(1, "3.1.1 工地现场", False)]
                raise RuntimeError("模拟进程停止")
            self.assertEqual(job['processed'],1)
            yield 2, [(2,"佩戴安全帽。",True)]
        with patch.object(jobs,"batches",side_effect=fake_batches):
            jobs.process_pending(ai.task_queue.connect)
            self.assertEqual(self.request("GET",path)["state"],"failed")
            self.request("POST",path+"/parse",{})
            jobs.process_pending(ai.task_queue.connect)
        doc=self.request("GET",path+"/result")
        self.assertEqual(doc["source_text"],"3.1.1 工地现场\n\n佩戴安全帽。")
        self.assertTrue(doc["ocr"])
        parts=self.request("POST","/split",{"source_text":doc["source_text"],"page_offsets":doc['page_offsets']})
        self.assertIn("至 2 页",parts["parts"][0]["locator"])
        other="/uploads/"+self.begin(b"wrong")["id"]
        self.block(other,b"abcde")
        self.request("POST",other+"/parse",{})
        jobs.process_pending(ai.task_queue.connect)
        self.assertIn("校验失败", self.request("GET",other)["error_message"])
        self.request("GET",other+"/result",expected=409)

    def test_word_and_bad_file(self):
        from tests.knowledge_samples import docx_bytes
        for name,data,state in (("附件.docx",docx_bytes(),"ready"),
                               ("错误.json",b'{bad',"failed")):
            key="/uploads/"+self.begin(data,name)["id"]
            self.block(key,data)
            self.request("POST",key+"/parse",{})
            jobs.process_pending(ai.task_queue.connect)
            self.assertEqual(self.request("GET",key)["state"],state)
        self.request("POST","/uploads",dict(filename="bad.exe",size=10,digest="0"*64),422)

    def test_atomic_import_and_discard_after_commit(self):
        body=document(title=self.w.prefix+"分片")
        data=json.dumps(body,ensure_ascii=False).encode()
        key=self.begin(data)["id"]
        path="/uploads/"+key
        target="/documents?upload_id="+key
        self.request("POST",target,body,409)
        self.block(path,data)
        self.request("POST",path+"/parse",{})
        jobs.process_pending(ai.task_queue.connect)
        self.request("POST",target,body|{"hazard_codes":["BAD"]},422)
        self.assertEqual(self.request("GET",path)["state"],'ready')
        self.request("POST",target,body,201)
        self.request("GET",path,expected=404)
        self.request("POST",target,body,404)
        self.request("POST","/documents",body,409)
        with transaction(ai.task_queue) as cur:
            for table in ("knowledge_upload_chunk","knowledge_upload_page"):
                cur.execute("SELECT COUNT(*) n FROM "+table)
                self.assertEqual(cur.fetchone()["n"],0)

    def add(self,**opts):
        return self.request("POST","/documents",document(title=self.w.prefix+"资料", **opts),201)["id"]

    def test_retrieval_settings_privacy_cache_and_downgrade(self):
        visible=self.add(project_id=self.w.p,org_id=self.w.org)
        self.add(project_id=self.w.q)
        self.add(verified=False)
        self.add(effective_to="2026-01-02")
        config=dict(method="hybrid",model=MODEL,revision=0,citation_model="deepseek-flash")
        self.request("PUT","/retrieval",config)
        self.request("PUT","/retrieval",config,409)
        self.request("PUT","/retrieval",config|{"model":"invented"},422)
        query=dict(query="头顶无防护",site="房建施工",hazard_code="PPE001",method="vector",model=MODEL)
        self.assertFalse(self.request("POST","/search",query)["candidates"])
        query.update(project_id=self.w.p,org_id=self.w.org)
        trace=self.request("POST","/search",query)
        self.assertEqual({c["document_id"] for c in trace["candidates"]},{visible})
        count=self.encode.call_count
        self.request("POST","/search",query)
        self.assertEqual(self.encode.call_count,count+1)
        self.request("POST","/search",query|{"model":"nomic-embed-text:latest"})
        self.assertEqual(self.encode.call_count,count+3)
        self.assertEqual(self.request("GET","/retrieval")["model"], MODEL)
        self.assertFalse(self.request("POST","/search",query|{"method":"keyword"})["candidates"])
        with patch.object(vectors,"available",side_effect=vectors.Offline("服务离线。")):
            vector=self.request("POST","/search",query)
            self.assertFalse(vector["candidates"])
            self.assertIn("离线",vector["warning"])
            mixed=retrieve(ai.task_queue.connect,"房建施工","PPE001","安全帽",self.w.p,organization_id=self.w.org)
            self.assertTrue(mixed.candidates)
            self.assertIn("关键词", mixed.warning)
        self.request("PATCH","/documents/"+str(visible),{"enabled":False})
        self.assertFalse(self.request("POST","/search",query)["candidates"])

    def test_inspection_uses_global_retrieval_and_independent_citation_model(self):
        self.add()
        self.request("PUT","/retrieval",dict(method="hybrid",model=MODEL,revision=0,citation_model="deepseek-flash"))
        def response(urls,prompt,schema,**kwargs):
            if schema==ai.Findings:
                self.assertEqual(kwargs["model"],"qwen3.8-flash")
                return findings()
            self.assertEqual(kwargs["model"],"deepseek-flash")
            candidate=json.loads(prompt[len(ai.RAG_SELECTOR_PROMPT):])[0]['candidates'][0]
            return Choices(selections=[{"hazard_index":0,"citations":[{"chunk_id":candidate["chunk_id"],"article":candidate["article"]}]}])
        with patch.object(ai,"request_vision",side_effect=response):
            result=REAL_REQUEST_FINDINGS("fake",model="qwen3.8-flash")
        trace=result.hazards[0].knowledge
        self.assertIn("RRF",trace.algorithm)
        self.assertTrue(trace.selected_ids)
        self.assertEqual(trace.citation_model,"deepseek-flash")
