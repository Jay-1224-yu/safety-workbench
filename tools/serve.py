"""Launch a configured workbench on loopback without installing a scheduled task."""
import argparse
import os

from backend.platform.settings import ROOT, database_options, demo_enabled, port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只检查环境和表结构")
    args = parser.parse_args()
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False, interpolate=False)
    if demo_enabled() or os.getenv("INSPECTION_TEST_DB") or os.getenv("INSPECTION_NETWORK_TEST_DB"):
        parser.error("测试和演示请使用 python -m tools.lab。")
    try:
        settings = database_options()
        listen = port("WORKBENCH_PORT", 18080)
    except ValueError as exc:
        parser.error(str(exc))
    import pymysql
    try:
        with pymysql.connect(**settings) as db, db.cursor() as cur:
            cur.execute("SELECT activation_expires FROM workflow_user LIMIT 0")
            cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE()")
            count = cur.fetchone()[0]
            if count < 45:
                parser.error("数据库结构不完整，请检查 sql/schema.sql。")
    except pymysql.MySQLError as exc:
        parser.error(f"数据库连接或结构检查失败（{exc.args[0]}），请核对 .env 和安装步骤。")
    if args.check:
        print(f"MySQL 连接正常，当前库有 {count} 张表。")
        return
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=listen, proxy_headers=False)


if __name__ == "__main__":
    main()
