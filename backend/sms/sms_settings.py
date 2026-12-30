"""本机工作台的短信设置。未在工作台保存时沿用原服务环境变量。"""

import json
import os
import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from threading import RLock
from uuid import uuid4

from fastapi import HTTPException

EVENTS = {
    "project": "项目创建", "list": "发现隐患", "order": "整改派单",
    "review": "待审核", "rejected": "整改退回", "done": "整改销项",
}
TEMPLATES = {**EVENTS, "trial": "专用试发"}
PNVS_SIGN = "恒创联众"
PNVS_TEMPLATE = "100005"
PNVS_TEMPLATES = {
    "100005": "验证绑定手机号", "100004": "绑定新手机号", "100001": "登录或注册",
}
PROFILE_PATH = Path(__file__).resolve().parents[2] / ".runtime" / "sms-settings.bin"
lock = RLock()
_local = None


@dataclass(frozen=True)
class Profile:
    version: str = "environment"
    key_id: str = field(default="", repr=False)
    secret: str = field(default="", repr=False)
    sign: str = ""
    report_queue: str = ""
    up_queue: str = ""
    automatic: bool = False
    receive: bool = False
    verify_project: bool = False
    verify_template: str = ""
    # 旧加密文件不含渠道标记，保留其既有设置。新安装默认使用号码认证。
    verify_provider: str = "sms"
    scheme: str = ""
    templates: dict = field(default_factory=dict)

    @property
    def authorized(self):
        return bool(self.key_id and self.secret)

    @property
    def pnvs(self):
        return self.verify_provider == "pnvs"

    @property
    def can_verify(self):
        return bool(self.authorized and self.sign and self.verify_template and
                    (not self.pnvs or self.verify_template in PNVS_TEMPLATES))

    def public(self):
        if self.pnvs:
            return dict(version=self.version, credentials=self.authorized, sign=self.sign,
                        verify_provider="pnvs", scheme=self.scheme, verify_project=self.verify_project,
                        verify_template=self.verify_template, choices=PNVS_TEMPLATES)
        return dict(version=self.version, credentials=self.authorized, sign=self.sign,
                    verify_provider="sms",
                    report_queue=self.report_queue, up_queue=self.up_queue, automatic=self.automatic,
                    receive=self.receive, templates=self.templates, labels=TEMPLATES,
                    verify_project=self.verify_project, verify_template=self.verify_template)


def current():
    # 只发布完整的配置快照，避免发送期间将两套凭据交叉使用。
    if _local is not None:
        return _local
    env = os.environ
    # 配过普通通知的服务仍沿用原渠道；空配置与纯数字验证码模板走 PNVS。
    template = env.get("SMS_TEMPLATE_VERIFY", "").strip()
    legacy = template.startswith("SMS_") or any(env.get(k) for k in (
        "SMS_REPORT_QUEUE", "SMS_UP_QUEUE", *("SMS_TEMPLATE_" + k.upper() for k in TEMPLATES),
    )) or env.get("SMS_ENABLED") == "1" or env.get("SMS_RECEIVE_ENABLED") == "1"
    provider = env.get("SMS_VERIFY_PROVIDER", "sms" if legacy else "pnvs").strip().lower()
    if provider not in ("pnvs", "sms"):
        return Profile(version="unreadable", verify_provider="pnvs")
    if provider == "pnvs":
        return Profile(
            verify_provider=provider,
            key_id=env.get("ALIBABA_CLOUD_ACCESS_KEY_ID", "").strip(),
            secret=env.get("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "").strip(),
            sign=env.get("PNVS_SIGN_NAME", env.get("SMS_SIGN_NAME", PNVS_SIGN) if not legacy else PNVS_SIGN).strip(),
            scheme=env.get("PNVS_SCHEME_NAME", "").strip(),
            verify_template=env.get("PNVS_TEMPLATE_CODE", template if template.isdigit() else PNVS_TEMPLATE).strip(),
            verify_project=env.get("SMS_VERIFY_PROJECT") == "1",
        )
    return Profile(
        key_id=env.get("ALIBABA_CLOUD_ACCESS_KEY_ID", "").strip(),
        secret=env.get("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "").strip(),
        sign=env.get("SMS_SIGN_NAME", "").strip(),
        report_queue=env.get("SMS_REPORT_QUEUE", "").strip(),
        up_queue=env.get("SMS_UP_QUEUE", "").strip(),
        automatic=env.get("SMS_ENABLED") == "1",
        receive=env.get("SMS_RECEIVE_ENABLED", env.get("SMS_ENABLED")) == "1",
        verify_project=env.get("SMS_VERIFY_PROJECT") == "1",
        verify_template=env.get("SMS_TEMPLATE_VERIFY", "").strip(),
        templates={k: env.get("SMS_TEMPLATE_" + k.upper(), "").strip() for k in TEMPLATES},
    )


def parse(data, previous):
    """错误消息只包含字段说明，禁止将密钥原文带回响应。"""
    if not isinstance(data, dict) or set(data) - {
        "key_id", "secret", "forget", "sign", "up_queue", "report_queue", "automatic",
        "receive", "templates", "version", "confirm_automatic", "verify_project", "verify_template",
        "verify_provider", "scheme",
    }:
        raise HTTPException(422, "短信设置格式不正确。")
    if data.get("version") != previous.version:
        raise HTTPException(409, "短信设置已变更，请刷新后重新填写。")
    if data.get("verify_provider", previous.verify_provider) != previous.verify_provider:
        raise HTTPException(409, "验证码服务已变更，请刷新后重新填写。")
    for key in ("automatic", "receive", "forget", "confirm_automatic", "verify_project"):
        if key in data and type(data[key]) is not bool:
            raise HTTPException(422, "请检查短信开关。")

    def clean(value, limit=128):
        if not isinstance(value, str) or len(value) > limit or not value.isprintable():
            raise HTTPException(422, "请检查短信设置中的字符和长度。")
        return value.strip()

    key_id, secret = clean(data.get("key_id", "")), clean(data.get("secret", ""), 256)
    if data.get("forget"):
        if key_id or secret:
            raise HTTPException(422, "清除凭据时请勿同时填写新密钥。")
    elif not key_id and not secret:
        key_id, secret = previous.key_id, previous.secret
    elif not (key_id and secret and key_id.isascii() and secret.isascii()) or re.search(r"\s", key_id + secret):
        raise HTTPException(422, "请同时填写完整的 AccessKey ID 和 AccessKey Secret，不能包含空格。")

    if previous.pnvs:
        if data.keys() & {"templates", "report_queue", "up_queue", "automatic", "receive", "confirm_automatic"}:
            raise HTTPException(422, "号码认证仅支持发送和核验验证码，请刷新短信设置。")
        sign = clean(data.get("sign", previous.sign))
        template = clean(data.get("verify_template", previous.verify_template), 64)
        if not sign or any(c in sign for c in "【】[]"):
            raise HTTPException(422, "请填写号码认证控制台的赠送签名名称，不含方括号。")
        if template not in PNVS_TEMPLATES:
            raise HTTPException(422, "请选择号码认证的数字赠送模板，不能使用 SMS_ 开头的普通短信模板。")
        scheme = clean(data.get("scheme", previous.scheme))
        if len(scheme) > 20:
            raise HTTPException(422, "方案名称不能超过 20 个字符。")
        enabled = data.get("verify_project", previous.verify_project)
        if enabled and not (key_id and secret):
            raise HTTPException(422, "请填写有号码认证发送与核验权限的 RAM 访问密钥。")
        return Profile(verify_provider="pnvs", version=uuid4().hex, key_id=key_id, secret=secret,
                       sign=sign, verify_project=enabled, verify_template=template, scheme=scheme)

    templates = data.get("templates", previous.templates)
    if not isinstance(templates, dict) or set(templates) - TEMPLATES.keys():
        raise HTTPException(422, "请核对短信模板的用途。")
    templates = {k: clean(templates.get(k, ""), 64) for k in TEMPLATES}
    for k, code in templates.items():
        if code and not re.fullmatch(r"SMS_[0-9]+", code):
            raise HTTPException(422, f"请核对「{TEMPLATES[k]}」模板编码，格式为 SMS_ 加数字。")
    profile = replace(previous, key_id=key_id, secret=secret, version=uuid4().hex, templates=templates,
                      sign=clean(data.get("sign", previous.sign)),
                      verify_project=data.get("verify_project", previous.verify_project),
                      verify_template=clean(data.get("verify_template", previous.verify_template), 64),
                      report_queue=clean(data.get("report_queue", previous.report_queue), 256),
                      up_queue=clean(data.get("up_queue", previous.up_queue), 256),
                      automatic=data.get("automatic", previous.automatic),
                      receive=data.get("receive", previous.receive))
    if profile.sign and any(c in profile.sign for c in "【】[]"):
        raise HTTPException(422, "签名名称请去掉外层方括号。")
    for name in (profile.report_queue, profile.up_queue):
        if name and not re.fullmatch("[A-Za-z][A-Za-z0-9_-]*", name):
            raise HTTPException(422, "请粘贴完整的队列名称，不能填写网址。")
    if profile.report_queue and profile.report_queue == profile.up_queue:
        raise HTTPException(422, "送达回执和手机回复必须使用各自的队列。")
    if profile.verify_template:
        if not re.fullmatch("SMS_[0-9]+", profile.verify_template):
            raise HTTPException(422, "请填写正确的验证码模板编码，格式为 SMS_ 加数字。")
        if profile.verify_template in profile.templates.values():
            raise HTTPException(422, "验证码必须单独使用验证码类模板。")
    if profile.verify_project and not (profile.sign and profile.verify_template):
        raise HTTPException(422, "开启建档手机验证前，请填写短信签名和验证码模板编码。")
    if profile.automatic or profile.receive or profile.verify_project:
        if not profile.authorized:
            raise HTTPException(422, "请先配置短信服务专用的 RAM 访问密钥。")
    if profile.receive and not (profile.report_queue or profile.up_queue):
        raise HTTPException(422, "开启接收前，请至少填写一个队列名称。")
    if profile.automatic:
        if not profile.sign or not any(templates[k] for k in EVENTS):
            raise HTTPException(422, "开启自动发送前，请填写签名和至少一个业务模板。")
        if data.get("confirm_automatic") is not True:
            raise HTTPException(422, "请确认已核实收件人，并同意自动发送产生的短信费用。")
    return profile


def read_file(path):
    import win32crypt

    raw = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1]
    return Profile(**json.loads(raw))


def write_file(path, profile):
    import win32crypt

    raw = json.dumps(asdict(profile), ensure_ascii=False).encode()
    encrypted = win32crypt.CryptProtectData(raw, "安全监管短信设置", None, None, None, 1)
    path.parent.mkdir(exist_ok=True, parents=True)
    pending = path.with_suffix("." + uuid4().hex + ".tmp")
    try:
        pending.write_bytes(encrypted)
        if read_file(pending) != profile:
            raise OSError("短信配置校验失败")
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def load():
    global _local
    with lock:
        if os.getenv("INSPECTION_TEST_DB"):
            return
        try:
            _local = read_file(PROFILE_PATH) if PROFILE_PATH.exists() else None
        except Exception:
            # 不可解密时不回退到可能已启用的旧环境配置。
            _local = Profile(version="unreadable", verify_provider="pnvs")


def persist(profile):
    global _local
    if os.getenv("INSPECTION_TEST_DB"):
        raise HTTPException(403, "测试环境不能修改本机短信设置。")
    try:
        write_file(PROFILE_PATH, profile)
    except Exception:
        raise HTTPException(503, "保存失败，请检查本机 Windows 账号及运行目录写入权限。") from None
    _local = profile
