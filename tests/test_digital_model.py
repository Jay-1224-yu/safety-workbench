"""DeepSeek 数字员工集成，业务写入仅在独立测试库，模型全部模拟。"""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
import re
import time
import unittest

import backend.api.ai as ai
import backend.digital.digital_model as digital_model
from backend.digital.digital_model import Analysis
from tests import test_digital_employee as digital_tests
from tests.test_digital_employee import BASE, seed_work
from tests.test_draft_agents import counts
from tests import test_workflow as flow
from backend.platform.workflow_access import transaction


@unittest.skipUnless(re.fullmatch('inspection_test_[a-z0-9_]+', flow.DB),'需要独立测试库')
class DigitalModel(unittest.TestCase):
    setUp = digital_tests.Digital.setUp

    def run_role(self, code, params=None, supersedes=None):
        payload=dict(code=code,input=params or {},use_model=True)
        if supersedes: payload['supersedes']=supersedes
        return self.w.call('POST',BASE+'/run',data=payload)

    def model_reply(self, urls, prompt, response_type, **kwargs):
        self.assertEqual(urls,[])
        self.assertIs(response_type,Analysis)
        self.assertEqual(kwargs['model'],'deepseek-flash')
        self.assertEqual(kwargs['max_tokens'],1600)
        kwargs['usage'].update(total_tokens=120,prompt_tokens=90,completion_tokens=30)
        return Analysis(paragraphs=[{'source':1,'text':'请根据原始依据核对现场情况，并由有权人员确认后续安排。'}])

    def test_all_roles_use_deepseek_and_keep_business_facts(self):
        w=self.w
        seed_work(w)
        before=counts()
        w.vision.reset_mock()
        w.vision.side_effect=self.model_reply
        for code in ('DE-01','DE-02','DE-03','DE-04','DE-05','DE-06','DE-07'):
            params={'project_id':w.p} if code!='DE-01' else {}
            if code=='DE-05':params.update(category='ELE001',staff=[dict(user_id=w.staff['safety']['user_id'],trade='电工',area='东侧')])
            if code=='DE-07':params['question']='安全帽怎么戴？'
            first=self.run_role(code,params)
            self.assertEqual(first['result']['model']['status'],'completed')
            paragraph = first["result"]["analysis"][0]
            self.assertTrue(paragraph["source_label"])
            if code in ("DE-02", "DE-03", "DE-04"):
                self.assertIn("滨江一期工程", paragraph["source_label"])
                self.assertIn("工单 #", paragraph["source_label"])
                self.assertIn("明细 #", paragraph["source_label"])
            self.assertEqual(first['tokens'],120)
            self.assertEqual(first['steps'][-1]['tool'],'deepseek_analysis')
            self.assertLessEqual(len(first['steps']),3)
            self.assertNotIn('DeepSeek 补充建议',first['output'])
            self.assertEqual(first['output'].count(paragraph['text']),1, code)
            self.assertIn(1,[n for b in first["result"]["final"] for n in b["sources"]])
            self.assertNotIn(paragraph['text'],first['original'])
            if code == "DE-04":
                self.assertEqual(first["output"].count("工单 #"),2)
                self.assertEqual(first["output"].count("截止时间为"),2)
                self.assertEqual(first['original'].count("明细 #"),3)
            if code == "DE-02":
                self.assertEqual(first["output"].count("明细 #"),1)
                self.assertNotIn("95%", first["output"])
                self.assertIn("95%", first["original"])
            calls=w.vision.call_count
            self.assertEqual(self.run_role(code,params)['run_id'],first['run_id'])
            self.assertEqual(w.vision.call_count,calls)
            prompt=w.vision.call_args.args[1]
            for sensitive in ('滨江一期工程','李工',w.p,'demo.png','access_token','明细 #','工单 #','候选人 #'):
                self.assertNotIn(sensitive,prompt)
        self.assertEqual(w.vision.call_count,7)
        self.assertEqual(before,counts())

    def test_failures_invalid_answers_and_explicit_retry(self):
        w=self.w
        seed_work(w)
        before=counts()
        for n, failure in enumerate((ai.AnalysisError(429,'限流'),ai.AnalysisError(504,'超时'),
                                    {'paragraphs':[{'source':999,'text':'请核实。'}]},
                                    {'paragraphs':[{'source':1,'text':'现场共有999项隐患。'}]},
                                    {'paragraphs':[{'source':1,'text':'已发送通知。'}]}),1):
            w.vision.side_effect=failure if isinstance(failure,Exception) else None
            w.vision.return_value=failure
            params=dict(top=n)
            row=self.run_role('DE-01',params)
            self.assertIn(row['result']['model']['status'],('unavailable','invalid'))
            self.assertFalse(row['result'].get('analysis'))
            self.assertTrue(row['result']['items'])
            w.vision.side_effect=self.model_reply
            fixed=self.run_role('DE-01',params,row['run_id'])
            self.assertEqual(fixed['result']['model']['status'],'completed')
            self.assertNotEqual(fixed['run_id'],row['run_id'])
            self.assertEqual(self.run_role('DE-01', params)['run_id'], fixed['run_id'])
            self.assertEqual(self.run_role('DE-01', params, row['run_id'])['run_id'], fixed['run_id'])
            old = w.call('GET', BASE+'/runs/'+str(row['run_id']))
            self.assertEqual(old['result']['model']['replaced_by'], fixed['run_id'])
            w.call('POST', BASE+'/action', data=dict(run_id=row['run_id'],action='accepted'), status=409)
        self.assertEqual(len(w.call('GET', BASE+'/inbox')['items']), 5)
        self.assertEqual(len(w.call('GET', BASE+'/runs')['items']), 10)
        self.assertEqual(before,counts())

    def test_retries_are_serialized_and_use_the_original_shift(self):
        w = self.w
        seed_work(w)
        params = dict(project_id=w.p, category="ELE001", location="东侧",
                      staff=[dict(user_id=w.staff["safety"]["user_id"], trade="电工", area="东侧")])
        w.vision.reset_mock()
        w.vision.side_effect = ai.AnalysisError(503, "模拟密钥缺失")
        failed = self.run_role("DE-05", params)
        self.assertEqual(failed["result"]["model"]["status"], "unavailable")
        self.assertNotIn("input_digest", str(failed))
        changed = dict(params, staff=[dict(params["staff"][0], trade="其他工种")])
        w.call("POST", BASE+"/run", data=dict(code="DE-05", input=changed, supersedes=failed["run_id"]), status=409)
        w.vision.side_effect = self.model_reply
        with ThreadPoolExecutor(max_workers=3) as pool:
            attempts = list(pool.map(lambda _: self.run_role("DE-05", params, failed["run_id"]), range(3)))
        self.assertEqual(len({r["run_id"] for r in attempts}), 1)
        self.assertEqual(w.vision.call_count, 2)
        self.assertEqual(len(w.call("GET", BASE+"/inbox")["items"]), 1)
        staff = {r["code"]:r for r in w.call("GET", BASE+"/roster")}
        self.assertEqual((staff["DE-05"]["pending"],staff["DE-05"]["samples"]), (1,1))

    def test_report_files_include_advice_and_do_not_repeat_calls(self):
        from docx import Document
        from pypdf import PdfReader
        w = self.w
        seed_work(w)
        w.vision.reset_mock()
        w.vision.side_effect = self.model_reply
        params = dict(project_id=w.p, days=7)
        local = w.call("POST", BASE+"/run", data=dict(code="DE-06",input=params,use_model=False))
        self.assertEqual(local["result"]["model"]["status"], "disabled")
        w.vision.assert_not_called()
        row = self.run_role("DE-06", params)
        self.assertEqual(local["result"]["counts"], row["result"]["counts"])
        self.assertEqual(len(row["steps"]), 3)
        for fmt in ("docx", "pdf"):
            response = w.client.get(f"{BASE}/runs/{row['run_id']}/report/{fmt}", headers=w.admin)
            self.assertEqual(response.status_code, 200)
            stream = BytesIO(response.content)
            if fmt == "pdf":
                text = "".join(p.extract_text() for p in PdfReader(stream).pages)
            else:
                text = "".join(p.text for p in Document(stream).paragraphs)
            compact = "".join(text.split())
            self.assertIn("DeepSeek辅助分析", compact)
            self.assertNotIn("补充意见", compact)
            self.assertEqual(compact.count("请根据原始依据核对现场情况"),1)
            for block in row["result"]["final"]:
                self.assertEqual(compact.count("".join(block["text"].split())),1)
        self.assertEqual(w.vision.call_count, 1)

    def test_pause_during_generation_does_not_publish(self):
        w = self.w
        entered, finish = Event(), Event()
        def delayed(*args, **kwargs):
            entered.set()
            self.assertTrue(finish.wait(8))
            return self.model_reply(*args, **kwargs)
        w.vision.side_effect = delayed
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(w.call, "POST", BASE+"/run", w.admin, dict(code="DE-01"), 409)
            try:
                self.assertTrue(entered.wait(5))
                w.call("PATCH", BASE+"/roster/DE-01", data={"status":"disabled"})
            finally:
                finish.set()
            future.result()
        self.assertFalse(w.call("GET", BASE+"/runs")["items"])

    def test_concurrency_empty_and_permission_recheck(self):
        w=self.w
        w.vision.reset_mock()
        self.run_role('DE-04',{'project_id':w.q})
        w.vision.assert_not_called()
        def slow(*args,**kwargs):
            time.sleep(.15)
            return self.model_reply(*args,**kwargs)
        w.vision.side_effect=slow
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows=list(pool.map(lambda _:self.run_role('DE-01'),range(4)))
        self.assertEqual(len({r['run_id'] for r in rows}),1)
        self.assertEqual(w.vision.call_count,1)
        def revoke(*args,**kwargs):
            with transaction(ai.task_queue) as cur:
                cur.execute('UPDATE workflow_user SET enabled=0 WHERE id=%s',(w.regulator['user_id'],))
            return self.model_reply(*args,**kwargs)
        w.vision.side_effect=revoke
        w.call('POST',BASE+'/run',data=dict(code='DE-01',input={'top':1},use_model=True),status=401)


class Adapter(unittest.TestCase):
    def analyze(self, code, facts, *paragraphs):
        job = SimpleNamespace(project_name=None, actor={}, params=SimpleNamespace(),
                              model_facts=facts, model_refs=[dict(item_index=i) for i in range(len(facts))],
                              result={"items": ["本地草稿"]})
        reply = dict(paragraphs=[dict(source=n, text=text) for n, text in paragraphs])
        with patch.object(ai, "request_vision", return_value=reply) as request:
            digital_model.enrich(job, code, True)
            request.assert_called_once()
        self.assertEqual(job.result["items"], ["本地草稿"])
        return job.result

    def test_role_and_source_conflicts_retain_local_draft(self):
        for code, fact, text in (
            ("DE-01", {"reasons":["高风险未销项 +40"]}, "该项目缺少有效巡检记录。"),
            ("DE-01", {"reasons":["高风险未销项 +40","逾期未销项 +25"]}, "存在高风险且逾期的事项。"),
            ("DE-02", {"reused":True}, "复用了初判结果，建议核查。"),
            ("DE-02", {"reused":True}, "建议复用巡检原图核验并要求补拍整改照片。"),
            ("DE-03", {}, "材料已经审核通过。"),
            ("DE-04", {"urgency":"已逾期，建议督办"}, "该事项即将到期。"),
            ("DE-04", {"urgency":"即将到期"}, "该事项已逾期。"),
            ("DE-04", {"urgency":"已逾期"}, "已逾期的必须写明已逾期。"),
            ("DE-05", {}, "由该候选人负责。"),
            ("DE-06", {"counts":{"done":2}}, "发现了失败批次。"),
            ("DE-06", {"counts":{"done":2}}, "该项已销项。"),
            ("DE-07", {}, "可直接通过验收。"),
        ):
            with self.subTest(code=code, text=text):
                result = self.analyze(code, [fact], (1, text))
                self.assertEqual(result["model"]["status"], "invalid")
                self.assertNotIn("analysis", result)

    def test_review_evidence_can_span_only_the_same_source(self):
        facts = [{"reused":True}, {"reused":False}]
        first = (1, "整改照片与巡检原图相同。")
        result = self.analyze("DE-02", facts, first, (2, "建议补拍。"))
        self.assertNotIn("analysis", result)
        result = self.analyze("DE-02", facts, first, (1, "建议重新拍照。"))
        self.assertEqual(len(result["analysis"]), 2)

    def test_project_citations_and_report_status(self):
        facts = [{"reasons":["常规轮换"]}, {"reasons":["近 14 天缺少有效巡检 +15"]}]
        wrong = self.analyze("DE-01", facts, (1, "核对设备。"), (1, "核对记录。"))
        self.assertNotIn("analysis", wrong)
        good = self.analyze("DE-01", facts, (2, "请核实记录缺口。"), (1, "请核对轮换。"))
        self.assertEqual([p["reference"]["item_index"] for p in good["analysis"]], [1,0])
        for done, expected in ((2, "completed"), (0, "invalid")):
            result = self.analyze("DE-06", [{"counts":dict(done=done,found=9)}], (1, "本期发现中已销项占少数。"))
            self.assertEqual(result["model"]["status"], expected)

    def test_positive_risk_and_aggregate_closures_only(self):
        risk = [{"score":65,"reasons":["高风险未销项 +40","逾期未销项 +25"]}]
        for text in ("请核对两条扣分理由。","这是减分项。","风险失分较多。"):
            self.assertEqual(self.analyze("DE-01",risk,(1,text))["model"]["status"],"invalid")
        self.assertIn("analysis",self.analyze("DE-01",risk,(1,"请逐项核实高风险和逾期记录。")))
        for done,text,valid in (
            (7,"本期发现中部分已销项、部分仍为未销项，期间销项按实际销项日统计且可含往期发现。",True),
            (7,"部分隐患已经销项，建议检查剩余事项。",True),
            (12,"本期发现的隐患均已销项。",True),
            (0,"本期发现中部分已销项。",False),
            (12,"部分已销项，其余仍未销项。",False),
            (7,"本期发现的隐患均已销项。",False),
            (7,"该工单已销项。",False),
            (7,"系统已自动销项。",False),
            (7,"部分已销项，我已完成销项。",False),
        ):
            with self.subTest(done=done,text=text):
                facts = [{"counts":dict(done=done,found=12)}]
                self.assertEqual("analysis" in self.analyze("DE-06",facts,(1,text)),valid)
        self.assertNotIn("analysis",self.analyze("DE-04",[{"urgency":"已逾期"}],(1,"部分已销项。")))

    def test_reminder_uses_deadline_classification_without_rounding(self):
        from datetime import datetime, timedelta
        from backend.digital.digital_tools import flow_fact
        now = datetime(2026,5,3)
        for seconds, expected in ((-1,"即将到期"), (1,"已逾期"), (86400,"已逾期，建议协调"),
                                  (259200,"已逾期，建议督办")):
            row = dict(deadline=now-timedelta(seconds=seconds), current_node="worker",
                       rectification_route=True, round_no=1, severity="中")
            self.assertEqual(flow_fact(row, "reminder", now),
                             dict(node="待整改", severity="中", urgency=expected))

    def test_only_refused_local_proxy_can_use_direct_text_route(self):
        with patch.dict("os.environ", DEEPSEEK_REQUIRE_PROXY="0"), patch.object(
                ai, "proxy_bypass", return_value=False), patch.object(ai, "getproxies") as proxies, patch.object(
                ai.socket, "create_connection") as connect:
            proxies.return_value = {"https": "http://proxy.example.test:8080"}
            self.assertFalse(ai._offline_loopback_proxy())
            connect.assert_not_called()
            proxies.return_value = {"https": "http://127.0.0.1:7897"}
            self.assertFalse(ai._offline_loopback_proxy())
            connect.side_effect = TimeoutError()
            self.assertFalse(ai._offline_loopback_proxy())
            connect.side_effect = ConnectionRefusedError()
            self.assertTrue(ai._offline_loopback_proxy())
            with patch.dict("os.environ", DEEPSEEK_REQUIRE_PROXY="1"):
                self.assertFalse(ai._offline_loopback_proxy())

    def test_sensitive_values_and_json_structure(self):
        job=SimpleNamespace(project_name='示例项目', params=SimpleNamespace(project_id='ABCDEF0001122'),
                            actor={'org_name':'测试单位','username':'source','real_name':'张某某'})
        raw=dict(source=2, title='示例项目 测试单位 张某某 ABCDEF0001122',
                 question='请核实 138-0000-0000 及 123456789012345678 或 test@example.com https://example.test/private')
        safe=digital_model.redact(raw,job)
        self.assertEqual(safe['source'],2)
        for value in ('示例项目','测试单位','张某某','ABCDEF0001122','138-', '1234567','test@','/private'):
            self.assertNotIn(value,str(safe))

    def test_text_usage_and_bounded_generation(self):
        with patch.dict('os.environ',DEEPSEEK_API_KEY='mock-d'),patch.object(ai,'OpenAI') as sdk, \
                patch.object(ai, '_offline_loopback_proxy', return_value=True), patch.object(ai, 'DefaultHttpxClient') as http:
            create=sdk.return_value.__enter__.return_value.chat.completions.create
            create.return_value=SimpleNamespace(usage=SimpleNamespace(total_tokens=24,prompt_tokens=20,completion_tokens=4),
                choices=[SimpleNamespace(finish_reason='stop',message=SimpleNamespace(content='{"paragraphs":[{"source":1,"text":"请核实。"}]}'))])
            usage={}
            result=ai.request_vision([],'JSON',Analysis,model='deepseek-flash',usage=usage,max_tokens=1600)
            self.assertEqual(usage['total_tokens'],24)
            http.assert_called_once_with(trust_env=False, follow_redirects=False)
            self.assertIs(sdk.call_args.kwargs['http_client'], http.return_value)
            self.assertEqual(create.call_args.kwargs['max_tokens'],1600)
            self.assertEqual(len(create.call_args.kwargs['messages'][0]['content']),1)
            self.assertEqual(result.paragraphs[0].text,'请核实。')
