"""Windows workbench supervisor. Run via the current user's scheduled task."""
import argparse
import logging
from logging.handlers import RotatingFileHandler
import msvcrt
import os
from pathlib import Path
import socket
import subprocess
import time
import threading


ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime"
HOST = "127.0.0.1"
PORT = 18080


def setup_logging(name, port):
    handler = RotatingFileHandler(RUNTIME / f"{name}-{port}.log", maxBytes=2_000_000,
                                  backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(process)d %(levelname)s %(message)s")


def exclusive_socket(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((HOST, port))
        return sock
    except OSError:
        sock.close()
        raise


def serve(port):
    # Reserve the port before loading FastAPI or starting the inspection dispatcher.
    with exclusive_socket(port) as sock:
        setup_logging("site", port)
        if port == PORT:
            os.environ["SITE_GUARD_ACTIVE"] = "1"
            from backend.operations.guard_store import SafeErrors
            logging.getLogger().addHandler(SafeErrors(level=logging.ERROR))
        if port != PORT:
            os.environ["INSPECTION_WORKER"] = "0"
        import uvicorn
        config = uvicorn.Config("main:app", host=HOST, port=port, log_config=None,
                                access_log=False, use_colors=False)
        logging.info("Starting workbench on %s:%s", HOST, port)
        uvicorn.Server(config).run(sockets=[sock])


def supervise(port):
    with (RUNTIME / f"guard-{port}.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno == 13:
                return  # Another supervisor owns the lock, including across logins.
            raise
        setup_logging("guard", port)
        logging.info("Supervisor started for %s:%s", HOST, port)
        watchdog = None
        relaunch = False
        if port == PORT:
            try:
                from backend.operations.guard_monitor import Watchdog, launch_delay
                from backend.api.ai import open_hazard_db
                watchdog = Watchdog(port, open_hazard_db)
                threading.Thread(target=watchdog.run, name="system-guard", daemon=True).start()
            except Exception:
                logging.exception("Monitoring unavailable, retaining basic supervision")
        delay = 3
        occupied = False
        while True:
            try:
                # Do not stop or restart a listener that was already there. The
                # worker repeats the exclusive bind to cover concurrent starts.
                with exclusive_socket(port):
                    pass
            except OSError as exc:
                if not occupied:
                    logging.info("Port %s unavailable (%s); waiting without starting another service",
                                 port, exc.winerror)
                occupied = True
                time.sleep(3)
                continue
            occupied = False
            if watchdog and relaunch:
                try:
                    cooldown = launch_delay(int(time.time()),record=True)
                    if cooldown:
                        time.sleep(cooldown)
                        continue
                except Exception:
                    logging.exception("Guard storage unavailable, delaying restart")
                    time.sleep(60)
            started = time.monotonic()
            try:
                with (RUNTIME / f"startup-{port}.log").open("w", encoding="utf-8") as errors:
                    child = subprocess.Popen(
                        [str(ROOT / ".venv/Scripts/python.exe"), "-B", str(Path(__file__).resolve()),
                         "serve", "--port", str(port)], cwd=ROOT, stdin=subprocess.DEVNULL,
                        stdout=errors, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
                    logging.info("Started site launcher PID %d", child.pid)
                    if watchdog:
                        watchdog.attach(child)
                    code = child.wait()
                    errors.flush()
                    logging.warning("Site exited with code %s after %.1fs", code, time.monotonic() - started)
            except OSError:
                logging.exception("Could not launch the workbench")
            relaunch = True
            if time.monotonic() - started >= 60:
                delay = 3
            logging.info("Checking port again in %ss", delay)
            time.sleep(delay)
            delay = min(60, delay * 2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["watch", "serve"])
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    RUNTIME.mkdir(exist_ok=True)
    os.chdir(ROOT)
    if args.mode == "watch":
        supervise(args.port)
    else:
        serve(args.port)
