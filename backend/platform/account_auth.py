"""个人密码与主账号注册审批。新单位注册不附带任何项目岗位。"""

import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from backend.platform.workflow_access import (
    CreditCode, Name, OrgType, Phone, admin, bearer, digest, encode_password,
    ensure_no_owner, identity, issue, transaction,
)


class AuthRoute(APIRoute):
    """校验失败时不把输入的密码或整份注册表单放进错误响应。"""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def sanitized(request):
            try:
                return await handle(request)
            except RequestValidationError as exc:
                hints = {
                    "username": "请填写有效用户名。",
                    "password": "请填写有效密码，设置密码时需 8 至 128 个字符。",
                    "real_name": "请输入姓名，最多 50 个字符。",
                    "phone": "请填写 11 位手机号码。",
                    "org_type": "角色类型请选择住建局、建设单位、监理单位或施工企业。",
                    "org_name": "请填写证照上的单位名称。",
                    "credit_code": "请填写有效的 18 位统一社会信用代码，并核对校验位。",
                    "account_level": "仅支持注册一级账号。请联系单位主账号创建二级账号。",
                }
                field = exc.errors()[0]["loc"][-1]
                raise HTTPException(422, hints.get(field, "请检查表单字段和格式。")) from None

        return sanitized


def matches(password: str, encoded: str | None):
    salt = encoded.split("$")[2] if encoded else None
    return secrets.compare_digest(encode_password(password, salt), encoded or "")


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Password(Payload):
    password: SecretStr

    @field_validator("password")
    @classmethod
    def validate_password(cls, value):
        raw = value.get_secret_value()
        if not 8 <= len(raw) <= 128 or not raw.strip():
            raise ValueError("密码需为 8 至 128 个字符，不能全为空格。")
        return value


class Login(Payload):
    username: Name
    password: SecretStr = Field(max_length=128)


class Activation(Password):
    username: Name
    code: SecretStr = Field(min_length=20, max_length=128)


class Registration(Password):
    username: Name
    real_name: str = Field(min_length=1, max_length=50)
    phone: Phone
    org_name: Name
    credit_code: CreditCode
    org_type: OrgType
    account_level: Literal[1] = 1

    @field_validator("account_level", mode="before")
    @classmethod
    def owner_only(cls, value):
        if type(value) is not int or value != 1:
            raise ValueError("仅支持注册一级账号。")
        return value

    @field_validator("real_name")
    @classmethod
    def non_blank(cls, value):
        if not value.strip():
            raise ValueError("请填写姓名。")
        return value.strip()


class Review(Payload):
    approved: bool = Field(strict=True)


def registration_unit(cur, name, org_type, code):
    """申请与审核均核对单位身份。旧档案的空代码仅在审批通过时补录。"""
    cur.execute("SELECT id,org_type,credit_code FROM organization WHERE name=%s FOR UPDATE", (name,))
    org = cur.fetchone()
    if org:
        ensure_no_owner(cur, org["id"])
        if org["org_type"] != org_type or org["credit_code"] not in (None, code):
            raise HTTPException(409, "单位名称、角色类型或统一社会信用代码与已有档案不一致。")
    cur.execute("SELECT id FROM organization WHERE credit_code=%s", (code,))
    existing = cur.fetchone()
    if existing and (not org or existing["id"] != org["id"]):
        raise HTTPException(409, "该统一社会信用代码已关联其他单位名称，请核对证照。")
    return org


def auth_router(queue):
    router = APIRouter(prefix="/auth", tags=["注册与登录"], route_class=AuthRoute)
    current = identity(queue, allow_operations=True)

    @router.post("/activation-codes/{user_id}", summary="为尚未设密的下级账号签发一次性激活码")
    def invite(user_id: int, response: Response, actor=Depends(current)):
        from backend.platform.role_permissions import manages_accounts
        with transaction(queue) as cur:
            cur.execute("SELECT account_level,parent_user_id,password_hash FROM workflow_user "
                        "WHERE id=%s AND enabled=1 FOR UPDATE", (user_id,))
            row = cur.fetchone()
            allowed = row and user_id != actor["id"] and (
                (row["account_level"] == 1 and manages_accounts(actor))
                or (row["account_level"] == 2 and actor["account_level"] == 1
                    and row["parent_user_id"] == actor["id"]))
            if not allowed:
                raise HTTPException(403, "只能为本单位直属成员或受管主账号签发激活码。")
            if row["password_hash"] is not None:
                raise HTTPException(409, "该账号已设置密码。")
            code = secrets.token_urlsafe(24)
            cur.execute("UPDATE workflow_user SET activation_hash=%s,"
                        "activation_expires=UTC_TIMESTAMP()+INTERVAL 24 HOUR WHERE id=%s",
                        (digest(code), user_id))
        response.headers["Cache-Control"] = "no-store"
        return {"code": code, "expires_in": 86400}

    @router.post("/activate", summary="凭一次性激活码设置首个密码")
    def activate(body: Activation):
        # Single conditional write. Neither a repeated activation nor an expired code can reset a password.
        raw = body.password.get_secret_value()
        if raw == body.username or raw == body.code.get_secret_value():
            raise HTTPException(422, "请使用不同于用户名和激活码的密码。")
        encoded = encode_password(raw)
        with transaction(queue) as cur:
            cur.execute("UPDATE workflow_user SET password_hash=%s,activation_hash=NULL,"
                        "activation_expires=NULL,session_hash=NULL,session_expires=NULL,token_hash=%s "
                        "WHERE username=%s AND enabled=1 AND account_level>0 AND password_hash IS NULL "
                        "AND activation_hash=%s AND activation_expires>UTC_TIMESTAMP()",
                        (encoded, digest(secrets.token_urlsafe(32)), body.username, digest(body.code.get_secret_value())))
            if cur.rowcount != 1:
                raise HTTPException(400, "激活码无效或已过期，请核对账号或联系管理员重新签发。")
        return {"ok": True}

    @router.post("/login", summary="账号密码登录，签发 12 小时会话")
    def login(body: Login):
        with transaction(queue) as cur:
            cur.execute("SELECT id,password_hash FROM workflow_user WHERE username=%s AND enabled=1",
                        (body.username,))
            user = cur.fetchone()
            if not matches(body.password.get_secret_value(), user and user["password_hash"]):
                raise HTTPException(401, "账号或密码错误，或账号尚未通过审核。")
            token = secrets.token_urlsafe(32)
            cur.execute(
                "UPDATE workflow_user SET session_hash=%s,session_expires=DATE_ADD(NOW(),INTERVAL 12 HOUR),"
                "login_date=CURDATE() WHERE id=%s AND password_hash=%s AND enabled=1",
                (digest(token), user["id"], user["password_hash"]),
            )
            if not cur.rowcount:
                raise HTTPException(401, "账号状态已变更，请重新登录。")
            return {"access_token": token, "token_type": "bearer", "expires_in": 43200}

    @router.post("/token", summary="使用已有令牌登录")
    def token_login(actor=Depends(current)):
        with transaction(queue) as cur:
            cur.execute("UPDATE workflow_user SET login_date=CURDATE() WHERE id=%s", (actor["id"],))
        return {"user_id": actor["id"]}

    @router.post("/logout", summary="退出本次密码会话，保留独立签发的个人令牌")
    def logout(actor=Depends(current), auth=Depends(bearer)):
        with transaction(queue) as cur:
            cur.execute("UPDATE workflow_user SET session_hash=NULL,session_expires=NULL "
                        "WHERE id=%s AND session_hash=%s", (actor["id"], digest(auth.credentials)))
        return {"ok": True}

    @router.post("/password", summary="凭个人令牌首次设置登录密码")
    def set_password(body: Password, actor=Depends(current), auth=Depends(bearer)):
        with transaction(queue) as cur:
            cur.execute("UPDATE workflow_user SET password_hash=%s,activation_hash=NULL,activation_expires=NULL "
                        "WHERE id=%s AND token_hash=%s "
                        "AND password_hash IS NULL AND enabled=1",
                        (encode_password(body.password.get_secret_value()), actor["id"], digest(auth.credentials)))
            if not cur.rowcount:
                raise HTTPException(409, "已有密码或当前凭据不支持首次设置。")
        return {"ok": True}

    @router.post("/register", status_code=201, summary="注册单位唯一的一级账号，由平台审核")
    def register(body: Registration):
        with transaction(queue) as cur:
            registration_unit(cur, body.org_name, body.org_type, body.credit_code)
            cur.execute("SELECT id FROM registration_request WHERE pending_credit_code=%s", (body.credit_code,))
            if cur.fetchone():
                raise HTTPException(409, "该统一社会信用代码已有待审核申请。")
            cur.execute("SELECT id FROM registration_request WHERE pending_org_name=%s", (body.org_name,))
            if cur.fetchone():
                raise HTTPException(409, "该单位已有待审核的主账号申请。")
            cur.execute("SELECT id FROM workflow_user WHERE username=%s", (body.username,))
            if cur.fetchone():
                raise HTTPException(409, "用户名已被使用。")
            cur.execute("SELECT id FROM registration_request WHERE pending_username=%s", (body.username,))
            if cur.fetchone():
                raise HTTPException(409, "该用户名已有待审核申请。")
            cur.execute(
                "INSERT INTO registration_request(username,real_name,phone,password_hash,org_name,org_type,"
                "credit_code,account_level) VALUES(%s,%s,%s,%s,%s,%s,%s,1)",
                (body.username, body.real_name, body.phone, encode_password(body.password.get_secret_value()),
                 body.org_name, body.org_type, body.credit_code),
            )
            return {"request_id": cur.lastrowid, "status": "pending"}

    @router.get("/requests", summary="平台查看待审核的单位主账号申请")
    def requests(actor=Depends(current)):
        admin(actor)
        with transaction(queue) as cur:
            cur.execute("SELECT id,username,real_name,phone,org_name,org_type,credit_code,account_level,created_at "
                        "FROM registration_request WHERE status='pending' AND account_level=1 ORDER BY id")
            return cur.fetchall()

    @router.post("/requests/{request_id}/review", summary="审核注册申请，通过时创建账号")
    def review(request_id: int, body: Review, actor=Depends(current)):
        admin(actor)
        with transaction(queue) as cur:
            cur.execute("SELECT * FROM registration_request WHERE id=%s AND status='pending' "
                        "AND account_level=1 FOR UPDATE", (request_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "申请不存在、已处理或不在审核范围。")
            user_id = None
            if body.approved:
                org = registration_unit(cur, row["org_name"], row["org_type"], row["credit_code"])
                if not org:
                    cur.execute("INSERT INTO organization(name,org_type,credit_code) VALUES(%s,%s,%s)",
                                (row["org_name"], row["org_type"], row["credit_code"]))
                    org = {"id": cur.lastrowid}
                elif not org["credit_code"]:
                    cur.execute("UPDATE organization SET credit_code=%s WHERE id=%s AND credit_code IS NULL",
                                (row["credit_code"], org["id"]))
                user_id = issue(cur, row["username"], row["real_name"], 1, org["id"],
                                phone=row["phone"], password_hash=row["password_hash"])["user_id"]
            status = "approved" if body.approved else "rejected"
            cur.execute("UPDATE registration_request SET status=%s,reviewed_at=NOW(3),reviewer_id=%s,"
                        "password_hash=NULL WHERE id=%s", (status, actor["id"], request_id))
            return {"status": status, "user_id": user_id}

    return router
