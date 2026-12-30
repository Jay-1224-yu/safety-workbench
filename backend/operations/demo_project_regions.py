"""为缺少市区的模拟项目分配虚构归属，并按已有项目岗位补齐监理、施工单位关联。"""

import argparse
import json
import secrets
from pathlib import Path
from datetime import datetime
from collections import defaultdict
from uuid import uuid4

from backend.api.ai import task_queue
from backend.platform.role_permissions import ROLE_ORG
from backend.inspection.inspection_tasks import final_status
from backend.platform.workflow_access import transaction

# 虚构市区，仅用于本机演示；不代表真实行政区划。
REGIONS = (
    ("明州市（模拟）", "海棠区"), ("明州市（模拟）", "云溪区"), ("明州市（模拟）", "锦川区"),
    ("云川市（模拟）", "青禾区"), ("云川市（模拟）", "望岳区"), ("云川市（模拟）", "星湖区"),
    ("澄江市（模拟）", "新澜区"), ("澄江市（模拟）", "松岚区"), ("澄江市（模拟）", "临浦区"),
)
PARTY_ROLES = {kind: tuple(role for role, unit in ROLE_ORG.items() if unit == kind)
               for kind in ("监理单位", "施工企业")}


def legacy_plans(cur, ids):
    cur.execute("SELECT task_id,project_count,project_id,created_at,start_time,end_time FROM task t "
                "WHERE project_count=0 AND status<>1 AND deleted_at IS NULL "
                "AND EXISTS(SELECT 1 FROM task_detail d WHERE d.task_id=t.task_id) "
                "AND NOT EXISTS(SELECT 1 FROM inspection_task i WHERE i.task_id=t.task_id) FOR UPDATE")
    tasks = list(cur.fetchall())
    plans = []
    for task in tasks:
        cur.execute("SELECT id,equipment_id,project_id,inspection_id,status,hazard_count,analyzed_count "
                    "FROM task_detail WHERE task_id=%s FOR UPDATE", (task["task_id"],))
        details = list(cur.fetchall())
        groups = defaultdict(list)
        for detail in details:
            cur.execute("SELECT DISTINCT project_id FROM equipment WHERE equipment_id=%s", (detail["equipment_id"],))
            candidates = {r["project_id"] for r in cur.fetchall()}
            if detail["project_id"] or detail["inspection_id"] or len(candidates) != 1 or not candidates.issubset(ids):
                break
            groups[candidates.pop()].append(detail)
        else:
            plans.append((task, details, groups))
    return plans


def populate(cur, backup_dir):
    cur.execute("SELECT * FROM project WHERE project_name LIKE %s ORDER BY project_id FOR UPDATE", ("%（模拟）%",))
    projects = list(cur.fetchall())
    ids = tuple(p["project_id"] for p in projects)
    if not ids:
        return {"projects_updated": 0, "parties_linked": 0}
    cur.execute("SELECT * FROM project_party WHERE project_id IN %s", (ids,))
    parties = list(cur.fetchall())
    existing = {(p["project_id"], p["org_type"]): p["org_id"] for p in parties}
    cur.execute(
        "SELECT DISTINCT m.project_id,m.role_code,o.org_type,o.id org_id FROM project_member m "
        "JOIN workflow_user u ON u.id=m.user_id JOIN organization o ON o.id=u.org_id "
        "WHERE m.project_id IN %s AND m.enabled=1 AND u.enabled=1",
        (ids,),
    )
    members = list(cur.fetchall())
    legacy = legacy_plans(cur, set(ids))
    links = []
    for pid in ids:
        for kind, roles in PARTY_ROLES.items():
            candidates = {m["org_id"] for m in members
                          if m["project_id"] == pid and m["org_type"] == kind and m["role_code"] in roles}
            current = existing.get((pid, kind))
            if current:
                if candidates and candidates != {current}:
                    raise ValueError(f"项目 {pid} 的{kind}与人员所属单位冲突，取消写入。")
            elif len(candidates) != 1:
                raise ValueError(f"项目 {pid} 无法唯一确定{kind}，取消写入。")
            else:
                links.append((pid, kind, candidates.pop()))
    pending = [p for p in projects if not p["city"] and not p["district"]]
    if any(bool(p["city"]) != bool(p["district"]) for p in projects):
        raise ValueError("项目市区信息不完整，请先核对，取消写入。")
    if not pending and not links and not legacy:
        return {"projects_updated": 0, "parties_linked": 0, "legacy_tasks_linked": 0}
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / ("project-regions-before-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
    backup.write_text(json.dumps({"projects": projects, "project_party": parties,
                                 "legacy_tasks": [{"task": t, "details": d} for t, d, _ in legacy]},
                                 ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    assignments = [REGIONS[i % len(REGIONS)] for i in range(len(pending))]
    secrets.SystemRandom().shuffle(assignments)
    for project, (city, district) in zip(pending, assignments):
        cur.execute("UPDATE project SET city=%s,district=%s WHERE project_id=%s",
                    (city, district, project["project_id"]))
    if links:
        cur.executemany("INSERT INTO project_party(project_id,org_type,org_id) VALUES(%s,%s,%s)", links)
    names = {p["project_id"]: p["project_name"] for p in projects}
    for task, _, groups in legacy:
        for pid, details in groups.items():
            inspection_id = uuid4().hex
            success = sum(d["status"] == 2 for d in details)
            failed = sum(d["status"] == 3 for d in details)
            status = final_status(len(details), success, failed) if success + failed else 0
            cur.execute("INSERT INTO inspection_task(inspection_id,task_id,project_id,project_name,status,"
                        "total_count,success_count,fail_count,hazard_count,processed_images,created_at,start_time,end_time) "
                        "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (inspection_id, task["task_id"], pid, names[pid], status, len(details), success, failed,
                         sum(d["hazard_count"] for d in details), sum(d["analyzed_count"] for d in details),
                         task["created_at"], task["start_time"], task["end_time"]))
            for detail in details:
                cur.execute("UPDATE task_detail SET project_id=%s,inspection_id=%s WHERE id=%s",
                            (pid, inspection_id, detail["id"]))
        cur.execute("UPDATE task SET project_count=%s WHERE task_id=%s", (len(groups), task["task_id"]))
    return {"projects_updated": len(pending), "parties_linked": len(links),
            "legacy_tasks_linked": len(legacy), "backup": str(backup)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", help="写入本机模拟项目；重复执行保留已有市区")
    args = parser.parse_args()
    if args.install:
        with transaction(task_queue) as cur:
            result = populate(cur, Path(".verification"))
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(json.dumps(REGIONS, ensure_ascii=False))
