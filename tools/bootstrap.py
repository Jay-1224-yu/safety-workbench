"""Opt-in configuration and first-administrator bootstrap, separate from the disposable demo."""
import argparse
from getpass import getpass
import os
from pathlib import Path
import secrets

from backend.platform.settings import ROOT, database_options, demo_enabled


def configure(folder: Path):
    template = (folder / ".env.example").read_text(encoding="utf-8-sig")
    target = folder / ".env"
    # Do not overwrite an existing configuration or reuse any machine credentials.
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
        for line in template.splitlines():
            if line in ("HAZARD_DB_PASSWORD=", "MYSQL_ROOT_PASSWORD="):
                line += secrets.token_urlsafe(36)
            output.write(line + "\n")


def create_admin(cur, username, password):
    from backend.platform.workflow_access import encode_password, issue
    if not username or len(username) > 128 or not 12 <= len(password) <= 128 or not password.strip() or username == password:
        raise ValueError("管理员名称为 1–128 个字符，密码需为 12–128 个字符且与用户名不同。")
    cur.execute("SELECT id FROM workflow_user WHERE account_level=0 LIMIT 1 FOR UPDATE")
    if cur.fetchone():
        raise ValueError("已有平台管理员，不会修改或覆盖。")
    issue(cur, username, "平台管理员", 0, password_hash=encode_password(password))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("env", "admin"))
    parser.add_argument("--username", default="platform_admin")
    args = parser.parse_args()
    if args.operation == "env":
        try:
            configure(ROOT)
        except FileExistsError:
            parser.error(".env 已存在，未做修改。")
        print("已生成私有 .env。请妥善保管，勿上传。")
        return

    from dotenv import load_dotenv
    import pymysql
    load_dotenv(ROOT / ".env", override=False, interpolate=False)
    if demo_enabled() or os.getenv("INSPECTION_TEST_DB") or os.getenv("INSPECTION_NETWORK_TEST_DB"):
        parser.error("演示和测试环境由隔离工具初始化。")
    try:
        config = database_options()
        if config["database"] == "anquanjianguan" or config["database"].startswith("inspection_test_"):
            parser.error("请使用独立部署的新数据库。")
        print(f"将在 {config['host']}:{config['port']}/{config['database']} 创建首个管理员。")
        password = getpass("新管理员密码（12 至 128 个字符） ")
        if password != getpass("再次输入密码 "):
            parser.error("两次输入不一致。")
        with pymysql.connect(**config) as db, db.cursor() as cur:
            cur.execute("SELECT GET_LOCK(CONCAT('safety-admin-',LEFT(SHA2(DATABASE(),256),40)),5)")
            if cur.fetchone()[0] != 1:
                parser.error("另一安装进程正在运行。")
            create_admin(cur, args.username.strip(), password)
            db.commit()
    except ValueError as exc:
        parser.error(str(exc))
    except pymysql.MySQLError as exc:
        parser.error(f"管理员创建失败（{exc.args[0]}），请检查连接和表结构。")
    print("管理员已创建，可以在本机登录。")


if __name__ == "__main__":
    main()
