"""项目视频监控。客户端只选择已登记的点位和媒体序号。"""
from datetime import datetime, timedelta, timezone
import hmac
import json
from pathlib import Path
import secrets
from time import time
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import Field

from backend.equipment.equipment_media import AnalysisError, IMAGES, VIDEOS, camera_url, capture_camera, parse_paths, resolve_media, video_version
from backend.equipment.media_quality import QUALITY_COUNT_SQL
from backend.inspection.project_inspection import ACTIVE, write_batch
from backend.inspection.remediation import LIST_SOURCE, flow_scope
from backend.platform.role_permissions import can_create_project, is_bureau_owner, is_operations
from backend.platform.workflow_access import Input, PROFILE, authorize_task, bearer, digest, project_access, task_scope, transaction

PRIVATE = {"Cache-Control": "private, no-store", "Cross-Origin-Resource-Policy": "same-origin",
           "X-Content-Type-Options": "nosniff"}
PLAY_KEY = secrets.token_bytes(32)
PLAY_SECONDS = 900


class Selection(Input):
    project_id: str = Field(min_length=1, max_length=255)
    equipment_id: str = Field(min_length=1, max_length=255)
    source: int = Field(ge=0)


class MonitorBatch(Input):
    items: list[Selection] = Field(min_length=1, max_length=100)


def monitor_scope(cur, actor):
    if is_bureau_owner(actor):
        return None
    if not can_create_project(actor):
        raise HTTPException(403, "当前账号无权查看设备画面。")
    # Secondary accounts need their own active assignment, not just a colleague's.
    return project_access(cur, actor, "tasks" if actor["account_level"] == 2 else "projects")


def catalog(cur, actor, pid=None, device=None):
    scope = monitor_scope(cur, actor)
    if scope is not None and pid is not None and pid not in scope:
        raise HTTPException(403, "无权查看该项目画面。")
    if scope == ():
        return {}
    conditions, params = ["TRIM(e.equipment_id)<>''"], []
    for col, value in (("p.project_id", pid), ("e.equipment_id", device)):
        if value is not None:
            conditions.append(col + "=%s")
            params.append(value)
    if scope is not None and pid is None:
        conditions.append("p.project_id IN %s")
        params.append(scope)
    cur.execute("SELECT p.project_id,p.project_name,p.city,p.district,e.equipment_id,e.equipment_position,"
                f"e.equipment_status,e.equipment_url,({ACTIVE}) active FROM project p "
                "JOIN equipment e ON e.project_id=p.project_id WHERE " + " AND ".join(conditions)
                + " ORDER BY p.city,p.district,p.project_name,p.project_id,e.equipment_id,e.id", params)
    points = {}
    for row in cur.fetchall():
        raw = row.pop("equipment_url")
        enabled = bool(row.pop("active"))
        key = (row["project_id"], row["equipment_id"])
        point = points.setdefault(key, dict(row, sources=[]))
        try:
            paths = parse_paths(raw)
        except AnalysisError:
            continue
        for value in paths:
            if camera_url(value):
                kind = "camera"
            elif "://" not in value and Path(value).suffix.lower() in IMAGES | VIDEOS:
                kind = "image" if Path(value).suffix.lower() in IMAGES else "video"
            else:
                continue
            if not any(s["value"] == value for s in point["sources"]):
                point["sources"].append(dict(kind=kind, value=value, enabled=enabled))
    return points


def choose(point, index):
    if not point or index >= len(point["sources"]):
        raise HTTPException(404, "设备或画面来源已变更，请刷新。")
    return point["sources"][index]


def local_file(value):
    try:
        return resolve_media(value)
    except (AnalysisError, OSError, ValueError):
        raise HTTPException(404, "本地媒体不可读取，请检查设备绑定。") from None


def play_proof(uid, channel, expiry, key):
    return hmac.digest(PLAY_KEY, f"{uid}/{channel}/{expiry}/{key}".encode(), "sha256").hex()


def playback_credentials(request):
    # Native video Range requests cannot set a Bearer header. Verify the short-lived
    # playback cookie against a still-valid login and recheck project membership.
    denied = HTTPException(401, "播放授权已失效，请刷新。")
    try:
        uid, expiry, proof = request.cookies.get("monitor_play", "").split(".")
        uid, expiry = int(uid), int(expiry)
    except ValueError:
        raise denied from None
    if expiry <= time() or not 0 < uid < 2**64:
        raise denied
    return uid, expiry, proof


def play_actor(cur, credentials, channel):
    uid, expiry, proof = credentials
    denied = HTTPException(401, "播放授权已失效，请刷新。")
    cur.execute(PROFILE + "WHERE u.id=%s AND u.enabled=1", (uid,))
    actor = cur.fetchone()
    if actor:
        cur.execute("SELECT token_hash,IF(session_expires>NOW(),session_hash,NULL) login_hash "
                    "FROM workflow_user WHERE id=%s AND enabled=1", (uid,))
        for key in (cur.fetchone() or {}).values():
            if key and hmac.compare_digest(proof.encode(), play_proof(uid, channel, expiry, key).encode()):
                if is_operations(actor):
                    raise HTTPException(403, "平台管理员无权播放现场录像。")
                return actor
    raise denied


def monitor_router(queue, current, check_local):
    router = APIRouter(prefix="/monitor", tags=["视频监控"], dependencies=[Depends(check_local)])

    @router.get("/devices")
    def devices(request: Request, response: Response, actor=Depends(current), auth=Depends(bearer)):
        with transaction(queue) as cur:
            points = catalog(cur, actor)
        for point in points.values():
            for src in point["sources"]:
                del src["value"]
        # A separate path for each login prevents tabs for different users sharing playback.
        key = digest(auth.credentials)
        channel = hmac.digest(PLAY_KEY, key.encode(), "sha256").hex()[:24]
        expiry = int(time()) + PLAY_SECONDS
        proof = play_proof(actor["id"], channel, expiry, key)
        response.set_cookie("monitor_play", f"{actor['id']}.{expiry}.{proof}", path=f"/monitor/play/{channel}",
                            httponly=True, secure=request.url.scheme == "https", samesite="strict", max_age=PLAY_SECONDS)
        response.headers.update(PRIVATE)
        return {"devices": list(points.values()), "channel": channel}

    @router.get("/play/{channel}")
    def video(request: Request, channel: str, project_id: str, equipment_id: str, source: int = Query(ge=0)):
        credentials = playback_credentials(request)
        with transaction(queue) as cur:
            actor = play_actor(cur, credentials, channel)
            point = catalog(cur, actor, project_id, equipment_id).get((project_id, equipment_id))
        src = choose(point, source)
        if src["kind"] != "video":
            raise HTTPException(404, "未找到录像。")
        if not src["enabled"]:
            raise HTTPException(409, "设备登记离线或已停用。")
        return FileResponse(local_file(src["value"]), headers=PRIVATE)

    @router.get("/play/{channel}/events/{task_id}/{detail_id}/{frame}", summary="回放巡检事件所属的原录像")
    def event_video(request: Request, channel: str, task_id: str, detail_id: int, frame: int):
        # 每个 Range 请求都重新校验登录、整个批次和当前设备。客户端不能提交文件路径。
        credentials = playback_credentials(request)
        with transaction(queue) as cur:
            actor = play_actor(cur, credentials, channel)
            authorize_task(cur, actor, task_id)
            cur.execute("SELECT project_id,equipment_id,result FROM task_detail "
                        "WHERE task_id=%s AND id=%s AND status=2", (task_id, detail_id))
            row = cur.fetchone()
            if not row or not row["result"] or not row["project_id"]:
                raise HTTPException(404, "未找到录像报告。")
            pid, eid = row["project_id"], row["equipment_id"]
            point = catalog(cur, actor, pid, eid).get((pid, eid))
        result = json.loads(row["result"])
        if not point or not 0 <= frame < len(result["results"]):
            raise HTTPException(404, "未找到巡检录像。")
        record = result["results"][frame]
        video = next((v for v in result.get("videos", []) if v["media_path"] == record["media_path"]), None)
        if not video or not video.get("version") or not any(h.get("video_event") for h in record["report"]["hazards"]):
            raise HTTPException(404, "当前画面没有可回放的录像事件。")
        for src in point["sources"]:
            if src["kind"] != "video" or not src["enabled"]:
                continue
            try:
                path = resolve_media(src["value"])
                if path == Path(video["media_path"]) and video_version(path) == video["version"]:
                    return FileResponse(path, headers=PRIVATE)
            except (OSError, AnalysisError):
                continue
        raise HTTPException(409, "设备或录像已变更，请查看巡检时保留的取证画面。")

    @router.get("/image")
    def image(project_id: str, equipment_id: str, source: int = Query(ge=0), actor=Depends(current)):
        with transaction(queue) as cur:
            point = catalog(cur, actor, project_id, equipment_id).get((project_id, equipment_id))
        src = choose(point, source)
        if not src["enabled"]:
            raise HTTPException(409, "设备登记离线或已停用。")
        if src["kind"] == "image":
            return FileResponse(local_file(src["value"]), headers=PRIVATE)
        if src["kind"] != "camera":
            raise HTTPException(404, "未找到图片。")
        try:
            frame = capture_camera(src["value"])
        except AnalysisError as exc:
            raise HTTPException(exc.status, str(exc)) from None
        now = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
        return Response(frame, media_type="image/jpeg", headers={**PRIVATE, "X-Captured-At": now})

    @router.get("/history")
    def history(response: Response, project_id: str, equipment_id: str | None = None,
                before: int | None = Query(None, gt=0), actor=Depends(current)):
        response.headers.update(PRIVATE)
        with transaction(queue) as cur:
            if not catalog(cur, actor, project_id, equipment_id):
                raise HTTPException(404, "未找到设备。")
            clause, params = task_scope(cur, actor)
            args = [project_id, *params]
            if equipment_id is not None:
                clause += " AND d.equipment_id=%s"
                args.append(equipment_id)
            else:
                clause += f" AND (d.hazard_count>0 OR d.status=3 OR {QUALITY_COUNT_SQL}>0)"
            if before:
                clause += " AND d.id<%s"
                args.append(before)
            cur.execute("SELECT d.id,d.task_id,d.equipment_id,d.status,d.end_time,d.hazard_count,t.inspection_mode,t.ai_model,"
                        f"{QUALITY_COUNT_SQL} quality_review_count "
                        "FROM task_detail d JOIN task t ON t.task_id=d.task_id "
                        "WHERE d.project_id=%s AND t.deleted_at IS NULL AND t.task_type='AI巡检' "
                        "AND d.status IN (2,3)" + clause + " ORDER BY d.id DESC LIMIT 21", args)
            rows = list(cur.fetchall())
            more = len(rows) > 20
            rows = rows[:20]
            if rows:
                visible, values = flow_scope(actor)
                cur.execute("SELECT p.task_id,l.id FROM rectification_list l" + LIST_SOURCE + visible
                            + " AND l.project_id=%s AND p.task_id IN %s",
                            (*values, project_id, tuple(row["task_id"] for row in rows)))
                links = {r["task_id"]: r["id"] for r in cur.fetchall()}
                for row in rows:
                    row["flow_id"] = links.get(row["task_id"]) if row["hazard_count"] else None
            return {"items": rows, "more": more}

    @router.post("/inspections", status_code=201)
    def inspect(body: MonitorBatch, actor=Depends(current)):
        pid = body.items[0].project_id
        if any(i.project_id != pid for i in body.items):
            raise HTTPException(422, "请在同一个项目内选择设备。")
        with transaction(queue) as cur:
            scope = project_access(cur, actor, "inspect")
            if scope is not None and pid not in scope:
                raise HTTPException(403, "没有该项目的巡检权限。")
            points = catalog(cur, actor, pid)
            selected = {}
            for item in body.items:
                point = points.get((pid, item.equipment_id))
                src = choose(point, item.source)
                if item.equipment_id in selected:
                    raise HTTPException(422, "请勿重复选择同一设备。")
                if not src["enabled"]:
                    raise HTTPException(409, "存在离线或停用的设备，请重新选择。")
                if src["kind"] == "camera":
                    selected[item.equipment_id] = dict(camera_url=src["value"], online=True)
                else:
                    local_file(src["value"])
                    selected[item.equipment_id] = [src["value"]]
            return write_batch(cur.connection, uuid4().hex, actor["id"], {pid: selected},
                               {pid: point["project_name"]}, "equipment")
    return router
