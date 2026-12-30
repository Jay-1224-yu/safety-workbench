"""施工许可证归档和参建单位开户。"""

from hashlib import sha256
from io import BytesIO
from typing import Annotated
from urllib.parse import quote

import pymysql
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool
from fastapi.responses import Response
from PIL import Image
from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator

from backend.project.permit_recognition import recognize_permit
import backend.project.project_sms_code as project_sms_code
from backend.platform.role_permissions import PROJECT_PARTIES, can_create_project, is_bureau_owner
from backend.sms.sms_outbox import enqueue
from backend.platform.workflow_access import (
    PENDING_PEOPLE, CreditCode, Input, Name, Phone, Project, authorize_page, identity, issue, transaction,
)

MAX_PERMIT_BYTES = 10 * 1024 * 1024
IMAGE_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png"}


class Party(Input):
    name: Name
    credit_code: CreditCode
    phone: Phone | None = None
    verification_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    verification_code: SecretStr | None = None

    @field_validator("verification_code")
    @classmethod
    def validate_code(cls, value):
        if value is not None:
            code = value.get_secret_value()
            if len(code) != 6 or not code.isascii() or not code.isdigit():
                raise ValueError("请填写 6 位数字验证码。")
        return value


class NewProject(Project):
    project_id: Name
    construction_permit: Name
    project_address: str = Field(min_length=1, max_length=500)
    owner: Party
    contractor: Party
    supervisor: Party

    @field_validator("project_id")
    @classmethod
    def project_number(cls, value):
        if value in (".", "..") or any(c in "/\\" or ord(c) < 32 for c in value):
            raise ValueError("请填写有效的项目编号，不能含斜杠或控制字符。")
        return value

    @model_validator(mode="after")
    def distinct_parties(self):
        parties = (self.owner, self.contractor, self.supervisor)
        if len({p.name.casefold() for p in parties}) != 3 or len({p.credit_code for p in parties}) != 3:
            raise ValueError("建设、施工、监理三方的单位名称与统一社会信用代码须分别填写。")
        return self


def read_permit(upload):
    content = upload.file.read(MAX_PERMIT_BYTES + 1)
    if len(content) > MAX_PERMIT_BYTES:
        raise HTTPException(413, "施工许可证文件须在 10 MB 以内。")
    if content.startswith(b"%PDF-") and b"%%EOF" in content[-1024:]:
        media_type = "application/pdf"
    else:
        try:
            with Image.open(BytesIO(content), formats=tuple(IMAGE_FORMATS)) as image:
                media_type = IMAGE_FORMATS[image.format]
                image.verify()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            raise HTTPException(422, "请上传可读取的 PDF、JPG 或 PNG 施工许可证。") from exc
    filename = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    filename = "".join(c for c in filename if c.isprintable()).strip()[:255]
    return filename or "施工许可证", media_type, sha256(content).digest(), content


def link_party(cur, party, org_type):
    cur.execute("SELECT id,org_type,credit_code FROM organization WHERE name=%s FOR UPDATE", (party.name,))
    org = cur.fetchone()
    if org and (org["org_type"] != org_type or org["credit_code"] not in (None, party.credit_code)):
        raise HTTPException(409, f"{org_type}名称、类型或统一社会信用代码与已有单位档案不一致。")
    cur.execute("SELECT id FROM organization WHERE credit_code=%s", (party.credit_code,))
    match = cur.fetchone()
    if match and (not org or match["id"] != org["id"]):
        raise HTTPException(409, f"{org_type}的统一社会信用代码已关联其他单位名称。")
    cur.execute(
        "SELECT id FROM registration_request WHERE pending_org_name=%s OR pending_credit_code=%s",
        (party.name, party.credit_code),
    )
    if cur.fetchone():
        raise HTTPException(409, f"请先处理{org_type}对应的待审核注册申请。")
    if org:
        org_id = org["id"]
        if not org["credit_code"]:
            cur.execute("UPDATE organization SET credit_code=%s WHERE id=%s", (party.credit_code, org_id))
    else:
        cur.execute("INSERT INTO organization(name,org_type,credit_code) VALUES(%s,%s,%s)",
                    (party.name, org_type, party.credit_code))
        org_id = cur.lastrowid

    cur.execute("SELECT id,enabled FROM workflow_user WHERE owner_org_id=%s FOR SHARE", (org_id,))
    owner = cur.fetchone()
    if owner:
        if not owner["enabled"]:
            raise HTTPException(409, f"{org_type}的主账号已停用，请联系管理员处理。")
        owner_id = owner["id"]
    else:
        cur.execute("SELECT id FROM registration_request WHERE pending_username=%s", (party.name,))
        if cur.fetchone():
            raise HTTPException(409, f"{org_type}名称对应的登录账号已有待审核注册申请。")
        cur.execute("SELECT id FROM workflow_user WHERE username=%s", (party.name,))
        if cur.fetchone():
            raise HTTPException(409, f"{org_type}名称已被用作登录账号，请联系管理员核对。")
        owner_id = issue(cur, party.name, party.name[:100], 1, org_id, phone=party.phone)["user_id"]
    return org_id, owner_id


def save_project(cur, body, permit, actor):
    attrs = body.model_dump(exclude={"project_id", "project_status", "owner", "contractor", "supervisor"})
    keys = ",".join(attrs)
    values = ",".join(["%s"] * len(attrs))
    try:
        cur.execute(
            f"INSERT INTO project(project_id,project_status,created_by,{keys}) VALUES(%s,%s,%s,{values})",
            (body.project_id, PENDING_PEOPLE, actor["id"], *attrs.values()),
        )
    except pymysql.err.IntegrityError as exc:
        if exc.args[0] == 1062 and "PRIMARY" in str(exc):
            raise HTTPException(409, "该项目编号已存在，请核对已有项目。") from exc
        raise
    cur.execute(
        "INSERT INTO project_permit_file(project_id,file_name,media_type,file_hash,content) "
        "VALUES(%s,%s,%s,_binary %s,_binary %s)",
        (body.project_id, *permit),
    )
    parties = sorted(zip(PROJECT_PARTIES, (body.owner, body.contractor, body.supervisor)),
                     key=lambda item: item[1].name.casefold())
    owners = []
    for org_type, party in parties:
        org_id, owner_id = link_party(cur, party, org_type)
        owners.append(owner_id)
        if not is_bureau_owner(actor) and actor["role_type"] == org_type and org_id != actor["org_id"]:
            raise HTTPException(403, "请在对应的参建单位栏填写本单位的证照信息。")
        cur.execute("INSERT INTO project_party(project_id,org_type,org_id) VALUES(%s,%s,%s)",
                    (body.project_id, org_type, org_id))
    enqueue(cur, body.project_id, "project", 0, owners)


def onboarding_router(queue):
    router = APIRouter(tags=["项目创建"])
    current = identity(queue)

    @router.get("/projects/phone-verification", summary="建档时是否需要验证参建方手机")
    def code_policy(response: Response, actor=Depends(current)):
        response.headers["Cache-Control"] = "private, no-store"
        return project_sms_code.policy(actor)

    @router.post("/projects/phone-verification", summary="向指定参建方负责人发送建档验证码")
    def request_code(body: project_sms_code.CodeRequest, response: Response, actor=Depends(current)):
        response.headers["Cache-Control"] = "private, no-store"
        return project_sms_code.send_code(queue, actor, body)

    @router.post("/projects/phone-verification/check", summary="单独核验一个参建方手机号，创建项目时仍核对身份及有效期")
    async def check_code(request: Request, response: Response, actor=Depends(current)):
        response.headers["Cache-Control"] = "private, no-store"
        if not can_create_project(actor):
            raise HTTPException(403, "当前账号无法创建项目。")
        try:
            body = project_sms_code.VerifyRequest.model_validate_json(await request.body())
        except ValidationError:
            raise HTTPException(422, "请先获取验证码并核对参建方资料。") from None
        await run_in_threadpool(project_sms_code.check_party, queue, actor, body)
        return {"verified": True}

    @router.post("/projects/permit-preview", summary="本地识别施工许可证，返回项目和参建单位预填字段")
    def preview_permit(response: Response, permit: Annotated[UploadFile, File()], actor=Depends(current)):
        if not can_create_project(actor):
            raise HTTPException(403, "当前账号无法创建项目。")
        _, media_type, _, content = read_permit(permit)
        response.headers["Cache-Control"] = "private, no-store"
        return {"fields": recognize_permit(content, media_type)}

    @router.post("/projects", status_code=201, summary="上传施工许可证并建立项目与三方单位账号")
    def create_project(project: Annotated[str, Form()], permit: Annotated[UploadFile, File()], actor=Depends(current)):
        if not can_create_project(actor):
            raise HTTPException(403, "当前账号无法创建项目。")
        try:
            body = NewProject.model_validate_json(project)
        except ValidationError as exc:
            labels = {
                "project_id": "项目编号", "construction_permit": "施工许可证编号", "project_name": "项目名称",
                "city": "市", "district": "区", "project_address": "项目地址", "project_type": "工程类型", "process_status": "施工阶段",
                "start_date": "开工日期", "end_date": "计划竣工日期", "name": "名称", "credit_code": "统一社会信用代码",
                "phone": "负责人手机号",
                "verification_id": "验证码请求", "verification_code": "验证码",
                **dict(zip(("owner", "contractor", "supervisor"), PROJECT_PARTIES)),
            }
            details = []
            for error in exc.errors(include_context=False, include_input=False, include_url=False):
                field = " ".join(labels.get(str(key), str(key)) for key in error["loc"])
                msg = error["msg"].removeprefix("Value error, ")
                if error["loc"][-1:] == ("phone",):
                    msg = "请填写 11 位手机号码。"
                if error["type"] == "missing" or error["type"] == "string_type":
                    msg = "请填写。"
                details.append(" ".join(part for part in (field, msg) if part))
            raise HTTPException(422, " ".join(details)) from exc
        if not is_bureau_owner(actor):
            party = dict(zip(PROJECT_PARTIES, (body.owner, body.contractor, body.supervisor)))[actor["role_type"]]
            if party.name != actor["org_name"] or actor["credit_code"] not in (None, party.credit_code):
                raise HTTPException(403, "请在对应的参建单位栏填写本单位的证照信息。")
        attachment = read_permit(permit)
        project_sms_code.check_parties(queue, actor, body)
        for attempt in range(3):
            try:
                with transaction(queue) as cur:
                    verification_error = project_sms_code.verify_project(cur, actor, body)
                    if not verification_error:
                        save_project(cur, body, attachment, actor)
                if verification_error:
                    raise HTTPException(422, verification_error)
                break
            except HTTPException as exc:
                cause = exc.__cause__
                if attempt == 2 or not isinstance(cause, pymysql.err.OperationalError) or cause.args[0] not in (1205, 1213):
                    raise
        return {"project_id": body.project_id, "project_status": PENDING_PEOPLE}

    @router.get("/projects/{project_id}/onboarding", summary="查询项目三方配置进度与施工许可证原件名称")
    def onboarding(project_id: str, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_page(cur, actor, "projects", project_id)
            cur.execute("SELECT file_name FROM project_permit_file WHERE project_id=%s", (project_id,))
            permit = cur.fetchone()
            cur.execute(
                "SELECT pp.org_id,pp.org_type,o.name,EXISTS("
                "SELECT 1 FROM project_member m JOIN workflow_user u ON u.id=m.user_id "
                "WHERE m.project_id=pp.project_id AND m.enabled=1 AND u.org_id=pp.org_id "
                "AND u.account_level=2 AND u.enabled=1) configured "
                "FROM project_party pp JOIN organization o ON o.id=pp.org_id WHERE pp.project_id=%s",
                (project_id,),
            )
            parties = {row["org_type"]: row for row in cur.fetchall()}
            return {"permit": permit, "parties": [parties[k] for k in PROJECT_PARTIES if k in parties]}

    @router.get("/projects/{project_id}/permit", summary="下载施工许可证原件")
    def download_permit(project_id: str, actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_page(cur, actor, "projects", project_id)
            cur.execute("SELECT file_name,media_type,content FROM project_permit_file WHERE project_id=%s", (project_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "该项目无施工许可证附件。")
        return Response(row["content"], media_type=row["media_type"], headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row["file_name"], safe=""),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        })

    return router
