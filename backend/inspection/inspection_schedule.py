"""Persist network inspection plans and enqueue camera batches at their due time."""

import json
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta, timezone
from typing import Annotated, Literal
from uuid import uuid4

import pymysql
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, StringConstraints, model_validator

from backend.platform.ai_models import ModelId, defaults
from backend.equipment.equipment_media import camera_url
from backend.inspection.inspection_tasks import Identifier
from backend.inspection.project_inspection import ACTIVE, add_inspection_warnings, inspection_route, write_batch
from backend.platform.workflow_access import PROFILE, Input, authorize_page, identity, project_access, transaction

CHINA = timezone(timedelta(hours=8))


def utc_now():
    return datetime.now(UTC).replace(tzinfo=None)


def next_daily(now, clock):
    local = now.replace(tzinfo=UTC).astimezone(CHINA)
    next_run = datetime.combine(local.date(), clock, CHINA)
    if next_run <= local:
        next_run += timedelta(days=1)
    return next_run.astimezone(UTC).replace(tzinfo=None)


class Plan(Input):
    model: ModelId | None = None
    name: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    project_ids: list[Identifier] = Field(min_length=1, max_length=100)
    frequency: Literal["once", "daily"]
    run_at: datetime | None = None
    daily_at: time | None = None

    @model_validator(mode="after")
    def check_time(self):
        if self.frequency == "once":
            if not self.run_at or self.run_at.utcoffset() is None or self.daily_at is not None:
                raise ValueError("单次巡检需要填写带时区的执行日期和时间。")
        elif self.daily_at is None or self.daily_at.tzinfo is not None or self.run_at is not None:
            raise ValueError("每日巡检需要填写北京时间。")
        return self

    def first_run(self, now):
        if self.frequency == "daily":
            return next_daily(now, self.daily_at)
        at = self.run_at.astimezone(UTC).replace(tzinfo=None)
        if at <= now:
            raise HTTPException(422, "单次巡检的执行时间必须晚于当前时间。")
        return at


class PlanState(Input):
    enabled: bool = Field(strict=True)


def camera_projects(cur, project_ids=None, *, locations=None):
    sql = (
        "SELECT p.project_id,p.project_name,p.city,p.district,e.equipment_id,e.equipment_url,"
        f"({ACTIVE}) AS online FROM project p LEFT JOIN equipment e "
        "ON e.project_id=p.project_id AND TRIM(e.equipment_id)<>'' "
        "AND COALESCE(e.equipment_status,'') NOT IN ('停用','禁用')"
    )
    if project_ids is not None:
        sql += " WHERE p.project_id IN %s"
    cur.execute(sql + " ORDER BY p.project_id,e.id", (project_ids,) if project_ids is not None else ())
    names = {}
    groups = defaultdict(dict)
    for row in cur.fetchall():
        pid = row["project_id"]
        names[pid] = row["project_name"]
        if locations is not None:
            locations[pid] = dict(city=row["city"], district=row["district"])
        if source := camera_url(row["equipment_url"]):
            device = row["equipment_id"]
            old = groups[pid].get(device)
            if old is None or (row["online"] and not old["online"]):
                groups[pid][device] = {"camera_url": source, "online": bool(row["online"])}
    return names, groups


def as_china(timestamp):
    return timestamp.replace(tzinfo=UTC).astimezone(CHINA) if timestamp else None


def plan_scope(actor, scope):
    if scope is None:
        return "", ()
    owner, owner_id = ("s.creator_id=%s", actor["id"]) if actor["account_level"] == 2 else (
        "EXISTS(SELECT 1 FROM workflow_user creator WHERE creator.id=s.creator_id AND creator.org_id=%s)",
        actor["org_id"],
    )
    return f" AND {owner} AND JSON_CONTAINS(%s,s.project_ids)", (owner_id, json.dumps(scope, ensure_ascii=False))


def dispatch_due(db):
    """Create and start a due batch in the same transaction that advances its plan."""
    with db.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute(
            "SELECT s.* FROM inspection_schedule s WHERE s.enabled=1 AND s.next_run_at<=UTC_TIMESTAMP(3) "
            "AND NOT EXISTS (SELECT 1 FROM task t WHERE t.task_id=s.last_task_id AND t.status IN (0,1)) "
            "ORDER BY s.next_run_at,s.id LIMIT 1 FOR UPDATE SKIP LOCKED"
        )
        plan = cur.fetchone()
        if not plan:
            db.commit()
            return
        now = utc_now()
        task_id, error = None, None
        repeat = plan["frequency"] == "daily"
        cur.execute(PROFILE + "WHERE u.id=%s AND u.enabled=1", (plan["creator_id"],))
        creator = cur.fetchone()
        project_ids = tuple(json.loads(plan["project_ids"]))
        scope = project_access(cur, creator, "network") if creator else ()
        if scope == ():
            error = "创建账号已停用或不再拥有网络巡检权限。"
            repeat = False
        elif scope is not None and not set(project_ids).issubset(scope):
            error = "创建账号已失去所选项目的网络巡检权限。"
            repeat = False
        else:
            names, groups = camera_projects(cur, project_ids)
            if groups:
                task_id = uuid4().hex
                unavailable = len(set(project_ids) - groups.keys())
                if unavailable:
                    error = f"{unavailable} 个项目已无已绑定摄像头，其余项目正常执行。"
                write_batch(db, task_id, plan["creator_id"], groups,
                            {pid: names[pid] for pid in groups}, "network")
                route = inspection_route(creator)
                model = plan["ai_model"] or defaults(cur).inspection_model
                cur.execute("UPDATE task SET status=1,start_time=NOW(3),rectification_route=%s,"
                            "inspection_started_by=%s,ai_model=%s WHERE task_id=%s",
                            (route, creator["id"], model, task_id))
                cur.execute("UPDATE inspection_task SET status=1,start_time=NOW(3) WHERE task_id=%s", (task_id,))
            else:
                error = "所选项目当前没有绑定 RTSP 摄像头。"
        scheduled = plan["next_run_at"]
        following = next_daily(now, as_china(scheduled).time()) if repeat else scheduled
        cur.execute(
            "UPDATE inspection_schedule SET enabled=%s,next_run_at=%s,last_run_at=UTC_TIMESTAMP(3),"
            "last_task_id=%s,last_error=%s WHERE id=%s",
            (repeat, following, task_id, error, plan["id"]),
        )
    db.commit()


def schedule_router(queue):
    router = APIRouter(prefix="/inspection/schedules", tags=["网络巡检"])
    current = identity(queue)

    @router.get("/projects", summary="可用于网络巡检的项目与摄像头数量")
    def projects(actor=Depends(current)):
        with transaction(queue) as cur:
            scope = authorize_page(cur, actor, "network")
            locations = {}
            names, groups = camera_projects(cur, scope, locations=locations)
            rows = [dict(project_id=pid, project_name=name, camera_count=len(groups[pid]), **locations[pid])
                    for pid, name in names.items()]
            add_inspection_warnings(cur, actor, [p for p in rows if p["camera_count"]])
            return rows

    @router.get("", summary="网络巡检计划与最近运行结果")
    def schedules(actor=Depends(current)):
        with transaction(queue) as cur:
            clause, params = plan_scope(actor, authorize_page(cur, actor, "network"))
            cur.execute(
                "SELECT s.id,s.name,s.project_ids,s.ai_model,s.frequency,s.next_run_at,s.enabled,s.last_run_at,"
                "s.last_task_id,s.last_error,t.status AS last_status FROM inspection_schedule s "
                "LEFT JOIN task t ON t.task_id=s.last_task_id AND t.deleted_at IS NULL WHERE TRUE" + clause +
                " ORDER BY s.enabled DESC,s.next_run_at,s.id DESC", params,
            )
            rows = cur.fetchall()
            project_ids = tuple({pid for row in rows for pid in json.loads(row["project_ids"])})
            names = {}
            if project_ids:
                cur.execute("SELECT project_id,project_name,city,district FROM project WHERE project_id IN %s", (project_ids,))
                names = {p["project_id"]: p for p in cur.fetchall()}
            for row in rows:
                if row["last_status"] is None:
                    row["last_task_id"] = None
                row["project_ids"] = json.loads(row["project_ids"])
                row["projects"] = [names.get(pid, {"project_id": pid, "project_name": None}) for pid in row["project_ids"]]
                row["next_run_at"] = as_china(row["next_run_at"])
                row["last_run_at"] = as_china(row["last_run_at"])
            return rows

    @router.post("", status_code=201, summary="新建单次或每日网络巡检计划")
    def create(body: Plan, actor=Depends(current)):
        project_ids = tuple(dict.fromkeys(body.project_ids))
        with transaction(queue) as cur:
            scope = authorize_page(cur, actor, "network")
            if scope is not None and not set(project_ids).issubset(scope):
                raise HTTPException(403, "所选项目超出当前账号的网络巡检范围。")
            scheduled = body.first_run(utc_now())
            _, groups = camera_projects(cur, project_ids)
            if set(project_ids) != groups.keys():
                raise HTTPException(422, "请选择已绑定 RTSP 摄像头的项目。")
            cur.execute(
                "INSERT INTO inspection_schedule(name,project_ids,creator_id,frequency,next_run_at,ai_model) "
                "VALUES(%s,%s,%s,%s,%s,%s)",
                (body.name, json.dumps(project_ids, ensure_ascii=False), actor["id"], body.frequency, scheduled, body.model),
            )
            return {"id": cur.lastrowid, "next_run_at": as_china(scheduled)}

    @router.patch("/{plan_id}", summary="暂停或恢复网络巡检计划")
    def update(plan_id: int, body: PlanState, actor=Depends(current)):
        with transaction(queue) as cur:
            clause, params = plan_scope(actor, authorize_page(cur, actor, "network"))
            cur.execute("SELECT s.* FROM inspection_schedule s WHERE s.id=%s" + clause + " FOR UPDATE",
                        (plan_id, *params))
            plan = cur.fetchone()
            if not plan:
                raise HTTPException(404, "未找到巡检计划。")
            at = plan["next_run_at"]
            if body.enabled and not plan["enabled"]:
                now = utc_now()
                if plan["frequency"] == "daily":
                    at = next_daily(now, as_china(at).time())
                elif plan["last_run_at"] or at <= now:
                    raise HTTPException(409, "该次巡检已执行或超过执行时间，请新建计划。")
            cur.execute("UPDATE inspection_schedule SET enabled=%s,next_run_at=%s WHERE id=%s",
                        (body.enabled, at, plan_id))
            return {"id": plan_id, "enabled": body.enabled, "next_run_at": as_china(at)}

    return router
