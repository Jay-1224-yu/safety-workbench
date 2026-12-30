"""Media and inspection permission tests. All writes use the isolated workflow fixture."""
import csv
import io
import os
import re
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import backend.api.ai as ai
import main
from tests import test_workflow
from backend.equipment.equipment_media import AnalysisError
from backend.platform.workflow_access import issue, transaction


def point(pid, equipment="same", source=0):
    return {"project_id": pid, "equipment_id": equipment, "source": source}


class AnonymousTests(unittest.TestCase):
    def test_missing_or_invalid_playback_cookie_never_opens_transaction(self):
        with patch("backend.video.video_monitor.transaction") as tx:
            client = TestClient(main.app, base_url="http://localhost", client=("127.0.0.1", 7300))
            try:
                for cookie in ("", "bad", "0.1.bad", "1.1.expired"):
                    client.cookies.set("monitor_play", cookie)
                    response = client.get("/monitor/play/demo", params=point("P"))
                    self.assertEqual(response.status_code, 401)
                tx.assert_not_called()
            finally:
                client.close()

    def test_login_required(self):
        with patch.dict(os.environ, INSPECTION_WORKER="0"), TestClient(main.app, base_url="http://localhost", client=("127.0.0.1", 7300),
                        raise_server_exceptions=True) as client:
            for url in ("devices", "image", "history", "play/noauth"):
                self.assertEqual(client.get("/monitor/" + url, params=point("P")).status_code, 401)
            self.assertEqual(client.post("/monitor/inspections", json={"items": [point("P")]}).status_code, 401)


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", os.getenv("INSPECTION_TEST_DB", "")), "独立测试库")
class MonitorTests(unittest.TestCase):
    headers = test_workflow.Workflow.headers
    call = test_workflow.Workflow.call

    def setUp(self):
        test_workflow.Workflow.setUp(self)
        self.local = TestClient(main.app, base_url="http://localhost", client=("127.0.0.1", 7000))
        self.addCleanup(self.local.close)
        (self.root / "video").mkdir()
        (self.root / "video" / "clip.mp4").write_bytes(b"0123456789")
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (self.prefix + '监管',))
            self.bureau = self.headers(issue(cur, self.prefix+'b', '监管', 1, cur.lastrowid))
            cur.execute("UPDATE project SET project_name='同名项目' WHERE project_id IN %s", ((self.p,self.q),))
            cur.execute("UPDATE equipment SET equipment_url='[demo.png,clip.mp4]' WHERE project_id IN %s "
                        "AND equipment_id='same'", ((self.p,self.q),))
        self.unit = self.headers(self.owner)

    def test_ranges_scope_and_revocation(self):
        self.assertEqual(self.local.get('/monitor/devices', headers=self.ops).status_code, 403)
        for auth in (self.bureau, self.unit, self.headers(self.staff['worker'])):
            global_scope = auth == self.bureau
            catalog = self.local.get('/monitor/devices', headers=auth).json()
            self.assertNotIn('clip.mp4', str(catalog))
            ids = {p['project_id'] for p in catalog['devices']}
            self.assertTrue(self.p in ids)
            self.assertEqual(self.q in ids, global_scope)
            stream = '/monitor/play/' + catalog['channel']
            for pid in (self.p,self.q):
                forbidden = pid == self.q and not global_scope
                res = self.local.get(stream, params=point(pid,source=1), headers={'Range':'bytes=2-5'})
                self.assertEqual(res.status_code, 403 if forbidden else 206, res.text[:120])
                if not forbidden:
                    self.assertEqual(res.content,b'2345')
                for name in ('image','history'):
                    res = self.local.get('/monitor/'+name,params=point(pid),headers=auth)
                    self.assertEqual(res.status_code,403 if forbidden else 200)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_member SET enabled=0 WHERE user_id=%s",(self.staff['worker']['user_id'],))
        self.assertEqual(self.local.get(stream,params=point(self.p,source=1)).status_code,403)
        self.assertEqual(self.local.get('/monitor/devices',headers=auth).json()['devices'],[])
        self.assertEqual(self.local.get('/monitor/image',params=point(self.p),headers=auth).status_code,403)
        self.assertEqual(self.local.get('/monitor/image',params=point(self.q,'broken'),headers=self.admin).status_code,404)

    def test_camera_and_invalid_media(self):
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE equipment SET equipment_url='rtsp://camera.invalid/live' "
                        "WHERE project_id=%s AND equipment_id='another'",(self.p,))
        with patch('backend.video.video_monitor.capture_camera',return_value=b'frame') as camera:
            self.assertNotIn('camera.invalid', self.local.get('/monitor/devices',headers=self.unit).text)
            res = self.local.get('/monitor/image',params=point(self.p,'another'),headers=self.unit)
            self.assertEqual(res.content,b'frame')
            self.assertIn('X-Captured-At',res.headers)
            camera.side_effect = AnalysisError(504,'抓帧超时')
            self.assertEqual(self.local.get('/monitor/image',params=point(self.p,'another'),headers=self.unit).status_code,504)
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE equipment SET equipment_status='0' WHERE project_id=%s AND equipment_id='another'",(self.p,))
            self.assertEqual(self.local.get('/monitor/image',params=point(self.p,'another'),headers=self.unit).status_code,409)
            self.assertEqual(camera.call_count,2)

    def test_video_event_through_inspection_history_evidence_order_and_review(self):
        video = self.root / "video" / "clip.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=c=gray:s=96x64:r=2:d=5", "-c:v", "mpeg4", str(video)], check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        hazard = self.model.return_value.hazards[0]
        hazard.hazard_code, hazard.title = "PPE001", "未戴安全帽"
        selected = point(self.p, source=1)
        created = self.local.post("/monitor/inspections", json={"items": [selected]}, headers=self.unit)
        self.assertEqual(created.status_code, 201)
        task = created.json()["task_id"]
        url = "/inspection/tasks/" + task
        self.model.assert_not_called()
        self.call("POST", url + "/start", self.unit, {"model": "deepseek-flash"}, status=202)
        for _ in range(300):
            state = self.call("GET", url + "/status", self.unit)
            if state["finished"]:
                break
            time.sleep(0.05)
        self.assertEqual((state["status"], state["success_count"], state["hazard_count"]), (2, 1, 1))
        self.assertEqual(state["ai_model"], "deepseek-flash")
        self.assertEqual({call.kwargs["model"] for call in self.model.call_args_list}, {"deepseek-flash"})
        self.assertEqual(state["projects"][0]["hazard_count"], 1)
        detail, = self.call("GET", url, self.unit)["details"]
        self.assertEqual((detail["analyzed_count"], detail["hazard_count"]), (6, 1))
        video_info, = detail["result"]["videos"]
        self.assertEqual((video_info["decoded_count"], video_info["event_count"]), (10, 1))
        image, supplemental = detail["result"]["results"]
        self.assertTrue(supplemental["evidence_only"])
        event = image["report"]["hazards"][0]["video_event"]
        self.assertEqual((event["start_ms"], event["end_ms"], event["observations"]), (0, 5000, 6))
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT id,frame_index FROM ai_hazard WHERE task_id=%s", (task,))
            stored, = cur.fetchall()
            self.assertEqual(stored["frame_index"], image["frame_index"])
            cur.execute("UPDATE project SET project_name='新名称（模拟）' WHERE project_id=%s", (self.p,))
        raw = self.call("GET", url + "/rectification-list", self.unit)
        self.assertEqual(raw["item_count"], 1)
        self.assertEqual(raw["items"][0]["video_event"], event)
        csv_response = self.client.get(url + "/rectification-list?format=csv", headers=self.unit)
        row, = csv.DictReader(io.StringIO(csv_response.content.decode("utf-8-sig")))
        self.assertEqual((row["项目"], row["隐患开始（毫秒）"], row["隐患结束（毫秒）"],
                          row["命中关键帧数"]), ("新名称（模拟）", "0", "5000", "6"))
        history = self.local.get("/monitor/history", params=selected, headers=self.unit).json()["items"]
        self.assertEqual(history[0]["ai_model"], "deepseek-flash")
        self.assertEqual([(r["task_id"], r["hazard_count"]) for r in history], [(task, 1)])
        self.call("GET", url, self.bureau, status=404)
        def playback(auth):
            channel = self.local.get("/monitor/devices", headers=auth).json()["channel"]
            return "/monitor/play/" + channel + f"/events/{task}/{detail['id']}/0"
        player = playback(self.unit)
        self.assertEqual(self.local.get(playback(self.bureau)).status_code, 404)
        self.assertEqual(self.local.get(player.rsplit("/", 1)[0] + "/99").status_code, 404)
        partial = self.local.get(player, headers={"Range": "bytes=0-127"})
        self.assertEqual((partial.status_code, partial.content), (206, video.read_bytes()[:128]))
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE equipment SET equipment_status='0' WHERE project_id=%s", (self.p,))
        self.assertEqual(self.local.get(player).status_code, 409)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE equipment SET equipment_status='1' WHERE project_id=%s", (self.p,))
        self.assertEqual(self.local.get(player).status_code, 200)
        lid = state["projects"][0]["list_id"]
        base = f"/rectification-lists/{lid}"
        flow = f"/rectification-flows/{lid}"
        item, = self.call("GET", base, "safety")["items"]
        self.assertEqual((item["hazard_id"], item["video_event"]), (stored["id"], event))
        self.assertEqual(self.call("GET", flow, self.unit)["items"][0]["video_event"], event)
        for ref in image["report"]["hazards"][0]["evidence_frames"]:
            evidence_url = flow + f"/items/{item['item_id']}/evidence/before?frame={ref['image_index']}"
            expected = Path(detail["result"]["results"][ref["image_index"]]["report"]["original_path"]).read_bytes()
            self.assertEqual(self.client.get(evidence_url, headers=self.unit).content, expected)
        self.assertEqual(self.client.get(flow + f"/items/{item['item_id']}/evidence/before?frame=999",
                                         headers=self.unit).status_code, 404)
        self.call("GET", flow, self.bureau, status=404)
        messages = self.call("GET", "/notifications", "safety")
        self.assertEqual(sum(m["object_id"] == lid and m["event_type"] == "list" for m in messages), 1)
        order = self.call("POST", base + "/claim", "safety", {"item_ids": [item["item_id"]]}, 201)
        did = order["details"][0]["detail_id"]
        detail_url = f"/rectification-details/{did}"
        self.assertEqual(self.call("GET", detail_url, "safety")["video_event"], event)
        for ref in image["report"]["hazards"][0]["evidence_frames"]:
            expected = Path(detail["result"]["results"][ref["image_index"]]["report"]["original_path"]).read_bytes()
            response = self.client.get(detail_url + f"/evidence/before?frame={ref['image_index']}",
                                       headers=self.headers(self.staff["safety"]))
            self.assertEqual((response.status_code, response.content), (200, expected))
        self.assertEqual(self.call("GET", "/rectifications?task_id=" + task, "safety")[0]["video_event"], event)
        self.assertEqual(self.client.get(detail_url + "/evidence/before", headers=self.unit).status_code, 403)
        self.assertEqual(self.client.get(detail_url + "/evidence/before",
                                         headers=self.headers(self.staff["safety"])).content,
                         (ai.UPLOAD_DIR / os.path.basename(image["report"]["original_path"])).read_bytes())
        submitted = self.call("POST", detail_url + "/feedback", "safety", status=201, data_form="已核实",
                              files={"after": ("after.png", test_workflow.image_bytes("green"), "image/png")})
        self.assertEqual(submitted["recheck_model"], "deepseek-flash")
        self.assertEqual(self.vision.call_args.kwargs["model"], "deepseek-flash")
        body = {"feedback_id": submitted["feedback_id"], "node": "contractor", "approved": True, "opinion": "核验完成"}
        self.call("POST", detail_url + "/approve", "contractor", body)
        final = self.call("GET", detail_url, "safety")
        self.assertEqual((final["video_event"], final["current_node"]), (event, "done"))
        summary = self.call("GET", "/data-overview", self.unit, params={"q": self.p, "period": "all"})["summary"]
        self.assertEqual(summary["hazards"], 1)
        self.assertEqual(self.model.call_count, video_info["model_calls"])
        video.write_bytes(b"replacement")
        self.assertEqual(self.local.get(player).status_code, 409)
        self.call("POST", "/inspection/tasks/delete", "contractor", {"ids": [task]})
        self.assertEqual(self.local.get(player).status_code, 404)

    def test_single_batch_history_and_private_scope(self):
        def create(items, status=201):
            res = self.local.post('/monitor/inspections',json={'items':items},headers=self.unit)
            self.assertEqual(res.status_code,status,res.text[:200])
            return res.json()
        create([point(self.p),point(self.q)],422)
        create([point(self.q)],403)
        create([point(self.p),point(self.p)],422)
        create([point(self.p),point(self.p,'missing')],404)
        created = create([point(self.p)])
        self.assertEqual(created['total_count'],1)
        batch = create([point(self.p),point(self.p,'another')])
        self.assertEqual(batch['status'],0)
        self.assertEqual(batch['total_count'],2)
        self.model.assert_not_called()
        url = '/inspection/tasks/'+batch['task_id']
        self.call('POST',url+'/start',self.unit,status=202)
        for _ in range(160):
            result = self.call('GET',url+'/status',self.unit)
            if result['finished']:
                break
            time.sleep(.05)
        self.assertEqual(result['success_count'],2)
        history = self.local.get('/monitor/history',params=point(self.p),headers=self.unit).json()['items']
        self.assertEqual(len(history),1)
        self.assertEqual(history[0]['task_id'],batch['task_id'])
        self.assertEqual(history[0]['flow_id'],result['projects'][0]['list_id'])
        self.assertEqual(self.local.get('/monitor/history',params=point(self.p),headers=self.bureau).json()['items'],[])
        self.call('POST','/inspection/tasks/delete','contractor',{'ids':[batch['task_id']]})
        self.assertEqual(self.local.get('/monitor/history',params=point(self.p),headers=self.unit).json()['items'],[])
