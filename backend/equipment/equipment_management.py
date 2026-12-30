"""项目设备维护。设备编号属于项目，旧数据允许同一设备绑定多行媒体。"""
import hmac
import ipaddress
import json
import re
import secrets
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import pymysql
from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from pydantic import Field, ValidationError

import backend.equipment.equipment_media as media
import backend.equipment.equipment_sheet as sheet
from backend.inspection.project_inspection import ACTIVE
from backend.platform.workflow_access import Input, Name, authorize_page, identity, lock_project, transaction

COLUMNS = ("e.id,e.project_id,e.equipment_id,e.equipment_position,e.equipment_url,e.equipment_status,"
           f"({ACTIVE}) AS active")
VERSION_KEY = secrets.token_bytes(32)
Kind = Literal["camera", "image", "video"]


class NewEquipment(Input):
    equipment_id: Name
    equipment_position: Name
    kind: Kind
    equipment_url: Name
    equipment_status: Literal["启用", "停用", "离线"] = "启用"


class Change(Input):
    version: str = Field(pattern=r"^[a-f0-9]{64}$")


class Edit(Change):
    equipment_position: Name
    kind: Kind | None = None
    equipment_url: Name | None = None


class Toggle(Change):
    enabled: bool = Field(strict=True)


class Probe(Input):
    equipment_url: Name | None = None
    record_id: int | None = None
    version: str | None = None


def checked(model, values):
    # 不回显输入，尤其是包含摄像头账号和口令的地址。
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        field = exc.errors()[0]["loc"][0]
        messages = {"equipment_id": "请填写设备编号（最多 255 个字符）。",
                    "equipment_position": "请填写安装位置（最多 255 个字符）。",
                    "equipment_url": "请填写设备地址（最多 255 个字符）。",
                    "kind": "设备类型请选择摄像头、本地图片或本地视频。",
                    "equipment_status": "设备状态请选择启用、停用或离线。",
                    "version": "缺少有效的设备版本，请刷新后重试。"}
        raise HTTPException(422, messages.get(field, "设备参数有误，请检查提交内容。")) from None


def validate_camera(value):
    error = HTTPException(422, "请填写有效的 RTSP 摄像头地址，不能使用本机、链路本地或组播地址。")
    if not value.lower().startswith("rtsp://") or not media.camera_url(value) or "\\" in value:
        raise error
    parsed = urlsplit(value)
    host = parsed.hostname.rstrip(".").lower()
    if (not host or parsed.port == 0 or parsed.fragment or parsed.netloc.count("@") > 1
            or host == "localhost" or host.endswith(".localhost") or "%" in host):
        raise error
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*", host) or re.fullmatch(
                r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*", host):
            raise error
    else:
        address = getattr(address, "ipv4_mapped", None) or address
        if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified:
            raise error
    return value


def source_for(kind, value):
    if not kind or not value or any(ord(c) < 32 for c in value):
        raise HTTPException(422, "请同时选择设备类型并填写设备地址。")
    if kind == "camera":
        return validate_camera(value)
    folder, formats = ("image", media.IMAGES) if kind == "image" else ("video", media.VIDEOS)
    path = Path(value.replace("\\", "/"))
    if (path.anchor or ":" in value or ".." in path.parts or path.suffix.lower() not in formats
            or len(path.parts) > 1 and path.parts[0] != folder):
        raise HTTPException(422, f"请填写 {folder} 目录内与设备类型匹配的文件名或相对路径。")
    try:
        resolved = media.resolve_media(value)
        if not resolved.is_relative_to(media.MEDIA_ROOT / folder):
            raise HTTPException(422, "媒体文件超出指定目录。")
    except media.AnalysisError:
        raise HTTPException(422, f"未找到媒体文件，请检查服务器 {folder} 目录和文件名。") from None
    return path.as_posix()


def version(row):
    raw = json.dumps(row, sort_keys=True, ensure_ascii=False).encode()
    return hmac.digest(VERSION_KEY, raw, "sha256").hex()


def public_record(row):
    result = dict(row, version=version(row))
    raw = row["equipment_url"] or ""
    try:
        paths = media.parse_paths(raw)
    except media.AnalysisError:
        paths = []
    kind = "legacy"
    if len(paths) == 1:
        if media.camera_url(paths[0]):
            kind = "camera"
        elif Path(paths[0]).suffix.lower() in media.IMAGES:
            kind = "image"
        elif Path(paths[0]).suffix.lower() in media.VIDEOS:
            kind = "video"
    result["kind"] = kind
    if "rtsp:" in raw.lower() or any(media.camera_url(path) for path in paths):
        result["equipment_url"] = "已绑定实时摄像头"
    elif kind in ("image", "video"):
        result["equipment_url"] = paths[0]
    return result


def authorize_management(cur, actor, pid, *, write=False):
    # 在首次一致性读之前取得项目锁，避免并发导入在旧快照上重复判断。
    if write:
        lock_project(cur, pid)
    authorize_page(cur, actor, "manage_equipment", pid)
    if not write:
        cur.execute("SELECT 1 FROM project WHERE project_id=%s", (pid,))
        if not cur.fetchone():
            raise HTTPException(404, "项目不存在。")


def current_record(cur, pid, record_id, change):
    cur.execute(f"SELECT {COLUMNS} FROM equipment e WHERE e.project_id=%s AND e.id=%s", (pid, record_id))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "未找到该项目的设备，请刷新。")
    if version(row) != change.version:
        raise HTTPException(409, "设备已被其他人修改，请刷新后重试。")
    return row


def insert_record(cur, pid, item):
    if re.search(r"[\s,，、\x00-\x1f]", item.equipment_id) or item.equipment_id[0] in "=+-@":
        raise HTTPException(422, "设备编号不能包含空格、逗号、顿号或以公式符号开头。")
    source = source_for(item.kind, item.equipment_url)
    cur.execute("SELECT 1 FROM equipment WHERE project_id=%s AND TRIM(equipment_id)=%s LIMIT 1",
                (pid, item.equipment_id))
    if cur.fetchone():
        raise HTTPException(409, "该项目已存在相同设备编号，请核对后重试。")
    # 原表 id 为非自增有符号 INT。项目锁串行化同项目新增，主键冲突只重试新 id。
    for _ in range(4):
        record_id = secrets.randbelow(2**31 - 1) + 1
        try:
            cur.execute("INSERT INTO equipment(id,project_id,equipment_id,equipment_position,"
                        "equipment_url,equipment_status) VALUES(%s,%s,%s,%s,%s,%s)",
                        (record_id, pid, item.equipment_id, item.equipment_position, source, item.equipment_status))
            return record_id
        except pymysql.err.IntegrityError as exc:
            if exc.args[0] != 1062:
                raise
    raise HTTPException(409, "分配设备记录失败，请重试。")


def equipment_router(queue, check_local):
    router = APIRouter(prefix="/projects/{project_id}/equipment", tags=["项目设备"])
    current = identity(queue)

    @router.get("", summary="查询项目设备和媒体")
    def devices(project_id: str, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_page(cur, actor, "projects", project_id)
            cur.execute("SELECT 1 FROM project WHERE project_id=%s", (project_id,))
            if not cur.fetchone():
                raise HTTPException(404, "项目不存在。")
            cur.execute(f"SELECT {COLUMNS} FROM equipment e WHERE e.project_id=%s ORDER BY e.equipment_id,e.id",
                        (project_id,))
            return [public_record(row) for row in cur.fetchall()]

    @router.post("", status_code=201, summary="添加设备")
    def add(project_id: str, body: dict, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_management(cur, actor, project_id, write=True)
            return {"id": insert_record(cur, project_id, checked(NewEquipment, body))}

    @router.get("/template", summary="下载设备导入模板")
    def template(project_id: str, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_management(cur, actor, project_id)
        return Response(sheet.template(), media_type=sheet.MIME,
                        headers={"Content-Disposition": 'attachment; filename="equipment.xlsx"'})

    @router.post("/import", status_code=201, summary="整批导入 Excel 设备表")
    def batch(project_id: str, file: UploadFile, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_management(cur, actor, project_id)
        rows = sheet.read_sheet(file)
        with transaction(queue) as cur:
            authorize_management(cur, actor, project_id, write=True)
            for number, values in rows:
                try:
                    insert_record(cur, project_id, checked(NewEquipment, values))
                except HTTPException as exc:
                    raise HTTPException(exc.status_code, f"第 {number} 行未通过，整批未导入。{exc.detail}") from None
        return {"imported": len(rows)}

    @router.post("/test", summary="测试 RTSP 连接并返回一张抓拍", dependencies=[Depends(check_local)])
    def test_connection(project_id: str, body: dict, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_management(cur, actor, project_id)
            request = checked(Probe, body)
            source = request.equipment_url
            if request.record_id is not None:
                row = current_record(cur, project_id, request.record_id, request)
                source = media.camera_url(row["equipment_url"])
        if not source:
            raise HTTPException(422, "请先填写 RTSP 摄像头地址。")
        try:
            frame = media.capture_camera(validate_camera(source))
        except media.AnalysisError as exc:
            raise HTTPException(exc.status, "抓拍失败，请检查摄像头地址、账号、网络和 FFmpeg。") from None
        return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    @router.put("/{record_id}", summary="修改设备位置或替换媒体")
    def edit(project_id: str, record_id: int, body: dict, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_management(cur, actor, project_id, write=True)
            change = checked(Edit, body)
            row = current_record(cur, project_id, record_id, change)
            source = row["equipment_url"]
            if change.equipment_url is not None or change.kind is not None:
                source = source_for(change.kind, change.equipment_url)
            cur.execute("UPDATE equipment SET equipment_position=%s,equipment_url=%s WHERE project_id=%s AND id=%s",
                        (change.equipment_position, source, project_id, record_id))
        return {"id": record_id}

    @router.patch("/{record_id}", summary="启用或停用设备")
    def toggle(project_id: str, record_id: int, body: Toggle, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_management(cur, actor, project_id, write=True)
            current_record(cur, project_id, record_id, body)
            status = "启用" if body.enabled else "停用"
            cur.execute("UPDATE equipment SET equipment_status=%s WHERE project_id=%s AND id=%s",
                        (status, project_id, record_id))
        return {"id": record_id, "equipment_status": status}

    @router.delete("/{record_id}", summary="删除项目设备绑定，保留历史记录和源文件")
    def delete(project_id: str, record_id: int, body: Change, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_management(cur, actor, project_id, write=True)
            current_record(cur, project_id, record_id, body)
            cur.execute("DELETE FROM equipment WHERE project_id=%s AND id=%s", (project_id, record_id))
        return {"deleted": 1}

    return router
