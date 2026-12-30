"""本机管理员令牌初始化和查看。不要把命令输出贴到聊天或日志中。"""

import argparse
import secrets

import win32cred
import pywintypes

from backend.api.ai import task_queue
from backend.platform.workflow_access import transaction, digest, issue

TARGET = "SafetyWorkbenchLocal/WorkflowAdmin"


def main():
    parser = argparse.ArgumentParser(description="在当前 Windows 用户的凭据管理器中保存平台令牌")
    parser.add_argument("--install", action="store_true", help="首次安装，不显示令牌")
    parser.add_argument("--rotate", action="store_true", help="显式更换平台管理员令牌，旧令牌失效")
    options = parser.parse_args()
    try:
        key = win32cred.CredRead(TARGET, win32cred.CRED_TYPE_GENERIC)["CredentialBlob"].decode("utf-16-le")
    except pywintypes.error as exc:
        if exc.winerror != 1168:
            raise
        key = None
    with transaction(task_queue) as cur:
        cur.execute("SELECT id,token_hash FROM workflow_user WHERE account_level=0 FOR UPDATE")
        record = cur.fetchone()
        if not record:
            key = issue(cur, "platform_admin", "平台管理员", 0)["access_token"]
        elif options.rotate:
            key = secrets.token_urlsafe(32)
            cur.execute("UPDATE workflow_user SET token_hash=%s WHERE id=%s", (digest(key), record["id"]))
        elif not key or digest(key) != record["token_hash"]:
            raise SystemExit("已有管理员，当前 Windows 账户无有效凭据。如需重置请使用 --rotate。")
        if not record or options.rotate:
            win32cred.CredWrite(
                dict(
                    Type=win32cred.CRED_TYPE_GENERIC,
                    TargetName=TARGET,
                    CredentialBlob=key,
                    Persist=win32cred.CRED_PERSIST_LOCAL_MACHINE,
                    UserName="platform_admin",
                ),
                0,
            )
    print("管理员已就绪。" if options.install else key)


if __name__ == "__main__":
    main()
