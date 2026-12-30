"""Create only fictitious records on the lab's empty, disposable schema."""
from pathlib import Path
import shutil

from backend.demo.adapter import ASSETS
from backend.platform.settings import demo_enabled

PROJECTS = (
    ("DEMO-A", "晴川科创中心二期", "澄川市", "南湾区"),
    ("DEMO-B", "映湖人才公寓", "澄川市", "映湖区"),
    ("DEMO-C", "青屿公共服务中心", "青屿市", "北岸区"),
)


def seed(root: Path, port: int):
    from backend.api import ai
    from backend.inspection.inspection_tasks import InspectionRequest
    from backend.platform.workflow_access import issue, transaction
    from backend.knowledge.knowledge import Document, store_document

    if not demo_enabled():
        raise RuntimeError("仅可初始化本地演示。")
    images = root / "image"
    images.mkdir()
    for name in ("edge-before.png", "edge-after.png", "opening.png"):
        shutil.copyfile(ASSETS / name, images / name)

    roles = {}
    with transaction(ai.task_queue) as cur:
        cur.execute("SELECT DATABASE() db, (SELECT COUNT(*) FROM workflow_user) users,"
                    "(SELECT COUNT(*) FROM project) projects")
        state = cur.fetchone()
        if not state["db"].startswith("inspection_test_demo_") or state["users"] or state["projects"]:
            raise RuntimeError("拒绝写入非空或非演示数据库。")

        def account(key, name, level, org=None, parent=None):
            uid = issue(cur, "sample_" + key, name, level, org, parent)["user_id"]
            roles[key] = uid
            return uid

        ops = account("knowledge", "资料管理员", 0)
        orgs = {}
        for label, kind in (("澄川市工程监管中心", "住建局"), ("晴川建设单位", "建设单位"),
                            ("青禾建工", "施工企业"), ("映湖工程监理", "监理单位")):
            cur.execute("INSERT INTO organization(name,org_type) VALUES(%s,%s)", (label, kind))
            orgs[kind] = cur.lastrowid
        inspector = account("inspector", "巡检负责人", 1, orgs["住建局"])
        company = account("company", "施工主账号", 1, orgs["施工企业"])
        supervisor = account("unit", "监理主账号", 1, orgs["监理单位"])
        account("owner", "建设主账号", 1, orgs["建设单位"])
        lead = account("lead", "总监理工程师", 2, orgs["监理单位"], supervisor)
        safety = account("safety", "现场安全员", 2, orgs["施工企业"], company)
        manager = account("manager", "项目经理", 2, orgs["施工企业"], company)
        cur.executemany("INSERT INTO project(project_id,project_name,city,district,project_type,"
                        "process_status,project_status,inspection_enabled) VALUES(%s,%s,%s,%s,"
                        "'房建施工','主体施工','在建',1)", PROJECTS)
        for pid, *_ in PROJECTS[:2]:
            for kind in ("建设单位", "施工企业", "监理单位"):
                cur.execute("INSERT INTO project_party(project_id,org_type,org_id) VALUES(%s,%s,%s)",
                            (pid, kind, orgs[kind]))
            for actor, role in ((lead, "chief_supervisor"), (safety, "safety"), (manager, "manager")):
                cur.execute("INSERT INTO project_member(project_id,user_id,role_code,receive_notice) "
                            "VALUES(%s,%s,%s,1)", (pid, actor, role))
        cur.executemany("INSERT INTO equipment(id,project_id,equipment_id,equipment_position,"
                        "equipment_url,equipment_status) VALUES(%s,%s,%s,%s,%s,'在线')", [
            (1, "DEMO-A", "A-05", "五层南侧临边", "edge-before.png"),
            (2, "DEMO-A", "A-06", "六层预留洞口", "opening.png"),
            (3, "DEMO-B", "B-03", "三层东侧临边", "edge-after.png"),
            (4, "DEMO-C", "C-01", "一层预留洞口", "opening.png"),
        ])
        checklist = Document.model_validate_json((ASSETS / "checklist.json").read_bytes())
        checklist.source_url = f"http://127.0.0.1:{port}/demo/source"
        saved = store_document(cur, checklist, ops, ai.CATEGORIES)
    queue = ai.task_queue

    def inspect(pid, ids):
        batch = queue.create(InspectionRequest(project_id=pid, equipment_ids=ids), inspector)
        uid = batch["task_id"]
        queue.start(uid, "bureau", inspector)
        with queue.connect() as connection:
            while job := queue.claim(connection):
                queue.execute(job)
        with transaction(queue) as cur:
            cur.execute("SELECT status,hazard_count FROM task WHERE task_id=%s", (uid,))
            result = cur.fetchone()
            if result["status"] != 2:
                cur.execute("SELECT error_message FROM task_detail WHERE task_id=%s", (uid,))
                raise RuntimeError(f"演示巡检失败 {cur.fetchall()}")
        return uid, result["hazard_count"]

    inspect("DEMO-B", ["B-03"])
    task, count = inspect("DEMO-A", ["A-05", "A-06"])
    if count != 2:
        raise RuntimeError(f"演示巡检预期两条隐患，实际 {count}。")
    return roles, task, saved["id"]
