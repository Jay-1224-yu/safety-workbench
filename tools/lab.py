"""Disposable local MySQL for the walkthrough and integration tests. No production credentials."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from backend.platform.settings import ROOT

IMAGE = "mysql:8.4"


def docker(*args, data=None, env=None, timeout=60):
    proc = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=timeout,
                          env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        # Never print the process environment or the MySQL initialization log.
        msg = proc.stderr.decode("utf-8", errors="replace").strip().splitlines()
        detail = msg[-1][:250] if msg else f"exit {proc.returncode}"
        raise RuntimeError(f"Docker {args[0]} 执行失败。{detail}")
    return proc.stdout.decode("utf-8").strip()


def safe_environment():
    # Strip inherited live settings. Only the temporary database is configured below.
    for key in list(os.environ):
        if key.startswith(("SMS_", "SITE_GUARD_", "DASHSCOPE_", "DEEPSEEK_", "INSPECTION_",
                           "ALIBABA_CLOUD_", "ALIYUN_", "HAZARD_", "OPENAI_", "PNVS_", "SAFETY_")):
            os.environ.pop(key)
    os.environ.update(SMS_ENABLED="0", SMS_WORKER="0", SMS_RECEIVE_ENABLED="0",
                      INSPECTION_WORKER="0", DASHSCOPE_API_KEY="", DEEPSEEK_API_KEY="",
                      OPENVINO_TELEMETRY_DISABLED="1", PYTHONDONTWRITEBYTECODE="1")
    os.environ.pop("EQUIPMENT_MEDIA_ROOT", None)


@contextmanager
def docker_server(name, password):
    """Start a disposable, loopback-only MySQL container on a local engine."""
    if not shutil.which("docker"):
        raise RuntimeError("请先安装 Docker 并启动本地引擎。")
    endpoint = os.getenv("DOCKER_HOST") or docker("context", "inspect", "--format",
                                                 "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith(("npipe://", "unix://")):
        raise RuntimeError("隔离环境只接受本机 Docker 引擎。")
    suffix = name.rsplit("_", 1)[-1]
    env = dict(os.environ, MYSQL_DATABASE=name, MYSQL_USER="workbench_lab",
               MYSQL_PASSWORD=password, MYSQL_ROOT_PASSWORD=secrets.token_urlsafe(38))
    container = docker("run", "-d", "--rm", "--name", "safety-" + suffix, "--memory=896m",
                       "--cpus=1.5", "--tmpfs", "/var/lib/mysql:rw,size=480m",
                       "-p", "127.0.0.1::3306", "-e", "MYSQL_USER", "-e", "MYSQL_DATABASE",
                       "-e", "MYSQL_ROOT_PASSWORD", "-e", "MYSQL_PASSWORD", IMAGE,
                       "--innodb-buffer-pool-size=64M", "--skip-log-bin", "--mysqlx=OFF",
                       "--innodb-flush-log-at-trx-commit=2", env=env, timeout=300)
    if not re.fullmatch("[0-9a-f]{64}", container):
        raise RuntimeError("无法确认新建容器的标识。")
    try:
        address = docker("port", container, "3306/tcp")
        match = re.fullmatch(r"127\.0\.0\.1:(\d+)", address)
        if not match:
            raise RuntimeError("临时数据库没有使用本机回环端口。")
        yield int(match[1])
    finally:
        docker("stop", "--timeout", "8", container, timeout=30)


@contextmanager
def isolated(mode, mysql_home=None):
    """Always provision a new, empty database before running the application's own DDL."""
    if mode not in {"demo", "test", "check"}:
        raise ValueError("未知的隔离环境。")
    suffix = secrets.token_hex(6)
    name = f"inspection_test_{mode}_{suffix}"
    password = secrets.token_urlsafe(30)
    if mysql_home:
        from tools.portable_mysql import portable_server
        server = portable_server(mysql_home, name, password)
    else:
        server = docker_server(name, password)
    original = os.environ.copy()
    try:
        safe_environment()
        with server as db_port:
            os.environ.update(HAZARD_DB_NAME=name, HAZARD_DB_USER="workbench_lab",
                              HAZARD_DB_PASSWORD=password, HAZARD_DB_HOST="127.0.0.1",
                              HAZARD_DB_PORT=str(db_port), INSPECTION_TEST_DB=name)
            if mode == "demo":
                os.environ.update(SAFETY_DEMO="1", INSPECTION_WORKER="1", INSPECTION_CONCURRENCY="2")
            install_schema()
            yield name
    finally:
        os.environ.clear()
        os.environ.update(original)
    print("独立数据库已关闭。", flush=True)


def install_schema():
    import pymysql
    from backend.platform.settings import database_options
    from pymysql.constants import CLIENT
    name = os.environ["INSPECTION_TEST_DB"]
    deadline = time.monotonic() + 90
    print(f"正在准备独立 MySQL • {name}", flush=True)
    while True:
        try:
            with pymysql.connect(**database_options()) as db, db.cursor() as cur:
                cur.execute("SELECT DATABASE()")
                if cur.fetchone()[0] != name:
                    raise RuntimeError("拒绝初始化非预期数据库。")
                cur.execute("SHOW TABLES")
                if cur.fetchone():
                    raise RuntimeError("拒绝在非空数据库安装。")
                break
        except (pymysql.OperationalError, OSError) as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError("临时数据库未在 90 秒内就绪。") from exc
            time.sleep(1)
    # Multi-statements are limited to these two shipped files on a fresh lab schema.
    with pymysql.connect(**database_options(), client_flag=CLIENT.MULTI_STATEMENTS) as db, db.cursor() as cur:
        for filename in ("schema.sql", "seed.sql", "seed.sql"):
            cur.execute((ROOT / "sql" / filename).read_text(encoding="utf-8-sig"))
            while cur.nextset():
                pass
        db.commit()
        cur.execute("SHOW TABLES")
        count = len(cur.fetchall())
        cur.execute("SELECT COUNT(*) FROM inspection_config")
        if count != 45 or cur.fetchone()[0] != 1:
            raise RuntimeError("空库基线或初始化配置验证失败。")
    print("45 张表已验证，重复初始化基础配置未产生副本。", flush=True)


@contextmanager
def demo_app(port, mysql_home=None):
    with tempfile.TemporaryDirectory(prefix="workbench-demo-") as tmp, isolated("demo", mysql_home):
        os.environ.update(WORKBENCH_PORT=str(port), EQUIPMENT_MEDIA_ROOT=tmp, SAFETY_DEMO_ROOT=tmp)
        # Media paths are resolved when the application modules are first imported.
        from backend.demo.runtime import build_demo, isolate_network
        with isolate_network(int(os.environ["HAZARD_DB_PORT"])):
            yield build_demo(Path(tmp), port)


def run_demo(port, mysql_home=None):
    # Reserve the port before touching Docker. No browser, login startup or Windows tasks.
    if not 1024 <= port <= 65535 or port == 8000:
        raise ValueError("请使用 1024–65535 之间的独立端口，避开 8000。")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", port))
        import uvicorn
        with demo_app(port, mysql_home) as app:
            config = uvicorn.Config(app, host="127.0.0.1", port=port, proxy_headers=False,
                                    access_log=False, log_level="warning")
            print(f"本地演示 http://127.0.0.1:{port}/  ·  Ctrl+C 结束并清理", flush=True)
            uvicorn.Server(config).run(sockets=[listener])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("demo", "test", "check", "unit", "demo-check"))
    parser.add_argument("tests", nargs="*", help="可指定 unittest 模块、类或用例")
    parser.add_argument("--port", default=18081, type=int)
    parser.add_argument("--mysql-home", type=Path, help="Windows MySQL 8.4 ZIP 根目录，无需 Docker")
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.mode == "demo":
        run_demo(args.port, args.mysql_home)
        return
    if args.mode == "demo-check":
        with demo_app(args.port, args.mysql_home) as app:
            from tools.demo_check import verify
            verify(app, args.port)
        return

    def run_tests():
        # A new interpreter makes all module-level test guards see the isolated config.
        return subprocess.call([sys.executable, "-B", "-m", "tools.verify", *args.tests])
    if args.mode == "unit":
        safe_environment()
        raise SystemExit(run_tests())
    with isolated(args.mode, args.mysql_home):
        if args.mode == "test":
            raise SystemExit(run_tests())


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (ValueError, RuntimeError, OSError) as exc:
        sys.exit(str(exc))
