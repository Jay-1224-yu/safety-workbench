"""阿里云国内通知短信和轻量消息队列。SDK 仅在启用后加载。"""

import json
import re
from datetime import datetime, timedelta, timezone

import backend.sms.sms_settings as sms_settings

MNS_ENDPOINT = "https://1943695596114318.mns.cn-hangzhou.aliyuncs.com"
CHINA = timezone(timedelta(hours=8))


def config(endpoint, profile):
    from alibabacloud_tea_openapi.models import Config

    return Config(access_key_id=profile.key_id, access_key_secret=profile.secret,
                  endpoint=endpoint, protocol="HTTPS", connect_timeout=3000, read_timeout=6000)


def send(phone, template, params, out_id, *, profile=None):
    from alibabacloud_dysmsapi20170525.client import Client
    from alibabacloud_dysmsapi20170525.models import SendSmsRequest
    from darabonba.runtime import RuntimeOptions

    profile = profile or sms_settings.current()
    request = SendSmsRequest(phone_numbers=phone, sign_name=profile.sign,
                             template_code=template, template_param=json.dumps(params, ensure_ascii=False) if params else None,
                             out_id=out_id)
    # SendSms 没有幂等保证。网络异常留待回执核对，不能自动重发。
    result = Client(config("dysmsapi.aliyuncs.com", profile)).send_sms_with_options(
        request, RuntimeOptions(autoretry=False, max_attempts=1),
    ).body
    return result.code, result.biz_id


def open_queue(kind, name, *, profile=None):
    from alibabacloud_dybaseapi20170525.client import Client
    from alibabacloud_dybaseapi20170525.models import QueryTokenForMnsQueueRequest
    from alibabacloud_tea_util.models import RuntimeOptions
    from mns.account import Account

    request = QueryTokenForMnsQueueRequest(message_type=kind, queue_name=name)
    result = Client(config("dybaseapi.aliyuncs.com", profile or sms_settings.current())).query_token_for_mns_queue_with_options(
        request, RuntimeOptions(autoretry=False, max_attempts=1),
    ).body
    if result.code != "OK" or not result.message_token_dto:
        raise RuntimeError("无法取得短信消息队列的临时授权")
    token = result.message_token_dto
    expires = datetime.strptime(token.expire_time, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CHINA)
    account = Account(MNS_ENDPOINT, token.access_key_id, token.access_key_secret, token.security_token)
    # mns 1.3.0 的 set_connection_timeout 仅修改 HTTP 连接。
    account.mns_client.http.conn.timeout = 10
    return account.get_queue(name), expires - timedelta(minutes=2)


def consume(kind, name, stop, save, log, *, profile=None):
    """每个队列独占客户端。只有业务库提交成功才能确认消费。"""
    from mns.mns_exception import MNSServerException

    source, refresh_at = None, datetime.now(CHINA)
    try:
        while not stop.is_set():
            try:
                if source is None or datetime.now(CHINA) >= refresh_at:
                    if source:
                        source.mns_client.close_connection()
                    source, refresh_at = open_queue(kind, name, profile=profile)
                try:
                    messages = source.batch_receive_message(10, wait_seconds=3)
                except MNSServerException as exc:
                    if exc.type == "MessageNotExist":
                        continue
                    raise
                for message in messages:
                    if stop.is_set():
                        break
                    try:
                        payload = json.loads(message.message_body, parse_float=str)
                        save(kind, payload)
                        source.delete_message(message.receipt_handle)
                    except Exception as exc:
                        log.warning("%s 消息未确认，等待重投 (%s)", kind, type(exc).__name__)
            except Exception as exc:
                log.warning("%s 拉取失败，稍后重连 (%s)", kind, type(exc).__name__)
                if source:
                    source.mns_client.close_connection()
                    source = None
                stop.wait(15)
    finally:
        if source:
            source.mns_client.close_connection()


def inspect_channel(profile):
    """用户手动检查。只查签名、通知模板和队列临时授权，不发短信，不消费任何消息。"""
    from alibabacloud_dysmsapi20170525.client import Client
    from alibabacloud_dysmsapi20170525.models import GetSmsSignRequest, GetSmsTemplateRequest
    from darabonba.runtime import RuntimeOptions

    client = Client(config("dysmsapi.aliyuncs.com", profile))
    runtime = RuntimeOptions(autoretry=False, max_attempts=1)
    checks = []

    def check(label, action):
        try:
            error = action()
        except Exception:
            error = "无法查询，请检查密钥、RAM 权限、配置和网络。"
        checks.append({"label": label, "ok": not error, "message": error or "检查通过"})

    def sign():
        result = client.get_sms_sign_with_options(GetSmsSignRequest(sign_name=profile.sign), runtime).body
        if result.code != "OK" or str(result.sign_status) != "1":
            return "未查到已通过审核的签名，请核对名称或审核状态。"

    def template(kind, code):
        result = client.get_sms_template_with_options(GetSmsTemplateRequest(template_code=code), runtime).body
        if result.code != "OK" or str(result.template_status) != "1":
            return "未查到已通过审核的模板。"
        if kind == "verify":
            if str(result.template_type) != "0" or re.findall(r"\$\{([^}]+)\}", result.template_content or "") != ["code"]:
                return "请选择仅含一个 code 变量的国内验证码模板。"
            return None
        if str(result.template_type) != "1":
            return "请使用国内通知短信模板。"
        expected = [] if kind == "trial" else ["project"] if kind == "project" else ["project", "number", "count"]
        if set(re.findall(r"\$\{([^}]+)\}", result.template_content or "")) != set(expected):
            return "请使用无变量模板。" if not expected else "模板变量应为 " + "、".join(expected) + "。"

    def queue(kind, name):
        source, _ = open_queue(kind, name, profile=profile)
        source.mns_client.close_connection()

    if profile.sign:
        check("签名审核", sign)
    if profile.verify_template:
        check("建档验证码", lambda: template("verify", profile.verify_template))
    for kind, label in sms_settings.TEMPLATES.items():
        code = profile.templates.get(kind)
        if code:
            check(label, lambda k=kind, c=code: template(k, c))
    if profile.report_queue:
        check("回执队列授权", lambda: queue("SmsReport", profile.report_queue))
    if profile.up_queue:
        check("回复队列授权", lambda: queue("SmsUp", profile.up_queue))
    return checks
