"""Run unittest with non-loopback traffic and real SMS / model keys disabled."""
import os
import sys
import unittest
from pathlib import Path


def offline(event, args):
    if event == "socket.connect":
        target = args[1]
        if not isinstance(target, tuple) or target[0] not in {"127.0.0.1", "::1"}:
            raise PermissionError("外部网络未启用。")
        if target[1] in {3306, 8000, 11434}:
            raise PermissionError("禁止访问业务端口。")
    if event == "socket.getaddrinfo" and args[0] not in (None, "::1", "localhost", "127.0.0.1"):
        raise PermissionError("离线测试禁止外部域名解析。")


def main():
    if os.getenv("INSPECTION_TEST_DB"):
        from backend.platform.settings import database_options
        conf = database_options()
        if conf["host"] != "127.0.0.1" or conf["port"] == 3306:
            raise RuntimeError("测试请使用独立的 MySQL 服务。")
    sys.addaudithook(offline)
    Path(".verification").mkdir(exist_ok=True)
    loader = unittest.defaultTestLoader
    tests = (loader.loadTestsFromNames(sys.argv[1:]) if sys.argv[1:]
             else loader.discover("tests", top_level_dir="."))
    result = unittest.TextTestRunner(verbosity=1).run(tests)
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
