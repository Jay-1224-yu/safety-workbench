"""阿里云号码认证服务。验证码由 PNVS 生成和核验，接口不索取明文验证码。"""

import json
import os

from fastapi import HTTPException

from backend.sms.sms_aliyun import config

ENDPOINT = "dypnsapi.aliyuncs.com"
VALID_SECONDS = 300
INTERVAL = 60
LENGTH = 6
ACCESS_DENIED = frozenset({"Forbidden.NoPermission", "isv.RAM_PERMISSION_DENY", "isp.RAM_PERMISSION_DENY"})


def check_permission(code, *, checking=False):
    """仅回传白名单中的拒绝码，不向建档人暴露云端账号或原始异常。"""
    if code in ACCESS_DENIED:
        action = "dypns:CheckSmsVerifyCode" if checking else "dypns:SendSmsVerifyCode"
        operation = "核验" if checking else "发送"
        raise HTTPException(
            502, f"阿里云拒绝{operation}验证码（{code}）。请管理员为当前密钥所属的 RAM 用户核对 {action} 权限。",
        ) from None


def client_for(profile):
    from alibabacloud_dypnsapi20170525.client import Client

    return Client(config(ENDPOINT, profile))


def options():
    from darabonba.runtime import RuntimeOptions

    return RuntimeOptions(autoretry=False, max_attempts=1)


def send(*, phone, out_id, profile):
    from alibabacloud_dypnsapi20170525.models import SendSmsVerifyCodeRequest

    if os.getenv("INSPECTION_TEST_DB"):
        raise RuntimeError("独立测试库不能发送真实短信")
    request = SendSmsVerifyCodeRequest(
        phone_number=phone, country_code="86", sign_name=profile.sign, template_code=profile.verify_template,
        template_param=json.dumps({"code": "##code##", "min": str(VALID_SECONDS // 60)}, separators=(",", ":")),
        scheme_name=profile.scheme or None, out_id=out_id, code_type=1, code_length=LENGTH, valid_time=VALID_SECONDS,
        interval=INTERVAL, duplicate_policy=1, return_verify_code=False, auto_retry=0,
    )
    result = client_for(profile).send_sms_verify_code_with_options(request, options()).body
    if result.code != "OK":
        return result.code, None
    if result.success is not True:
        return "PNVS_SEND_FAILED", None
    if not result.model or result.model.out_id not in (None, "", out_id):
        return None, None
    return "OK", result.model.biz_id


def check(*, phone, out_id, code, profile):
    """只有本次流水的 PASS 才算核验成功。网络或权限异常不计作用户输错。"""
    if os.getenv("INSPECTION_TEST_DB"):
        raise HTTPException(403, "独立测试库不能核验真实短信。")
    try:
        from alibabacloud_dypnsapi20170525.models import CheckSmsVerifyCodeRequest

        request = CheckSmsVerifyCodeRequest(
            phone_number=phone, country_code="86", scheme_name=profile.scheme or None,
            out_id=out_id, verify_code=code,
        )
        result = client_for(profile).check_sms_verify_code_with_options(request, options()).body
    except Exception as exc:
        check_permission(getattr(exc, "code", None), checking=True)
        raise HTTPException(503, "号码认证服务暂时不可用，请稍后重试或联系管理员核对权限。") from None
    check_permission(getattr(result, "code", None), checking=True)
    if not result or result.code != "OK" or result.success is not True or not result.model:
        raise HTTPException(502, "阿里云未完成验证码核验，请核对号码认证权限和服务状态。")
    if result.model.verify_result == "UNKNOWN":
        return False
    if result.model.verify_result != "PASS" or result.model.out_id != out_id:
        raise HTTPException(502, "验证码核验结果与请求不匹配，请重新获取。")
    return True
