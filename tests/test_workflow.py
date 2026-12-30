"""只在还原后的独立 MySQL 测试库运行，用模拟模型验证完整流程。"""

import io
import json
import os
import re
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import backend.api.ai as ai
import backend.equipment.equipment_media as equipment_media
from backend.equipment.media_quality import FrameQuality
import main
from backend.api.console_routes import console_router
from backend.platform.workflow_access import digest, issue, transaction, validate_credit_code
from backend.platform.role_permissions import ADMIN_ACCESS, OVERVIEW_ACCESS, can_create_project, permissions
from backend.inspection.rectification_verification import ModelVerdict

DB = os.getenv("INSPECTION_TEST_DB", "")
URL = "/inspection/tasks"


def sample_code():
    prefix = "91000000" + uuid4().hex[:9].upper()
    alphabet = "0123456789ABCDEFGHJKLMNPQRTUWXY"
    weights = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
    return prefix + alphabet[-sum(alphabet.index(c)*w for c, w in zip(prefix, weights)) % 31]


class CreditCodeTests(unittest.TestCase):
    def test_credit_code(self):
        self.assertEqual(validate_credit_code(" 91000000te5t00006c "), "91000000TE5T00006C")
        for code in ("", "0" * 18, "91000000TE5T00006A", "91000000TEST00006C", "91A00000TE5T00006C"):
            with self.assertRaises(ValueError):
                validate_credit_code(code)


class RolePermissionTests(unittest.TestCase):
    def test_bureau_primary_has_management_permissions_except_project_creation(self):
        actor = {"id": 1, "account_level": 1, "role_type": "住建局", "org_id": 2}
        removed = {"lists", "orders", "progress", "reviews", "dispatch", "notify", "inbox"}
        self.assertEqual(permissions(actor, []), {"global": sorted(set(ADMIN_ACCESS) - removed | {"manage_equipment"}), "projects": {}})
        self.assertTrue({"manage", "people", "inspect", "reports"} <= set(permissions(actor, [])["global"]))
        self.assertFalse(can_create_project(actor))
        self.assertNotIn("create_project", permissions(actor, [])["global"])
        platform = {"id": 2, "account_level": 0}
        self.assertNotIn("manage_equipment", permissions(platform, [])["global"])
        self.assertFalse(can_create_project(platform))
        self.assertNotIn("create_project", permissions(platform, [])["global"])

    def test_bureau_secondary_has_no_global_access(self):
        actor = {"id": 2, "account_level": 2, "role_type": "住建局", "org_id": 2}
        self.assertEqual(permissions(actor, [{"project_id": "P", "role_code": "regulator"}]),
                         {"global": [], "projects": {}})

    def test_organization_project_inspection_permissions(self):
        pages = list(OVERVIEW_ACCESS)
        owner = {"id": 3, "account_level": 1, "role_type": "施工企业", "org_id": 4}
        self.assertEqual(permissions(owner, [], ["P"]),
                         {"global": sorted(["create_project", "digital", "people", *pages]),
                          "projects": {"P": ["inspect", "network", "projects", "reports", "tasks"]}})
        worker = {"id": 4, "account_level": 2, "role_type": "施工企业", "org_id": 4}
        self.assertEqual(permissions(worker, [], ["P"]),
                         {"global": sorted(["create_project", *pages]), "projects": {"P": ["projects"]}})
        supervisor = {"id": 5, "account_level": 1, "role_type": "监理单位", "org_id": 6}
        self.assertEqual(permissions(supervisor, [], ["P"]),
                         {"global": sorted(["create_project", "digital", "people", *pages]), "projects": {"P": ["inspect", "projects", "reports", "tasks"]}})
        owner_role = {"id": 6, "account_level": 1, "role_type": "建设单位", "org_id": 7}
        self.assertEqual(permissions(owner_role, [], ["P"]),
                         {"global": sorted(["create_project", "digital", "people", *pages]),
                          "projects": {"P": ["inspect", "network", "projects", "reports", "tasks"]}})


def image_bytes(color):
    f = io.BytesIO()
    Image.new("RGB", (48, 48), color).save(f, format="PNG")
    return f.getvalue()


def review_verdict(result="pass", reason="测试通过"):
    return ModelVerdict(result=result, reason=reason, confidence=.95, same_location=True, target_visible=True,
                        evidence=[{"before_box": [0, 0, 500, 500], "after_box": [0, 0, 500, 500], "finding": reason}])


@unittest.skipUnless(re.fullmatch("inspection_test_[a-z0-9_]+", DB), "需要独立测试库")
class Workflow(unittest.TestCase):
    def setUp(self):
        # 本套业务流程使用 48px 色块，质量检测由 test_video_quality 单独运行真实算法。
        self.quality_gate = patch.object(ai.QualityGate, "inspect", return_value=(FrameQuality(
            brightness=128, sharpness=100, dark_fraction=0, bright_fraction=0, flat_fraction=0), None))
        self.quality_gate.start()
        self.addCleanup(self.quality_gate.stop)
        # 48px 色块只用于状态和权限回归；真实配准及图像质量另在证据复核套件运行。
        self.pair_analysis = patch("backend.inspection.rectification_verification.analyze_pair", return_value=(
            {"status": "matched", "matrix": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "overlap": 1},
            {"changed_ratio": .2, "boxes": [[0, 0, 500, 500]], "coordinate_space": "before_normalized_1000"}))
        self.pair_analysis.start()
        self.addCleanup(self.pair_analysis.stop)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(equipment_media, "MEDIA_ROOT", self.root))
        self.enterContext(patch.object(ai, "UPLOAD_DIR", self.root / "uploads"))
        (self.root / "image").mkdir()
        (self.root / "image" / "demo.png").write_bytes(image_bytes("red"))

        def connect():
            db = ai.open_hazard_db()
            db.select_db(DB)
            return db

        self.enterContext(patch.object(ai.task_queue, "connect", connect))
        self.enterContext(patch.dict(os.environ, INSPECTION_WORKER="1", INSPECTION_CONCURRENCY="3"))
        self.model = self.enterContext(
            patch.object(
                ai,
                "request_findings",
                return_value=ai.Findings(
                    site_type="房建施工",
                    scene="测试",
                    review_notes=[],
                    hazards=[
                        ai.ObservedHazard(
                            title="测试",
                            severity="中",
                            confidence=0.8,
                            location="测试",
                            evidence="测试",
                            consequence="测试",
                            recommendation="测试",
                            bbox=[0, 0, 500, 500],
                        )
                    ],
                ),
            )
        )
        self.vision = self.enterContext(
            patch.object(ai, "request_vision", return_value=review_verdict())
        )
        self.prefix = uuid4().hex[:12]
        self.p, self.q = self.prefix + "A", self.prefix + "B"
        with transaction(ai.task_queue) as cur:
            self.root_user = issue(cur, self.prefix, "测试管理员", 0)
            cur.execute("UPDATE project SET inspection_enabled=0")
            cur.executemany("INSERT INTO project(project_id,project_name) VALUES(%s,%s)",
                            [(pid, pid) for pid in (self.p, self.q)])
        self.client = self.enterContext(TestClient(main.app))
        self.ops = self.headers(self.root_user)
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (self.prefix + "默认监管单位",))
            self.regulator = issue(cur, self.prefix + "reg", "监管主账号", 1, cur.lastrowid)
        self.admin = self.headers(self.regulator)
        with transaction(ai.task_queue) as cur:
            cur.executemany(
                "INSERT INTO equipment(id,equipment_id,project_id,equipment_url,equipment_status) "
                "VALUES(%s,%s,%s,%s,'1')",
                [
                    (int(uuid4().hex[:7], 16), name, pid, path)
                    for name, pid, path in [
                        ("same", self.p, "demo.png"),
                        ("another", self.p, "demo.png"),
                        ("same", self.q, "demo.png"),
                        ("broken", self.q, "missing.png"),
                    ]
                ],
            )
        self.org = self.call(
            "POST", "/organizations", self.admin, {"name": self.prefix, "org_type": "施工企业"}, 201
        )["org_id"]
        self.owner = self.call(
            "POST",
            "/users",
            self.admin,
            {"username": self.prefix + "org", "real_name": "测试单位", "org_id": self.org},
            201,
        )
        self.staff = {}
        for role in ("worker", "safety", "manager", "contractor", "dispatcher"):
            account = self.call(
                "POST",
                "/users",
                self.headers(self.owner),
                {"username": self.prefix + role, "real_name": role},
                201,
            )
            self.call(
                "PUT",
                f"/projects/{self.p}/members",
                self.admin,
                {"user_id": account["user_id"], "role": role},
            )
            self.staff[role] = account

    def headers(self, user):
        return {"Authorization": "Bearer " + user["access_token"]}

    def call(self, method, url, headers=None, data=None, status=200, **kw):
        if headers is None and status != 401:
            headers = self.admin
        if isinstance(headers, str):
            headers = self.headers(self.staff[headers])
        if "data_form" in kw:
            kw["data"] = {"description": kw.pop("data_form")}
        r = self.client.request(method, url, headers=headers, json=data, **kw)
        self.assertEqual(r.status_code, status, (url, r.text[:250]))
        return r.json()

    def run_task(self, body, headers=None, *, legacy=True, creator=None):
        created = self.call("POST", URL, creator or headers, data=body, status=201)
        url = URL + "/" + created["task_id"]
        if legacy:
            with patch("backend.inspection.inspection_tasks.inspection_route", return_value=None):
                self.call("POST", url + "/start", headers, status=202)
        else:
            self.call("POST", url + "/start", headers, status=202)
        for _ in range(120):
            result = self.call("GET", url + "/status", headers)
            if result["finished"]:
                return url, result
            time.sleep(0.05)
        self.fail(str(result))

    def test_notification_read_and_clear_preserves_user_and_project_boundaries(self):
        manager = self.staff["manager"]["user_id"]
        worker = self.staff["worker"]["user_id"]
        with transaction(ai.task_queue) as cur:
            ids = []
            for uid, pid, message, read in [
                (manager, self.p, "单条已读", False),
                (manager, self.p, "选中已读", False),
                (manager, self.p, "保留未读", False),
                (manager, self.q, "越权项目已读", True),
                (manager, self.q, "越权项目未读", False),
                (worker, self.p, "其他用户已读", True),
                (worker, self.p, "其他用户未读", False),
            ]:
                cur.execute(
                    "INSERT INTO notification(user_id,project_id,event_type,object_id,message,read_at) "
                    "VALUES(%s,%s,'order',0,%s,IF(%s,NOW(3),NULL))", (uid, pid, message, read),
                )
                ids.append(cur.lastrowid)
        one, two, unread, foreign_read, foreign_unread, other_read, other_unread = ids
        self.assertEqual({n["id"] for n in self.call("GET", "/notifications", "manager")}, set(ids[:3]))
        self.assertEqual(self.call("DELETE", "/notifications/read", "manager"), {"deleted": 0})
        self.assertEqual(self.call("POST", f"/notifications/{one}/read", "manager"), {"updated": True})
        first_read = next(n["read_at"] for n in self.call("GET", "/notifications", "manager") if n["id"] == one)
        self.assertEqual(self.call("POST", f"/notifications/{one}/read", "manager"), {"updated": False})
        self.assertEqual(self.call("POST", "/notifications/read", "manager",
                                  {"ids": [two, two, foreign_unread, other_unread, 9223372036854775807]}),
                         {"updated": 1})
        self.assertEqual(next(n["read_at"] for n in self.call("GET", "/notifications", "manager") if n["id"] == one),
                         first_read)
        self.assertEqual([n["id"] for n in self.call("GET", "/notifications?unread_only=true", "manager")], [unread])
        self.assertEqual(self.call("DELETE", "/notifications/read", "manager"), {"deleted": 2})
        self.assertEqual(self.call("DELETE", "/notifications/read", "manager"), {"deleted": 0})
        self.assertEqual([n["id"] for n in self.call("GET", "/notifications", "manager")], [unread])
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT id,read_at FROM notification WHERE id IN %s", (tuple(ids),))
            remaining = {row["id"]: row["read_at"] for row in cur.fetchall()}
        self.assertEqual(set(remaining), {unread, foreign_read, foreign_unread, other_read, other_unread})
        self.assertTrue(remaining[foreign_read] and remaining[other_read])
        self.assertIsNone(remaining[foreign_unread])
        self.assertIsNone(remaining[other_unread])
        self.assertEqual(self.call("POST", "/notifications/read", "manager", {}), {"updated": 1})
        self.assertEqual(self.call("POST", "/notifications/read", "manager", {}), {"updated": 0})
        self.assertEqual(self.call("GET", "/notifications?unread_only=true", "manager"), [])
        self.assertEqual(self.call("DELETE", "/notifications/read", "manager"), {"deleted": 1})
        self.assertEqual(self.call("GET", "/notifications", "manager"), [])

    def test_notification_invalid_input_and_revoked_access_do_not_change_messages(self):
        uid = self.staff["manager"]["user_id"]
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO notification(user_id,project_id,event_type,object_id,message) "
                        "VALUES(%s,%s,'order',0,'权限回归')", (uid, self.p))
            notice_id = cur.lastrowid
        self.call("GET", "/notifications", status=401)
        self.call("POST", "/notifications/read", data={}, status=401)
        self.call("DELETE", "/notifications/read", status=401)
        for ids in ([], [0], [-1], ["1"], [True]):
            self.call("POST", "/notifications/read", "manager", {"ids": ids}, 422)
        self.assertIsNone(self.call("GET", "/notifications", "manager")[0]["read_at"])
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_member SET enabled=0 WHERE project_id=%s AND user_id=%s", (self.p, uid))
        self.assertEqual(self.call("GET", "/notifications", "manager"), [])
        self.assertEqual(self.call("POST", f"/notifications/{notice_id}/read", "manager"), {"updated": False})
        self.assertEqual(self.call("POST", "/notifications/read", "manager", {}), {"updated": 0})
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE notification SET read_at=NOW(3) WHERE id=%s", (notice_id,))
        self.assertEqual(self.call("DELETE", "/notifications/read", "manager"), {"deleted": 0})
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT read_at FROM notification WHERE id=%s", (notice_id,))
            self.assertIsNotNone(cur.fetchone()["read_at"])

    def test_invitation_scope_expiry_rotation_and_single_use(self):
        uid = self.staff["worker"]["user_id"]
        url = f"/auth/activation-codes/{uid}"
        manager = self.headers(self.owner)
        for actor in (self.admin, self.ops, "worker", "safety"):
            self.call("POST", url, actor, status=403)
        self.call("POST", url, {}, status=401)
        form = {"username": self.prefix + "worker", "password": uuid4().hex}
        expired = self.call("POST", url, manager)["code"]
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE workflow_user SET activation_expires=UTC_TIMESTAMP()-INTERVAL 1 MINUTE "
                        "WHERE id=%s", (uid,))
        self.call("POST", "/auth/activate", {}, {**form, "code": expired}, 400)
        old = self.call("POST", url, manager)["code"]
        code = self.call("POST", url, manager)["code"]
        self.call("POST", "/auth/activate", {}, {**form, "code": old}, 400)
        self.call("POST", "/auth/activate", {}, {**form, "code": code, "password": form["username"]}, 422)
        self.assertNotIn(code, json.dumps(self.call("GET", "/users", manager)))
        self.call("POST", "/auth/activate", {}, {**form, "code": code})
        self.call("POST", "/auth/activate", {}, {**form, "code": code}, 400)
        self.call("POST", url, manager, status=409)
        self.call("GET", "/users/me", "worker", status=401)
        auth = self.headers(self.call("POST", "/auth/login", {}, form))
        self.assertEqual(self.call("GET", "/users/me", auth)["id"], uid)

    def test_account_and_auth(self):
        user = self.staff["safety"]
        url = f"/users/{user['user_id']}/rotate-token"
        self.call("POST", url, "worker", status=403)
        reset = self.call("POST", url, self.headers(self.owner))
        self.call("GET", "/users/me", "safety", status=401)
        self.assertEqual(self.call("GET", "/users/me", self.headers(reset))["id"], user["user_id"])

    def test_project_regions_sync_to_units_and_mixed_task_keeps_each_location(self):
        org = self.call("POST", "/organizations", data={
            "name": self.prefix + "监理", "org_type": "监理单位",
        }, status=201)["org_id"]
        supervisor = self.call("POST", "/users", data={
            "username": self.prefix + "jl", "real_name": "监理", "org_id": org,
        }, status=201)
        with transaction(ai.task_queue) as cur:
            cur.executemany("INSERT INTO project_party(project_id,org_type,org_id) VALUES(%s,%s,%s)", [
                (self.p, "施工企业", self.org), (self.p, "监理单位", org),
            ])
        self.call("PUT", f"/projects/{self.p}", data={
            "project_name": self.p, "city": "明州市（模拟）", "district": "海棠区",
        })
        self.call("PUT", f"/projects/{self.q}", data={
            "project_name": self.q, "city": "云川市（模拟）", "district": "青禾区",
        })
        for account in (self.owner, supervisor, self.staff["safety"]):
            rows = self.call("GET", "/projects", self.headers(account))
            project = next(p for p in rows if p["project_id"] == self.p)
            self.assertEqual((project["city"], project["district"]), ("明州市（模拟）", "海棠区"))
            self.assertEqual(set(project["parties"]), {"施工企业", "监理单位"})
            self.assertNotIn(self.q, {p["project_id"] for p in rows})
        created = self.call("POST", URL, data={"project_ids": [self.p, self.q]}, status=201)
        url = URL + "/" + created["task_id"]
        task = self.call("GET", url)
        self.assertEqual({p["city"] for p in task["locations"]}, {"明州市（模拟）", "云川市（模拟）"})
        self.assertEqual({p["district"] for p in task["projects"]}, {"海棠区", "青禾区"})
        self.call("GET", url, self.headers(self.owner), status=404)
        self.call("PUT", f"/projects/{self.p}", data={
            "project_name": self.p, "city": "澄江市（模拟）", "district": "临浦区",
        })
        updated = self.call("GET", url)
        self.assertIn("澄江市（模拟）", {p["city"] for p in updated["locations"]})

    def test_project_creation_is_atomic_and_three_parties_can_configure_staff(self):
        owner = {"name": self.prefix + "建设", "credit_code": sample_code()}
        contractor = {"name": self.prefix, "credit_code": sample_code()}
        supervisor = {"name": self.prefix + "监理", "credit_code": sample_code()}
        pid = self.prefix + "new"
        base = {
            "project_id": pid, "project_name": "项目流程集成测试", "project_address": "测试路",
            "construction_permit": pid, "owner": owner, "contractor": contractor, "supervisor": supervisor,
        }
        salt = int(self.prefix[:6], 16)
        permit, other_permit, new_permit = (
            image_bytes("#%06x" % (salt ^ rgb)) for rgb in (0, 0x0000FF, 0xFF0000)
        )

        def create(data, auth, file=permit):
            return self.client.post("/projects", headers=auth, data={"project": json.dumps(data)},
                                    files={"permit": ("测试许可证.png", file, "image/png")})

        staff = self.headers(self.staff["worker"])
        self.assertEqual(create(base, {}, permit).status_code, 401)
        bureau_org = self.call("POST", "/organizations", self.admin,
                               {"name": self.prefix + "住建局", "org_type": "住建局"}, 201)["org_id"]
        bureau = self.call("POST", "/users", self.admin, {
            "username": self.prefix + "bureau", "real_name": "住建局账号", "org_id": bureau_org,
        }, 201)
        bureau_auth = self.headers(bureau)
        self.assertEqual(create(base, bureau_auth, permit).status_code, 403)
        self.assertEqual(create(base, staff, b"not a permit").status_code, 422)
        other_company = {**contractor, "name": self.prefix + "其他施工单位"}
        self.assertEqual(create({**base, "contractor": other_company}, staff).status_code, 403)

        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [
                pool.submit(create, base, staff),
                pool.submit(create, {**base, "construction_permit": f" {pid.upper()} ", "project_id": pid + "-2"},
                            self.headers(self.owner), other_permit),
            ]
            responses = [job.result() for job in requests]
        self.assertEqual(sorted(r.status_code for r in responses), [201, 409], [r.text for r in responses])
        result = next(r.json() for r in responses if r.status_code == 201)
        self.assertEqual(result["project_status"], "待三方配置人员")
        pid = result["project_id"]
        uploaded_bytes = permit if pid == base["project_id"] else other_permit
        url = f"/projects/{pid}"
        self.assertEqual(create({**base, "project_id": pid + "-copy", "construction_permit": pid + "-copy"},
                                staff, uploaded_bytes).status_code, 409)
        self.assertEqual(create({**base, "project_id": pid, "construction_permit": pid + "-another"},
                                staff, new_permit).status_code, 409)

        def sign_in(party):
            self.call("POST", "/auth/login", {}, {"username": party["name"],
                      "password": party["credit_code"]}, 401)
            uid = next(u["id"] for u in self.call("GET", "/users", self.ops)
                       if u["username"] == party["name"])
            invite = self.call("POST", f"/auth/activation-codes/{uid}", self.ops)
            form = {"username": party["name"], "password": uuid4().hex}
            self.call("POST", "/auth/activate", {}, {**form, "code": invite["code"]})
            return self.headers(self.call("POST", "/auth/login", {}, form))

        owner_auth, supervisor_auth = map(sign_in, (owner, supervisor))
        firm_auth = self.headers(self.owner)
        # 许可证已登记三方时，无需等人员配置结束即可维护设备。
        for actor in (owner_auth, supervisor_auth, firm_auth):
            profile = self.call("GET", "/users/me", actor)
            self.assertIn("manage_equipment", profile["permissions"]["projects"][pid])
        device = dict(equipment_id="IMG-01", equipment_position="北门", kind="image", equipment_url="demo.png")
        self.call("POST", url + "/equipment", staff, device, 403)
        self.call("POST", url + "/equipment", firm_auth, device, 201)
        bound, = self.call("GET", url + "/equipment", owner_auth)
        self.call("PUT", url + "/equipment/" + str(bound["id"]), supervisor_auth,
                  dict(version=bound["version"], equipment_position="大门"))
        self.assertEqual(self.call("GET", url + "/equipment", bureau_auth)[0]["equipment_position"], "大门")
        self.call("POST", "/auth/login", data={
            "username": contractor["name"], "password": contractor["credit_code"],
        }, status=401)
        self.assertEqual(self.client.get(url + "/permit", headers=owner_auth).content, uploaded_bytes)
        detail = self.call("GET", url + "/onboarding", owner_auth)
        self.assertEqual([p["configured"] for p in detail["parties"]], [0, 0, 0])
        self.assertNotIn(owner["credit_code"], json.dumps(detail))
        self.call("PUT", url + "/members", staff,
                  {"user_id": self.staff["worker"]["user_id"], "role": "worker"}, 403)
        self.call("PUT", url + "/members", supervisor_auth,
                  {"user_id": self.staff["worker"]["user_id"], "role": "worker"}, 403)
        self.call("PUT", url + "/members", firm_auth,
                  {"user_id": self.staff["worker"]["user_id"], "role": "worker"})
        for auth, job, start in [(owner_auth, "owner_lead", "195"),
                                 (supervisor_auth, "chief_supervisor", "197")]:
            phone = start + f"{uuid4().int % 10**8:08d}"
            person = {"phone": phone, "real_name": "配置人员", "assignments": [{"project_id": pid, "role": job}]}
            self.call("POST", "/users", auth, {**person, "assignments": [{"project_id": pid, "role": "worker"}]}, 403)
            created = self.call("POST", "/users", auth, person, 201)
            self.call("POST", "/users", auth, person, 409)
            self.assertNotIn("access_token", created)
            self.call("POST", "/auth/login", {}, {"username": phone, "password": phone}, 401)
            code = self.call("POST", f"/auth/activation-codes/{created['user_id']}", auth)["code"]
            form = {"username": phone, "password": uuid4().hex}
            self.call("POST", "/auth/activate", {}, {**form, "code": code})
            signed_in = self.call("POST", "/auth/login", {}, form)
            profile = self.call("GET", "/users/me", self.headers(signed_in))
            self.assertEqual(profile["id"], created["user_id"])
            self.assertEqual(profile["account_level"], 2)
            self.assertEqual([(r["project_id"], r["role_code"]) for r in profile["roles"]], [(pid, job)])
        self.call("GET", url + "/onboarding", bureau_auth)
        self.assertEqual([p["configured"] for p in self.call("GET", url + "/onboarding", owner_auth)["parties"]],
                         [1, 1, 1])
        self.assertEqual(next(p for p in self.call("GET", "/projects", staff) if p["project_id"] == pid)
                         ["project_status"], "在建")
        url, result = self.run_task({"project_ids": [pid]}, firm_auth, legacy=False)
        self.assertEqual((result["success_count"], result["hazard_count"]), (1, 1))
        self.assertEqual(self.call("GET", url, firm_auth)["details"][0]["equipment_id"], "IMG-01")

    def test_workbench_role_pages_and_project_scope(self):
        def account(role, unit, *projects):
            org = self.call("POST", "/organizations", self.admin,
                            {"name": self.prefix + role, "org_type": unit}, 201)["org_id"]
            with transaction(ai.task_queue) as cur:
                user = issue(cur, self.prefix + role, role, 2, org)
            for pid in projects:
                self.call("PUT", f"/projects/{pid}/members", self.admin,
                          {"user_id": user["user_id"], "role": role})
            return self.headers(user)

        bureau_org = self.call("POST", "/organizations", self.admin,
                               {"name": self.prefix + "bureau", "org_type": "住建局"}, 201)["org_id"]
        bureau = self.call("POST", "/users", self.admin, {
            "username": self.prefix + "bureau_admin", "real_name": "住建局管理员", "org_id": bureau_org,
        }, 201)
        bureau_auth = self.headers(bureau)
        owner = account("owner_staff", "建设单位", self.p)
        reviewer = account("professional_supervisor", "监理单位", self.p)
        inspector = account("site_supervisor", "监理单位", self.q)

        my_access = self.call("GET", "/users/me", owner)["permissions"]
        self.assertEqual(my_access, {
            "global": sorted(["create_project", *OVERVIEW_ACCESS]),
            "projects": {self.p: ["inspect", "network", "projects", "reports", "tasks"]},
        })
        self.assertEqual([p["project_id"] for p in self.call("GET", "/projects", owner)], [self.p])
        self.call("GET", f"/projects/{self.q}/equipment", owner, status=403)
        self.call("GET", "/projects", status=401)
        self.call("GET", "/inspection/tasks", status=401)

        post = {"kind": "opinions", "content": "已完成现场核查。"}
        created = self.call("POST", f"/projects/{self.p}/notes", reviewer, post, 201)
        self.assertEqual((created["project_id"], created["content"]), (self.p, post["content"]))
        self.assertEqual(created["org_name"], self.prefix + "professional_supervisor")
        self.call("POST", f"/projects/{self.q}/notes", reviewer, post, 403)
        self.call("POST", f"/projects/{self.q}/notes", inspector, {"kind": "logs", "content": "巡查完成。"}, 201)
        opinions = self.call("GET", "/project-notes?kind=opinions", reviewer)
        self.assertEqual((opinions["total"], opinions["items"][0]["content"]), (1, post["content"]))
        self.assertEqual(
            self.call("GET", "/project-notes", reviewer, params={"kind": "opinions", "q": "现场核查"})["total"], 1
        )
        self.assertEqual(
            self.call("GET", "/project-notes", reviewer, params={"kind": "opinions", "q": "不存在的记录"})["total"], 0
        )
        self.call("GET", "/project-notes", reviewer, params={"kind": "opinions", "project_id": self.q}, status=403)
        self.call("POST", f"/projects/{self.prefix}missing/notes", self.admin, post, 404)
        self.call("POST", f"/projects/{self.p}/notes", reviewer, {"kind": "opinions", "content": " "}, 422)
        self.call("GET", "/project-notes?kind=logs", reviewer, status=403)

        bureau_me = self.call("GET", "/users/me", bureau_auth)
        self.assertEqual((bureau_me["account_level"], bureau_me["role_type"], bureau_me["roles"]), (1, "住建局", []))
        removed = {"lists", "orders", "progress", "reviews", "dispatch", "notify", "inbox"}
        self.assertEqual(set(bureau_me["permissions"]["global"]), set(ADMIN_ACCESS) - removed | {"manage_equipment"})
        self.assertTrue({self.p, self.q} <= {p["project_id"] for p in self.call("GET", "/projects", bureau_auth)})
        new_unit = self.call("POST", "/organizations", bureau_auth,
                             {"name": self.prefix + "新单位", "org_type": "施工企业"}, 201)
        unit_owner = self.call("POST", "/users", bureau_auth, {
            "username": self.prefix + "unit_owner", "real_name": "新单位主账号", "org_id": new_unit["org_id"],
        }, 201)
        self.assertEqual(unit_owner["account_level"], 1)
        self.call("GET", "/users/assignment-options", bureau_auth, status=403)
        for payload, status in [
            ({"username": self.prefix + "bureau_child_1", "real_name": "二级人员",
              "org_id": bureau_org, "parent_user_id": bureau["user_id"]}, 403),
            ({"username": self.prefix + "bureau_child_2", "real_name": "二级人员",
              "org_id": bureau_org, "assignments": [{"project_id": self.p, "role": "manager"}]}, 403),
            ({"username": self.prefix + "bureau_child_3", "real_name": "二级人员", "org_id": bureau_org}, 409),
        ]:
            self.call("POST", "/users", bureau_auth, payload, status)
        for actor in (bureau_auth, self.admin):
            self.call("PUT", f"/projects/{self.p}/members", actor, {
                "user_id": bureau["user_id"], "role": "regulator",
            }, 422)
        self.call("POST", URL, owner, {"project_ids": [self.p]}, 201)
        created = self.call("POST", URL, bureau_auth, {"project_ids": [self.q]}, 201)
        detail = f"{URL}/{created['task_id']}"
        self.call("GET", detail, status=401)
        self.call("POST", detail + "/start", owner, status=404)
        self.call("POST", detail + "/start", bureau_auth, status=202)
        for _ in range(120):
            finished = self.call("GET", detail + "/status", bureau_auth)
            if finished["finished"]:
                break
            time.sleep(0.05)
        self.assertTrue(finished["finished"])
        self.assertEqual(self.call("GET", detail, bureau_auth)["project_id"], self.q)

        subcontract = account("subcontract_lead", "施工企业", self.p)
        account("chief_supervisor", "监理单位", self.p)
        _, status = self.run_task({"project_ids": [self.p]}, self.admin)
        lid = status["projects"][0]["list_id"]
        order = self.call("POST", f"/rectification-lists/{lid}/orders", "manager", {
            "responsible_id": self.staff["worker"]["user_id"], "requirement": "修复", "deadline": "2099-01-01T00:00:00",
        }, 201)
        self.call("GET", f"/rectification-details/{order['details'][0]['detail_id']}", subcontract, status=403)
        self.call("GET", f"/rectification-lists/{lid}", subcontract, status=403)
        self.assertEqual(self.call("GET", "/rectifications?view=assigned", subcontract), [])

    def test_project_people_only_see_their_tasks_and_rectification_duties(self):
        worker = self.headers(self.staff["worker"])
        safety = self.headers(self.staff["safety"])
        dispatcher = self.headers(self.staff["dispatcher"])
        manager = self.headers(self.staff["manager"])
        org = self.call("POST", "/organizations", self.admin,
                        {"name": self.prefix + "监理", "org_type": "监理单位"}, 201)["org_id"]
        with transaction(ai.task_queue) as cur:
            supervisor = issue(cur, self.prefix + "supervisor", "监理", 2, org)
        self.call("PUT", f"/projects/{self.p}/members", self.admin,
                  {"user_id": supervisor["user_id"], "role": "chief_supervisor"})

        mine = self.call("POST", URL, worker, {"project_ids": [self.p]}, 201)["task_id"]
        theirs = self.call("POST", URL, safety, {"project_ids": [self.p]}, 201)["task_id"]
        path = f"{URL}/{mine}"
        for method, suffix in (("GET", ""), ("GET", "/status"), ("POST", "/start"),
                               ("GET", "/rectification-list"), ("GET", "/rectification-list?format=csv"),
                               ("POST", "/rectification-list")):
            self.call(method, path + suffix, safety, status=404)
        self.call("GET", path, self.ops, status=403)
        self.call("GET", path, self.headers(self.owner))
        with patch("backend.inspection.inspection_tasks.inspection_route", return_value=None):
            self.call("POST", path + "/start", worker, status=202)
        for _ in range(100):
            status = self.call("GET", path + "/status", worker)
            if status["finished"]:
                break
            time.sleep(0.05)
        self.assertTrue(status["finished"])
        self.call("GET", path + "/rectification-list", worker)
        self.assertEqual(self.client.get(path + "/rectification-list?format=csv", headers=worker).status_code, 200)
        task = self.call("GET", path, worker)
        console = FastAPI()
        console.include_router(console_router(ai.task_queue, self.root / "uploads"))
        with TestClient(
            console, base_url="http://127.0.0.1", client=("127.0.0.1", 8080)
        ) as local:
            page = local.get(URL, headers=worker).json()
            self.assertEqual([task["task_id"] for task in page["items"]], [mine])
            self.assertEqual(page["overview"]["tasks"], 1)
            self.assertEqual([task["task_id"] for task in local.get(URL, headers=safety).json()["items"]], [theirs])
            image = f"{path}/images/{task['details'][0]['id']}/0"
            self.assertEqual(local.get(image, headers=worker).status_code, 200)
            self.assertEqual(local.get(image, headers=safety).status_code, 404)

        lid = status["projects"][0]["list_id"]
        checklist = f"/rectification-lists/{lid}"
        self.call("GET", checklist, worker, status=403)
        self.call("GET", checklist, safety, status=403)
        visible_list = self.call("GET", "/rectification-lists", dispatcher)[0]
        self.assertEqual((visible_list["id"], visible_list["item_count"], visible_list["task_id"]), (lid, 2, None))
        items = self.call("GET", checklist, dispatcher)["items"]

        orders = []
        for actor, person, item in zip((dispatcher, manager), ("worker", "safety"), items):
            created = self.call("POST", checklist + "/orders", actor, {
                "responsible_id": self.staff[person]["user_id"], "item_ids": [item["item_id"]],
                "requirement": "测试整改", "deadline": "2099-01-01T10:00:00+08:00",
            }, 201)
            orders.append(created["details"][0]["detail_id"])
        first, second = (f"/rectification-details/{order}" for order in orders)
        for actor, own, other, expected in [(worker, first, second, orders[0]), (safety, second, first, orders[1]),
                                          (dispatcher, first, second, orders[0]), (manager, second, first, orders[1])]:
            self.assertEqual([r["detail_id"] for r in self.call("GET", "/rectifications", actor)], [expected])
            self.call("GET", own, actor)
            self.call("GET", other, actor, status=403)
            self.call("GET", other + "/evidence/before", actor, status=403)
        self.assertEqual([i["detail_id"] for i in self.call("GET", checklist, dispatcher)["items"]], [orders[0]])
        self.assertEqual(self.call("GET", "/rectification-lists", dispatcher)[0]["assigned_count"], 1)
        self.call("GET", checklist, self.ops, status=403)
        self.call("PUT", f"/projects/{self.p}/members", self.admin,
                  {"user_id": self.owner["user_id"], "role": "manager"})
        self.assertEqual(len(self.call("GET", checklist, self.headers(self.owner))["items"]), 2)
        self.assertFalse(any(n["event_type"] == "list" for n in self.call("GET", "/notifications", safety)))

        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE rectification_detail SET current_node='safety' WHERE id IN %s", (tuple(orders),))
        # The current reviewer can read the first item and cannot review their own second item.
        self.assertEqual([r["detail_id"] for r in self.call("GET", "/rectifications?view=reviews", safety)], [orders[0]])
        self.call("GET", first, safety)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE rectification_detail SET current_node='manager' WHERE id=%s", (orders[0],))
        self.call("GET", first, safety, status=403)

    def test_routes_notify_only_participants_and_failed_ai_reaches_reviewer(self):
        org_id = self.call("POST", "/organizations", self.admin,
                           {"name": self.prefix + "bureau_clearance", "org_type": "住建局"}, 201)["org_id"]
        bureau = self.call("POST", "/users", self.admin, {
            "username": self.prefix + "bureau_clearance", "real_name": "住建局审核人", "org_id": org_id,
        }, 201)
        bureau_auth = self.headers(bureau)
        org = self.call("POST", "/organizations", self.admin,
                        {"name": self.prefix + "monitor", "org_type": "监理单位"}, 201)["org_id"]
        with transaction(ai.task_queue) as cur:
            supervisor = issue(cur, self.prefix + "monitor", "监理负责人", 2, org)
        monitor = self.headers(supervisor)
        self.call("PUT", f"/projects/{self.p}/members", self.admin,
                  {"user_id": supervisor["user_id"], "role": "chief_supervisor"})
        self.model.return_value.hazards *= 2
        self.vision.return_value = review_verdict("fail", "仍发现问题")

        for source, initiator, reviewer, node in (
            ("bureau", bureau_auth, monitor, "supervisor"),
            ("supervision", monitor, monitor, "supervisor"),
            ("construction", "worker", "contractor", "contractor"),
        ):
            with self.subTest(source=source):
                if source == "construction":
                    self.call("PUT", f"/projects/{self.p}/members", self.admin,
                              {"user_id": self.staff["safety"]["user_id"], "role": "contractor"})
                task_url, status = self.run_task(
                    {"project_ids": [self.p]}, initiator, legacy=False,
                    creator=self.admin if source == "bureau" else None,
                )
                lid = status["projects"][0]["list_id"]
                base = f"/rectification-lists/{lid}"
                first_actor = monitor if source == "bureau" else "safety"
                report = self.call("GET", task_url, initiator)["projects"][0]["rectification"]
                self.assertEqual(report["state"], "handoff" if source == "bureau" else "claim")
                self.assertEqual(report["actions"], [])
                self.assertIsNone(report["list_id"])
                self.assertEqual(report["flow_id"], lid)
                flows = "/rectification-flows"
                flow_url = f"{flows}/{lid}"
                shared = self.call("GET", flow_url, initiator)
                starters = {"bureau": "住建局审核人", "supervision": "监理负责人", "construction": "worker"}
                self.assertEqual(shared["inspection_person"]["real_name"], starters[source])
                self.assertTrue(shared["inspection_person"]["org_name"])
                self.assertEqual(shared["eligible_workers"][0]["role_code"], "safety")
                participants = (initiator, reviewer, "safety", "manager", self.headers(self.owner))
                if source != "construction":
                    participants += (bureau_auth,)
                else:
                    for outsider in (bureau_auth, monitor):
                        self.call("GET", flow_url, outsider, status=404)
                        self.assertNotIn(lid, [r["id"] for r in self.call("GET", flows, outsider)["items"]])
                for participant in participants:
                    individual = self.call("GET", flow_url, participant)
                    expected_detection = participant in (reviewer, bureau_auth) or (
                        source == "construction" and participant == "safety"
                    )
                    self.assertEqual(individual["can_review_detection"], expected_detection)
                    self.assertEqual({key: value for key, value in individual.items() if key != "can_review_detection"},
                                     {key: value for key, value in shared.items() if key != "can_review_detection"})
                    self.assertIn(lid, [r["id"] for r in self.call("GET", flows, participant)["items"]])
                self.assertTrue(all(item["title"] and item["evidence"] for item in shared["items"]))
                self.assertTrue(all("original_path" not in item and "after_image" not in item for item in shared["items"]))
                self.assertEqual(report["eligible_safety_names"], None if source == "bureau" else ["safety"])
                self.assertEqual(report["assigned_safety_names"], [])
                profile = {"real_name": "safety", "org_name": self.prefix, "role_code": "safety"}
                self.assertEqual(report["eligible_safety_staff"], None if source == "bureau" else [profile])
                task_id = task_url.rsplit("/", 1)[-1]
                first_id = supervisor["user_id"] if source == "bureau" else self.staff["safety"]["user_id"]
                with transaction(ai.task_queue) as cur:
                    cur.execute("SELECT user_id FROM notification WHERE event_type='list' AND object_id=%s", (lid,))
                    self.assertEqual({r["user_id"] for r in cur.fetchall()}, {first_id})
                self.assertTrue(any(r["id"] == lid for r in self.call("GET", "/rectification-lists", first_actor)))
                checklist = self.call("GET", base, first_actor)
                self.assertEqual(checklist["rectification_route"], source)
                items = [checklist["items"][0]["item_id"]]
                self.call("GET", base, bureau_auth, status=404 if source == "construction" else 403)
                if source == "bureau":
                    self.call("POST", base + "/claim", "safety", {"item_ids": items}, 403)
                    order = self.call("POST", base + "/orders", monitor, {
                        "responsible_id": self.staff["safety"]["user_id"], "item_ids": items,
                        "requirement": "现场核验", "deadline": "2099-01-01T00:00:00",
                    }, 201)
                else:
                    order = self.call("POST", base + "/claim", "safety", {"item_ids": items}, 201)
                    self.call("POST", base + "/claim", "safety", {"item_ids": items}, 409)
                self.assertEqual(order["stages"], [node])
                report = self.call("GET", task_url, initiator)["projects"][0]["rectification"]
                self.assertEqual(report["assigned_safety_names"], ["safety"])
                self.assertEqual(report["assigned_safety_staff"], [profile])
                did = order["details"][0]["detail_id"]
                detail = f"/rectification-details/{did}"
                self.call("GET", detail, bureau_auth, status=404 if source == "construction" else 403)
                for approved in (False, True):
                    model_unavailable = source == "construction" and approved
                    self.vision.side_effect = ai.AnalysisError(503, "测试模型不可用") if model_unavailable else None
                    files = {"after": ("after.png", image_bytes("green"), "image/png")}
                    submitted = self.call("POST", detail + "/feedback", "safety",
                                          status=201, files=files, data_form="已整改")
                    self.assertEqual(submitted["current_node"], "recheck")
                    history = self.call("GET", detail, reviewer)
                    expected_result = "uncertain" if model_unavailable else "fail"
                    self.assertEqual((history["feedback"][-1]["result"], history["current_node"]), (expected_result, node))
                    review_flow = self.call("GET", flow_url, reviewer)
                    review_item = next(item for item in review_flow["items"] if item["item_id"] == items[0])
                    safety_person = {"real_name": "safety", "org_name": self.prefix,
                                     "role_codes": ["safety"], "account_level": 2}
                    self.assertEqual(review_item["worker_person"], safety_person)
                    self.assertEqual(review_item["upload_person"], safety_person)
                    self.assertEqual(history["upload_person"], safety_person)
                    if source == "bureau":
                        self.assertEqual(review_item["handoff_person"]["real_name"], "监理负责人")
                        self.assertIn("chief_supervisor", review_item["handoff_person"]["role_codes"])
                    reviewer_profile = (
                        {"real_name": "监理负责人", "org_name": self.prefix + "monitor", "role_code": "chief_supervisor"}
                        if node == "supervisor" else
                        {"real_name": "contractor", "org_name": self.prefix, "role_code": "contractor"}
                    )
                    self.assertEqual(review_item["eligible_reviewers"], [reviewer_profile])
                    self.assertEqual(review_item["review_detail_id"], did)
                    safety_flow = self.call("GET", flow_url, "safety")
                    visible_item = next(item for item in safety_flow["items"] if item["item_id"] == items[0])
                    self.assertEqual(visible_item["description"], "已整改")
                    self.assertTrue(visible_item["has_after"])
                    flow_photo = f"{flow_url}/items/{items[0]}/evidence/after?feedback_id={submitted['feedback_id']}"
                    image_reply = self.client.get(flow_photo, headers=initiator if isinstance(initiator, dict)
                                                  else self.headers(self.staff[initiator]))
                    self.assertEqual(image_reply.status_code, 200, image_reply.text[:100])
                    self.assertEqual(image_reply.content, image_bytes("green"))
                    self.call("GET", f"{flow_url}/items/{items[0]}/evidence/after?feedback_id=999999",
                              initiator, status=409)
                    self.assertEqual(visible_item["eligible_reviewers"], [reviewer_profile])
                    self.assertNotIn("review_detail_id", visible_item)
                    queue = "/rectifications?view=reviews&task_id="
                    self.assertIn(did, [r["detail_id"] for r in self.call("GET", queue + task_id, reviewer)])
                    self.assertEqual(self.call("GET", queue + "another-batch", reviewer), [])
                    body = {"feedback_id": submitted["feedback_id"], "node": node, "approved": approved, "opinion": "现场核验"}
                    self.call("POST", detail + "/approve", bureau_auth, body, 404 if source == "construction" else 403)
                    self.call("POST", detail + "/approve", "manager", body, 403)
                    result = self.call("POST", detail + "/approve", reviewer, body)
                    self.assertEqual(result["current_node"], "done" if approved else "rejected")
                    shared = self.call("GET", flow_url, initiator)
                    item = next(item for item in shared["items"] if item["item_id"] == items[0])
                    self.assertEqual(item["current_node"], result["current_node"])
                    self.assertEqual(item["reviewed_by"], reviewer_profile)
                    self.assertNotIn("review_detail_id", item)
                    safety_flow = self.call("GET", flow_url, "safety")
                    self.assertEqual(safety_flow["can_review_detection"], source == "construction")
                    self.assertEqual({key: value for key, value in safety_flow.items() if key != "can_review_detection"},
                                     {key: value for key, value in shared.items() if key != "can_review_detection"})
                self.assertEqual(self.call("GET", "/notifications", bureau_auth), [])
                with transaction(ai.task_queue) as cur:
                    cur.execute(
                        "SELECT user_id,event_type FROM notification WHERE object_id=%s AND event_type IN "
                        "('review','rejected','done')", (did,),
                    )
                    events = {(r["user_id"], r["event_type"]) for r in cur.fetchall()}
                review_id = supervisor["user_id"] if node == "supervisor" else self.staff["contractor"]["user_id"]
                safety_id = self.staff["safety"]["user_id"]
                expected = {(review_id, "review"), (safety_id, "rejected"), (safety_id, "done")}
                if source == "bureau":
                    expected.add((review_id, "done"))
                self.assertEqual(events, expected)

                batch_items = [item["item_id"] for item in checklist["items"][1:3]]
                if source == "bureau":
                    batch = self.call("POST", base + "/orders", monitor, {
                        "responsible_id": safety_id, "item_ids": batch_items,
                        "requirement": "现场复核", "deadline": "2099-01-01T00:00:00",
                    }, 201)
                else:
                    batch = self.call("POST", base + "/claim", "safety", {"item_ids": batch_items}, 201)
                batch_entries = [{"detail_id": detail["detail_id"], "description": "现场已整改"}
                                 for detail in batch["details"]]
                self.vision.side_effect = None
                response = self.client.post(
                    "/rectification-feedback/batch",
                    headers=self.headers(self.staff["safety"]),
                    data={"entries": json.dumps(batch_entries)},
                    files=[("after", (f"{index}.png", image_bytes(color), "image/png"))
                           for index, color in enumerate(("blue", "green"))],
                )
                self.assertEqual(response.status_code, 201, response.text)
                pending = self.call("GET", "/rectifications?view=reviews&task_id=" + task_id, reviewer)
                self.assertEqual(len(pending), 2)
                self.assertTrue(all(item["can_review"] and item["current_node"] == node for item in pending))
                batch_results = self.call("POST", "/rectification-reviews/batch", reviewer, {
                    "items": [{"detail_id": item["detail_id"], "feedback_id": item["feedback_id"], "node": node}
                              for item in pending],
                    "approved": True, "opinion": "已逐条核实现场整改",
                })["items"]
                self.assertEqual([item["current_node"] for item in batch_results], ["done", "done"])

    def test_flow_scope_uses_registered_organizations_and_recorded_handlers(self):
        def unit(label, unit_type):
            with transaction(ai.task_queue) as cur:
                cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,%s)", (self.prefix + label, unit_type))
                org_id = cur.lastrowid
                account = issue(cur, self.prefix + label, label, 1, org_id)
            return org_id, account

        _, bureau = unit("bureau", "住建局")
        monitor_id, monitor = unit("monitor", "监理单位")
        _, external_monitor = unit("external_monitor", "监理单位")
        new_contractor, contractor = unit("replacement", "施工企业")
        bureau_auth = self.headers(bureau)
        with transaction(ai.task_queue) as cur:
            cur.execute(
                "INSERT INTO project_party(project_id,org_type,org_id) VALUES(%s,'监理单位',%s),(%s,'施工企业',%s)",
                (self.p, monitor_id, self.p, self.org),
            )
            cur.execute(
                "INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,'supervisor'),(%s,%s,'supervisor')",
                (self.p, monitor["user_id"], self.p, external_monitor["user_id"]),
            )
        task_url, started = self.run_task({"project_ids": [self.p]}, self.headers(monitor), legacy=False)
        lid = started["projects"][0]["list_id"]
        _, historical = self.run_task({"project_ids": [self.q]})
        old_id = historical["projects"][0]["list_id"]
        base = f"/rectification-lists/{lid}"
        flows = "/rectification-flows"
        flow_url = f"{flows}/{lid}"

        for actor in (self.headers(self.owner), self.headers(monitor), bureau_auth):
            self.call("GET", flow_url, actor)
            self.assertIn(lid, [r["id"] for r in self.call("GET", flows, actor)["items"]])
        outside = self.headers(external_monitor)
        self.call("GET", flow_url, outside, status=404)
        self.assertNotIn(lid, [r["id"] for r in self.call("GET", flows, outside)["items"]])
        outside_report = self.call("GET", task_url, outside)
        self.assertIsNone(outside_report["projects"][0]["rectification"])
        self.call("GET", f"{flows}/{old_id}", bureau_auth)
        self.assertIn(old_id, [r["id"] for r in self.call("GET", flows, bureau_auth)["items"]])
        self.call("GET", f"{flows}/{old_id}", self.headers(self.owner), status=404)
        self.call("GET", base, bureau_auth, status=403)

        checklist = self.call("GET", base, "safety")
        self.call("POST", base + "/claim", "safety", {"item_ids": [checklist["items"][0]["item_id"]]}, 201)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE project_party SET org_id=%s WHERE project_id=%s AND org_type='施工企业'",
                        (new_contractor, self.p))
            cur.execute("UPDATE task SET creator_id=%s,inspection_started_by=%s WHERE task_id=%s",
                        (bureau["user_id"], bureau["user_id"], task_url.rsplit("/", 1)[-1]))
        self.call("GET", flow_url, self.headers(contractor))
        self.call("GET", flow_url, self.headers(self.owner))
        self.call("GET", base, self.headers(contractor), status=403)

    def test_construction_self_inspections_are_private_across_all_entry_points(self):
        from backend.inspection.project_inspection import notify
        from backend.inspection.remediation import report_rectification
        outsiders = []
        for label, kind, role in (("bureau_private", "住建局", None),
                                  ("monitor_private", "监理单位", "supervisor"),
                                  ("peer_private", "施工企业", "contractor"),
                                  ("owner_private", "建设单位", "owner_lead")):
            with transaction(ai.task_queue) as cur:
                # All units share this project; project access must not grant self-inspection access.
                cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,%s)", (self.prefix + label, kind))
                person = issue(cur, self.prefix + label, label, 1, cur.lastrowid)
                if role:
                    cur.execute("INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,%s)",
                                (self.p, person["user_id"], role))
            outsiders.append(self.headers(person))
        self.model.return_value.hazards *= 2
        private_lists = []
        for mode in ("project", "equipment", "network", "legacy"):
            with self.subTest(mode=mode):
                body = {"equipment_ids": ["same"], "project_id": self.p} if mode == "equipment" else {"project_ids": [self.p]}
                url, result = self.run_task(body, "worker", legacy=False)
                tid = url.rsplit("/", 1)[-1]
                lid = result["projects"][0]["list_id"]
                private_lists.append(lid)
                base, flow = f"/rectification-lists/{lid}", f"/rectification-flows/{lid}"
                checklist = self.call("GET", base, "safety")
                order = self.call("POST", base + "/claim", "safety",
                                  {"item_ids": [i["item_id"] for i in checklist["items"]]}, 201)
                dids = [d["detail_id"] for d in order["details"]]
                did = dids[0]
                feedback = self.call("POST", f"/rectification-details/{did}/feedback", "safety", status=201,
                                     files={"after": ("after.png", image_bytes("blue"), "image/png")}, data_form="已整改")
                fid = feedback["feedback_id"]
                with transaction(ai.task_queue) as cur:
                    if mode == "network":
                        cur.execute("UPDATE task SET inspection_mode='network' WHERE task_id=%s", (tid,))
                    if mode == "legacy":
                        cur.execute("UPDATE task SET rectification_route=NULL,inspection_started_by=NULL WHERE task_id=%s", (tid,))
                    for auth in outsiders:
                        cur.execute("SELECT id FROM workflow_user WHERE token_hash=%s", (digest(auth['Authorization'][7:]),))
                        uid = cur.fetchone()["id"]
                        for event, oid in (("list", lid), ("order", order["order_id"]),
                                           ("review", did), ("rejected", did), ("done", did)):
                            notify(cur, self.p, event, oid, "不应发送的自查消息", user=uid)
                            cur.execute("SELECT COUNT(*) n FROM notification WHERE user_id=%s AND event_type=%s AND object_id=%s", (uid, event, oid))
                            self.assertEqual(cur.fetchone()["n"], 0)
                            # Simulate an old notification issued before privacy enforcement.
                            cur.execute("INSERT INTO notification(project_id,user_id,event_type,object_id,message) VALUES(%s,%s,%s,%s,%s)",
                                        (self.p, uid, event, oid, "历史自查消息"))
                for auth in outsiders:
                    for target in (flow, base, base + "/assignees", f"/rectification-details/{did}",
                                   f"/rectification-details/{did}/evidence/before",
                                   f"{flow}/items/{checklist['items'][0]['item_id']}/evidence/after?feedback_id={fid}",
                                   url, url + "/status", url + "/rectification-list?format=csv"):
                        self.call("GET", target, auth, status=404)
                    self.assertNotIn(lid, {r["id"] for r in self.call("GET", "/rectification-flows", auth)["items"]})
                    self.assertNotIn(lid, {r["id"] for r in self.call("GET", "/rectification-lists", auth)})
                    self.assertEqual(self.call("GET", "/rectifications?view=progress&task_id=" + tid, auth), [])
                    self.assertEqual(self.call("GET", "/rectifications?view=reviews&task_id=" + tid, auth), [])
                    self.assertEqual(self.call("GET", "/notifications", auth), [])
                    self.assertEqual(self.call("POST", "/notifications/read", auth, {})["updated"], 0)
                    self.call("POST", base + "/claim", auth, {"item_ids": [checklist["items"][0]["item_id"]]}, 404)
                    self.call("POST", f"/rectification-details/{did}/approve", auth,
                              {"feedback_id": fid, "node": "contractor", "approved": True, "opinion": "越权"}, 404)
                    self.call("POST", "/rectification-reviews/batch", auth, {
                        "items": [{"detail_id": value, "feedback_id": fid, "node": "contractor"} for value in dids[:2]],
                        "approved": True, "opinion": "越权批量审核",
                    }, 404)
                    response = self.client.post("/rectification-feedback/batch", headers=auth,
                        data={"entries": json.dumps([{"detail_id": value, "description": "越权整改"} for value in dids[:2]])},
                        files=[("after", ("after.png", image_bytes(color), "image/png")) for color in ("green", "blue")])
                    self.assertEqual(response.status_code, 404, response.text)
                    with transaction(ai.task_queue) as cur:
                        cur.execute("SELECT u.*,o.org_type role_type FROM workflow_user u LEFT JOIN organization o ON o.id=u.org_id WHERE u.token_hash=%s",
                                    (digest(auth['Authorization'][7:]),))
                        actor = cur.fetchone()
                        self.assertEqual(report_rectification(cur, actor, (tid,)), {})
                for auth in ("safety", "manager", "contractor", self.headers(self.owner)):
                    self.call("GET", flow, auth)
                self.call("POST", "/rectification-flows/delete", outsiders[0], {"ids": [lid]}, 403)
                self.call("POST", "/inspection/tasks/delete", outsiders[0], {"ids": [tid]}, 403)
        self.assertEqual(len(set(private_lists)), 4)
        public_url, public = self.run_task({"project_ids": [self.p]}, outsiders[0], legacy=False)
        public_list = public["projects"][0]["list_id"]
        # Mixed selections fail as a whole; an authorized record is not partially deleted.
        self.call("POST", "/rectification-flows/delete", outsiders[0],
                  {"ids": [public_list, private_lists[0]]}, 403)
        self.call("POST", "/inspection/tasks/delete", outsiders[0],
                  {"ids": [public_url.rsplit('/', 1)[-1], tid]}, 403)
        self.call("GET", public_url, outsiders[0])
        self.call("GET", f"/rectification-flows/{public_list}", outsiders[0])

    def test_inspection_deletion_is_atomic_and_closes_associated_flows(self):
        self.enterContext(patch("backend.api.console_routes.check_local"))
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (self.prefix + "bureau",))
            bureau = issue(cur, self.prefix + "bureau", "住建局", 1, cur.lastrowid)
        authority = self.headers(bureau)
        urls = []
        for mode in ("project", "random", "network"):
            url, result = self.run_task({"project_ids": [self.p]}, authority, legacy=False)
            tid = url.rsplit("/", 1)[-1]
            with transaction(ai.task_queue) as cur:
                cur.execute("UPDATE task SET inspection_mode=%s WHERE task_id=%s", (mode, tid))
            urls.append((url, tid, result["projects"][0]["list_id"]))
            criteria = {"project": "active", "random": "random", "network": "network"}[mode]
            index = self.call("GET", "/inspection/tasks?mode=" + criteria, authority)
            self.assertTrue(next(row for row in index["items"] if row["task_id"] == tid)["can_delete"])
            selectable = self.call("GET", "/inspection/tasks?deletable=true&mode=" + criteria, authority)
            self.assertIn(tid, {row["task_id"] for row in selectable["items"]})
        delete_url = "/inspection/tasks/delete"
        self.call("POST", delete_url, "safety", {"ids": [urls[0][1]]}, 403)
        self.call("POST", delete_url, self.ops, {"ids": [urls[0][1]]}, 403)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE task SET status=1 WHERE task_id=%s", (urls[-1][1],))
        self.call("POST", delete_url, authority, {"ids": [r[1] for r in urls]}, 409)
        with transaction(ai.task_queue) as cur:
            cur.execute("UPDATE task SET status=2 WHERE task_id=%s", (urls[-1][1],))
        for url, _, _ in urls:
            self.call("GET", url, authority)
        self.assertEqual(self.call("POST", delete_url, authority, {"ids": [r[1] for r in urls]})["deleted"], 3)
        for url, _, lid in urls:
            for suffix in ("", "/status", "/rectification-list"):
                self.call("GET", url + suffix, authority, status=404)
            self.call("POST", url + "/start", authority, status=404)
            self.call("GET", f"/rectification-flows/{lid}", authority, status=404)
        self.call("POST", delete_url, authority, {"ids": [urls[0][1]]}, 409)

        for reviewer in ("contractor", "manager"):
            url, _ = self.run_task({"project_ids": [self.p]}, reviewer, legacy=False)
            tid = url.rsplit("/", 1)[-1]
            row = next(row for row in self.call("GET", "/inspection/tasks", reviewer)["items"] if row["task_id"] == tid)
            self.assertEqual(bool(row["can_delete"]), reviewer == "contractor")
            self.call("POST", delete_url, reviewer, {"ids": [tid]}, status=200 if reviewer == "contractor" else 403)
        other_url, _ = self.run_task({"project_ids": [self.p]}, "manager", legacy=False)
        other_tid = other_url.rsplit("/", 1)[-1]
        self.call("GET", other_url, "contractor")
        self.assertIn(other_tid, {row["task_id"] for row in self.call("GET", "/inspection/tasks", "contractor")["items"]})
        mixed_url, _ = self.run_task({"project_ids": [self.p, self.q]}, authority, legacy=False)
        mixed_tid = mixed_url.rsplit("/", 1)[-1]
        self.call("POST", delete_url, "contractor", {"ids": [other_tid, mixed_tid]}, 403)
        self.call("GET", other_url, "contractor")
        self.call("POST", delete_url, "contractor", {"ids": [other_tid]})

    def test_flow_deletion_requires_review_scope_and_closes_pending_work(self):
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'住建局')", (self.prefix + "bureau",))
            bureau = issue(cur, self.prefix + "bureau", "住建局", 1, cur.lastrowid)
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,'监理单位')", (self.prefix + "monitor",))
            monitor = issue(cur, self.prefix + "monitor", "监理负责人", 2, cur.lastrowid)
        monitor_auth = self.headers(monitor)
        bureau_auth = self.headers(bureau)
        self.call("PUT", f"/projects/{self.p}/members", self.admin,
                  {"user_id": monitor["user_id"], "role": "chief_supervisor"})
        task_url, task = self.run_task({"project_ids": [self.p]}, "worker", legacy=False)
        list_id = task["projects"][0]["list_id"]
        _, other = self.run_task({"project_ids": [self.p]}, bureau_auth, legacy=False)
        other_id = other["projects"][0]["list_id"]
        base = f"/rectification-lists/{list_id}"
        items = self.call("GET", base, "safety")["items"]
        order = self.call("POST", base + "/claim", "safety", {"item_ids": [items[0]["item_id"]]}, 201)
        detail_id = order["details"][0]["detail_id"]
        detail_url = f"/rectification-details/{detail_id}"
        feedback = self.call("POST", detail_url + "/feedback", "safety", status=201,
                             files={"after": ("after.png", image_bytes("blue"), "image/png")}, data_form="已整改")
        flows = "/rectification-flows"
        for actor, allowed in ((bureau_auth, {other_id}), ("contractor", {list_id}),
                               (monitor_auth, {other_id}), ("safety", set()), (self.admin, {other_id})):
            index = self.call("GET", flows, actor)
            visible = {row["id"] for row in index["items"] if row["can_delete"]}
            selectable = {row["id"] for row in self.call("GET", flows + "/deletable", actor)}
            self.assertEqual(visible & {list_id, other_id}, allowed)
            self.assertEqual(selectable & {list_id, other_id}, allowed)
        self.call("POST", flows + "/delete", "safety", {"ids": [list_id]}, 403)
        self.call("POST", flows + "/delete", self.ops, {"ids": [list_id]}, 403)
        self.call("POST", flows + "/delete", monitor_auth, {"ids": [other_id, list_id]}, 403)
        self.call("GET", f"{flows}/{other_id}", bureau_auth)
        self.assertEqual(self.call("POST", flows + "/delete", "contractor", {"ids": [list_id]})["deleted"], 1)
        for actor in (bureau_auth, "safety", "contractor"):
            self.call("GET", f"{flows}/{list_id}", actor, status=404)
            self.assertNotIn(list_id, {r["id"] for r in self.call("GET", flows, actor)["items"]})
        self.call("GET", base, "safety", status=404)
        self.call("GET", detail_url, "contractor", status=404)
        self.call("POST", detail_url + "/approve", "contractor",
                  {"feedback_id": feedback["feedback_id"], "node": "contractor", "approved": True, "opinion": "通过"}, 404)
        self.assertNotIn(detail_id, {r["detail_id"] for r in self.call("GET", "/rectifications?view=reviews", "contractor")})
        self.assertFalse(any(row["object_id"] == detail_id and row["event_type"] == "review"
                             for row in self.call("GET", "/notifications", "contractor")))
        self.assertIsNone(self.call("POST", task_url + "/rectification-list", "worker")["projects"][0]["list_id"])
        project = self.call("GET", task_url, "worker")["projects"][0]
        self.assertIsNone(project["rectification"])
        self.assertGreater(project["hazard_count"], 0)
        with transaction(ai.task_queue) as cur:
            cur.execute("SELECT deleted_at,deleted_by FROM rectification_list WHERE id=%s", (list_id,))
            audit = cur.fetchone()
            self.assertIsNotNone(audit["deleted_at"])
            self.assertEqual(audit["deleted_by"], self.staff["contractor"]["user_id"])
            cur.execute("SELECT COUNT(*) n FROM rectification_feedback WHERE detail_id=%s", (detail_id,))
            self.assertEqual(cur.fetchone()["n"], 1)
        self.call("POST", flows + "/delete", bureau_auth, {"ids": [list_id, other_id]}, 409)
        self.assertEqual(self.call("POST", flows + "/delete", bureau_auth, {"ids": [other_id]})["deleted"], 1)

    def test_batch_feedback_preserves_individual_evidence_and_rejects_partial_writes(self):
        _, status = self.run_task({"project_ids": [self.p]}, "worker", legacy=False)
        lid = status["projects"][0]["list_id"]
        base = f"/rectification-lists/{lid}"
        items = self.call("GET", base, "safety")["items"]
        detail_ids = [
            self.call("POST", base + "/claim", "safety", {"item_ids": [item["item_id"]]}, 201)["details"][0]["detail_id"]
            for item in items
        ]
        evidence = [image_bytes("blue"), image_bytes("green")]
        entries = [{"detail_id": did, "round_no": 0, "description": f"已完成 {did} 对应整改"} for did in detail_ids]

        def submit(actor, images, payload=entries):
            return self.client.post(
                "/rectification-feedback/batch",
                headers=self.headers(self.staff[actor]),
                data={"entries": json.dumps(payload)},
                files=[("after", (f"{i}.png", content, "image/png")) for i, content in enumerate(images)],
            )

        self.assertEqual(submit("manager", evidence).status_code, 403)
        self.assertEqual(submit("safety", evidence[:1]).status_code, 422)
        self.assertEqual(submit("safety", evidence, [entries[0], entries[0]]).status_code, 422)
        self.assertEqual(submit("safety", [evidence[0], b"invalid"]).status_code, 415)
        self.assertEqual(list(ai.UPLOAD_DIR.glob("feedback_*")), [])
        for did in detail_ids:
            self.assertEqual(self.call("GET", f"/rectification-details/{did}", "safety")["feedback"], [])

        entries.reverse()
        evidence.reverse()
        self.vision.return_value = review_verdict("fail", "待现场审核")
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: submit("safety", evidence), range(2)))
        self.assertEqual(sorted(response.status_code for response in responses), [201, 409])
        saved = next(response.json()["items"] for response in responses if response.status_code == 201)
        self.assertEqual([result["detail_id"] for result in saved], [entry["detail_id"] for entry in entries])
        self.assertEqual(len(list(ai.UPLOAD_DIR.glob("feedback_*"))), 2)
        self.assertEqual(submit("safety", evidence).status_code, 409)
        for entry, photo in zip(entries, evidence):
            detail = f"/rectification-details/{entry['detail_id']}"
            row = self.call("GET", detail, "contractor")
            self.assertEqual(row["current_node"], "contractor")
            self.assertEqual(len(row["feedback"]), 1)
            self.assertEqual(row["feedback"][0]["result"], "fail")
            self.assertEqual(row["feedback"][0]["description"], entry["description"])
            response = self.client.get(detail + "/evidence/after", headers=self.headers(self.staff["safety"]))
            self.assertEqual(response.content, photo)

        queue = self.call("GET", "/rectifications?view=reviews", "contractor")
        self.assertTrue(all(row["can_review"] and row["feedback_id"] and row["review_result"] == "fail" for row in queue))
        view_only = self.call("GET", "/rectifications?view=reviews", self.admin)
        self.assertFalse(any(row["can_review"] for row in view_only if row["detail_id"] in detail_ids))
        reviews = [
            {"detail_id": result["detail_id"], "feedback_id": result["feedback_id"], "node": "contractor"}
            for result in saved
        ]
        review_url = "/rectification-reviews/batch"
        reject = {"items": reviews, "approved": False, "opinion": "补充能照到整改位置的照片"}
        self.call("POST", review_url, "manager", reject, 403)
        self.call("POST", review_url, "contractor", {**reject, "items": [reviews[0], reviews[0]]}, 422)
        stale = [reviews[0], {**reviews[1], "feedback_id": reviews[1]["feedback_id"] + 1}]
        self.call("POST", review_url, "contractor", {**reject, "items": stale}, 409)
        for review in reviews:
            history = self.call("GET", f"/rectification-details/{review['detail_id']}", "safety")
            self.assertEqual(history["current_node"], "contractor")
            self.assertEqual(history["approvals"], [])

        self.assertEqual([item["current_node"] for item in self.call("POST", review_url, "contractor", reject)["items"]],
                         ["rejected", "rejected"])
        second_round = [{**entry, "round_no": 1} for entry in entries]
        resubmitted = submit("safety", evidence, second_round)
        self.assertEqual(resubmitted.status_code, 201, resubmitted.text)
        self.call("POST", review_url, "contractor", reject, 409)
        approved = {
            "items": [{"detail_id": r["detail_id"], "feedback_id": r["feedback_id"], "node": "contractor"}
                      for r in resubmitted.json()["items"]],
            "approved": True,
            "opinion": "现场已复核",
        }
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(lambda _: self.client.post(
                review_url, headers=self.headers(self.staff["contractor"]), json=approved
            ), range(2)))
        self.assertEqual(sorted(r.status_code for r in attempts), [200, 409])
        self.assertEqual(self.call("GET", base, "safety")["items"][0]["current_node"], "done")
        for did in detail_ids:
            history = self.call("GET", f"/rectification-details/{did}", "safety")
            self.assertEqual(history["current_node"], "done")
            self.assertEqual([approval["opinion"] for approval in history["approvals"]], [reject["opinion"], approved["opinion"]])

    def test_child_creation_and_login(self):
        username = self.prefix + "_new"
        credentials = {"username": username, "password": uuid4().hex}
        body = dict(credentials, real_name="测试人员", phone="13800000000", account_level=1,
                    org_name=self.prefix, org_type="施工企业", credit_code=sample_code())
        register = "/auth/register"
        invalid = self.client.post(register, json={**body, "password": "short!"})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn("short!", invalid.text)
        for bad in ({"account_level": 0}, {"account_level": 2}, {"org_type": "其他"}, {"phone": "123"}):
            self.call("POST", register, {}, {**body, **bad}, 422)
        self.call("POST", register, {}, body, 409)
        self.call("POST", "/auth/login", {}, credentials, 401)
        owner = self.headers(self.owner)
        child = dict(credentials, real_name="测试人员", phone=body["phone"])
        self.call("POST", "/users", self.admin, dict(child, org_id=self.org), 409)
        self.call("POST", "/users", self.admin, dict(child, parent_user_id=self.owner["user_id"]), 403)
        self.call("POST", "/users", owner, dict(child, org_id=self.org + 1), 403)
        self.call("POST", "/users", owner, dict(child, parent_user_id=self.root_user["user_id"]), 403)
        self.call("POST", "/users", "worker", child, 403)
        created = self.call("POST", "/users", owner, child, 201)
        self.assertEqual(created["account_level"], 2)
        self.call("POST", "/auth/login", {}, {**credentials, "password": "incorrect"}, 401)
        auth = self.headers(self.call("POST", "/auth/login", {}, credentials))
        previous = auth
        auth = self.headers(self.call("POST", "/auth/login", {}, credentials))
        self.call("GET", "/users/me", previous, status=401)
        me = self.call("GET", "/users/me", auth)
        self.assertEqual(me["roles"], [])
        self.assertEqual(me["role_type"], "施工企业")
        self.assertEqual(me["parent_user_id"], self.owner["user_id"])
        self.assertTrue(me["login_date"])
        self.assertNotIn("password_hash", me)
        self.call("GET", "/users", auth, status=403)
        self.call("POST", "/auth/logout", auth)
        self.call("GET", "/users/me", auth, status=401)
        rows = self.call("GET", "/users", owner)
        self.assertTrue(all(r["org_id"] == self.org for r in rows))
        self.assertIn(me["id"], rows[0]["child_user_ids"])
        self.assertFalse(any("password_hash" in r for r in rows))

    def test_create_child_with_project_roles(self):
        owner = self.headers(self.owner)
        options = "/users/assignment-options"
        self.call("GET", options, "worker", status=403)
        self.call("GET", options, self.admin, status=403)
        self.call("PUT", f"/projects/{self.q}/members", self.admin,
                  {"user_id": self.staff["worker"]["user_id"], "role": "worker"})
        projects = {r["project_id"]: r["roles"] for r in self.call("GET", options, owner)}
        self.assertEqual(set(projects), {self.p, self.q})
        self.assertEqual(projects[self.q], ["worker"])
        assignments = [
            {"project_id": self.p, "role": "manager", "receive_notice": False},
            {"project_id": self.p, "role": "safety"},
            {"project_id": self.q, "role": "worker"},
        ]
        body = {"username": self.prefix+"member", "real_name": "多项目人员", "assignments": assignments}
        self.call("POST", "/users", self.admin, body, 403)
        self.call("POST", "/users", "worker", body, 403)
        self.call("POST", "/users", owner, dict(body, assignments=assignments*2), 422)
        self.call("POST", "/users", owner, dict(body, assignments=[
            *assignments, {"project_id": self.q, "role": "manager"}]), 403)
        created = self.call("POST", "/users", owner, body, 201)
        auth = self.headers(created)
        me = self.call("GET", "/users/me", auth)
        self.assertEqual({(r["project_id"], r["role_code"]) for r in me["roles"]},
                         {(self.p, "manager"), (self.p, "safety"), (self.q, "worker")})
        entry = next(r for r in self.call("GET", "/users", owner) if r["id"] == created["user_id"])
        self.assertEqual(len(entry["assignments"]), 3)
        self.assertEqual({r["role"]: bool(r["receive_notice"]) for r in entry["assignments"]},
                         {"manager": False, "safety": True, "worker": True})
        self.call("GET", f"/projects/{self.q}/members", auth)
        self.call("PUT", f"/projects/{self.q}/members", owner,
                  {"user_id": created["user_id"], "role": "manager"}, 403)

    def test_owner_scope_and_revocation(self):
        org = self.call("POST", "/organizations", self.admin,
                        {"name": self.prefix+"监理", "org_type": "监理单位"}, 201)["org_id"]
        other = self.call("POST", "/users", self.admin,
                          {"username": self.prefix+"another", "real_name": "另一单位", "org_id": org}, 201)
        auth = self.headers(other)
        self.assertEqual(self.call("GET", "/users/assignment-options", auth), [])
        body = {"username": self.prefix+"another_child", "real_name": "测试人员",
                "assignments": [{"project_id": self.p, "role": "supervisor"}]}
        self.call("POST", "/users", auth, body, 403)
        url = f"/projects/{self.p}/members"
        member = {"user_id": other["user_id"], "role": "supervisor"}
        self.call("PUT", url, self.admin, member)
        self.assertEqual(self.call("GET", "/users/assignment-options", auth)[0]["roles"], ["supervisor"])
        self.call("PUT", url, self.admin, dict(member, enabled=False))
        self.call("POST", "/users", auth, body, 403)
        self.assertEqual(len(self.call("GET", "/users", auth)), 1)

    def test_unit_approval(self):
        body = {"org_name": self.prefix+"新单位", "org_type": "监理单位",
                "username": self.prefix+"boss", "password": uuid4().hex, "phone": "13800000000",
                "real_name": "测试负责人"}
        self.call("POST", "/auth/register", {}, body, 422)
        code = sample_code()
        body["credit_code"] = code.lower()
        for bad in ({"org_name": "  "}, {"credit_code": "123"}, {"account_level": 2},
                    {"account_level": True}, {"account_level": 0}):
            self.call("POST", "/auth/register", {}, {**body, **bad}, 422)
        duplicate = dict(body, username=self.prefix+"other", org_name=self.prefix+"其他单位", credit_code=code)
        for decision in (False, True):
            req = self.call("POST", "/auth/register", {}, body, 201)
            url = f"/auth/requests/{req['request_id']}/review"
            self.call("POST", "/auth/register", {}, dict(body, username=self.prefix+"other"), 409)
            self.call("POST", url, self.headers(self.owner), {"approved": True}, 403)
            self.call("POST", url, "worker", {"approved": True}, 403)
            pending = self.call("GET", "/auth/requests", self.ops)
            self.assertEqual(next(p["credit_code"] for p in pending if p["id"] == req["request_id"]), code)
            self.call("POST", "/auth/register", {}, duplicate, 409)
            self.assertNotIn("password_hash", pending[0])
            self.call("POST", url, self.ops if decision else self.admin, {"approved": decision})
            self.call("POST", url, self.admin, {"approved": decision}, 404)
        auth = self.headers(self.call("POST", "/auth/login", {}, {
            "username": body["username"], "password": body["password"]}))
        me = self.call("GET", "/users/me", auth)
        self.assertEqual(me["account_level"], 1)
        self.assertEqual(me["org_name"], body["org_name"])
        self.assertEqual(me["credit_code"], code)
        self.call("POST", "/auth/register", {}, duplicate, 409)
        self.assertEqual(me["role_type"], body["org_type"])
        self.call("GET", "/auth/requests", auth, status=403)
        self.call("POST", "/auth/register", {}, dict(body, username=self.prefix+"other"), 409)
        self.call("POST", "/auth/token", self.admin)
        self.call("POST", "/auth/password", self.admin, {"password": uuid4().hex})
        self.call("POST", "/auth/password", self.admin, {"password": uuid4().hex}, 409)

    def test_existing_unit_credit(self):
        name = self.prefix+"已登记"
        code = sample_code()
        org = {"name": name, "org_type": "施工企业", "credit_code": code}
        self.call("POST", "/organizations", self.admin, org, 201)
        body = {"org_name": name, "org_type": "施工企业", "username": self.prefix+"applicant",
                "password": uuid4().hex, "phone": "13800000000", "real_name": "测试", "account_level": 1}
        self.call("POST", "/auth/register", {}, dict(body, credit_code=sample_code()), 409)
        self.call("POST", "/auth/register", {}, dict(body, credit_code=code), 201)

    def test_concurrent_owners(self):
        name = self.prefix + "另一单位"
        code = sample_code()
        org_id = self.call("POST", "/organizations", self.admin,
                           {"name": name, "org_type": "住建局"}, 201)["org_id"]

        def submit(index):
            return self.client.post("/auth/register", json={
                "username": self.prefix + str(index), "password": uuid4().hex, "real_name": "测试",
                "phone": "13800000000", "org_name": name, "org_type": "住建局", "credit_code": code,
            })

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(submit, (1, 2)))
        self.assertEqual(sorted(r.status_code for r in replies), [201, 409])
        req = next(r.json()["request_id"] for r in replies if r.status_code == 201)
        direct = {"username": self.prefix + "direct", "real_name": "直接开通", "org_id": org_id}
        self.call("POST", "/users", self.admin, direct, 409)
        self.call("POST", f"/auth/requests/{req}/review", self.admin, {"approved": False})

        def create(index):
            return self.client.post("/users", headers=self.admin,
                                    json=dict(direct, username=direct["username"] + str(index))).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(create, (1, 2))), [201, 409])

    def test_sampling(self):
        self.call("POST", "/inspection/configs", data={}, status=401)
        config = self.call(
            "POST",
            "/inspection/configs",
            self.admin,
            {"config_name": "全项目", "project_count": 2, "exclude_recent_days": 1},
            201,
        )
        url, result = self.run_task(config)
        self.assertEqual(
            (result["total_count"], result["success_count"], result["completed_project_count"]), (4, 3, 2)
        )
        self.assertEqual(self.model.call_count, 3)
        self.call("POST", URL, data=config, status=409)
        self.call("POST", url + "/rectification-list", self.ops, status=403)
        self.call("POST", url + "/rectification-list", self.admin, status=403)
        first = self.call("GET", url + "/status")
        self.assertEqual(first["projects"], self.call("GET", url + "/status")["projects"])
        self.assertEqual(len({p["list_id"] for p in first["projects"]}), 2)
        visible = self.call("GET", "/rectification-lists", "manager")
        self.assertEqual(len(visible), 1)
        foreign = next(p["list_id"] for p in first["projects"] if p["project_id"] == self.q)
        self.call("GET", f"/rectification-lists/{foreign}", "safety", status=403)
        cfg = self.call(
            "POST",
            "/inspection/configs",
            self.admin,
            {"config_name": "每项目一个设备", "project_count": 2, "device_count": 1},
            201,
        )
        self.assertEqual(self.call("POST", URL, data=cfg, status=201)["total_count"], 2)
        self.call("POST", URL, data={"equipment_id": "same"}, status=422)

    def test_manual_merge(self):
        self.model.return_value.hazards *= 2
        _, status = self.run_task({"project_ids": [self.p]})
        base = f"/rectification-lists/{status['projects'][0]['list_id']}"
        rows = self.call("GET", base, "manager")["items"]
        self.assertEqual(len(rows), 4)
        body = {
            "keep_item_id": rows[0]["item_id"],
            "duplicate_item_id": rows[2]["item_id"],
            "reason": "同区域同目标",
        }
        self.call("POST", base + "/merge", "manager", body, 409)
        body["duplicate_item_id"] = rows[1]["item_id"]
        self.call("POST", base + "/merge", "manager", body)
        self.call("PUT", f"/projects/{self.p}/members", self.admin,
                  {"user_id": self.owner["user_id"], "role": "manager"})
        merged = self.call("GET", "/rectification-lists", self.headers(self.owner))[0]
        self.assertEqual((merged["raw_count"], merged["item_count"]), (4, 3))

    def test_closure(self):
        org = self.call("POST", "/organizations", self.admin,
                        {"name": self.prefix + "monitor", "org_type": "监理单位"}, 201)["org_id"]
        with transaction(ai.task_queue) as cur:
            self.staff["supervisor"] = issue(cur, self.prefix + "monitor", "监理负责人", 2, org)
        self.call("PUT", f"/projects/{self.p}/members", self.admin,
                  {"user_id": self.staff["supervisor"]["user_id"], "role": "chief_supervisor"})
        url, status = self.run_task({"project_ids": [self.p]})
        self.assertEqual(status["hazard_count"], 2)
        lid = status["projects"][0]["list_id"]
        base = f"/rectification-lists/{lid}"
        items = self.call("GET", base, "manager")["items"]
        self.assertEqual(len(items), 2)
        notices = self.call("GET", "/notifications", "manager")
        self.assertEqual(notices[0]["object_id"], lid)
        self.call("POST", f"/notifications/{notices[0]['id']}/read", "manager")
        order = {
            "responsible_id": self.staff["worker"]["user_id"],
            "requirement": "测试整改",
            "deadline": "2099-01-01T10:00:00+08:00",
            "item_ids": [items[0]["item_id"]],
        }
        self.call("POST", base + "/orders", "worker", order, 403)
        first = self.call("POST", base + "/orders", "dispatcher", order, 201)
        self.call("POST", base + "/orders", "manager", order, 409)
        self.call("PUT", f"/projects/{self.p}", self.admin, {"project_name": "改名", "is_eav": False})
        order.pop("item_ids")
        second = self.call("POST", base + "/orders", "manager", order, 201)
        self.assertNotIn("manager", second["stages"])
        self.assertIn("manager", first["stages"])
        order_rows = self.call("GET", "/rectifications", "worker")
        self.assertEqual(len(order_rows), 2)
        self.assertEqual({row["order_id"] for row in order_rows}, {first["order_id"], second["order_id"]})
        self.assertEqual({row["project_id"] for row in order_rows}, {self.p})
        self.assertEqual({row["project_name"] for row in order_rows}, {"改名"})
        for index, task in enumerate([first, second]):
            detail = "/rectification-details/" + str(task["details"][0]["detail_id"])

            def submit(camera):
                images = {"after": ("after.png", image_bytes("blue"))}
                if camera:
                    images["camera"] = ("new.png", image_bytes("green"))
                return self.call(
                    "POST", detail + "/feedback", "worker", status=201, files=images, data_form="整改"
                )["feedback_id"]

            def approve(fid, node, ok, status=200):
                return self.call(
                    "POST",
                    detail + "/approve",
                    node,
                    {"feedback_id": fid, "node": node, "approved": ok, "opinion": "验证"},
                    status,
                )

            if index == 0:
                fid = submit(False)
                result = self.call("POST", detail + f"/recheck?feedback_id={fid}", "worker")
                self.assertEqual(result["result"], "uncertain")
                self.vision.assert_not_called()
                approve(fid, "manager", True, 409)
                self.assertEqual(approve(fid, "safety", False)["current_node"], "rejected")
                self.vision.return_value = review_verdict("fail", "未消除")
                fid = submit(True)
                self.assertEqual(
                    self.call("POST", detail + f"/recheck?feedback_id={fid}", "worker",
                              {"model": "deepseek-flash"})["current_node"],
                    "safety",
                )
                self.assertEqual(self.vision.call_args.kwargs["model"], "deepseek-flash")
                self.assertEqual(self.call("GET", detail, "worker")["feedback"][-1]["recheck_model"],
                                 "deepseek-flash")
                approve(fid, "safety", False)
                self.vision.return_value = review_verdict("pass", "已处理")
            fid = submit(index == 0)
            if index:
                time.sleep(0.1)
                (self.root / "image" / "demo.png").write_bytes(image_bytes("green"))
            recheck = detail + f"/recheck?feedback_id={fid}"
            self.call("POST", recheck, "worker")
            self.call("POST", recheck, "worker", status=409)
            if index == 0:
                approve(fid - 1, "safety", True, 409)
            for node in task["stages"]:
                decision = approve(fid, node, True)
            self.assertTrue(decision["finished"])
            history = self.call("GET", detail, "worker")
            self.assertEqual(history["camera_source"], "device" if index else "manual")
            self.assertEqual(len(history["feedback"]), 3 if index == 0 else 1)
            self.assertEqual(history["current_node"], "done")
            self.assertEqual(
                self.client.get(
                    detail + "/evidence/after", headers=self.headers(self.staff["worker"])
                ).content,
                image_bytes("blue"),
            )
        self.assertEqual(sum(self.call("GET", "/rectification-lists", actor)[0]["completed_count"]
                             for actor in ("manager", "dispatcher")), 2)
        self.assertEqual(self.vision.call_count, 3)
