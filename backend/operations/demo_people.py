"""本机模拟单位、上下级及项目授权。默认仅列出模拟账号，显式 --install 才写入。"""
import argparse
import secrets

import pywintypes
import win32cred

from backend.platform.account_auth import encode_password, matches
from backend.api.ai import task_queue
from backend.platform.workflow_access import issue, transaction, validate_credit_code

PROJECTS = ("06", "15", "16")
# 仅供联调，行政区划段 000000 和 TE5T 标记均为模拟数据。
DEMO_CODES = {
    "住建局": "11000000TE5T000015",
    "监理单位": "91000000TE5T000020",
    "施工企业": "91000000TE5T000033",
}
# 每组第一位为单位一级账号，其余为直属二级账号。项目岗位单独写入 project_member。
GROUPS = (
    ("示范区住建局（模拟）", "住建局", (
        ("zjj_admin", "周明远", None),
    )),
    ("安澜工程监理有限公司（模拟）", "监理单位", (
        ("jl_admin", "邵文静", None),
        ("jl_supervisor", "林涛", "supervisor"),
    )),
    ("云川建设有限公司（模拟）", "施工企业", (
        ("sg_admin", "方志成", None),
        ("sg_manager", "许晨", "manager"),
        ("sg_safety", "陈晓安", "safety"),
        ("sg_worker", "梁伟", "worker"),
        ("sg_review", "贺敏", "contractor"),
    )),
)
NAMES = [username for _, _, group in GROUPS for username, _, _ in group]


def credential(username, create=False):
    if username not in NAMES:
        raise ValueError("非模拟账号。")
    target = "SafetyWorkbenchLocal/Demo/" + username
    try:
        saved = win32cred.CredRead(target, win32cred.CRED_TYPE_GENERIC)
        return saved["CredentialBlob"].decode("utf-16-le")
    except pywintypes.error as exc:
        if exc.winerror != 1168 or not create:
            raise
    value = secrets.token_urlsafe(15)
    win32cred.CredWrite(dict(Type=win32cred.CRED_TYPE_GENERIC, TargetName=target, UserName=username,
                             Persist=win32cred.CRED_PERSIST_LOCAL_MACHINE, CredentialBlob=value), 0)
    return value


def populate(cur, get_password):
    cur.execute("SELECT project_id FROM project WHERE project_id IN %s", (PROJECTS,))
    if {r["project_id"] for r in cur.fetchall()} != set(PROJECTS):
        raise ValueError("缺少目标项目，未写入。")
    counts = {"单位": 0, "账号": 0, "岗位授权": 0}
    for name, org_type, group in GROUPS:
        code = validate_credit_code(DEMO_CODES[org_type])
        cur.execute("SELECT id,org_type,credit_code FROM organization WHERE name=%s FOR UPDATE", (name,))
        existing = cur.fetchone()
        if existing:
            if existing["org_type"] != org_type:
                raise ValueError("单位类型冲突，取消写入。")
            org = existing["id"]
            if not existing["credit_code"]:
                cur.execute("UPDATE organization SET credit_code=%s WHERE id=%s AND credit_code IS NULL",
                            (code, org))
        else:
            cur.execute("INSERT INTO organization(name,org_type,credit_code) VALUES(%s,%s,%s)",
                        (name, org_type, code))
            org = cur.lastrowid
            counts["单位"] += 1
        owner = None
        for username, real_name, role in group:
            cur.execute("SELECT id,org_id,account_level,parent_user_id,password_hash,enabled "
                        "FROM workflow_user WHERE username=%s FOR UPDATE", (username,))
            user = cur.fetchone()
            level = 2 if owner else 1
            password = get_password(username, not user)
            if user:
                if (user["org_id"] != org or user["parent_user_id"] != owner or
                        user["account_level"] != level or not user["enabled"] or
                        not matches(password, user["password_hash"])):
                    raise ValueError(f"{username} 与现有账号冲突，取消写入。")
                uid = user["id"]
            else:
                # 100 前缀为演示占位，避免填入可拨打的个人手机号。
                uid = issue(cur, username, real_name, level, org, owner,
                            phone=f"100{NAMES.index(username)+1:08d}",
                            password_hash=encode_password(password))["user_id"]
                counts["账号"] += 1
            if level == 1:
                owner = uid
            if role:
                for project in PROJECTS:
                    cur.execute("SELECT enabled FROM project_member WHERE project_id=%s AND user_id=%s "
                                "AND role_code=%s", (project, uid, role))
                    if cur.fetchone() is None:
                        cur.execute("INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,%s)",
                                    (project, uid, role))
                        counts["岗位授权"] += 1
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--install", action="store_true")
    group.add_argument("--show", choices=NAMES, help="仅在本机私密终端显示指定账号的密码")
    args = parser.parse_args()
    if args.install:
        with transaction(task_queue) as cursor:
            result = populate(cursor, credential)
        print("本次新增", result)
    elif args.show:
        print(credential(args.show))
    else:
        for org_name, kind, staff in GROUPS:
            for login, person, job in staff:
                print(kind, org_name, login, person, job or "一级账号")
