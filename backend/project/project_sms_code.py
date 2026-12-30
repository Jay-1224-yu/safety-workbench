"""新建项目的三方手机验证。每次发送只针对一方，核销和项目保存共用事务。"""

import hmac
import json
import secrets
from functools import partial
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, SecretStr, field_validator

import backend.sms.sms_aliyun as sms_aliyun
import backend.sms.sms_pnvs as sms_pnvs
import backend.sms.sms_settings as sms_settings
from backend.inspection.inspection_tasks import db_errors
from backend.platform.role_permissions import can_create_project
from backend.sms.sms_service import deliver, require_live
from backend.platform.workflow_access import CreditCode, Input, Name, Phone, Project, transaction

PARTIES = {"owner": "建设单位", "contractor": "施工单位", "supervisor": "监理单位"}
EXPIRES = sms_pnvs.VALID_SECONDS
COOLDOWN = sms_pnvs.INTERVAL
MAX_ATTEMPTS = 5


class CodeRequest(Input):
    project_id: Name
    project_name: Name
    construction_permit: Name
    role: Literal["owner", "contractor", "supervisor"]
    name: Name
    credit_code: CreditCode
    phone: Phone

    @field_validator("construction_permit", mode="before")
    @classmethod
    def normalize_permit(cls, value):
        return Project.permit_number(value)

    @field_validator("project_id")
    @classmethod
    def validate_id(cls, value):
        if value in (".", "..") or any(c in "/\\" or ord(c) < 32 for c in value):
            raise ValueError("请先填写有效的项目编号。")
        return value


class VerifyRequest(CodeRequest):
    verification_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    verification_code: SecretStr


def policy(actor):
    if not can_create_project(actor):
        raise HTTPException(403, "当前账号无法创建项目。")
    profile = sms_settings.current()
    required = profile.verify_project or profile.version == "unreadable"
    return {"required": required, "ready": profile.verify_project and profile.can_verify,
            "provider": profile.verify_provider, "expires_in": EXPIRES, "retry_after": COOLDOWN}


def scope(uid, project, role, party, profile):
    # 项目名称是展示信息。即使不同项目同名，或多个角色留同一号码，也不能互用验证码。
    data = [uid, project.project_id, project.construction_permit, role, party.credit_code, party.name, party.phone]
    if profile.pnvs:
        return pnvs_scope(profile, data)
    return sha256(json.dumps(data, ensure_ascii=False).encode()).digest()


def pnvs_scope(profile, data):
    payload = ["pnvs", profile.key_id, profile.scheme, profile.sign, profile.verify_template, *data]
    return hmac.digest(profile.secret.encode(), json.dumps(payload, ensure_ascii=False).encode(), "sha256")


def proof(profile, out_id, code):
    key = hmac.digest(profile.secret.encode(), b"project-phone-verification-v1", "sha256")
    return hmac.digest(key, (out_id + ":" + code).encode(), "sha256")


def send_code(queue, actor, body):
    if not policy(actor)["ready"]:
        raise HTTPException(409, "建档验证码未配置，请联系平台管理员。")
    profile = sms_settings.current()
    org = "施工企业" if body.role == "contractor" else PARTIES[body.role]
    if actor.get("role_type") == org and (
        actor["org_name"] != body.name or actor["credit_code"] not in (None, body.credit_code)
    ):
        raise HTTPException(403, "请核对本单位的名称和统一社会信用代码。")
    uid = actor["id"]
    return reserve_and_send(queue, profile, uid, body.phone, scope(uid, body, body.role, body, profile), body)


def reserve_and_send(queue, profile, uid, phone, scope_hash, body=None):
    require_live()
    phone_hash = sha256(phone.encode()).digest()
    out_id = uuid4().hex
    code = None if profile.pnvs else f"{secrets.randbelow(1000000):06d}"
    pid, name, role = (body.project_id, body.project_name, body.role) if body else ("", "验证码试发", "trial")
    with transaction(queue) as cur:
        # 仅在短事务内串行检查限额和登记发送请求，事务连接关闭时释放锁。
        cur.execute("SELECT GET_LOCK(SHA2(CONCAT(DATABASE(),'.project.sms.reserve'),256),3) reserved")
        if not cur.fetchone()["reserved"]:
            raise HTTPException(429, "验证码请求较多，请稍后再试。")
        if body:
            cur.execute("SELECT 1 FROM project WHERE project_id=%s OR construction_permit=%s LIMIT 1",
                        (pid, body.construction_permit))
            if cur.fetchone():
                raise HTTPException(409, "项目编号或施工许可证已登记，请核对后再获取验证码。")
        cur.execute("SELECT COUNT(*) total,MAX(created_at > NOW(3)-INTERVAL %s SECOND) recent "
                    "FROM project_sms_code WHERE phone_hash=%s AND created_at>NOW(3)-INTERVAL 24 HOUR",
                    (COOLDOWN, phone_hash))
        limits = cur.fetchone()
        if limits["recent"]:
            raise HTTPException(429, "该手机号刚收到过验证码请求，请间隔 60 秒再试。")
        if limits["total"] >= 10:
            raise HTTPException(429, "该手机号 24 小时内的验证码请求已达上限。")
        cur.execute("SELECT COUNT(*) n FROM project_sms_code WHERE actor_id=%s AND created_at>NOW(3)-INTERVAL 1 HOUR",
                    (uid,))
        if cur.fetchone()["n"] >= 30:
            raise HTTPException(429, "当前账号一小时内的验证码请求已达上限。")
        # 同号码的云端旧码会被覆盖。其他角色已通过的核验在原有效期内保留。
        cur.execute("UPDATE project_sms_code SET code_digest=NULL,expires_at=NOW(3) WHERE used_at IS NULL "
                    "AND expires_at>NOW(3) AND (scope_hash=%s OR (phone_hash=%s AND code_digest IS NULL))",
                    (scope_hash, phone_hash))
        cur.execute(
            "INSERT INTO sms_outbox(project_id,project_name,user_id,event_type,object_id,scope_id,node,phone_hash,"
            "phone_mask,state,out_id,ready_at,submitted_at) VALUES(%s,%s,%s,%s,%s,0,%s,%s,%s,'sending',%s,"
            "NOW(3),NOW(3))",
            (pid, name, uid, "pnvs" if profile.pnvs else "verify", int(out_id[:15], 16), role, phone_hash,
             phone[:3] + "****" + phone[-4:], out_id),
        )
        cur.execute("INSERT INTO project_sms_code(out_id,actor_id,phone_hash,scope_hash,code_digest,expires_at) "
                    "VALUES(%s,%s,%s,%s,%s,DATE_ADD(NOW(3),INTERVAL %s SECOND))",
                    (out_id, uid, phone_hash, scope_hash, proof(profile, out_id, code) if code else None, EXPIRES))
    if profile.pnvs:
        result = deliver(queue, dict(phone=phone, out_id=out_id), partial(sms_pnvs.send, profile=profile),
                         accepted_state="submitted")
    else:
        result = deliver(queue, dict(phone=phone, template=profile.verify_template, params={"code": code},
                                     out_id=out_id), partial(sms_aliyun.send, profile=profile))
    if result["state"] == "failed":
        if profile.pnvs:
            sms_pnvs.check_permission(result["reason"])
        raise HTTPException(502, "验证码发送失败，请联系管理员核对短信发送记录。")
    return dict(verification_id=out_id, state=result["state"], phone_mask=result["phone_mask"],
                expires_in=EXPIRES, retry_after=COOLDOWN)


def check_cloud(queue, profile, uid, phone, out_id, code, scope_hash, label, *, trial=False):
    """按流水串行核验。云端一次性 PASS 独立提交，项目重试时用摘要复核，建档事务才核销。"""
    expired = f"{label}验证码已失效或资料已变更，请重新获取。"
    digest = proof(profile, out_id, code)
    with db_errors(), queue.connect() as guard, guard.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(SHA2(CONCAT(DATABASE(),'.pnvs.',%s),256),3)", (out_id,))
        if cursor.fetchone()[0] != 1:
            raise HTTPException(409, f"{label}验证码正在核验，请稍后再试。")
        with transaction(queue) as cur:
            cur.execute("SELECT v.code_digest,v.attempts,s.state FROM project_sms_code v "
                        "JOIN sms_outbox s ON s.out_id=v.out_id WHERE v.out_id=%s AND v.actor_id=%s "
                        "AND v.scope_hash=%s AND v.phone_hash=%s AND s.event_type='pnvs' "
                        "AND v.used_at IS NULL AND v.expires_at>NOW(3) AND v.attempts<%s",
                        (out_id, uid, scope_hash, sha256(phone.encode()).digest(), MAX_ATTEMPTS))
            row = cur.fetchone()
        if not row or row["state"] not in ("submitted", "unknown", "verified"):
            raise HTTPException(422, expired)
        if row["state"] == "verified":
            passed = bool(row["code_digest"]) and hmac.compare_digest(row["code_digest"], digest)
            if passed:
                return
        else:
            require_live()
            try:
                passed = sms_pnvs.check(phone=phone, out_id=out_id, code=code, profile=profile)
            except HTTPException as exc:
                raise HTTPException(exc.status_code, label + "验证码核验失败。" + exc.detail) from None
        # 云端请求期间不持有业务行锁。并发重发、过期或已核销的流水不能重新激活。
        with transaction(queue) as cur:
            if passed:
                cur.execute("UPDATE project_sms_code SET code_digest=%s,used_at=IF(%s,NOW(3),NULL) "
                            "WHERE out_id=%s AND expires_at>NOW(3) AND used_at IS NULL AND attempts<%s",
                            (None if trial else digest, trial, out_id, MAX_ATTEMPTS))
                if cur.rowcount != 1:
                    raise HTTPException(422, expired)
                cur.execute("UPDATE sms_outbox SET state='verified',reason=NULL WHERE out_id=%s", (out_id,))
                return
            remaining = MAX_ATTEMPTS - row["attempts"] - 1
            cur.execute("UPDATE project_sms_code SET attempts=attempts+1,code_digest=IF(%s=0,NULL,code_digest) "
                        "WHERE out_id=%s AND expires_at>NOW(3) AND used_at IS NULL", (remaining, out_id))
    if not remaining:
        raise HTTPException(422, f"{label}验证码错误次数过多，请重新获取。")
    raise HTTPException(422, f"{label}验证码不正确，还可尝试 {remaining} 次。")


def check_party(queue, actor, body):
    profile = sms_settings.current()
    if not can_create_project(actor):
        raise HTTPException(403, "当前账号无法创建项目。")
    if not (profile.pnvs and profile.verify_project and profile.can_verify):
        raise HTTPException(409, "建档验证码配置已变更，请刷新后重试。")
    code = body.verification_code.get_secret_value()
    if len(code) != sms_pnvs.LENGTH or not code.isascii() or not code.isdigit():
        raise HTTPException(422, "请填写 6 位数字验证码。")
    check_cloud(queue, profile, actor["id"], body.phone, body.verification_id, code,
                scope(actor["id"], body, body.role, body, profile), PARTIES[body.role] + "负责人")


def check_parties(queue, actor, body):
    profile = sms_settings.current()
    if not profile.pnvs or not profile.verify_project:
        return
    for role, unit in PARTIES.items():
        party = getattr(body, role)
        if not party.phone:
            continue
        if not profile.can_verify:
            raise HTTPException(409, "建档验证码未配置，请联系平台管理员。")
        if not party.verification_id or not party.verification_code:
            raise HTTPException(422, f"请先获取并填写{unit}负责人的短信验证码。")
        check_cloud(queue, profile, actor["id"], party.phone, party.verification_id,
                    party.verification_code.get_secret_value(), scope(actor["id"], body, role, party, profile),
                    unit + "负责人")


def verify_project(cur, actor, body):
    """错误次数也要提交。全部通过后才消费，建档失败时事务回滚，验证码仍可用。"""
    profile = sms_settings.current()
    if not profile.verify_project and profile.version != "unreadable":
        return None
    requested = [(role, getattr(body, role)) for role in PARTIES if getattr(body, role).phone]
    if not requested:
        return None
    if not profile.authorized:
        return "短信验证暂不可用，请联系平台管理员检查配置。"
    for role, party in requested:
        if not party.verification_id or not party.verification_code:
            return f"请先获取并填写{PARTIES[role]}负责人的短信验证码。"
    ids = tuple(p.verification_id for _, p in requested)
    cur.execute("SELECT v.out_id,v.scope_hash,v.code_digest,v.attempts,s.state,s.event_type,v.expires_at>NOW(3) valid "
                "FROM project_sms_code v JOIN sms_outbox s ON s.out_id=v.out_id "
                "WHERE v.actor_id=%s AND v.out_id IN %s AND v.used_at IS NULL ORDER BY v.out_id FOR UPDATE",
                (actor["id"], ids))
    rows = {r["out_id"]: r for r in cur.fetchall()}
    for role, party in requested:
        row = rows.get(party.verification_id)
        label = PARTIES[role] + "负责人"
        states = ("verified",) if profile.pnvs else ("accepted", "delivered", "unknown")
        if (not row or not row["valid"] or not row["code_digest"] or row["attempts"] >= MAX_ATTEMPTS or
                row["event_type"] != ("pnvs" if profile.pnvs else "verify") or row["state"] not in states or
                row["scope_hash"] != scope(actor["id"], body, role, party, profile)):
            return f"{label}的验证码已失效或资料已变更，请重新获取。"
        candidate = proof(profile, party.verification_id, party.verification_code.get_secret_value())
        if not hmac.compare_digest(row["code_digest"], candidate):
            remaining = MAX_ATTEMPTS - row["attempts"] - 1
            cur.execute("UPDATE project_sms_code SET attempts=attempts+1,code_digest=IF(%s=0,NULL,code_digest) "
                        "WHERE out_id=%s", (remaining, party.verification_id))
            if not remaining:
                return f"{label}验证码错误次数过多，请重新获取。"
            return f"{label}验证码不正确，还可尝试 {remaining} 次。"
    cur.execute("UPDATE project_sms_code SET used_at=NOW(3),code_digest=NULL WHERE out_id IN %s", (ids,))
    return None
