"""Deployment configuration. No implicit Windows or shared MySQL credentials."""
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEST_NAME = re.compile(r"inspection_test_[a-z0-9_]{1,48}")


def demo_enabled():
    return os.getenv("SAFETY_DEMO") == "1"


def port(name, default):
    raw = os.getenv(name, str(default))
    if not raw.isdecimal() or len(raw) > 5 or not 1 <= int(raw) <= 65535:
        raise ValueError(f"{name} 需要 1 到 65535 之间的端口号。")
    return int(raw)


def database_options():
    user = os.getenv("HAZARD_DB_USER", "").strip()
    password = os.getenv("HAZARD_DB_PASSWORD", "")
    host = os.getenv("HAZARD_DB_HOST", "127.0.0.1").strip()
    name = os.getenv("HAZARD_DB_NAME", "safety_workbench")
    test_db = os.getenv("INSPECTION_TEST_DB") or os.getenv("INSPECTION_NETWORK_TEST_DB")
    if test_db and (not TEST_NAME.fullmatch(test_db) or name != test_db):
        raise ValueError("独立测试库名无效或与 HAZARD_DB_NAME 不一致。")
    if demo_enabled() and (not name.startswith("inspection_test_demo_") or not TEST_NAME.fullmatch(name)
                           or host != "127.0.0.1" or not test_db):
        raise ValueError("演示仅允许连接本机专用临时库。")
    if not host or not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", name):
        raise ValueError("请检查数据库地址和数据库名。")
    if not user or not password:
        raise ValueError("请配置独立的 MySQL 用户和密码。")
    return dict(host=host, port=port("HAZARD_DB_PORT", 13306), database=name, user=user,
                password=password, charset="utf8mb4", autocommit=False,
                # Business deadlines are Beijing wall-clock times. UTC_TIMESTAMP is still used for schedules.
                init_command="SET SESSION time_zone = '+08:00'",
                connect_timeout=5, read_timeout=15, write_timeout=15)
