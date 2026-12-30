"""Sampling runs in the independent Windows supervisor, never in a request handler."""

import http.client
import logging
import re
import shutil
import threading
import time
from uuid import uuid4

import psutil
import pymysql
from fastapi import HTTPException

import backend.operations.guard_store as g


def web_alive(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        conn.request("GET", "/workbench")
        response = conn.getresponse()
        return response.status == 200 and b"/web/app.js" in response.read(16384)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def state(bad, detail):
    return ("bad" if bad else "ok", detail)


def business_metrics(connect, cfg):
    # Read aggregate counters only. Do not fetch camera URLs, frames, project files or raw errors.
    with connect() as db, db.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute("START TRANSACTION READ ONLY")
        cur.execute(
            "SELECT COUNT(*) running,COALESCE(SUM(total_count-success_count-fail_count),0) remaining,"
            "COUNT(CASE WHEN start_time < NOW()-INTERVAL %s MINUTE THEN 1 END) slow "
            "FROM task WHERE task_type='AI巡检' AND status=1 AND deleted_at IS NULL",
            (cfg.minutes,),
        )
        tasks = cur.fetchone()
        cur.execute(
            "SELECT COUNT(*) due FROM inspection_schedule s WHERE enabled=1 AND "
            "next_run_at<UTC_TIMESTAMP()-INTERVAL 5 MINUTE AND NOT EXISTS "
            "(SELECT 1 FROM task t WHERE t.task_id=s.last_task_id AND t.status IN (0,1))"
        )
        due = cur.fetchone()["due"]
        cur.execute(
            "SELECT COUNT(*) total,COUNT(CASE WHEN equipment_status='离线' THEN 1 END) offline "
            "FROM equipment WHERE TRIM(equipment_id)<>''"
        )
        devices = cur.fetchone()
        cur.execute(
            "SELECT COUNT(*) n FROM task_detail WHERE status=3 AND end_time>NOW()-INTERVAL 15 MINUTE "
            "AND LOCATE('摄像头',error_message)>0"
        )
        camera = cur.fetchone()["n"]
        cur.execute(
            "SELECT COUNT(CASE WHEN state IN ('failed','unknown') AND created_at>NOW()-INTERVAL 15 MINUTE "
            "THEN 1 END) failed, COUNT(CASE WHEN state='sending' THEN 1 END) sending,"
            "COUNT(CASE WHEN state='pending' AND ready_at<NOW()-INTERVAL 5 MINUTE THEN 1 END) pending "
            "FROM sms_outbox WHERE state IN ('failed','unknown','pending','sending')"
        )
        sms = cur.fetchone()
        db.rollback()
    left = int(tasks["remaining"])
    return (
        {
            "queue": state(
                tasks["slow"] or left >= cfg.backlog,
                f"{tasks['running']} 个批次执行中，{left} 台待完成，{tasks['slow']} 个批次超过 {cfg.minutes} 分钟",
            ),
            "camera": state(
                devices["offline"] or camera,
                f"{devices['total']} 条设备登记，{devices['offline']} 条离线，近 15 分钟抓帧错误 {camera} 次",
            ),
            "sms": state(
                sms["failed"] or sms["pending"],
                f"近 15 分钟失败或待核对 {sms['failed']} 条，积压 {sms['pending']} 条",
            ),
            "schedule": state(due, f"{due} 个计划逾期超过 5 分钟"),
        },
        left,
        not tasks["running"] and not sms["sending"],
    )


def collect(port, connect, cfg, now):
    checks = {}
    started = time.monotonic()
    up = web_alive(port)
    checks["web"] = state(
        not up, f"工作台响应 {round((time.monotonic() - started) * 1000)} ms" if up else "本机工作台无法响应"
    )
    cpu = psutil.cpu_percent(interval=0.2)
    memory = psutil.virtual_memory().percent
    volume = shutil.disk_usage(g.ROOT)
    disk = round(100 * volume.free / volume.total, 1)
    free = round(volume.free / 2**30, 2)
    checks.update(
        cpu=state(cpu >= cfg.cpu, f"使用率 {cpu}%"),
        memory=state(memory >= cfg.memory, f"使用率 {memory}%"),
        disk=state(disk <= cfg.disk, f"剩余 {free} GB · {disk}%"),
    )
    started = time.monotonic()
    idle, backlog = False, None
    try:
        business, backlog, idle = business_metrics(connect, cfg)
        checks.update(business)
        checks["mysql"] = state(False, f"只读查询 {round((time.monotonic() - started) * 1000)} ms")
        connected = 1
    except Exception as exc:
        connected = 0
        checks["mysql"] = state(True, "连接或只读查询失败 · " + type(exc).__name__)
        for k in ("sms", "queue", "camera", "schedule"):
            checks[k] = ("unknown", "等待数据库恢复")
    with g.store() as db:
        results = dict(
            db.execute("SELECT result,SUM(n) FROM vision WHERE minute>=? GROUP BY result", (now - 900,))
        )
    n = sum(results.values())
    failed = n - results.get("ok", 0)
    checks["model"] = (
        state(failed > 0, f"近 15 分钟 {n} 次请求，失败 {failed} 次，限流 {results.get('limit', 0)} 次")
        if n
        else ("unknown", "近 15 分钟无模型请求")
    )
    return checks, (cpu, memory, disk, free, int(up), connected, backlog), idle


def alert_sms(ids, connect):
    import backend.sms.sms_settings as sms_settings
    import backend.sms.sms_aliyun as sms_aliyun

    with g.store() as db:
        cfg = g.policy(db)
        owner = g.get(db, "sms_owner")
        if not cfg.sms or not owner:
            return
    sms_settings.load()
    profile = sms_settings.current()
    if profile.pnvs or not profile.authorized or not profile.sign:
        raise ValueError()
    with connect() as db, db.cursor() as cur:
        cur.execute("SELECT phone FROM workflow_user WHERE id=%s AND account_level=0 AND enabled=1", (owner,))
        row = cur.fetchone()
    if not row or not re.fullmatch(r"1\d{10}", row[0] or ""):
        raise ValueError()
    now = int(time.time())
    with g.store(True) as db:
        if g.policy(db).revision != cfg.revision:
            return
        if now - g.get(db, "last_sms", 0) < 600:
            g.log(db, "sms", "10 分钟内已有告警短信，新增异常仅在站内展示")
            return
        g.put(db, "last_sms", now)
        g.log(db, "sms", "告警短信已登记，接收人为启用策略的管理员")
    from backend.sms.sms_service import require_live
    require_live()
    code, biz = sms_aliyun.send(
        row[0], cfg.sms_template, {"count": str(len(ids))}, "guard" + uuid4().hex, profile=profile
    )
    with g.store(True) as db:
        g.log(db, "sms", "告警短信已受理" if code == "OK" and biz else "告警短信未确认受理，不自动重发")


def handle_events(ids, report, connect):
    from backend.operations.guard_service import advise, Question

    with g.store() as db:
        cfg = g.policy(db)
    if ids and cfg.sms:
        try:
            alert_sms(ids, connect)
        except Exception:
            with g.store(True) as db:
                g.log(db, "sms", "告警短信发送失败或结果未知，请检查配置和回执，不自动重发")
    analyses = []
    if cfg.auto_ai:
        analyses.extend(
            (Question(question="请分析指定告警，说明依据和安全处置建议。", incident=i), None) for i in ids
        )
    if report and cfg.daily_ai:
        analyses.append((Question(question="根据指定日期的监测统计撰写运维日报，标明数据覆盖范围。"), report))
    for body, day in analyses:
        try:
            advise(body, report=day)
        except HTTPException as exc:
            # 模型调用异常已经由 advise 记录，避免用重复的通用提示掩盖原因。
            if exc.status_code != 502:
                with g.store(True) as db:
                    g.log(db, "ai", f"自动分析未提交 · {exc.detail}")
        except Exception:
            with g.store(True) as db:
                g.log(db, "ai", "自动分析未完成，请检查调用额度及模型配置。可在工作台手动分析。")


class Watchdog:
    def __init__(self, port, connect):
        self.port = port
        self.connect = connect
        self.started = int(time.time())
        self.child = None
        self.lock = threading.Lock()

    def attach(self, child):
        with self.lock:
            self.child = child
            self.launched = time.time()

    def stop_hung(self, child):
        # Only terminate the exact server launched here, including the Windows venv redirector.
        with self.lock:
            if (
                not child
                or child is not self.child
                or child.poll() is not None
                or time.time() - self.launched < 60
            ):
                return
            proc = psutil.Process(child.pid)
            candidates = proc.children() or [proc]
            for target in candidates:
                try:
                    args = target.cmdline()
                except (psutil.Error, OSError):
                    continue
                if (
                    len(args) < 3
                    or args[-3:] != ["serve", "--port", str(self.port)]
                    or str(g.ROOT / "site_guard.py") not in args
                ):
                    continue
                if child.poll() is None and not web_alive(self.port):
                    with g.store(True) as db:
                        if not g.policy(db).restart_hung:
                            return
                        g.log(db, "action", "平台持续无响应，已请求重启本次托管的空闲服务")
                    target.terminate()
                return

    def tick(self, cfg, now):
        child = self.child
        checks, metrics, idle = collect(self.port, self.connect, cfg, now)
        ids, report = g.save_sample(checks, metrics, now, cfg)
        if ids or report:
            threading.Thread(target=handle_events, args=(ids, report, self.connect), daemon=True).start()
        if cfg.restart_hung and not metrics[4] and idle:
            with g.store() as db:
                row = db.execute("SELECT streak FROM checks WHERE key='web'").fetchone()
            if row and row[0] >= cfg.threshold:
                self.stop_hung(child)

    def run(self):
        initialized = False
        time.sleep(10)
        while True:
            delay = 30
            try:
                if not initialized:
                    with g.store(True) as db:
                        g.put(db, "started", self.started)
                        g.log(db, "guard", "系统守护已启动")
                    initialized = True
                with g.store() as db:
                    cfg = g.policy(db)
                delay = cfg.interval
                self.tick(cfg, int(time.time()))
            except Exception as exc:
                logging.error("Guard sample failed: %s", type(exc).__name__)
            time.sleep(delay)


def launch_delay(now, record=False):
    """Bound relaunches across process restarts. Never apply this to the initial launch."""
    with g.store(True) as db:
        recent = [t for t in g.get(db, "restarts", []) if now - 600 < t <= now]
        if len(recent) >= g.policy(db).restarts:
            if not g.get(db, "cooldown", False):
                g.log(db, "guard", "10 分钟重启次数已达上限，进入冷却期", now=now)
                g.put(db, "cooldown", True)
            return max(1, recent[0] + 600 - now)
        if record:
            g.put(db, "cooldown", False)
            g.put(db, "restarts", recent + [now])
            g.log(db, "restart", "守护进程重新启动平台服务", now=now)
        return 0
