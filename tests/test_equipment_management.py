"""设备维护联调，仅在显式指定的独立 MySQL 副本写入。"""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
import re
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

import backend.api.ai as ai
import backend.equipment.equipment_media as equipment_media
import backend.equipment.equipment_sheet as equipment_sheet
import main
from tests import test_workflow as workflow
from backend.inspection.inspection_schedule import dispatch_due
from backend.platform.workflow_access import issue, transaction


CAMERA = "rtsp://operator:private-test@camera.invalid/stream"
CAM = dict(equipment_id="CAM-01", equipment_position="东门", kind="camera", equipment_url=CAMERA)
IMG = dict(equipment_id="IMG-01", equipment_position="西门", kind="image", equipment_url="demo.png")


def workbook(*rows):
    book = load_workbook(BytesIO(equipment_sheet.template()))
    for row in rows:
        book.active.append(row)
    raw = BytesIO()
    book.save(raw)
    return raw.getvalue()


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", os.getenv("INSPECTION_TEST_DB", "")), "独立测试库")
class EquipmentManagementTests(unittest.TestCase):
    headers = workflow.Workflow.headers
    call = workflow.Workflow.call
    run_task = workflow.Workflow.run_task

    def setUp(self):
        workflow.Workflow.setUp(self)
        self.local = TestClient(main.app, base_url="http://localhost", client=("127.0.0.1", 7000))
        self.addCleanup(self.local.close)
        self.base = f"/projects/{self.p}/equipment"
        self.other = f"/projects/{self.q}/equipment"
        self.unit = self.headers(self.owner)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET project_name='同名工程' WHERE project_id IN %s", ((self.p, self.q),))
            for suffix, kind in [("bureau", "住建局"), ("builder", "建设单位"), ("supervisor", "监理单位")]:
                cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,%s)", (self.prefix + suffix, kind))
                org = cur.lastrowid
                setattr(self, suffix, self.headers(issue(cur, self.prefix + suffix, kind, 1, org)))
                if kind != "住建局":
                    cur.execute("INSERT INTO project_party(project_id,org_type,org_id) VALUES(%s,%s,%s)",
                                (self.p, kind, org))
            cur.execute("INSERT INTO project_party(project_id,org_type,org_id) VALUES(%s,'施工企业',%s)",
                        (self.p, self.org))
            cur.execute("INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,'manager')",
                        (self.q, self.owner["user_id"]))
        self.camera = self.enterContext(patch("backend.api.ai.capture_camera", return_value=workflow.image_bytes("yellow")))
        self.enterContext(patch("backend.video.video_monitor.capture_camera", self.camera))
        self.enterContext(patch("backend.equipment.equipment_media.capture_camera", self.camera))

    def get(self, code, url=None):
        rows = self.call("GET", url or self.base, self.bureau)
        self.assertNotIn("private-test", json.dumps(rows))
        return next(row for row in rows if row["equipment_id"] == code)

    def upload(self, content, auth=None, url=None, status=201):
        res = self.client.post((url or self.base)+"/import", headers=auth or self.unit,
                               files={"file": ("设备.xlsx", content, equipment_sheet.MIME)})
        self.assertEqual(res.status_code, status, res.text[:180])
        self.assertNotIn("private-test", res.text)
        return res.json()

    def test_scope_versions_legacy_and_revocation(self):
        self.call("POST", self.base, data=CAM, status=401)
        self.call("POST", self.base, self.builder, CAM, 201)
        self.call("POST", self.other, self.bureau, CAM, 201)
        self.call("POST", self.base, self.unit, dict(CAM, equipment_id="cam-01"), 409)
        row, other = self.get("CAM-01"), self.get("CAM-01", self.other)
        self.assertNotEqual(row["id"], other["id"])
        address = self.base + "/" + str(row["id"])
        version = {"version": row["version"]}
        edit = dict(version, equipment_position="楼前")
        for auth in (self.ops, self.headers(self.staff["worker"])):
            self.call("POST", self.base, auth, IMG, 403)
            self.call("PUT", address, auth, edit, 403)
            self.call("PATCH", address, auth, dict(version, enabled=False), 403)
            self.call("DELETE", address, auth, version, 403)
            self.call("GET", self.base+"/template", auth, status=403)
            self.upload(b"not-a-sheet", auth=auth, status=403)
            self.assertEqual(self.local.post(self.base+"/test", headers=auth, json=CAM).status_code, 403)
        self.call("PUT", address, self.supervisor, edit)
        self.call("DELETE", address, self.bureau, version, 409)
        updated = self.get("CAM-01")
        self.assertEqual(updated["equipment_position"], "楼前")
        self.assertEqual(self.get("CAM-01", self.other)["equipment_position"], "东门")
        self.call("DELETE", self.base+"/"+str(other["id"]), self.unit, {"version": other["version"]}, 404)
        self.call("POST", self.other, self.unit, IMG, 403)  # 有岗位无参建关系
        self.call("POST", self.other, self.builder, IMG, 403)
        self.call("PUT", address, self.unit, dict(edit, version=updated["version"], project_id=self.q), 422)
        with transaction(ai.task_queue) as cur:
            cur.execute("DELETE FROM project_party WHERE project_id=%s AND org_id=%s", (self.p, self.org))
        self.call("POST", self.base, self.unit, IMG, 403)
        self.assertNotIn("manage_equipment", self.call("GET", "/users/me", self.unit)["permissions"]["projects"][self.p])
        self.camera.assert_not_called()

    def test_template_atomic_import_and_concurrency(self):
        res = self.client.get(self.base+"/template", headers=self.supervisor)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(tuple(c.value for c in load_workbook(BytesIO(res.content)).active[1]), equipment_sheet.HEADERS)
        image = ["0001", "北侧", "本地图片", "image/demo.png", ""]
        camera = ["0002", "入口", "摄像头", CAMERA, "启用"]
        self.upload(b"bad", status=422)
        self.upload(b"0" * (equipment_sheet.MAX_BYTES + 1), status=413)
        self.upload(res.content, status=422)
        self.upload(workbook(*([image]*201)), status=422)
        self.upload(workbook(["=SUM(1,2)", *image[1:]]), status=422)
        for bad in ([*camera[:3], "http://invalid/", "启用"], ["0002", "侧门", "本地视频", "missing.mp4", ""],
                    ["0002", "", "摄像头", CAMERA, "启用"], [*camera, self.q]):
            failure = self.upload(workbook(image, bad), status=422)
            self.assertIn("第 3 行", failure["detail"])
        self.upload(workbook(image, image), status=409)
        self.assertEqual(len(self.call("GET", self.base)), 2)
        self.assertEqual(self.upload(workbook(image, camera))["imported"], 2)
        self.assertEqual(self.get("0001")["equipment_status"], "启用")
        self.upload(workbook(camera), status=409)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda auth: self.client.post(self.base, headers=auth, json=IMG),
                                    [self.unit, self.bureau]))
        self.assertEqual(sorted(r.status_code for r in results), [201, 409])
        self.assertEqual(len(self.call("GET", self.base)), 5)
        self.camera.assert_not_called()

    def test_validation_private_camera_and_legacy_media(self):
        for source in ("file:///image/demo.png", "rtsp://", "rtsp://host:0", "rtsp://127.0.0.1/x",
                       "rtsp://[::1]/x", "rtsp://localhost/live", "rtsp://169.254.1.1/x", "rtsp://host/a b"):
            self.call("POST", self.base, self.unit, dict(CAM, equipment_url=source), 422)
        for source in ("../image/demo.png", "uploads/demo.png", str(self.root/"image/demo.png"),
                       "demo.mp4", "no-such-file.jpg", "image/../../sample.jpg"):
            self.call("POST", self.base, self.unit, dict(IMG, equipment_url=source), 422)
        for name in ("a,b", "a b", "   ", "@bad"):
            self.call("POST", self.base, self.unit, dict(IMG, equipment_id=name), 422)
        test = self.base + "/test"
        self.assertEqual(self.client.post(test, headers=self.bureau, json={"equipment_url":CAMERA}).status_code, 403)
        res = self.local.post(test, headers=self.bureau, json={"equipment_url":CAMERA})
        self.assertEqual(res.content, self.camera.return_value)
        self.assertIn("no-store", res.headers["Cache-Control"])
        self.assertEqual(len(self.call("GET", self.base)), 2)
        self.call("POST", self.base, self.unit, CAM, 201)
        row = self.get("CAM-01")
        self.assertEqual(row["kind"], "camera")
        self.camera.side_effect = equipment_media.AnalysisError(504, CAMERA)
        res = self.local.post(test, headers=self.builder, json={"record_id": row["id"], "version": row["version"]})
        self.assertEqual(res.status_code, 504)
        self.assertNotIn("private-test", res.text)
        self.camera.assert_called_with(CAMERA)
        self.model.assert_not_called()
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE equipment SET equipment_url=%s WHERE project_id=%s AND equipment_id='same'",
                        (json.dumps(["demo.png", CAMERA]),self.p))
        self.assertEqual(self.get("same")["kind"],"legacy")
        self.camera.side_effect = None
        url, final = self.run_task({"project_id":self.p, "equipment_id":"same"},self.unit)
        self.assertEqual((final["success_count"],final["hazard_count"]), (1,2))
        self.assertNotIn("private-test", str(self.call("GET",url,self.unit)))

    def test_lifecycle_monitor_schedule_overview_and_history(self):
        self.call("POST", self.base, self.unit, CAM, 201)
        row = self.get("CAM-01")
        path = self.base+"/"+str(row["id"])
        point = dict(project_id=self.p, equipment_id="CAM-01", source=0)
        params = dict(project_id=self.p, equipment_id="CAM-01")
        def schedule_count():
            rows = self.call("GET","/inspection/schedules/projects",self.unit)
            return next(p["camera_count"] for p in rows if p["project_id"]==self.p)
        def count():
            return next(p["device_count"] for p in self.call("GET","/projects",self.unit) if p["project_id"]==self.p)
        def preview():
            return self.local.get("/monitor/image",params=point,headers=self.unit)
        def issue():
            return self.call("POST","/inspection/tasks",self.unit,params,201)["task_id"]
        def blocked(task):
            self.call("POST",f"/inspection/tasks/{task}/start",self.unit,status=409)
            self.assertEqual(self.call("GET",f"/inspection/tasks/{task}/status",self.unit)["status"],0)
        self.assertEqual((schedule_count(),count(),preview().status_code),(1,3,200))
        self.assertNotIn("private-test",self.local.get("/monitor/devices",headers=self.unit).text)
        pending = issue()
        self.call("PATCH",path,self.unit,dict(version=row["version"],enabled=False))
        self.assertEqual((schedule_count(),count(),preview().status_code),(0,2,409))
        self.assertEqual(self.local.post("/monitor/inspections",headers=self.unit,
                                        json={"items":[point,dict(point,equipment_id="same")]}).status_code,409)
        self.call("POST","/inspection/tasks",self.unit,params,409)
        self.call("POST","/inspection/tasks",self.unit,dict(project_id=self.p,equipment_ids=["same","CAM-01"]),409)
        overview = self.call("GET","/data-overview",self.unit)
        self.assertTrue(any(d["equipment_id"]=="CAM-01" and d["project_id"]==self.p for d in overview["device_alerts"]))
        self.assertNotIn("private-test",self.client.get("/data-overview/export?view=devices",headers=self.unit).text)
        blocked(pending)
        self.call("PATCH",path,self.bureau,dict(version=self.get("CAM-01")["version"],enabled=True))
        self.assertEqual((schedule_count(),count()),(1,3))
        self.call("PUT",path,self.builder,dict(version=self.get("CAM-01")["version"],equipment_position="北门",
                                               kind="camera",equipment_url=CAMERA+"2"))
        blocked(pending)
        url, final = self.run_task(params,self.unit,legacy=False)
        self.assertEqual((final["success_count"],final["hazard_count"]),(1,1))
        self.camera.assert_called_with(CAMERA+"2")
        batch = self.local.post("/monitor/inspections",headers=self.unit,
                                json={"items":[point,dict(point,equipment_id="another")]}).json()
        self.assertEqual(batch["total_count"],2)
        self.call("PUT",f"/projects/{self.p}",self.bureau,{"project_name":"北岸工程改造"})
        self.call("DELETE",path,self.supervisor,{"version":self.get("CAM-01")["version"]})
        self.assertEqual((schedule_count(),count(),preview().status_code),(0,2,404))
        blocked(batch["task_id"])
        report = self.call("GET",url,self.unit)
        self.assertEqual(report["projects"][0]["project_name"],"北岸工程改造")
        self.assertNotIn("private-test", str(report))
        csv = self.client.get(url+"/rectification-list?format=csv",headers=self.unit).content.decode("utf-8-sig")
        self.assertIn("北岸工程改造",csv)
        self.assertNotIn("private-test",csv)
        self.assertTrue((self.root/"image/demo.png").exists())
        # 删除绑定后仍能从消息、清单和批次找到同一条历史隐患并完成整改。
        lid = report["projects"][0]["list_id"]
        inbox = self.call("GET", "/notifications", "safety")
        self.assertEqual(sum(m["object_id"] == lid and m["event_type"] == "list" for m in inbox), 1)
        checklist = f"/rectification-lists/{lid}"
        item, = self.call("GET", checklist, "safety")["items"]
        self.call("GET", f"/rectification-flows/{lid}", self.bureau, status=404)
        order = self.call("POST", checklist + "/claim", "safety", {"item_ids": [item["item_id"]]}, 201)
        did = order["details"][0]["detail_id"]
        detail = f"/rectification-details/{did}"
        history, = self.call("GET", "/rectifications?task_id="+url.rsplit("/", 1)[-1], "safety")
        self.assertEqual((history["order_id"], history["project_name"]), (order["order_id"], "北岸工程改造"))
        self.assertEqual(self.client.get(detail+"/evidence/before", headers=self.headers(self.staff["safety"])).status_code, 200)
        feedback = self.call("POST", detail+"/feedback", "safety", status=201, data_form="现场已核实",
                             files={"after": ("after.png", workflow.image_bytes("green"), "image/png")})
        self.call("POST", detail+"/approve", "contractor", dict(feedback_id=feedback["feedback_id"],
                  node="contractor", approved=True, opinion="整改完成"))
        self.assertEqual(self.call("GET", detail, "safety")["current_node"], "done")

    def test_camera_schedule_and_project_sampling(self):
        self.call("POST",self.base,self.bureau,CAM,201)
        plan = dict(name="设备管理联调",project_ids=[self.p],frequency="daily",daily_at="05:31")
        route = "/inspection/schedules"
        created = self.call("POST", route, self.unit, plan, 201)
        def dispatch():
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE inspection_schedule SET next_run_at=UTC_TIMESTAMP(3) WHERE id=%s",(created["id"],))
            with ai.task_queue.connect() as db:
                dispatch_due(db)
            return next(p for p in self.call("GET",route,self.unit) if p["id"]==created["id"])
        run = dispatch()
        url = "/inspection/tasks/"+run["last_task_id"]
        for _ in range(160):
            final = self.call("GET",url+"/status",self.unit)
            if final["finished"]:
                break
            time.sleep(.05)
        self.assertEqual(final["success_count"],1)
        self.camera.assert_called_with(CAMERA)
        self.assertNotIn("private-test",str(self.call("GET",url,self.unit)))
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project SET inspection_enabled=(project_id=%s)",(self.p,))
        cfg = self.call("POST","/inspection/configs",self.bureau,
                        dict(config_name="项目抽查",project_count=1,exclude_recent_days=0),201)
        for body in ({"project_ids":[self.p]},cfg):
            url, final = self.run_task(body,self.bureau)
            self.assertEqual((final["success_count"],final["hazard_count"]),(3,3))
            self.assertNotIn("private-test",str(self.call("GET",url,self.bureau)))
        row = self.get("CAM-01")
        self.call("PATCH",self.base+"/"+str(row["id"]),self.bureau,dict(version=row["version"],enabled=False))
        self.call("POST",route,self.unit,plan,422)
        next_run = dispatch()
        self.assertIsNone(next_run["last_task_id"])
        self.assertIn("摄像头",next_run["last_error"])
