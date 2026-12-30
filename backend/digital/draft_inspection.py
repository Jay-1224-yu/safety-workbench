"""巡检编排草稿。只从启用的项目、点位与当前可见的巡检历史计算，不访问现场。"""
from collections import defaultdict
from datetime import datetime, timedelta
from hashlib import sha256
from math import ceil

from fastapi import HTTPException
from pydantic import Field

from backend.inspection.project_inspection import ACTIVE
from backend.platform.project_names import MISSING_NAME, project_label, valid_name_sql
from backend.platform.role_permissions import is_bureau_owner
from backend.platform.workflow_access import Input, authorize_page, project_access, task_scope


class InspectionPlan(Input):
    capacity: int = Field(20, ge=1, le=500, strict=True)
    config_id: int | None = Field(None, gt=0, strict=True)


def _tie(day, *ids):
    # 同分时按日轮换，同一天重复查看不改变推荐点位。
    return sha256(repr((day, *ids)).encode()).digest()


def allocate(projects, capacity, today, limit=None):
    """重点项目先保底，留出一个轮换点位，剩余容量按分数补足目标。"""
    projects.sort(key=lambda p: (-p["score"], p["oldest"], _tie(today, p["project_id"])))
    if limit is not None:
        del projects[limit:]
    focus = [p for p in projects if p["score"] >= 30]
    rotation = [p for p in projects if p["score"] < 30]
    slots = capacity
    for project in focus + rotation[:1]:
        if slots:
            project["count"] = 1
            slots -= 1
    for project in focus + rotation[1:]:
        size = min(slots, project["target"] - project["count"])
        project["count"] += size
        slots -= size
    for p in projects:
        p.pop("oldest")
        p["devices"] = p["devices"][:p["count"]]
    return capacity - slots


def snapshots(cur, ids, clause, args):
    if not ids:
        return {}
    valid = valid_name_sql("i.project_name", "i.project_id")
    cur.execute(
        "SELECT project_id,project_name FROM (SELECT i.project_id,i.project_name,"
        "ROW_NUMBER() OVER (PARTITION BY i.project_id ORDER BY i.created_at DESC,i.inspection_id DESC) seq "
        "FROM inspection_task i JOIN task t ON t.task_id=i.task_id WHERE t.deleted_at IS NULL "
        f"AND i.project_id IN %s AND {valid} IS NOT NULL" + clause + ") candidates WHERE seq=1",
        (tuple(ids), *args))
    return {r["project_id"]: r["project_name"] for r in cur.fetchall()}


def inspect_plan(cur, actor, body, now):
    if not is_bureau_owner(actor):
        raise HTTPException(403, "仅住建局一级账号可编排抽检。")
    authorize_page(cur, actor, "random")
    return rank_projects(cur, actor, body, now)


def rank_projects(cur, actor, body, now, *, limit=None):
    """共享风险算法。单位主账号只能排本单位可巡检项目，不授予随机抽检权限。"""
    scope = project_access(cur, actor, "inspect")
    if scope == ():
        return dict(projects=[], total=0, excluded=[], capacity=body.capacity)
    cap, recent = None, 0
    if body.config_id:
        cur.execute("SELECT device_count,exclude_recent_days FROM inspection_config WHERE id=%s AND enabled=1",
                    (body.config_id,))
        rule = cur.fetchone()
        if not rule:
            raise HTTPException(409, "抽检规则已停用或不存在，请重选。")
        cap, recent = rule["device_count"], rule["exclude_recent_days"]
    clause, args = task_scope(cur, actor, "reports")
    cur.execute(
        "SELECT p.project_id,p.project_name,e.equipment_id,MAX(e.equipment_position) position "
        "FROM project p JOIN equipment e ON e.project_id=p.project_id "
        f"WHERE p.project_status='在建' AND p.inspection_enabled=1 AND {ACTIVE} "
        "AND TRIM(e.equipment_id)<>'' AND NULLIF(TRIM(e.equipment_url),'') IS NOT NULL "
        + ("AND p.project_id IN %s " if scope is not None else "") +
        "GROUP BY p.project_id,p.project_name,e.equipment_id", (scope,) if scope is not None else ())
    inventory = defaultdict(list)
    for device in cur.fetchall():
        inventory[device["project_id"]].append(device)
    if not inventory:
        return dict(projects=[], total=0, excluded=[], capacity=body.capacity)
    missing = [pid for pid, group in inventory.items() if project_label(pid, group[0]["project_name"]) == MISSING_NAME]
    names = snapshots(cur, missing, clause, args)
    # 排除仅依据已发起的随机批次。有效覆盖排除失败或所有画面均无法判定的设备。
    cur.execute(
        "SELECT i.project_id,d.equipment_id,MAX(CASE WHEN t.inspection_mode='random' THEN i.start_time END) sampled,"
        "MAX(CASE WHEN d.status=2 AND d.analyzed_count>COALESCE(CAST(JSON_EXTRACT(d.result,"
        "'$.unjudgeable_count') AS UNSIGNED),0) THEN d.end_time END) checked,"
        "MAX(CASE WHEN d.status IN (2,3) THEN d.end_time END) attempted "
        "FROM task t JOIN inspection_task i ON i.task_id=t.task_id JOIN task_detail d ON d.inspection_id=i.inspection_id "
        "WHERE t.deleted_at IS NULL AND i.start_time IS NOT NULL" + clause +
        " GROUP BY i.project_id,d.equipment_id", args)
    history, excluded = {}, set()
    for row in cur.fetchall():
        history[(row["project_id"], row["equipment_id"])] = row
        if recent and row["sampled"] and row["sampled"] >= now - timedelta(days=recent):
            excluded.add(row["project_id"])
    # 复发线索要求同设备、同编码、同一非空地点，且前次在再次发现前已实际销项。
    cur.execute(
        "SELECT i.project_id,d.equipment_id,h.hazard_code,h.location,h.severity,d.end_time observed,"
        "r.deadline,rd.completed_at FROM task t JOIN inspection_task i ON i.task_id=t.task_id "
        "JOIN task_detail d ON d.inspection_id=i.inspection_id JOIN ai_hazard h ON h.task_detail_id=d.id "
        "LEFT JOIN rectification_list l ON l.inspection_id=i.inspection_id "
        "LEFT JOIN rectification_list_item li ON li.hazard_id=h.id "
        "LEFT JOIN rectification_detail rd ON rd.item_id=li.id LEFT JOIN rectification r ON r.id=rd.rectification_id "
        "WHERE t.deleted_at IS NULL AND l.deleted_at IS NULL AND li.duplicate_of IS NULL "
        "AND d.status=2 AND i.status IN (2,3) AND (rd.completed_at IS NULL OR rd.completed_at>=%s)"
        + clause + " ORDER BY d.end_time,h.id", (now - timedelta(days=30), *args))
    risks, closed = defaultdict(set), {}
    for row in cur.fetchall():
        key = (row["project_id"], row["equipment_id"])
        site = (*key, row["hazard_code"], (row["location"] or "").strip())
        if row["completed_at"]:
            closed[site] = min(row["completed_at"], closed.get(site, datetime.max))
        else:
            if row["severity"] == "高":
                risks[key].add("高风险未销项")
            if row["deadline"] and row["deadline"] < now:
                risks[key].add("逾期未销项")
            if site[-1] and site in closed and row["observed"] and closed[site] < row["observed"]:
                risks[key].add("近 30 天疑似复发")

    weights = {"高风险未销项": 40, "逾期未销项": 25, "近 30 天疑似复发": 20, "近 14 天缺少有效巡检": 15}
    projects, skipped = [], []
    for pid, devices in inventory.items():
        name = project_label(pid, devices[0]["project_name"], names.get(pid))
        signals, choices = set(), []
        for device in devices:
            eid = device["equipment_id"]
            key = (pid, eid)
            rec = history.get(key, {})
            checked = rec.get("checked")
            reasons = set(risks[key])
            if checked is None or checked <= now - timedelta(days=14):
                reasons.add("近 14 天缺少有效巡检")
            signals.update(reasons)
            labels = [reason for reason in weights if reason in reasons]
            if rec.get("attempted") and rec["attempted"] != checked:
                labels.append("上次未取得可判定画面，请核对来源")
            choices.append(dict(equipment_id=eid, position=device["position"], last_check=checked,
                                reasons=labels or ["常规轮换"], score=sum(weights[r] for r in reasons)))
        breakdown = [f"{key} +{value}" for key, value in weights.items() if key in signals]
        if pid in excluded:
            skipped.append(dict(project_id=pid, project_name=name, reasons=breakdown))
            continue
        choices.sort(key=lambda x: (-x["score"], x["last_check"] or datetime.min,
                                    _tie(now.date(), pid, x["equipment_id"])))
        score = sum(weights[r] for r in signals)
        target = ceil(len(devices) / (2 if score >= 60 else 4)) if score >= 30 else 1
        projects.append(dict(project_id=pid, project_name=name, score=score, reasons=breakdown or ["常规轮换"],
                             devices=choices, available=len(choices), target=min(target, cap or target), count=0,
                             oldest=min(x["last_check"] or datetime.min for x in choices)))
    total = allocate(projects, body.capacity, now.date(), limit=limit)
    return dict(projects=projects, total=total, excluded=skipped, capacity=body.capacity)
