"""持久化 AI 巡检队列。API 和后台线程通过 MySQL 协作。"""

import asyncio
import json
import logging
import os
from backend.platform.project_names import name_sql
from concurrent.futures import ThreadPoolExecutor
from backend.operations.guard_store import parallelism
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from threading import Event, Thread
from time import monotonic
from typing import Annotated, Callable, Literal, TYPE_CHECKING
from uuid import uuid4

import pymysql
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from backend.platform.ai_models import ModelChoice, ModelId, defaults
from backend.equipment.equipment_media import AnalysisError
from backend.equipment.media_quality import QUALITY_COUNT_SQL
from backend.inspection.rectification import build_checklist, csv_download
from backend.inspection.project_inspection import (add_inspection_warnings, create_batch, inspection_route, project_summary, settle_project,
                                task_locations, validate_pending_sources)

if TYPE_CHECKING:
    from backend.api.ai import EquipmentReport

logger = logging.getLogger(__name__)
TASK_STATES = ("待发起", "执行中", "全部成功", "部分成功", "全部失败")
DEVICE_STATES = ("等待中", "执行中", "成功", "失败")
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class InspectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    equipment_ids: list[Identifier] | None = Field(default=None, min_length=1, examples=[["E1", "E2"]])
    equipment_id: Identifier | Annotated[list[Identifier], Field(min_length=1)] | None = None
    project_id: Identifier | None = None
    task_type: Literal["equipment", "project", "random"] | None = None
    project_ids: list[Identifier] | None = Field(default=None, min_length=1)
    config_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_devices(self):
        choices = [self.equipment_id, self.equipment_ids, self.project_ids, self.config_id]
        mode = "random" if self.config_id else ("project" if self.project_ids else "equipment")
        if sum(x is not None for x in choices) != 1 or self.task_type and self.task_type != mode:
            raise ValueError("指定设备、指定项目、按配置抽检三选一。")
        if self.project_id and mode != "equipment":
            raise ValueError("project_id 仅适用于指定设备。")
        return self

    def devices(self) -> list[str]:
        # 本地 equipment 和 task_detail 均使用不区分大小写的排序规则。
        unique = {}
        ids = self.equipment_ids or self.equipment_id
        for item in [ids] if isinstance(ids, str) else ids:
            unique.setdefault(item.casefold(), item)
        return list(unique.values())


FORM_TYPES = ("multipart/form-data", "application/x-www-form-urlencoded")
TASK_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            mime: {
                "schema": InspectionRequest.model_json_schema(),
                "example": {"equipment_ids": ["E1", "E2"]},
            }
            for mime in ("application/json", *FORM_TYPES)
        },
    }
}


async def parse_task(request: Request) -> InspectionRequest:
    mime = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    try:
        if mime in FORM_TYPES:
            async with request.form() as form:
                data = dict(form)
                for key in ("equipment_id", "equipment_ids", "project_ids"):
                    if key in data:
                        data[key] = form.getlist(key)
                if str(data.get("config_id", "")).isdecimal():
                    data["config_id"] = int(data["config_id"])
                if len(form.getlist("project_id")) > 1:
                    raise HTTPException(422, "一次只能指定一个 project_id。")
                return InspectionRequest.model_validate(data)
        return InspectionRequest.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(
            422, "请指定 equipment_ids、project_ids 或 config_id 中的一种，task_type 应与其匹配。"
        ) from None


@dataclass(frozen=True)
class Job:
    id: int
    task_id: str
    equipment_id: str
    attempts: int
    project_id: str | None
    inspection_id: str | None = None
    media_snapshot: str | None = None
    ai_model: ModelId | None = None


def final_status(total: int, success: int, failed: int) -> int:
    if success + failed < total:
        return 1
    if success == total:
        return 2
    return 3 if success else 4


class InspectionQueue:
    def __init__(self, connect: Callable, analyze: Callable, insert: Callable, dispatch_due=None):
        self.connect = connect
        self.analyze = analyze
        self.insert = insert
        self.wake = Event()
        self.dispatch_due = dispatch_due

    def create(self, request: InspectionRequest, creator_id=None, allowed_projects=None, *,
               task_id: str | None = None) -> dict:
        with self.connect() as db:
            return create_batch(db, request, task_id or uuid4().hex, creator_id, allowed_projects)

    def start(self, task_id: str, rectification_route=None, started_by=None, model: ModelId | None = None) -> dict:
        # 只有第一次发起可以将任务从待发起改为执行中。重复请求不会重置进度或时间。
        with self.connect() as db, db.cursor() as cursor:
            selected = model or defaults(cursor).inspection_model
            changed = cursor.execute(
                "UPDATE task SET status=1,start_time=NOW(3),rectification_route=%s,inspection_started_by=%s,ai_model=%s "
                "WHERE task_id=%s AND task_type='AI巡检' AND total_count>0 AND status=0 AND deleted_at IS NULL",
                (rectification_route, started_by, selected, task_id),
            )
            cursor.execute(
                "SELECT task_id,status,start_time,ai_model FROM task "
                "WHERE task_id=%s AND task_type='AI巡检' AND total_count>0 AND deleted_at IS NULL FOR UPDATE",
                (task_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise HTTPException(404, "未找到该巡检任务。")
            if changed:
                validate_pending_sources(cursor, task_id)
                cursor.execute(
                    "UPDATE inspection_task SET status=1,start_time=%s WHERE task_id=%s AND status=0",
                    (row[2], task_id),
                )
            db.commit()
        if changed:
            self.wake.set()
        task_id, status, start_time, actual = row
        return {
            "task_id": task_id,
            "ai_model": actual,
            "status": status,
            "status_name": TASK_STATES[status],
            "start_time": start_time,
            "started_now": bool(changed),
            "finished": status in (2, 3, 4),
        }

    def read(self, task_id: str, *, details: bool = False, initiator=None) -> dict:
        with self.connect() as db, db.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(
                "SELECT task_id,task_type,inspection_mode,project_id,project_count,status,total_count,success_count,fail_count, "
                "hazard_count, created_at, start_time, end_time, rectification_route, ai_model, "
                f"(SELECT COALESCE(SUM({QUALITY_COUNT_SQL}),0) FROM task_detail d WHERE d.task_id=t.task_id) quality_review_count,"
                f"(SELECT {name_sql('p.project_id','p.project_name')} FROM project p WHERE p.project_id=t.project_id) project_name,"
                "(SELECT COUNT(*) FROM task_detail d WHERE d.task_id=t.task_id AND d.status=1) running_count "
                "FROM task t WHERE task_id=%s AND task_type='AI巡检' AND total_count>0 AND deleted_at IS NULL",
                (task_id,),
            )
            task = cursor.fetchone()
            if not task:
                raise HTTPException(404, "未找到该巡检任务。")
            done = task["success_count"] + task["fail_count"]
            progress = round(done * 100 / task["total_count"], 2)
            task.update(
                status_name=TASK_STATES[task["status"]],
                completed_count=done,
                pending_count=task["total_count"] - done - task["running_count"],
                progress=progress,
                progress_text=f"{progress:g}%",
                finished=task["status"] in (2, 3, 4),
            )
            if task.get("project_count"):
                project_summary(cursor, task)
                if initiator and task["status"] == 0:
                    add_inspection_warnings(cursor, initiator, task["projects"])
                for project in task["projects"]:
                    project["status_name"] = TASK_STATES[project["status"]]
                task["project_name"] = next((p["project_name"] for p in task["projects"] if p["project_id"] == task["project_id"]), None)
            if details:
                task_locations(cursor, [task])
                cursor.execute(
                    "SELECT d.id,d.project_id,d.inspection_id,d.equipment_id,d.status,d.hazard_count,d.analyzed_count,"
                    "d.error_message,d.start_time,d.end_time,d.attempts,d.result,"
                    f"{name_sql('d.project_id', 'p.project_name', 'i.project_name')} project_name "
                    "FROM task_detail d LEFT JOIN project p ON p.project_id=d.project_id "
                    "LEFT JOIN inspection_task i ON i.inspection_id=d.inspection_id WHERE d.task_id=%s",
                    (task_id,),
                )
                task["details"] = sorted(cursor.fetchall(), key=lambda item: item["id"])
                # Keep the report order stable without forcing MySQL to filesort the
                # JSON report rows. Older installations do not have (task_id, id)
                # and may fail this query when sort_buffer_size is small.
                for item in task["details"]:
                    item["status_name"] = DEVICE_STATES[item["status"]]
                    if item["result"] is not None:
                        item["result"] = json.loads(item["result"])
            return task

    def claim(self, db) -> Job | None:
        # 调度连接已持有命名锁。候选查询不加范围锁，避免与并发创建任务的 INSERT 死锁。
        with db.cursor() as cursor:
            cursor.execute(
                "SELECT d.id,d.task_id,d.equipment_id,d.attempts+1,COALESCE(d.project_id,t.project_id),d.inspection_id,d.media_snapshot,t.ai_model "
                "FROM task_detail d JOIN task t ON t.task_id=d.task_id "
                "WHERE d.status=0 AND t.status=1 AND t.task_type='AI巡检' ORDER BY d.id LIMIT 1"
            )
            row = cursor.fetchone()
            if not row:
                db.commit()
                return None
            job = Job(*row)
            claimed = cursor.execute(
                "UPDATE task_detail SET status=1, attempts=%s, start_time=NOW(3) "
                "WHERE id=%s AND status=0 AND attempts=%s",
                (job.attempts, job.id, job.attempts - 1),
            )
            if not claimed:
                db.rollback()
                return None
            db.commit()
            return job

    def finish(self, job: Job, report: "EquipmentReport | None", error: str | None = None) -> bool:
        """先校验本次领取，再在同一事务内写报告、隐患和主任务计数。"""
        success = report is not None
        hazards = report.hazard_count if success else 0
        payload = report.model_dump_json() if success else None
        with self.connect() as db, db.cursor() as cursor:
            changed = cursor.execute(
                "UPDATE task_detail SET status=%s,hazard_count=%s,result=%s,error_message=%s,end_time=NOW(3),analyzed_count=%s "
                "WHERE id=%s AND status=1 AND attempts=%s",
                (
                    2 if success else 3,
                    hazards,
                    payload,
                    error,
                    report.analyzed_count if success else 0,
                    job.id,
                    job.attempts,
                ),
            )
            if not changed:
                return False
            if success:
                for image in report.results:
                    self.insert(cursor, image.report.rows(), job=job, image=image)
            cursor.execute(
                "SELECT total_count,success_count,fail_count FROM task WHERE task_id=%s FOR UPDATE",
                (job.task_id,),
            )
            total, passed, failed = cursor.fetchone()
            passed += int(success)
            failed += int(not success)
            status = final_status(total, passed, failed)
            cursor.execute(
                "UPDATE task SET status=%s,success_count=%s,fail_count=%s,hazard_count=hazard_count+%s,"
                "end_time=IF(%s=1,NULL,NOW(3)) WHERE task_id=%s",
                (status, passed, failed, hazards, status, job.task_id),
            )
            settle_project(
                cursor, job, success, hazards, report.analyzed_count if success else 0, final_status
            )
            if success and report.prompt_revision:
                # Read our just-written rows after settling the project. Reading earlier would
                # establish a snapshot before a concurrent device can commit its list items.
                from backend.inspection.hazard_learning import register_observations
                register_observations(cursor, job, report)
            db.commit()
            return True

    def execute(self, job: Job):
        from backend.knowledge.knowledge import KNOWLEDGE_ORGANIZATION
        token = KNOWLEDGE_ORGANIZATION.set(None)
        try:
            with self.connect() as db, db.cursor() as cursor:
                cursor.execute("SELECT u.org_id FROM task t JOIN workflow_user u "
                               "ON u.id=COALESCE(t.inspection_started_by,t.creator_id) "
                               "JOIN organization o ON o.id=u.org_id "
                               "WHERE t.task_id=%s", (job.task_id,))
                origin = cursor.fetchone()
                KNOWLEDGE_ORGANIZATION.set(origin[0] if origin else None)
            report = self.analyze(
                job.equipment_id,
                job.project_id,
                json.loads(job.media_snapshot) if job.media_snapshot else None,
                model=job.ai_model,
            )
            self.finish(job, report)
        except AnalysisError as exc:
            self.finish(job, None, str(exc))
        except Exception:
            logger.exception("设备巡检或报告保存出错，明细 %s", job.id)
            # 成功提交后断线时，条件更新不会覆盖已保存的状态或重复计数。
            self.finish(job, None, "巡检或保存报告失败，请查看服务日志。")
        finally:
            KNOWLEDGE_ORGANIZATION.reset(token)

    def recover(self, db):
        # 仅新调度者接管时执行。旧线程即使稍后返回，也无法结算已被重新领取的任务。
        with db.cursor() as cursor:
            cursor.execute(
                "SELECT d.id,d.task_id,d.equipment_id,d.attempts,COALESCE(d.project_id,t.project_id),d.inspection_id,d.media_snapshot,t.ai_model "
                "FROM task_detail d JOIN task t ON t.task_id=d.task_id "
                "WHERE d.status=1 AND t.status=1 AND t.task_type='AI巡检'"
            )
            interrupted = [Job(*row) for row in cursor.fetchall()]
            db.commit()
            for job in interrupted:
                if job.attempts >= 2:
                    self.finish(job, None, "后台执行连续中断，请重新发起巡检。")
                else:
                    cursor.execute(
                        "UPDATE task_detail SET status=0,start_time=NULL "
                        "WHERE id=%s AND status=1 AND attempts=%s",
                        (job.id, job.attempts),
                    )
                    db.commit()

    def dispatch(self, stop: Event, concurrency: int):
        while not stop.is_set():
            try:
                with self.connect() as db:
                    # 多个 API 进程共用一个调度者。连接关闭或进程崩溃会释放命名锁。
                    with db.cursor() as cursor:
                        cursor.execute("SELECT GET_LOCK(CONCAT(DATABASE(),'.inspection'),0)")
                        leader = cursor.fetchone()[0] == 1
                    if not leader:
                        stop.wait(3)
                        continue
                    self.recover(db)
                    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="inspect") as pool:
                        active = set()
                        next_schedule_check = 0
                        while not stop.is_set():
                            self.wake.clear()
                            if self.dispatch_due and monotonic() >= next_schedule_check:
                                try:
                                    self.dispatch_due(db)
                                    next_schedule_check = monotonic() + 2
                                except pymysql.MySQLError as exc:
                                    db.rollback()
                                    next_schedule_check = monotonic() + 30
                                    if exc.args[0] not in (1142, 1146):
                                        logger.exception("网络巡检计划调度失败")
                            for future in list(active):
                                if future.done():
                                    active.remove(future)
                                    future.result()
                            if len(active) < parallelism(concurrency):
                                job = self.claim(db)
                                if job:
                                    future = pool.submit(self.execute, job)
                                    active.add(future)
                                    future.add_done_callback(lambda _: self.wake.set())
                                    continue
                            else:
                                db.ping(reconnect=False)
                            self.wake.wait(2)
            except Exception:
                logger.exception("巡检调度中断，将在 5 秒后重连")
                stop.wait(5)

    @asynccontextmanager
    async def lifespan(self, app):
        if os.getenv("INSPECTION_WORKER", "1") == "0":
            yield
            return
        concurrency = int(os.getenv("INSPECTION_CONCURRENCY", "3"))
        if concurrency < 1:
            raise ValueError("INSPECTION_CONCURRENCY 必须是正整数。")
        stop = Event()
        thread = Thread(
            target=self.dispatch, args=(stop, concurrency), name="inspection-dispatch", daemon=True
        )
        thread.start()
        try:
            yield
        finally:
            stop.set()
            self.wake.set()
            await asyncio.to_thread(thread.join)


@contextmanager
def db_errors():
    try:
        yield
    except pymysql.err.IntegrityError as exc:
        if exc.args[0] == 1062:
            raise HTTPException(422, "存在按数据库排序规则重复的设备编号。") from exc
        raise HTTPException(503, "巡检任务数据校验失败。") from exc
    except (pymysql.MySQLError, OSError, AnalysisError) as exc:
        logger.exception("巡检任务数据库操作失败")
        raise HTTPException(503, "巡检任务数据库不可用，请检查连接、表结构与权限。") from exc


def task_router(queue: InspectionQueue, identify=lambda: None) -> APIRouter:
    router = APIRouter(prefix="/inspection/tasks", tags=["异步巡检"], lifespan=queue.lifespan)

    def task_access(task_id, actor, capability):
        if actor:
            from backend.platform.workflow_access import authorize_task, transaction
            with transaction(queue) as cur:
                authorize_task(cur, actor, task_id, capability)
            return
        raise HTTPException(401, "请先登录。")

    @router.post("", status_code=201, summary="3. 创建巡检任务", openapi_extra=TASK_BODY)
    def create_task(body: Annotated[InspectionRequest, Depends(parse_task)], actor=Depends(identify)):
        """随机抽检传 {"config_id":1}，指定项目传 {"project_ids":["TYG1"]}，也可传设备编号。
        只保存任务和设备列表，调用发起巡检接口后才会执行。"""
        allowed_projects = None
        if not actor:
            raise HTTPException(401, "请先登录。")
        from backend.platform.workflow_access import authorize_page, transaction
        with transaction(queue) as cur:
            allowed_projects = authorize_page(cur, actor, "inspect")
            if body.config_id:
                authorize_page(cur, actor, "random")
        with db_errors():
            return queue.create(body, actor["id"], allowed_projects)

    @router.post(
        "/{task_id}/start",
        status_code=202,
        summary="4. 发起巡检",
        responses={200: {"description": "已发起或已结束，返回当前状态"}},
    )
    def start_task(task_id: str, response: Response, body: ModelChoice | None = None, actor=Depends(identify)):
        """首次发起返回 202。重复请求返回 200 和 started_now=false，不重复巡检。"""
        task_access(task_id, actor, "inspect")
        with db_errors():
            result = queue.start(task_id, inspection_route(actor), actor["id"], body.model if body else None)
        if not result["started_now"]:
            response.status_code = 200
        return result

    @router.get("/{task_id}/status", summary="5. 轮询任务状态")
    def task_status(task_id: str, actor=Depends(identify)):
        """progress 为数值，progress_text 带百分号，例如 66.67%。finished 为 true 时停止轮询。

        status 取 0 待发起、1 执行中、2 全部成功、3 部分成功、4 全部失败。
        """
        task_access(task_id, actor, "tasks")
        with db_errors():
            return queue.read(task_id, initiator=actor)

    @router.get("/{task_id}", summary="6. 查询巡检结果")
    def task_details(task_id: str, actor=Depends(identify)):
        task_access(task_id, actor, "tasks")
        with db_errors():
            task = queue.read(task_id, details=True)
        if task.get("finished") and task.get("hazard_count") and task.get("projects"):
            from backend.inspection.remediation import report_rectification
            from backend.platform.workflow_access import transaction
            with transaction(queue) as cur:
                overview = report_rectification(cur, actor, (task_id,)).get(task_id, {})
            for project in task["projects"]:
                project["rectification"] = overview.get(project["project_id"])
        return task

    @router.get(
        "/{task_id}/rectification-list",
        summary="查看或导出原始隐患清单",
        responses={409: {"description": "巡检尚未结束或全部设备失败"}},
    )
    def rectification_list(task_id: str, format: Literal["json", "csv"] = "json", actor=Depends(identify)):
        """基于已保存的成功设备报告生成清单，按风险从高到低排序。format=csv 可下载。"""
        task_access(task_id, actor, "reports" if format == "csv" else "tasks")
        with db_errors():
            task = queue.read(task_id, details=True)
        checklist = build_checklist(task)
        return csv_download(checklist) if format == "csv" else checklist

    return router
