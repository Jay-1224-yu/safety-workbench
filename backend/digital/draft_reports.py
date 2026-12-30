"""从同一份已授权的巡检记录生成预览与导出。按设备报告完成日统计发现，按明细完成日统计销项。"""
import json
from collections import Counter
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from typing import Literal

from fastapi import HTTPException
from pydantic import Field

from backend.digital.draft_inspection import snapshots
from backend.platform.project_names import MISSING_NAME, name_sql, project_label
from backend.inspection.remediation import read_order, status_name
from backend.platform.workflow_access import Input, authorize_page, task_scope


class ReportScope(Input):
    kind: Literal["day", "week", "special"] = "day"
    day: date | None = None
    start: date | None = None
    project_id: str | None = Field(None, min_length=1, max_length=255)
    task_id: str | None = Field(None, min_length=1, max_length=255)
    subject: str = Field("", max_length=60)


class ReportExport(Input):
    scope: ReportScope
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field("", max_length=1500)


def window(scope, today):
    end = scope.day or today
    if not date(1900, 1, 1) <= end <= today:
        raise HTTPException(422, "报告日期不能晚于今天或早于 1900 年。")
    if scope.kind == "day":
        start = end
    elif scope.kind == "week":
        start = end - timedelta(days=end.weekday())
        end = min(today, start + timedelta(days=6))
    else:
        start = scope.start or end - timedelta(days=6)
        if not scope.task_id and not scope.project_id and not scope.subject:
            raise HTTPException(422, "专报请选择项目、批次或填写隐患关键词。")
    if start > end or (end - start).days >= 31:
        raise HTTPException(422, "请按先后顺序选择 1 至 31 天。")
    return start, end


def _history(cur, rows):
    permitted = {row["detail_id"]: row for row in rows if row.get("detail_id")}
    if not permitted:
        return
    cur.execute(
        "SELECT f.detail_id,f.round_no,f.created_at,a.result,ar.approved,ar.opinion,ar.node_code "
        "FROM rectification_feedback f LEFT JOIN ai_recheck a ON a.feedback_id=f.id "
        "LEFT JOIN approval_record ar ON ar.feedback_id=f.id WHERE f.detail_id IN %s "
        "ORDER BY f.detail_id,f.round_no,ar.id", (tuple(permitted),))
    verdicts = {"pass": "通过", "fail": "未通过", "uncertain": "无法判断"}
    for f in cur.fetchall():
        step = f"第 {f['round_no']} 轮 {f['created_at']:%m-%d %H:%M} 提交，复核{verdicts.get(f['result'], '待核对')}"
        if f["approved"] is not None:
            step += ("，审核通过" if f["approved"] else "，退回") + "「" + (f["opinion"] or "未填意见") + "」"
        permitted[f["detail_id"]]["history"].append(step)


def _evidence(cur, actor, rows):
    proof, allowed = [], {}
    for row in rows:
        item = {k: row[k] for k in ("project_id", "project_name", "task_id", "device_id", "equipment_id", "title", "location",
                                    "severity", "hazard_id", "evidence", "image_index", "hazard_index")}
        item["discovered"] = row["discovered"].strftime("%Y-%m-%d %H:%M")
        item["history"] = []
        if str(row["start_ms"]).isdigit() and str(row["end_ms"]).isdigit():
            item["video"] = f"{int(row['start_ms']) / 1000:g}–{int(row['end_ms']) / 1000:g} 秒"
        if row["detail_id"]:
            # 每一岗位和节点单独核对。巡检可见不代表能读工单及审核意见。
            key = (row["order_id"], row["current_node"])
            if key not in allowed:
                try:
                    read_order(cur, actor, row)
                    allowed[key] = True
                except HTTPException as exc:
                    if exc.status_code not in (403, 404):
                        raise
                    allowed[key] = False
            if allowed[key]:
                item.update(order_id=row["order_id"], detail_id=row["detail_id"], item_id=row["item_id"],
                            list_id=row["list_id"], stage=status_name(row["current_node"], row["rectification_route"]))
        proof.append(item)
    _history(cur, proof)
    return proof


def report(cur, actor, scope, now, *, period_days=None, sources=None):
    authorize_page(cur, actor, "reports", scope.project_id)
    clause, args = task_scope(cur, actor, "reports")
    name = "授权范围内的巡检"
    if scope.project_id:
        cur.execute("SELECT project_name FROM project WHERE project_id=%s", (scope.project_id,))
        p = cur.fetchone()
        if not p:
            raise HTTPException(404, "项目不存在或已无权访问。")
        name = project_label(scope.project_id, p["project_name"])
        if name == MISSING_NAME:
            name = snapshots(cur, [scope.project_id], clause, args).get(scope.project_id, name)
    if scope.task_id:
        if scope.kind != "special" or scope.project_id or scope.start or scope.day:
            raise HTTPException(422, "批次专报按整批的实际期间统计。")
        cur.execute("SELECT DATE(t.start_time) first_day,DATE(t.end_time) last_day FROM task t "
                    "WHERE t.task_id=%s AND t.deleted_at IS NULL AND t.status IN (2,3,4)" + clause,
                    (scope.task_id, *args))
        task = cur.fetchone()
        if not task or not task["last_day"]:
            raise HTTPException(404, "批次未结束或无权查看。")
        start, end = task["first_day"] or task["last_day"], task["last_day"]
        clause += " AND t.task_id=%s"
        args = (*args, scope.task_id)
        name = "巡检批次 " + scope.task_id
    else:
        if period_days is not None:
            if not 1 <= period_days <= 31:
                raise HTTPException(422, "报告天数应为 1 至 31 天。")
            end = scope.day or now.date()
            start = end - timedelta(days=period_days - 1)
        else:
            start, end = window(scope, now.date())
        if scope.project_id:
            clause += " AND i.project_id=%s"
            args = (*args, scope.project_id)
    if scope.kind != "special" and (scope.start or scope.subject):
        raise HTTPException(422, "仅专题报告可指定起始日和关键词。")
    trend_start = (start - timedelta(days=6)) if scope.kind == "day" else start
    lower = datetime.combine(trend_start, time.min)
    upper = datetime.combine(end + timedelta(days=1), time.min)
    base = (" FROM task t JOIN inspection_task i ON i.task_id=t.task_id "
            "JOIN task_detail d ON d.inspection_id=i.inspection_id AND d.task_id=t.task_id "
            "LEFT JOIN project p ON p.project_id=i.project_id ")
    valid = (" WHERE t.deleted_at IS NULL AND t.status IN (2,3,4) AND i.status IN (2,3,4) " + clause)
    display = name_sql("i.project_id", "p.project_name", "i.project_name")
    cur.execute(f"SELECT i.project_id,{display} project_name,t.task_id,d.status,d.end_time,"
                "COALESCE(JSON_EXTRACT(d.result,'$.unjudgeable_count'),0) unclear,"
                "COALESCE(JSON_EXTRACT(d.result,'$.limited_count'),0) partial" + base + valid +
                " AND d.end_time>=%s AND d.end_time<%s ORDER BY d.end_time DESC,d.id DESC",
                (*args, start, upper))
    devices = cur.fetchall()
    if sources is not None:
        sources.update(d["task_id"] for d in devices)
    projects = {}
    for device in devices:
        pid = device["project_id"]
        projects[pid] = project_label(pid, projects.get(pid), device["project_name"])
    if scope.project_id and projects:
        name = project_label(scope.project_id, name, next(iter(projects.values())))
    dates = "d.end_time>=%s AND d.end_time<%s"
    if not scope.task_id:
        dates += " OR rd.completed_at>=%s AND rd.completed_at<%s"
    search = ""
    params = (*args, lower, upper) if scope.task_id else (*args, lower, upper, lower, upper)
    if scope.subject:
        search = " AND LOCATE(%s,CONCAT_WS(' ',h.category,h.sub_category,h.title,h.hazard_code))>0"
        params += (scope.subject,)
    # 整批权限先于项目、时间、专题筛选。合并项不再次计入隐患或排名。
    cur.execute(
        f"SELECT i.project_id,{display} project_name,t.task_id,d.id device_id,d.equipment_id,d.end_time discovered,"
        "h.id hazard_id,h.category,h.severity,h.title,h.location,h.evidence,t.rectification_route,"
        "obs.image_index,obs.hazard_index,obs.canonical_id,COALESCE(obs.observations,1)+"
        "COALESCE((SELECT SUM(COALESCE(m.observations,1)) FROM rectification_list_item dup "
        "LEFT JOIN hazard_event_observation m ON m.hazard_id=dup.hazard_id "
        "WHERE dup.list_id=li.list_id AND dup.duplicate_of=li.id),0) hits,"
        "JSON_EXTRACT(d.result,CONCAT('$.results[',obs.image_index,'].report.hazards[',obs.hazard_index,'].video_event.start_ms')) start_ms,"
        "JSON_EXTRACT(d.result,CONCAT('$.results[',obs.image_index,'].report.hazards[',obs.hazard_index,'].video_event.end_ms')) end_ms,"
        "l.id list_id,li.id item_id,r.id order_id,r.creator_id,r.responsible_id,r.deadline,"
        "rd.id detail_id,rd.completed_at,rd.current_node" + base +
        "JOIN ai_hazard h ON h.task_detail_id=d.id LEFT JOIN hazard_event_observation obs ON obs.hazard_id=h.id "
        "LEFT JOIN rectification_list l ON l.inspection_id=i.inspection_id "
        "LEFT JOIN rectification_list_item li ON li.hazard_id=h.id AND li.list_id=l.id "
        "LEFT JOIN rectification_detail rd ON rd.item_id=li.id LEFT JOIN rectification r ON r.id=rd.rectification_id "
        + valid + " AND d.status=2 AND l.deleted_at IS NULL AND li.duplicate_of IS NULL AND (" + dates + ")"
        + search + " ORDER BY i.project_id,r.id,FIELD(h.severity,'高','中','低'),h.id", params)
    trend = {trend_start + timedelta(days=n): dict(day=str(trend_start + timedelta(days=n)), found=0, closed=0)
             for n in range((end - trend_start).days + 1)}
    cohort = []
    for row in cur.fetchall():
        if sources is not None:
            sources.add(row["task_id"])
        found = row["discovered"].date() if row["discovered"] else None
        closed = row["completed_at"]
        if closed and closed.date() in trend:
            trend[closed.date()]["closed"] += 1
        if found in trend:
            trend[found]["found"] += 1
        if found and start <= found <= end:
            pid = row["project_id"]
            row["project_name"] = project_label(pid, row["project_name"], projects.get(pid))
            cohort.append(row)
    if len(cohort) > 1500:
        raise HTTPException(422, "证据超过 1500 项，请缩短时段或按项目生成。")
    top = Counter(r["category"] or "类别待核" for r in cohort)
    done = sum(bool(r["completed_at"]) for r in cohort)
    total = len(cohort)
    counts = dict(batches=len({d["task_id"] for d in devices}), devices=len(devices),
                  failed=sum(d["status"] == 3 for d in devices), unclear=sum(int(d["unclear"]) for d in devices),
                  partial=sum(int(d["partial"]) for d in devices), found=total,
                  high=sum(r["severity"] == "高" for r in cohort), done=done, pending=total-done,
                  closed=sum(v["closed"] for k, v in trend.items() if k >= start),
                  events=len({(r["project_id"], r["canonical_id"] or r["hazard_id"]) for r in cohort}),
                  hits=sum(int(r["hits"]) for r in cohort),
                  overdue=sum(bool(r["deadline"] and r["deadline"] < now and not r["completed_at"]) for r in cohort))
    period = str(start) if start == end else f"{start} 至 {end}"
    title = {"day": "巡检日报", "week": "巡检周报", "special": "巡检专报"}[scope.kind]
    summary = (f"本期发现 {total} 项，初筛高风险 {counts['high']} 项。其中已销项 {done} 项，"
               f"仍有 {total-done} 项未销项（逾期 {counts['overdue']} 项）。"
               f"本期实际销项 {counts['closed']} 项。")
    basis = ("按设备巡检完成日统计发现，按实际完成日统计销项，合并项不重复计算。"
             "未销项和逾期反映生成时的状态。")
    if scope.kind == "day":
        basis += "日报趋势含当天及此前六天。"
    if scope.subject:
        basis += "关键词只筛选隐患，设备和批次按整个范围统计。"
    data = dict(title=title, period=period, scope=name, subject=scope.subject, projects=list(projects.values()), basis=basis,
                counts=counts, summary=summary, trend=list(trend.values()),
                top=[dict(name=k, count=v) for k, v in top.most_common(5)], evidence=_evidence(cur, actor, cohort))
    data["revision"] = sha256(json.dumps([actor["id"], scope.model_dump(mode="json"), data],
                                        sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    data["as_of"] = now.strftime("%Y-%m-%d %H:%M")
    return data
