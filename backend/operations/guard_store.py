"""Local operational state. The supervisor must remain usable when MySQL is down."""

import json
import logging
import os
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from backend.platform.ai_models import ModelId, DEEPSEEK_MODEL

ZONE = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[2]
_isolated = tempfile.TemporaryDirectory(prefix="inspection_guard_") if os.getenv("INSPECTION_TEST_DB") else None
PATH = (Path(_isolated.name) if _isolated else ROOT / ".runtime") / "guardian.sqlite3"
DAY = 86400
NAMES = {
    "web": "平台服务",
    "mysql": "MySQL 数据库",
    "model": "模型调用",
    "queue": "巡检队列",
    "camera": "摄像头与设备",
    "sms": "短信服务",
    "schedule": "定时调度",
    "cpu": "CPU",
    "memory": "内存",
    "disk": "磁盘",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS checks (
 key TEXT PRIMARY KEY, state TEXT, detail TEXT, streak INTEGER, at INTEGER);
CREATE TABLE IF NOT EXISTS incidents (
 id INTEGER PRIMARY KEY, key TEXT, opened INTEGER, closed INTEGER, acknowledged INTEGER,
 detail TEXT, diagnosis TEXT, model TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS incident_open ON incidents(key) WHERE closed IS NULL;
CREATE TABLE IF NOT EXISTS journal (
 id INTEGER PRIMARY KEY, at INTEGER, kind TEXT, message TEXT, actor INTEGER);
CREATE INDEX IF NOT EXISTS journal_time ON journal(at);
CREATE TABLE IF NOT EXISTS samples (
 at INTEGER PRIMARY KEY, cpu REAL, memory REAL, disk REAL, free REAL, web INTEGER, db INTEGER, backlog INTEGER);
CREATE TABLE IF NOT EXISTS vision (
 minute INTEGER, model TEXT, result TEXT, n INTEGER, PRIMARY KEY(minute,model,result));
CREATE TABLE IF NOT EXISTS calls (
 id INTEGER PRIMARY KEY, at INTEGER, model TEXT, purpose TEXT, reserve INTEGER, status TEXT, tokens INTEGER);
CREATE TABLE IF NOT EXISTS reports (
 day TEXT PRIMARY KEY, content TEXT, analysis TEXT);
CREATE TABLE IF NOT EXISTS guard_conversations (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 owner_id INTEGER NOT NULL,
 title TEXT NOT NULL,
 created_at INTEGER NOT NULL,
 updated_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS guard_conversations_owner_time
 ON guard_conversations(owner_id,updated_at DESC,id DESC);
CREATE TABLE IF NOT EXISTS guard_messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 conversation_id INTEGER NOT NULL,
 owner_id INTEGER NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('user','assistant')),
 content TEXT NOT NULL,
 question TEXT,
 days INTEGER,
 incident INTEGER,
 evidence_json TEXT,
 created_at INTEGER NOT NULL,
 FOREIGN KEY(conversation_id) REFERENCES guard_conversations(id));
CREATE INDEX IF NOT EXISTS guard_messages_conversation_time
 ON guard_messages(conversation_id,created_at,id);
"""


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(default=0, ge=0)
    interval: int = Field(default=30, ge=15, le=300)
    threshold: int = Field(default=3, ge=1, le=10)
    restarts: int = Field(default=3, ge=1, le=5)
    restart_hung: bool = True
    throttle: bool = True
    cpu: int = Field(default=90, ge=50, le=100)
    memory: int = Field(default=85, ge=50, le=100)
    disk: int = Field(default=10, ge=2, le=40)
    backlog: int = Field(default=100, ge=1, le=50000)
    minutes: int = Field(default=30, ge=5, le=1440)
    model: ModelId = DEEPSEEK_MODEL
    auto_ai: bool = False
    daily_ai: bool = False
    daily_limit: int = Field(default=10, ge=0, le=100)
    budget_fen: int = Field(default=100, ge=0, le=10000)
    per_call_fen: int = Field(default=10, ge=1, le=10000)
    sms: bool = False
    sms_template: str = Field(default="", pattern=r"^(SMS_[0-9]{1,24})?$")


@contextmanager
def store(write=False):
    PATH.parent.mkdir(exist_ok=True)
    db = sqlite3.connect(PATH, timeout=3)
    db.row_factory = sqlite3.Row
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        db.executescript(SCHEMA)
        if version == 0:
            db.execute("PRAGMA user_version=1")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    finally:
        db.close()


def get(db, key, default=None):
    row = db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))


def policy(db):
    return Policy(**get(db, "policy", {}))


def log(db, kind, message, actor=None, now=None):
    db.execute(
        "INSERT INTO journal(at,kind,message,actor) VALUES(?,?,?,?)",
        (int(time.time()) if now is None else now, kind, message, actor),
    )


def rows(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def midnight(now):
    return int(datetime.fromtimestamp(now, ZONE).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def day_label(ts):
    return datetime.fromtimestamp(ts, ZONE).date().isoformat()


def usage(db, now):
    return dict(
        db.execute(
            "SELECT COUNT(*) calls,COUNT(CASE WHEN status='failed' THEN 1 END) failed,"
            "COALESCE(SUM(reserve),0) reserved,"
            "COALESCE(SUM(tokens),0) tokens FROM calls WHERE at>=?",
            (midnight(now),),
        ).fetchone()
    )


def stats(db, start, end):
    span = (start, end)
    data = dict(
        db.execute(
            "SELECT COUNT(*) samples, MIN(at) first, MAX(at) last, MAX(cpu) peak_cpu, MAX(memory) peak_memory,"
            "MIN(disk) min_disk, MAX(backlog) max_backlog, SUM(web=0) web_failures, SUM(db=0) db_failures "
            "FROM samples WHERE at>=? AND at<?",
            span,
        ).fetchone()
    )
    data.update(start=start, end=end)
    data["alerts"] = rows(
        db, "SELECT key,COUNT(*) n FROM incidents WHERE opened>=? AND opened<? GROUP BY key", span
    )
    data["recoveries"] = db.execute(
        "SELECT COUNT(*) FROM incidents WHERE closed>=? AND closed<?", span
    ).fetchone()[0]
    data["vision"] = rows(
        db, "SELECT model,result,SUM(n) n FROM vision WHERE minute>=? AND minute<? GROUP BY model,result", span
    )
    data["restarts"] = db.execute(
        "SELECT COUNT(*) FROM journal WHERE kind='restart' AND at>=? AND at<?", span
    ).fetchone()[0]
    data["ai_calls"], data["ai_failed"] = db.execute(
        "SELECT COUNT(*), COUNT(CASE WHEN status='failed' THEN 1 END) FROM calls WHERE at>=? AND at<?", span
    ).fetchone()
    samples = rows(db, "SELECT at,free FROM samples WHERE at>=? AND at<? AND free IS NOT NULL ORDER BY at", span)
    data["events"] = rows(
        db,
        "SELECT at,kind,message FROM journal WHERE at>=? AND at<? "
        "AND kind IN ('restart','recovery','alert','error','action') ORDER BY at DESC,id DESC LIMIT 16",
        span,
    )
    data["disk_days"] = None
    if samples and samples[-1]["at"] - samples[0]["at"] >= DAY:
        used = samples[0]["free"] - samples[-1]["free"]
        if used > 0:
            data["disk_days"] = round(
                samples[-1]["free"] / used * (samples[-1]["at"] - samples[0]["at"]) / DAY, 1
            )
    return data


class SafeErrors(logging.Handler):
    """Keep only fixed operational categories. Never persist exception messages or parameters."""

    def emit(self, record):
        if record.levelno < logging.ERROR:
            return
        label = {
            "inspection_tasks": "巡检调度或任务处理",
            "sms_service": "短信通道",
            "uvicorn.error": "工作台请求",
            "inspection_schedule": "定时巡检",
            "remediation": "复核服务",
            "ai": "模型服务",
        }.get(record.name, "平台运行")
        try:
            now = int(time.time())
            with store(True) as db:
                if now - get(db, "error_" + label, 0) >= 60:
                    log(db, "error", label + "异常，请核对本机服务日志")
                    put(db, "error_" + label, now)
        except Exception:
            pass


def record_vision(model, result):
    # Only the actual site child publishes aggregate counters. Never record prompts or files.
    if os.environ.get("SITE_GUARD_ACTIVE") != "1":
        return
    try:
        with store(True) as db:
            db.execute(
                "INSERT INTO vision VALUES(?,?,?,1) ON CONFLICT(minute,model,result) DO UPDATE SET n=n+1",
                (int(time.time()) // 60 * 60, model, result),
            )
    except (OSError, sqlite3.Error):
        pass


def parallelism(limit):
    if os.environ.get("SITE_GUARD_ACTIVE") == "1":
        try:
            with store() as db:
                if get(db, "slow_until", 0) > time.time() and policy(db).throttle:
                    return 1
        except (OSError, sqlite3.Error):
            pass
    return limit


def save_sample(checks, metrics, now, cfg):
    """Only scheduled observations advance streaks. Unknown readings never close incidents."""
    opened = []
    report = None
    with store(True) as db:
        if cfg.revision != policy(db).revision:
            return [], None
        prior = get(db, "sample_at", 0)
        if prior and now - prior < cfg.interval - 1:
            return [], None
        put(db, "sample_at", now)
        db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?,?,?)", (now, *metrics))
        for key, (state, detail) in checks.items():
            prev = db.execute("SELECT streak,at FROM checks WHERE key=?", (key,)).fetchone()
            streak = (prev[0] if prev and now - prev[1] < cfg.interval * 3 else 0) + 1 if state == "bad" else 0
            db.execute("INSERT OR REPLACE INTO checks VALUES(?,?,?,?,?)", (key, state, detail, streak, now))
            if streak >= cfg.threshold:
                cur = db.execute(
                    "INSERT OR IGNORE INTO incidents(key,opened,detail) VALUES(?,?,?)", (key, now, detail)
                )
                if cur.rowcount:
                    opened.append(cur.lastrowid)
                    log(db, "alert", NAMES[key] + " · " + detail, now=now)
                else:
                    db.execute("UPDATE incidents SET detail=? WHERE key=? AND closed IS NULL", (detail, key))
            elif state == "ok":
                if db.execute(
                    "UPDATE incidents SET closed=? WHERE key=? AND closed IS NULL", (now, key)
                ).rowcount:
                    log(db, "recovery", NAMES[key] + "已恢复", now=now)
        limited = cfg.throttle and any(
            r[0] in ("cpu", "memory", "model")
            for r in db.execute("SELECT key FROM checks WHERE streak>=?", (cfg.threshold,))
        )
        if limited != bool(get(db, "slow_until", 0) > now):
            log(db, "action", "新巡检并发已临时降为 1" if limited else "已恢复原巡检并发", now=now)
        put(db, "slow_until", now + cfg.interval * 2 + 30 if limited else 0)
        today = midnight(now)
        if prior and prior < today:
            # Generate the last observed day even after the machine was offline.
            start = midnight(prior)
            day = day_label(start)
            data = stats(db, start, start + DAY)
            if db.execute(
                "INSERT OR IGNORE INTO reports(day,content) VALUES(?,?)", (day, json.dumps(data))
            ).rowcount:
                report = day
                log(db, "report", day + " 运维日报已生成", now=now)
        if get(db, "cleanup", 0) < today:
            for table, col, days in (
                ("samples", "at", 9),
                ("vision", "minute", 9),
                ("journal", "at", 90),
                ("incidents", "closed", 90),
                ("calls", "at", 90),
            ):
                db.execute(f"DELETE FROM {table} WHERE {col}<?", (now - days * DAY,))
            db.execute("DELETE FROM reports WHERE day<?", (day_label(now - 90 * DAY),))
            put(db, "cleanup", now)
    return opened, report
