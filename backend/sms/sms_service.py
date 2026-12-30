"""领取发件任务、重新核对业务可见范围、保存阿里云回执及回复。"""

import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime
from functools import partial
from hashlib import sha256
from threading import Event, Thread
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

import backend.sms.sms_aliyun as aliyun
import backend.sms.sms_settings as settings
from backend.api.console_routes import check_local
from backend.inspection.project_inspection import SUPERVISION_HANDOFF, SUPERVISION_LEADS
from backend.platform.role_permissions import DISPATCHERS, PROJECT_PARTIES, ROLE_ORG, WORKERS
from backend.sms.sms_outbox import DETAIL_EVENTS, EVENTS
from backend.platform.workflow_access import PROFILE, identity, transaction
from backend.platform.workflow_visibility import self_inspection_visibility

log = logging.getLogger(__name__)
MOBILE = re.compile(r"1[3-9][0-9]{9}")


def channel_status(profile=None):
    profile = profile or settings.current()
    ready = profile.authorized and bool(profile.sign)
    receiving = profile.authorized and profile.receive
    return {
        "verify_provider": profile.verify_provider,
        "verify_project": profile.verify_project,
        "enabled": profile.automatic,
        "sending": profile.automatic and ready,
        "trial": ready and any(profile.templates.values()),
        "templates": [label for event, label in EVENTS.items() if not profile.templates.get(event)],
        "SmsReport": receiving and bool(profile.report_queue),
        "SmsUp": receiving and bool(profile.up_queue),
    }


def valid_targets(cur, actor, rows):
    """返回仍然可处理的事件及隐患数量。收到提醒后，授权、岗位、单位和流程都可能改变。"""
    first = rows[0]
    event, pid, scope = first["event_type"], first["project_id"], first["scope_id"]
    uid, org = actor["id"], actor["role_type"]
    if org not in PROJECT_PARTIES:
        return [], 0
    cur.execute("SELECT org_type,org_id FROM project_party WHERE project_id=%s", (pid,))
    parties = {p["org_type"]: p["org_id"] for p in cur.fetchall()}
    if parties and actor["org_id"] != parties.get(org):
        return [], 0
    if event == "project":
        return (rows, 1) if parties and actor["account_level"] == 1 else ([], 0)

    cur.execute("SELECT role_code,receive_notice FROM project_member WHERE project_id=%s AND user_id=%s "
                "AND enabled=1", (pid, uid))
    roles = {m["role_code"] for m in cur.fetchall()
             if ROLE_ORG.get(m["role_code"], org) == org and (event != "list" or m["receive_notice"])}
    if not roles:
        return [], 0
    visible, args = self_inspection_visibility(actor)
    is_list = event == "list"
    cur.execute(
        "SELECT l.id,t.rectification_route" + ("" if is_list else ",r.creator_id,r.responsible_id") +
        " FROM rectification_list l JOIN inspection_task i ON i.inspection_id=l.inspection_id "
        "JOIN task t ON t.task_id=i.task_id " +
        ("" if is_list else "JOIN rectification r ON r.list_id=l.id AND r.project_id=l.project_id ") +
        "WHERE l.project_id=%s AND " + ("l" if is_list else "r") + ".id=%s AND l.deleted_at IS NULL "
        "AND t.deleted_at IS NULL AND (" + visible + ")", (pid, scope, *args),
    )
    source = cur.fetchone()
    if not source:
        return [], 0
    route = source["rectification_route"]
    if is_list:
        allowed = SUPERVISION_LEADS if route in SUPERVISION_HANDOFF else ("safety",) if route else DISPATCHERS
        if not roles.intersection(allowed):
            return [], 0
        cur.execute("SELECT COUNT(*) n FROM rectification_list_item i WHERE i.list_id=%s AND i.duplicate_of IS NULL "
                    "AND NOT EXISTS(SELECT 1 FROM rectification_detail d WHERE d.item_id=i.id)", (scope,))
        count = cur.fetchone()["n"]
        return (rows, count) if count else ([], 0)

    owner = uid == source["responsible_id"]
    worker = owner and roles.intersection(("safety",) if route else WORKERS)
    if event == "order":
        if not worker:
            return [], 0
        cur.execute("SELECT COUNT(*) n FROM rectification_detail WHERE rectification_id=%s AND current_node='worker'",
                    (scope,))
        count = cur.fetchone()["n"]
        return (rows, count) if count else ([], 0)
    node = first["node"]
    if event == "review":
        if owner or not roles.intersection(SUPERVISION_LEADS if node == "supervisor" else (node,)):
            return [], 0
    elif not worker and not (event == "done" and uid == source["creator_id"] and
                             roles.intersection(SUPERVISION_LEADS if route else DISPATCHERS)):
        return [], 0
    cur.execute("SELECT id,round_no FROM rectification_detail WHERE rectification_id=%s AND current_node=%s "
                "AND id IN %s", (scope, node, tuple(r["object_id"] for r in rows)))
    versions = {d["id"]: d["round_no"] for d in cur.fetchall()}
    valid = [r for r in rows if versions.get(r["object_id"]) == r["round_no"]]
    return valid, len(valid)


def claim(cur, profile):
    """串行领取同工单、同接收人、同节点的一组提醒。返回 None 表示空队列。"""
    cur.execute("SELECT * FROM sms_outbox WHERE state='pending' AND ready_at<=NOW(3) "
                "ORDER BY ready_at,id LIMIT 1 FOR UPDATE")
    first = cur.fetchone()
    if not first:
        return None
    rows = [first]
    event, pid = first["event_type"], first["project_id"]
    if event in DETAIL_EVENTS:
        cur.execute("SELECT * FROM sms_outbox WHERE user_id=%s AND event_type=%s AND scope_id=%s AND node=%s "
                    "AND state='pending' AND project_id=%s AND phone_hash <=> %s ORDER BY id FOR UPDATE",
                    (first["user_id"], event, first["scope_id"], first["node"], pid, first["phone_hash"]))
        rows = cur.fetchall()

    def skip(items, reason):
        if items:
            cur.execute("UPDATE sms_outbox SET state='skipped',reason=%s WHERE id IN %s",
                        (reason, tuple(item["id"] for item in items)))
        return {}

    cur.execute(PROFILE + "WHERE u.id=%s AND u.enabled=1", (first["user_id"],))
    actor = cur.fetchone()
    if not actor:
        return skip(rows, "账号已停用或不存在")
    phone = (actor["phone"] or "").strip()
    if not MOBILE.fullmatch(phone):
        return skip(rows, "手机号缺失或格式无效")
    if sha256(phone.encode()).digest() != first["phone_hash"]:
        return skip(rows, "手机号已变更")
    cur.execute("SELECT project_name FROM project WHERE project_id=%s", (pid,))
    project = cur.fetchone()
    name = (project and project["project_name"] or "").strip()
    if not name or name == pid:
        return skip(rows, "项目名称未登记")
    template = profile.templates.get(event)
    if not template:
        return skip(rows, "未配置此类短信模板")
    valid, count = valid_targets(cur, actor, rows)
    ids = {item["id"] for item in valid}
    skip([item for item in rows if item["id"] not in ids], "权限或流程状态已变更")
    if not valid:
        return {}
    primary = valid[0]["id"]
    if len(valid) > 1:
        cur.execute("UPDATE sms_outbox SET state='merged',merged_into=%s WHERE id IN %s",
                    (primary, tuple(ids - {primary})))
    out_id = uuid4().hex
    cur.execute("UPDATE sms_outbox SET state='sending',submitted_at=NOW(3),out_id=%s,project_name=%s,"
                "item_count=%s WHERE id=%s", (out_id, name, count, primary))
    params = {"project": name}
    if event != "project":
        params.update(number=str(first["scope_id"]), count=str(count))
    return dict(phone=phone, template=template, params=params, out_id=out_id)


def safe_code(value):
    text = str(value or "")
    return text if re.fullmatch(r"[a-zA-Z0-9_.:-]{1,80}", text) else "未返回有效状态码"


def dispatch_one(queue, send, profile=None):
    with transaction(queue) as cur:
        job = claim(cur, profile or settings.current())
    if not job:
        return job is not None
    deliver(queue, job, send)
    return True


def deliver(queue, job, send, *, accepted_state="accepted"):
    state, reason, biz = "unknown", "提交结果待核对", None
    try:
        code, biz_id = send(**job)
        if code == "OK" and biz_id:
            state, reason, biz = accepted_state, None, biz_id
        elif code and code != "OK":
            state, reason = "failed", safe_code(code)
    except Exception as exc:
        # 不打印请求地址、手机号或 SDK 异常原文。
        log.warning("短信提交异常 (%s)，等待回执核对", type(exc).__name__)
        if getattr(exc, "status_code", None) in (400, 401, 403) and getattr(exc, "code", None):
            state, reason = "failed", safe_code(exc.code)
    with transaction(queue) as cur:
        # 回执可能先于本次响应到达。
        cur.execute("UPDATE sms_outbox SET state=%s,reason=%s,biz_id=%s WHERE out_id=%s AND state='sending'",
                    (state, reason, biz, job["out_id"]))
        cur.execute("SELECT id,state,phone_mask,reason FROM sms_outbox WHERE out_id=%s", (job["out_id"],))
        return cur.fetchone()


def save_message(queue, kind, payload):
    """仅由已授权的阿里云队列消费线程调用。上行短信无可靠工单标识，不按号码猜测项目。"""
    phone = re.sub(r"^(?:\+86|0086|86)(?=1[0-9]{10}$)", "", str(payload["phone_number"]).strip())
    if not MOBILE.fullmatch(phone):
        raise ValueError("无效短信号码")
    digest = sha256(phone.encode()).digest()
    with transaction(queue) as cur:
        if kind == "SmsUp":
            sequence = str(payload["sequence_id"])
            if not re.fullmatch(r"[a-zA-Z0-9_.+-]{1,128}", sequence) or not isinstance(payload["content"], str):
                raise ValueError("无效上行消息")
            cur.execute("INSERT INTO sms_reply(sequence_id,phone_mask,phone_hash,content,sent_at) "
                        "VALUES(%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE id=sms_reply.id",
                        (sequence, phone[:3] + "****" + phone[-4:], digest, payload["content"],
                         datetime.strptime(payload["send_time"], "%Y-%m-%d %H:%M:%S")))
            return
        if kind != "SmsReport" or type(payload["success"]) is not bool or not payload.get("biz_id"):
            raise ValueError("无效下行回执")
        ok, biz, out = payload["success"], str(payload["biz_id"]), payload.get("out_id")
        where, args = ("out_id=%s AND (biz_id IS NULL OR biz_id=%s)", (out, biz)) if out else ("biz_id=%s", (biz,))
        cur.execute("UPDATE sms_outbox SET state=%s,report_at=%s,biz_id=%s,reason=%s WHERE " + where +
                    " AND phone_hash=%s AND state IN ('sending','accepted','unknown')",
                    ("delivered" if ok else "failed", datetime.strptime(payload["report_time"], "%Y-%m-%d %H:%M:%S"),
                     biz, None if ok else safe_code(payload.get("err_code")), *args, digest))


def dispatch(queue, stop, profile=None):
    send = partial(aliyun.send, profile=profile) if profile else aliyun.send
    while not stop.is_set():
        try:
            with transaction(queue) as cur:
                cur.execute("UPDATE sms_outbox SET state='unknown',reason='提交结果待核对' WHERE state='sending' "
                            "AND submitted_at<NOW(3)-INTERVAL 2 MINUTE")
            while not stop.is_set() and dispatch_one(queue, send, profile):
                pass
            stop.wait(3)
        except Exception as exc:
            log.warning("短信调度暂不可用 (%s)，稍后重试", type(exc).__name__)
            stop.wait(15)


class SmsWorkers:
    """每个服务进程只有一组短信线程，切换配置时先通知旧线程退出。"""

    def __init__(self, queue):
        self.queue = queue
        self.threads = []
        self.stop = Event()

    def restart(self, profile):
        self.stop.set()
        self.threads = [thread for thread in self.threads if thread.is_alive()]
        if os.getenv("INSPECTION_TEST_DB") or os.getenv("SMS_WORKER", os.getenv("INSPECTION_WORKER", "1")) != "1":
            return
        self.stop = Event()
        status = channel_status(profile)

        def start(name, target, *args):
            thread = Thread(target=target, args=args, kwargs={"profile": profile}, name=name, daemon=True)
            self.threads.append(thread)
            thread.start()

        if status["sending"]:
            start("sms-send", dispatch, self.queue, self.stop)
        for kind, name in (("SmsReport", profile.report_queue), ("SmsUp", profile.up_queue)):
            if status[kind]:
                start(kind, aliyun.consume, kind, name, self.stop, partial(save_message, self.queue), log)


def trial_params(kind):
    if kind == "trial":
        return {}
    params = {"project": "短信联调演示项目"}
    if kind != "project":
        params.update(number="1", count="1")
    return params


def send_trial(queue, actor, profile, data, sender):
    phone, kind, token = data.get("phone"), data.get("event"), data.get("request_id")
    if (data.keys() - {"phone", "event", "request_id", "confirmed", "version"} or
            not isinstance(phone, str) or not MOBILE.fullmatch(phone) or
            not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token) or
            not isinstance(kind, str) or kind not in settings.TEMPLATES or data.get("confirmed") is not True):
        raise HTTPException(422, "请确认本次试发，并填写一个有效的 11 位测试手机号。")
    if profile.version != data.get("version"):
        raise HTTPException(409, "配置已变更，请刷新后重新确认试发内容。")
    template = profile.templates.get(kind)
    if not (profile.authorized and profile.sign and template):
        raise HTTPException(422, "请先保存访问密钥、签名和所选短信模板。")
    uid = actor["id"]
    out_id = sha256(f"trial:{uid}:{token}".encode()).hexdigest()[:32]
    digest = sha256(phone.encode()).digest()
    with transaction(queue) as cur:
        # 先锁操作者，按请求号去重。提交结果不确定时也保留流水，不重试计费请求。
        cur.execute("SELECT id FROM workflow_user WHERE id=%s AND account_level=0 AND enabled=1 FOR UPDATE", (uid,))
        if not cur.fetchone():
            raise HTTPException(403, "仅平台管理员可试发。")
        cur.execute("SELECT id,state,phone_mask,reason FROM sms_outbox WHERE out_id=%s", (out_id,))
        existing = cur.fetchone()
        if existing:
            return existing
        cur.execute("SELECT id FROM sms_outbox WHERE user_id=%s AND event_type='test' AND phone_hash=%s "
                    "AND created_at>NOW(3)-INTERVAL 60 SECOND LIMIT 1", (uid, digest))
        if cur.fetchone():
            raise HTTPException(429, "一分钟内已向这个号码试发过，请先查看发送记录。")
        cur.execute(
            "INSERT INTO sms_outbox(project_id,project_name,user_id,event_type,object_id,scope_id,node,"
            "phone_hash,phone_mask,state,out_id,ready_at,submitted_at) "
            "VALUES('','短信试发',%s,'test',%s,0,%s,%s,%s,'sending',%s,NOW(3),NOW(3))",
            (uid, int(out_id[:15], 16), kind, digest, phone[:3] + "****" + phone[-4:], out_id),
        )
    job = dict(phone=phone, template=template, params=trial_params(kind), out_id=out_id)
    return deliver(queue, job, sender)


def require_live():
    if os.getenv("INSPECTION_TEST_DB"):
        raise HTTPException(403, "独立测试库禁止调用真实短信服务。")


def sms_router(queue):
    workers = SmsWorkers(queue)

    @asynccontextmanager
    async def lifespan(app):
        settings.load()
        workers.restart(settings.current())
        try:
            yield
        finally:
            workers.stop.set()
            await asyncio.gather(*(asyncio.to_thread(thread.join, 12) for thread in workers.threads))

    router = APIRouter(tags=["手机短信"], lifespan=lifespan)
    current = identity(queue, allow_operations=True)

    def local_admin(request: Request, response: Response, actor=Depends(current)):
        if actor["account_level"] != 0:
            raise HTTPException(403, "仅平台管理员可以管理短信设置。")
        check_local(request)
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(403, "请从本机工作台进行此操作。")
        response.headers["Cache-Control"] = "private, no-store"
        return actor

    async def payload(request: Request, actor=Depends(local_admin)):
        # 显式解析并清理校验错误，避免框架将含密钥或号码的原始输入回显给浏览器。
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "请使用 JSON 提交。")
        try:
            body = await request.body()
            if len(body) > 8192:
                raise ValueError()
            data = await request.json()
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (ValueError, RecursionError):
            raise HTTPException(422, "提交内容不正确，请核对后重试。") from None

    @router.get("/notifications/sms/settings", summary="本机查看短信通道配置，不返回凭据")
    def read_settings(actor=Depends(local_admin)):
        return settings.current().public()

    @router.put("/notifications/sms/settings", summary="加密保存本机短信配置并立即生效")
    def update_settings(data=Depends(payload)):
        with settings.lock:
            profile = settings.parse(data, settings.current())
            settings.persist(profile)
            workers.restart(profile)
            return profile.public()

    @router.post("/notifications/sms/check", summary="检查已保存的签名、模板和队列授权，不发送短信")
    def check(data=Depends(payload)):
        profile = settings.current()
        if data.get("version") != profile.version:
            raise HTTPException(409, "配置已变更，请刷新后重试。")
        if profile.pnvs:
            raise HTTPException(409, "请使用号码认证的验证码试发与核验功能。")
        if not profile.authorized or not (profile.sign or profile.report_queue or profile.up_queue):
            raise HTTPException(422, "请先保存访问密钥和要检查的签名或队列。")
        require_live()
        try:
            return {"checks": aliyun.inspect_channel(profile)}
        except Exception:
            raise HTTPException(503, "无法初始化短信服务，请检查 SDK 和服务配置。") from None

    @router.post("/notifications/sms/test", summary="确认计费后向一个授权号码试发一条已配置的模板短信")
    def test_message(data=Depends(payload), actor=Depends(local_admin)):
        require_live()
        profile = settings.current()
        if profile.pnvs:
            raise HTTPException(409, "此通道只发送验证码。")
        return send_trial(queue, actor, profile, data, partial(aliyun.send, profile=profile))

    @router.post("/notifications/sms/verification/{action}", summary="平台管理员在本机试发或核验号码认证验证码")
    def verify_mobile(action: Literal["send", "check"], data=Depends(payload), actor=Depends(local_admin)):
        import backend.project.project_sms_code as codes

        profile = settings.current()
        if not profile.pnvs or not profile.can_verify:
            raise HTTPException(409, "请先保存号码认证的访问密钥、赠送签名和模板。")
        if data.get("version") != profile.version:
            raise HTTPException(409, "配置已变更，请刷新后重试。")
        phone = data.get("phone")
        if not isinstance(phone, str) or not MOBILE.fullmatch(phone):
            raise HTTPException(422, "请填写有效的 11 位手机号。")
        scope = codes.pnvs_scope(profile, ["trial", actor["id"], phone])
        if action == "send":
            if data.keys() != {"phone", "version", "confirmed"} or data["confirmed"] is not True:
                raise HTTPException(422, "请确认有权向此号码发送一条可能计费的验证码。")
            return codes.reserve_and_send(queue, profile, actor["id"], phone, scope)
        if (data.keys() != {"phone", "version", "verification_id", "code"} or
                not isinstance(data["verification_id"], str) or not re.fullmatch("[a-f0-9]{32}", data["verification_id"]) or
                not isinstance(data["code"], str) or not re.fullmatch("[0-9]{6}", data["code"])):
            raise HTTPException(422, "请先获取验证码并填写 6 位数字。")
        codes.check_cloud(queue, profile, actor["id"], phone, data["verification_id"], data["code"],
                          scope, "试发", trial=True)
        return {"verified": True}

    @router.put("/users/{user_id}/notification-phone", summary="平台管理员更新联系手机号，保留登录账号和密码")
    def update_phone(user_id: int, data=Depends(payload)):
        phone = data.get("phone")
        if set(data) != {"phone", "previous"} or not isinstance(phone, str) or not MOBILE.fullmatch(phone):
            raise HTTPException(422, "请填写有效的 11 位手机号码。")
        with transaction(queue) as cur:
            cur.execute("SELECT id,org_id,phone,account_level FROM workflow_user WHERE id=%s AND enabled=1 "
                        "AND account_level IN (1,2) FOR UPDATE", (user_id,))
            person = cur.fetchone()
            if not person:
                raise HTTPException(404, "无可维护的人员账号。")
            if person["phone"] != data["previous"]:
                raise HTTPException(409, "手机号已变更，请刷新后重试。")
            cur.execute("SELECT id FROM workflow_user WHERE org_id=%s AND id<>%s AND phone=%s LIMIT 1 FOR UPDATE",
                        (person["org_id"], user_id, phone))
            if cur.fetchone():
                raise HTTPException(409, "本单位其他账号已登记该手机号，请核对。")
            cur.execute("UPDATE workflow_user SET phone=%s WHERE id=%s", (phone, user_id))
        return {"updated": True}

    @router.get("/notifications/sms", summary="平台管理员查看短信回执和手机回复")
    def history(response: Response, view: Literal["sent", "replies"] = "sent",
                page: int = Query(default=1, ge=1, le=1000000), actor=Depends(current)):
        if actor["account_level"] != 0:
            raise HTTPException(403, "仅平台管理员可查看短信记录。")
        response.headers["Cache-Control"] = "private, no-store"
        status = channel_status()
        with transaction(queue) as cur:
            cur.execute("SELECT COUNT(*) n FROM information_schema.tables WHERE table_schema=DATABASE() "
                        "AND table_name IN ('sms_outbox','sms_reply')")
            status["storage"] = cur.fetchone()["n"] == 2
            if not status["storage"]:
                return {"channel": status, "items": [], "has_more": False}
            if view == "replies":
                query = "SELECT id,phone_mask,content,sent_at FROM sms_reply ORDER BY id DESC"
            else:
                query = (
                    "SELECT s.id,s.event_type,s.scope_id,s.node,s.item_count,s.phone_mask,s.state,s.reason,"
                    "s.created_at,s.submitted_at,s.report_at,s.biz_id,u.real_name,"
                    "IF(s.event_type='test','短信试发',COALESCE(NULLIF(NULLIF(TRIM(IF(p.project_id IS NULL,"
                    "s.project_name,p.project_name)),''),s.project_id),'项目名称未登记')) project_name FROM sms_outbox s "
                    "LEFT JOIN project p ON p.project_id=s.project_id LEFT JOIN workflow_user u ON u.id=s.user_id "
                    "WHERE s.merged_into IS NULL ORDER BY s.id DESC"
                )
            cur.execute(query + " LIMIT 21 OFFSET %s", ((page - 1) * 20,))
            rows = cur.fetchall()
        return {"channel": status, "items": rows[:20], "has_more": len(rows) > 20}

    return router
