"""巡检工作台。静态资源和报告画面均按明确范围读取。"""
import json
from backend.platform.project_names import name_sql
from backend.platform.role_permissions import is_operations
from backend.inspection.project_inspection import ACTIVE
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse

from backend.equipment.equipment_media import IMAGES, MEDIA_ROOT
from backend.equipment.media_quality import QUALITY_COUNT_SQL
from backend.inspection.inspection_tasks import TASK_STATES
from backend.inspection.project_inspection import task_locations
from backend.inspection.remediation import report_rectification
from backend.inspection.inspection_deletion import task_delete_permission
from backend.platform.workflow_access import Input
from pydantic import Field
from backend.platform.workflow_access import authorize_page, authorize_task, task_scope, identity, transaction

WEB = Path(__file__).resolve().parents[2] / "web"
ASSETS = {"guardian.js", "guardian.css", "operations.js", "app.js", "base.js", "inspections.js", "hazard-learning.js", "workflow.js", "rectification-verification.js", "sms.js", "models.js", "knowledge.js", "management.js", "overview.js", "overview.css",
          "drafts.js", "drafts.css", "employees.js", "employees.css", "knowledge-tools.js", "monitor.js", "monitor.css", "equipment.js", "account.js", "account.css", "style.css", "icons.svg", "logo.svg", "lucide-LICENSE.txt"}
LOCAL = {"127.0.0.1", "localhost", "::1"}


class DeleteInspections(Input):
    ids: set[str] = Field(min_length=1)


def console_router(queue, uploads):
    router = APIRouter(tags=["巡检工作台"])
    current = identity(queue)

    def operations(actor=Depends(identity(queue, allow_operations=True))):
        if not is_operations(actor):
            raise HTTPException(403, "仅平台管理员可查看系统运行状态。")

    # Separate projections keep operational diagnostics independent of business grants.
    tasks_filter = " FROM task WHERE task_type='AI巡检' AND total_count>0 AND deleted_at IS NULL"
    devices_from = " FROM project p LEFT JOIN equipment e ON e.project_id=p.project_id AND TRIM(e.equipment_id)<>''"

    @router.get("/operations", dependencies=[Depends(operations)])
    def operations_summary():
        with transaction(queue) as cur:
            cur.execute("SELECT COUNT(DISTINCT p.project_id) projects, COUNT(e.id) devices,"
                        "COUNT(CASE WHEN e.equipment_status='离线' THEN 1 END) offline" + devices_from)
            counts = cur.fetchone()
            cur.execute("SELECT COUNT(CASE WHEN status=1 THEN 1 END) running,"
                        "COUNT(CASE WHEN status IN (3,4) AND created_at>=NOW()-INTERVAL 1 DAY THEN 1 END) failed"
                        + tasks_filter)
            counts.update(cur.fetchone())
            cur.execute("SELECT ai_model, COUNT(*) batches, SUM(success_count) successes, SUM(fail_count) failures,"
                        "SUM(total_count) total" + tasks_filter +
                        " AND status<>0 AND created_at>=NOW()-INTERVAL 1 DAY GROUP BY ai_model ORDER BY batches DESC")
            return {**counts, "models": cur.fetchall()}

    @router.get("/operations/devices", dependencies=[Depends(operations)])
    def operations_devices(q: str = Query("", max_length=100), offline: bool = False, page: int = Query(1, ge=1)):
        name = name_sql("p.project_id", "p.project_name")
        where = " WHERE e.equipment_status='离线'" if offline else " WHERE TRUE"
        args = ()
        if q.strip():
            where += f" AND (LOCATE(%s,{name}) OR LOCATE(%s,e.equipment_id))"
            args = (q.strip(), q.strip())
        with transaction(queue) as cur:
            cur.execute(f"SELECT p.project_id,{name} project_name,p.city,p.district,e.equipment_id,"
                        f"CASE WHEN e.id IS NULL THEN '未绑定' WHEN e.equipment_status='离线' THEN '离线' "
                        f"WHEN {ACTIVE} THEN '启用' ELSE '停用' END device_state" + devices_from + where +
                        " ORDER BY p.project_id,e.equipment_id,e.id LIMIT 21 OFFSET %s", (*args, (page - 1) * 20))
            rows = cur.fetchall()
            return {"items": rows[:20], "has_more": len(rows) > 20}

    @router.get("/operations/tasks", dependencies=[Depends(operations)])
    def operations_tasks(state: Literal["all", "running", "failed"] = "all", page: int = Query(1, ge=1)):
        clause = {"all": "", "running": " AND status=1", "failed": " AND status IN (3,4)"}[state]
        with transaction(queue) as cur:
            cur.execute("SELECT created_at,ai_model,status,total_count,success_count,fail_count" + tasks_filter +
                        clause + " ORDER BY id DESC LIMIT 21 OFFSET %s", ((page - 1) * 20,))
            rows = cur.fetchall()
            return {"items": [{**row, "status_name": TASK_STATES[row["status"]]} for row in rows[:20]],
                    "has_more": len(rows) > 20}

    def page(name):
        return FileResponse(WEB / name, headers={
            "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; "
                                       "base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
            "Cache-Control": "no-cache",
            "Referrer-Policy": "no-referrer",
        })

    @router.get("/workbench", include_in_schema=False)
    def index():
        return page("index.html")

    @router.get("/", include_in_schema=False)
    @router.get("/login", include_in_schema=False)
    def login_page():
        return page("account.html")

    @router.get("/register", include_in_schema=False)
    def register_page():
        return page("account.html")

    @router.get("/web/{name}", include_in_schema=False)
    def asset(name: str):
        if name not in ASSETS:
            raise HTTPException(404)
        return FileResponse(WEB / name, headers={"Cache-Control": "no-cache"})

    @router.get("/inspection/tasks", summary="按创建时间、状态、批次、项目或设备查询巡检记录")
    def tasks(request: Request, q: str = Query("", max_length=255),
              state: Literal["all", "waiting", "running", "done", "failed"] = "all",
              days: int = Query(0, ge=0, le=3650), page: int = Query(1, ge=1),
              size: int = Query(10, ge=1, le=50), mode: Literal["all", "active", "random", "network"] = "all",
              deletable: bool = False, actor=Depends(current)):
        check_local(request)
        scope = " FROM task t WHERE t.task_type='AI巡检' AND t.total_count>0 AND t.deleted_at IS NULL"
        params = []
        if days:
            scope += " AND t.created_at>=DATE_SUB(CURDATE(), INTERVAL %s DAY)"
            params.append(days - 1)
        with transaction(queue) as cur:
            authorize_page(cur, actor, "tasks")
            clause, scope_params = task_scope(cur, actor)
            permission, permission_params = task_delete_permission(actor)
            if permission not in ("TRUE", "FALSE"):
                clause = " AND ((TRUE" + clause + ") OR (" + permission + "))"
                scope_params = (*scope_params, *permission_params)
            scope += clause
            params.extend(scope_params)
            if mode == "random":
                authorize_page(cur, actor, "random")
                scope += " AND t.inspection_mode='random'"
            elif mode == "network":
                authorize_page(cur, actor, "network")
                scope += " AND t.inspection_mode='network'"
            elif mode == "active":
                scope += " AND t.inspection_mode IN ('project','equipment')"
            cur.execute("SELECT COUNT(*) tasks, SUM(total_count) devices, SUM(success_count) success, "
                        "SUM(fail_count) failed, SUM(hazard_count) hazards, SUM(status=1) running" + scope, params)
            overview = {k: int(v or 0) for k, v in cur.fetchone().items()}
            scope += {"all": "", "waiting": " AND status=0", "running": " AND status=1",
                      "done": " AND status IN (2,3,4)", "failed": " AND status IN (3,4)"}[state]
            if q.strip():
                scope += (
                    " AND (LOCATE(%s,t.task_id)>0 OR LOCATE(%s,t.project_id)>0 OR "
                    "EXISTS(SELECT 1 FROM task_detail d WHERE d.task_id=t.task_id AND "
                    "(LOCATE(%s,d.equipment_id)>0 OR LOCATE(%s,d.project_id)>0)) OR "
                    "EXISTS(SELECT 1 FROM inspection_task i LEFT JOIN project p ON p.project_id=i.project_id "
                    "WHERE i.task_id=t.task_id AND (LOCATE(%s,i.project_name)>0 OR LOCATE(%s,p.project_name)>0)))"
                )
                params += [q.strip()] * 6
            delete_scope = scope + " AND t.status<>1 AND (" + permission + ")"
            cur.execute("SELECT EXISTS(SELECT 1" + delete_scope + ") available", (*params, *permission_params))
            has_deletable = bool(cur.fetchone()["available"])
            if deletable:
                cur.execute("SELECT t.task_id,t.project_id,"
                            f"COALESCE((SELECT {name_sql('i.project_id', 'p.project_name', 'i.project_name')} "
                            "FROM inspection_task i LEFT JOIN project p ON p.project_id=i.project_id "
                            "WHERE i.task_id=t.task_id ORDER BY i.project_id LIMIT 1),"
                            f"(SELECT {name_sql('p.project_id', 'p.project_name')} FROM project p WHERE p.project_id=t.project_id)) project_name"
                            + delete_scope + " ORDER BY t.id DESC", (*params, *permission_params))
                items = list(cur.fetchall())
                task_locations(cur, items)
                return {"items": items}
            cur.execute("SELECT COUNT(*) total" + scope, params)
            total = cur.fetchone()["total"]
            page = min(page, max(1, (total + size - 1) // size))
            cur.execute(
                "SELECT t.task_id,t.inspection_mode,t.ai_model,t.status,t.created_at,t.total_count,t.success_count,"
                "t.fail_count,t.hazard_count,t.project_count,t.project_id,"
                f"(SELECT COALESCE(SUM({QUALITY_COUNT_SQL}),0) FROM task_detail d WHERE d.task_id=t.task_id) quality_review_count,"
                f"COALESCE((SELECT {name_sql('i.project_id', 'p.project_name', 'i.project_name')} "
                "FROM inspection_task i LEFT JOIN project p ON p.project_id=i.project_id WHERE i.task_id=t.task_id "
                f"ORDER BY i.project_id LIMIT 1),(SELECT {name_sql('p.project_id', 'p.project_name')} FROM project p WHERE p.project_id=t.project_id)) project_name,"
                "(SELECT MIN(d.id) FROM task_detail d WHERE d.task_id=t.task_id AND d.status=2) cover_id,"
                "(t.status<>1 AND (" + permission + ")) can_delete"
                + scope + " ORDER BY t.id DESC LIMIT %s OFFSET %s",
                [*permission_params, *params, size, (page - 1) * size])
            items = list(cur.fetchall())
            if items:
                cur.execute(
                    "SELECT task_id,equipment_id FROM (SELECT task_id,equipment_id, "
                    "ROW_NUMBER() OVER (PARTITION BY task_id ORDER BY id) AS rn "
                    "FROM task_detail WHERE task_id IN %s) ranked WHERE rn<=3 ORDER BY rn",
                    (tuple(t["task_id"] for t in items),))
                devices = {}
                for row in cur.fetchall():
                    devices.setdefault(row["task_id"], []).append(row["equipment_id"])
                ready = tuple(t["task_id"] for t in items if t["status"] in (2, 3) and t.get("hazard_count"))
                progress = report_rectification(cur, actor, ready) if ready else {}
                for item in items:
                    item["status_name"] = TASK_STATES[item["status"]]
                    item["devices"] = devices.get(item["task_id"], [])
                    item["rectification"] = list(progress.get(item["task_id"], {}).values())
                task_locations(cur, items)
            return dict(items=items, page=page, total=total, size=size, overview=overview, has_deletable=has_deletable)

    @router.post("/inspection/tasks/delete", summary="删除选中的巡检批次")
    def delete_tasks(body: DeleteInspections, actor=Depends(current)):
        permission, permission_params = task_delete_permission(actor)
        if permission == "FALSE":
            raise HTTPException(403, "仅住建局和项目对应单位的审核人员可以删除巡检。")
        with transaction(queue) as cur:
            ids = tuple(sorted(body.ids))
            cur.execute("SELECT task_id,status FROM task WHERE task_id IN %s AND deleted_at IS NULL "
                        "AND task_type='AI巡检' ORDER BY id FOR UPDATE", (ids,))
            rows = cur.fetchall()
            if len(rows) != len(ids):
                raise HTTPException(409, "部分巡检已删除或不存在，请刷新列表。")
            if any(row["status"] == 1 for row in rows):
                raise HTTPException(409, "所选巡检正在执行，请等待结束后删除。")
            cur.execute("SELECT t.task_id FROM task t WHERE t.task_id IN %s AND (" + permission + ")",
                        (ids, *permission_params))
            if len(cur.fetchall()) != len(ids):
                raise HTTPException(403, "所选巡检中存在超出删除权限的批次。")
            cur.execute("SELECT l.id FROM rectification_list l JOIN inspection_task p ON p.inspection_id=l.inspection_id "
                        "WHERE p.task_id IN %s ORDER BY l.id FOR UPDATE", (ids,))
            cur.fetchall()
            cur.execute("UPDATE rectification_list l JOIN inspection_task p ON p.inspection_id=l.inspection_id "
                        "SET l.deleted_at=NOW(3),l.deleted_by=%s WHERE p.task_id IN %s AND l.deleted_at IS NULL",
                        (actor["id"], ids))
            deleted = cur.execute("UPDATE task SET deleted_at=NOW(3),deleted_by=%s WHERE task_id IN %s",
                                  (actor["id"], ids))
            return {"deleted": deleted}

    @router.get("/inspection/tasks/{task_id}/images/{detail_id}/{frame}", summary="读取本机报告中的指定画面")
    def image(request: Request, task_id: str, detail_id: int, frame: int, marked: bool = False, actor=Depends(current)):
        check_local(request)
        with transaction(queue) as cur:
            authorize_task(cur, actor, task_id)
            cur.execute("SELECT result FROM task_detail WHERE task_id=%s AND id=%s AND status=2",
                        (task_id, detail_id))
            row = cur.fetchone()
        results = json.loads(row["result"])["results"] if row and row["result"] else []
        if 0 <= frame < len(results):
            value = results[frame]["report"].get("annotated_path" if marked else "original_path")
            return FileResponse(report_image_path(value, uploads), headers={"Cache-Control": "private, no-store",
                                "Cross-Origin-Resource-Policy": "same-origin", "X-Content-Type-Options": "nosniff"})
        raise HTTPException(404, "未找到该报告画面。")

    return router


def report_image_path(value, uploads):
    if value:
        path = Path(value).resolve()
        roots = (uploads.resolve(), (MEDIA_ROOT / "image").resolve())
        if path.suffix.lower() in IMAGES and any(path.is_relative_to(r) for r in roots) and path.is_file():
            return path
    raise HTTPException(404, "未找到该报告画面。")


def check_local(request: Request):
    if not request.client or request.client.host not in LOCAL or request.url.hostname not in LOCAL:
        raise HTTPException(403, "仅限本机访问。")
