"""Optional Windows lab. Use only explicitly selected, unmodified MySQL 8.4 ZIP binaries."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
import time


@contextmanager
def portable_server(home, name, password):
    """Yield a loopback port. Never register services, reuse data dirs, or read machine defaults."""
    if os.name != "nt":
        raise ValueError("便携模式仅用于 Windows 版 MySQL 8.4。")
    if not re.fullmatch("inspection_test_(?:demo|check|test)_[0-9a-f]{12}", name):
        raise ValueError("无效的临时库名。")
    binary = Path(home).resolve() / "bin" / "mysqld.exe"
    if not binary.is_file():
        raise ValueError("请指定 MySQL 8.4 ZIP 解压后的根目录（内含 bin/mysqld.exe）。")
    flags = subprocess.CREATE_NO_WINDOW
    version = subprocess.run([str(binary), "--no-defaults", "--version"], capture_output=True,
                             creationflags=flags, timeout=20, check=True)
    if not re.search(rb"\bVer 8\.4\.", version.stdout):
        raise ValueError("本地测试需要 MySQL 8.4。")
    with tempfile.TemporaryDirectory(prefix="safety-lab-db-") as folder:
        root = Path(folder).resolve()
        if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith("safety-lab-db-"):
            raise RuntimeError("临时数据库目录校验失败。")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        data = root / "data"
        init = root / "setup.sql"
        admin = secrets.token_urlsafe(36)
        commands = [
            f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{admin}';",
            f"CREATE DATABASE {name} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;",
            f"CREATE USER 'workbench_lab'@'127.0.0.1' IDENTIFIED BY '{password}';",
            f"GRANT ALL ON {name}.* TO 'workbench_lab'@'127.0.0.1';",
        ]
        init.write_text("\n".join(commands)+"\n", encoding="ascii")
        options = [str(binary), "--no-defaults", "--console", f"--basedir={binary.parents[1]}",
                   f"--datadir={data}", f"--tmpdir={root}", "--mysqlx=OFF", "--bind-address=127.0.0.1",
                   f"--port={port}", "--skip-log-bin", "--local-infile=OFF", "--innodb-buffer-pool-size=64M",
                   "--innodb-flush-log-at-trx-commit=2", "--innodb-redo-log-capacity=32M",
                   "--default-time-zone=+08:00", "--secure-file-priv=NULL"]
        with (root / "startup.log").open("wb") as log:
            def startup(args, **kw):
                return subprocess.Popen(args, cwd=root, stdout=log, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, creationflags=flags, **kw)
            with startup([*options, "--initialize"]) as initialize:
                try:
                    code = initialize.wait(timeout=100)
                except subprocess.TimeoutExpired:
                    initialize.kill()
                    raise RuntimeError("便携 MySQL 初始化超时。") from None
                if code:
                    raise RuntimeError("便携 MySQL 初始化失败，请检查 ZIP 版本和本地运行库。")
            process = startup([*options, f"--init-file={init}"])
            try:
                import pymysql
                deadline = time.monotonic() + 65
                while True:
                    if process.poll() is not None:
                        raise RuntimeError("便携 MySQL 未能启动。请检查 ZIP 版本与可用端口。")
                    try:
                        with pymysql.connect(host="127.0.0.1", port=port, user="workbench_lab",
                                             password=password, database=name, connect_timeout=2):
                            break
                    except (pymysql.OperationalError, OSError):
                        if time.monotonic() >= deadline:
                            raise RuntimeError("便携 MySQL 连接超时。") from None
                        time.sleep(.35)
                init.unlink()
                yield port
            finally:
                if process.poll() is None:
                    try:
                        import pymysql
                        with pymysql.connect(host="127.0.0.1", port=port, user="root", password=admin,
                                             connect_timeout=2, read_timeout=5) as db, db.cursor() as cur:
                            cur.execute("SHUTDOWN")
                        process.wait(timeout=15)
                    except (pymysql.MySQLError, OSError, subprocess.TimeoutExpired):
                        # Only the private subprocess spawned above, never a named service.
                        if process.poll() is None:
                            process.terminate()
                process.wait(timeout=15)
