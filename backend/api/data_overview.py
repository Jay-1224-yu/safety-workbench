"""住建局数据总览：只读档案快照与监管巡检统计，复用自查隔离边界。"""

import csv
import io
from backend.platform.project_names import project_label, valid_name_sql
from collections import defaultdict
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from backend.platform.role_permissions import PROJECT_PARTIES, is_bureau_owner
from backend.platform.workflow_access import identity, project_access, task_scope, transaction
from backend.platform.workflow_visibility import self_inspection_visibility

Period = Literal["day", "month", "year", "all"]
View = Literal["safety", "risks", "devices"]
ONLINE = "('1','在线','启用','正常')"
OFFLINE = "('0','离线','禁用','停用','异常','故障')"


def window(period, now):
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = {"day": today, "month": today.replace(day=1),
             "year": today.replace(month=1, day=1), "all": None}[period]
    return start, today + timedelta(days=1)


def rate(part, whole):
    return round(part * 100 / whole, 1) if whole else None


def bucket(value, period):
    return value.strftime("%Y-%m" if period in ("year", "all") else "%Y-%m-%d")


def summarize(projects, devices, hazards, inspections, period, now):
    """Aggregate by stable project, device and order IDs, never by display names."""
    start, end = window(period, now)
    indexed = {p["project_id"]: dict(p, devices=0, online=0, offline=0, unknown=0,
                                   hazards=0, events=0, observations=0, completed=0, pending=0, unassigned=0, overdue=0)
               for p in projects}
    anomalies = []
    for device in devices:
        p = indexed[device["project_id"]]
        p["devices"] += 1
        p[{0: "online", 1: "unknown", 2: "offline"}[int(device["state"])]] += 1
        if device["state"] != 0:
            anomalies.append(dict(device, project_name=p["project_name"], city=p["city"], district=p["district"]))
    trend = defaultdict(lambda: {"discovered": 0, "completed": 0})
    if period == "all":
        dates = [h["discovered_at"] for h in hazards if h["discovered_at"] < end]
        dates += [h["completed_at"] for h in hazards if h.get("completed_at") and h["completed_at"] < end]
        cursor = min(dates, default=now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        cursor = start
    while cursor < end:
        trend[bucket(cursor, period)]
        cursor = ((cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
                  if period in ("year", "all") else cursor + timedelta(days=1))
    orders = {}
    counted_events = set()
    elapsed, closed = 0, 0
    for h in hazards:
        n = int(h["hazards"])
        discovered = h["discovered_at"]
        complete = h.get("completed_at")
        if complete and (start is None or complete >= start) and complete < end:
            trend[bucket(complete, period)]["completed"] += n
        if (start and discovered < start) or discovered >= end:
            continue
        trend[bucket(discovered, period)]["discovered"] += n
        p = indexed[h["project_id"]]
        key = (h["project_id"], h.get("canonical_id"))
        if key[1] is None:
            p["events"] += n
        elif key not in counted_events:
            p["events"] += 1
            counted_events.add(key)
        p["observations"] += int(h.get("observations", n))
        done = n if complete else 0
        overdue = n if h.get("deadline") and h["deadline"] < now and not complete else 0
        for row in (p,):
            row["hazards"] += n
            row["completed"] += done
            row["pending"] += n - done
            row["unassigned"] += n if h["order_id"] is None else 0
            row["overdue"] += overdue
        if complete and h.get("assigned_at"):
            elapsed += max(0, (complete - h["assigned_at"]).total_seconds()) * n
            closed += n
        if h["order_id"] is not None and h.get("detail_visible", True):
            key = (h["project_id"], h["order_id"])
            order = orders.setdefault(key, dict(project_id=h["project_id"], project_name=p["project_name"],
                order_id=h["order_id"], list_id=h["list_id"], task_id=h["task_id"],
                hazards=0, completed=0, overdue=0, deadline=h["deadline"]))
            order["hazards"] += n
            order["completed"] += done
            order["overdue"] += overdue
    districts = {}
    for p in indexed.values():
        key = (p["city"], p["district"])
        row = districts.setdefault(key, dict(city=key[0], district=key[1], projects=0, active=0,
            insured=0, insurance_unknown=0, risk_projects=0, devices=0, online=0, offline=0, unknown=0,
            hazards=0, events=0, observations=0, completed=0, pending=0, unassigned=0, overdue=0))
        row["projects"] += 1
        row["active"] += p["project_status"] == "在建"
        row["insured"] += p["project_status"] == "在建" and p["is_az"] == 1
        row["insurance_unknown"] += p["project_status"] == "在建" and p["is_az"] is None
        row["risk_projects"] += p["pending"] > 0
        for k in ("devices", "online", "offline", "unknown", "hazards", "events", "observations", "completed", "pending", "unassigned", "overdue"):
            row[k] += p[k]
        p["completion_rate"] = rate(p["completed"], p["hazards"])
    summary = {k: sum(p[k] for p in districts.values()) for k in (
        "projects", "active", "insured", "insurance_unknown", "risk_projects", "devices", "online", "offline",
        "unknown", "hazards", "events", "observations", "completed", "pending", "unassigned", "overdue")}
    summary.update(online_rate=rate(summary["online"], summary["devices"]),
                   completion_rate=rate(summary["completed"], summary["hazards"]),
                   risk_rate=rate(summary["risk_projects"], summary["projects"]),
                   insurance_rate=rate(summary["insured"], summary["active"]),
                   average_days=round(elapsed / closed / 86400, 1) if closed else None)
    for row in districts.values():
        row.update(online_rate=rate(row["online"], row["devices"]),
                   completion_rate=rate(row["completed"], row["hazards"]),
                   insurance_rate=rate(row["insured"], row["active"]))
    statuses = {name: sum(p["project_status"] == name for p in projects)
                for name in ("在建", "停工", "未开工", "竣工")}
    known = sum(statuses.values())
    if known < len(projects):
        statuses["其他"] = len(projects) - known
    return dict(summary=summary, statuses=statuses, districts=list(districts.values()),
        projects=sorted(indexed.values(), key=lambda p: (-p["overdue"], -p["pending"], -p["hazards"], p["project_id"])),
        orders=sorted(orders.values(), key=lambda o: (-o["overdue"], -o["hazards"], o["order_id"]))[:10],
        device_alerts=sorted(anomalies, key=lambda d: (-d["state"], d["project_id"], d["equipment_id"]))[:10],
        device_alert_count=len(anomalies),
        trend=[dict(label=k, **v) for k, v in sorted(trend.items())], inspections=inspections)


def load_overview(cur, actor, city, district, period, q=""):
    # Read one consistent database snapshot; do not infer scope from display names.
    scope = project_access(cur, actor, "projects")
    scope_sql = "" if scope is None else " AND p.project_id IN %s" if scope else " AND FALSE"
    scope_params = [] if scope is None or not scope else [scope]
    cur.execute("SELECT CONVERT_TZ(UTC_TIMESTAMP(3),'+00:00','+08:00') now_time")
    now = cur.fetchone()["now_time"]
    start, end = window(period, now)
    cur.execute("SELECT DISTINCT COALESCE(NULLIF(TRIM(city),''),'未登记市') city,"
                "COALESCE(NULLIF(TRIM(district),''),'未登记区县') district FROM project p WHERE TRUE"
                + scope_sql + " ORDER BY city,district", scope_params)
    regions = list(cur.fetchall())
    where, params = " WHERE TRUE" + scope_sql, list(scope_params)
    for column, value, missing in (("city", city, "未登记市"), ("district", district, "未登记区县")):
        if value:
            where += f" AND COALESCE(NULLIF(TRIM(p.{column}),''),%s)=%s"
            params.extend((missing, value))
    if q.strip():
        where += " AND (LOCATE(%s,p.project_id)>0 OR LOCATE(%s,p.project_name)>0)"
        params += [q.strip()] * 2
    cur.execute("SELECT p.project_id,p.project_name,p.project_status,p.is_az,"
                "COALESCE(NULLIF(TRIM(p.city),''),'未登记市') city,"
                "COALESCE(NULLIF(TRIM(p.district),''),'未登记区县') district FROM project p" + where
                + " ORDER BY p.project_id", params)
    projects = list(cur.fetchall())
    # 当前档案为空时，只从该账号可见的未删除批次取最近的真实名称。
    missing = tuple(p["project_id"] for p in projects
                    if not p["project_name"].strip() or p["project_name"].strip().casefold() == p["project_id"].casefold())
    if missing:
        clause, allowed = task_scope(cur, actor)
        valid = valid_name_sql("i.project_name", "i.project_id")
        cur.execute(
            "SELECT project_id,project_name FROM (SELECT i.project_id,i.project_name,"
            "ROW_NUMBER() OVER (PARTITION BY i.project_id ORDER BY i.created_at DESC,i.inspection_id DESC) AS seq "
            "FROM inspection_task i JOIN task t ON t.task_id=i.task_id WHERE t.deleted_at IS NULL "
            f"AND i.project_id IN %s AND {valid} IS NOT NULL" + clause + ") candidates WHERE seq=1",
            (missing, *allowed),
        )
        snapshots = {r["project_id"]: r["project_name"] for r in cur.fetchall()}
        for row in projects:
            pid = row["project_id"]
            row["project_name"] = project_label(pid, row["project_name"], snapshots.get(pid))
    cur.execute("SELECT e.project_id,TRIM(e.equipment_id) equipment_id,MAX(e.equipment_position) position,"
                f"MAX(CASE WHEN e.equipment_status IN {ONLINE} THEN 0 "
                f"WHEN e.equipment_status IN {OFFLINE} THEN 2 ELSE 1 END) state "
                "FROM equipment e JOIN project p ON p.project_id=e.project_id" + where
                + " AND TRIM(e.equipment_id)<>'' GROUP BY e.project_id,TRIM(e.equipment_id)", params)
    devices = list(cur.fetchall())
    visible, access = self_inspection_visibility(actor)
    # Bureau statistics cover all records as requested, while private order IDs
    # and existing drill-through endpoints retain their original permissions.
    statistics_visible = "TRUE" if is_bureau_owner(actor) else visible
    discovered = "COALESCE(td.end_time,i.end_time,i.start_time,i.created_at)"
    completed = "IF(d.current_node='done',d.completed_at,NULL)"
    base = (" FROM ai_hazard h JOIN task_detail td ON td.id=h.task_detail_id "
            "JOIN inspection_task i ON i.inspection_id=td.inspection_id "
            "JOIN task t ON t.task_id=i.task_id JOIN project p ON p.project_id=i.project_id "
            "LEFT JOIN rectification_list l ON l.inspection_id=i.inspection_id "
            "LEFT JOIN rectification_list_item li ON li.hazard_id=h.id "
             "LEFT JOIN hazard_event_observation obs ON obs.hazard_id=h.id "
            "LEFT JOIN rectification_detail d ON d.item_id=li.id "
            "LEFT JOIN rectification r ON r.id=d.rectification_id" + where
            + " AND t.deleted_at IS NULL AND l.deleted_at IS NULL AND li.duplicate_of IS NULL "
            "AND td.status=2 AND i.status IN (2,3) AND (" + statistics_visible + ")")
    interval_params = [*params, *(() if is_bureau_owner(actor) else access)]
    if start:
        base += f" AND (({discovered}>=%s AND {discovered}<%s) OR ({completed}>=%s AND {completed}<%s))"
        interval_params += [start, end, start, end]
    else:
        base += f" AND {discovered}<%s"
        interval_params.append(end)
    cur.execute("SELECT (" + visible + ") detail_visible,i.project_id,i.task_id,l.id list_id,r.id order_id,r.deadline,r.created_at assigned_at,"
                f"{discovered} discovered_at,{completed} completed_at,COUNT(*) hazards,obs.canonical_id,"
                "SUM(COALESCE(obs.observations,1)+COALESCE((SELECT SUM(COALESCE(m.observations,1)) "
                "FROM rectification_list_item dup LEFT JOIN hazard_event_observation m ON m.hazard_id=dup.hazard_id "
                "WHERE dup.list_id=li.list_id AND dup.duplicate_of=li.id),0)) observations" + base
                + " GROUP BY detail_visible,i.project_id,i.task_id,l.id,r.id,r.deadline,r.created_at,discovered_at,completed_at,obs.canonical_id",
                [*access, *interval_params])
    hazards = list(cur.fetchall())
    inspection_where = where + " AND t.deleted_at IS NULL AND (" + statistics_visible + ") AND i.start_time<%s"
    inspection_params = [*params, *(() if is_bureau_owner(actor) else access), end]
    if start:
        inspection_where += " AND i.start_time>=%s"
        inspection_params.append(start)
    cur.execute("SELECT t.inspection_mode mode,COUNT(*) inspections,SUM(i.status IN (2,3)) successful,"
                "SUM(i.status=4) failed,SUM(i.status=1) running FROM inspection_task i "
                "JOIN task t ON t.task_id=i.task_id JOIN project p ON p.project_id=i.project_id"
                + inspection_where + " GROUP BY t.inspection_mode", inspection_params)
    inspections = [dict(row, **{k: int(row[k] or 0) for k in ("inspections", "successful", "failed", "running")})
                   for row in cur.fetchall()]
    result = summarize(projects, devices, hazards, inspections, period, now)
    return dict(result, regions=regions, generated_at=now.isoformat(), period=period,
                city=city, district=district, q=q, scope="all" if scope is None else "organization", start=start.isoformat() if start else None,
                end=end.isoformat(), timezone="Asia/Shanghai")


def csv_cell(value):
    # Spreadsheet exports must not execute project names as formulas.
    if value is None:
        return "—"
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def overview_csv(data, view):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    if view == "devices":
        columns = [("city", "市"), ("district", "区县"), ("devices", "设备总数"), ("online", "登记在线"),
                   ("offline", "登记离线/异常"), ("unknown", "状态未登记"), ("online_rate", "在线率(%)")]
        rows = data["districts"]
    elif view == "risks":
        columns = [("project_id", "项目编号"), ("project_name", "项目名称"), ("city", "市"), ("district", "区县"),
                   ("events", "去重隐患事件"), ("observations", "观测命中"), ("hazards", "整改口径隐患"),
                   ("unassigned", "待派单"), ("pending", "未销项"),
                   ("completed", "已销项"), ("overdue", "逾期未销项"), ("completion_rate", "销项率(%)")]
        rows = data["projects"]
    else:
        columns = [("city", "市"), ("district", "区县"), ("projects", "项目总数"), ("active", "在建项目"),
                   ("risk_projects", "未销项隐患项目"), ("insurance_rate", "在建安责险覆盖率(%)"),
                   ("insurance_unknown", "在建安责险未登记"), ("hazards", "发现隐患"),
                   ("events", "去重隐患事件"), ("observations", "观测命中"),
                   ("completed", "已销项"), ("completion_rate", "销项率(%)")]
        rows = data["districts"]
    writer.writerow([csv_cell(v) for v in ["统计时段", data["period"], "市", data["city"] or "全部", "区县", data["district"] or "全部",
                     "项目检索", data.get("q", ""), "更新时间", data["generated_at"], "档案及设备为当前快照"]])
    writer.writerow([title for _, title in columns])
    writer.writerows([[csv_cell(row.get(key)) for key, _ in columns] for row in rows])
    return "\ufeff" + out.getvalue()


def overview_router(queue):
    router = APIRouter(prefix="/data-overview", tags=["住建局数据总览"])
    current = identity(queue)

    def read(actor, city, district, period, q):
        if not is_bureau_owner(actor) and not (actor.get("org_id") and actor.get("role_type") in PROJECT_PARTIES
                                                  and actor.get("account_level") in (1, 2)):
            raise HTTPException(403, "数据总览需要住建局监管权限或参建单位项目权限。")
        with transaction(queue) as cur:
            return load_overview(cur, actor, city, district, period, q)

    @router.get("")
    def overview(response: Response, city: str = Query("", max_length=100), district: str = Query("", max_length=100),
                 period: Period = "year", q: str = Query("", max_length=255), actor=Depends(current)):
        response.headers["Cache-Control"] = "no-store"
        return read(actor, city, district, period, q)

    @router.get("/export")
    def export(view: View = "safety", city: str = Query("", max_length=100),
               district: str = Query("", max_length=100), period: Period = "year",
               q: str = Query("", max_length=255), actor=Depends(current)):
        data = read(actor, city, district, period, q)
        return Response(overview_csv(data, view), media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="overview-{view}-{period}.csv"',
            "Cache-Control": "no-store",
        })

    return router
