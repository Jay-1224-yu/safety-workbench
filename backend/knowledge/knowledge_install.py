"""安装随项目交付的核对摘录。默认只预检，页面上传的资料不在安装范围内。"""

import argparse
import os
from hashlib import sha256
from pathlib import Path
import re
from urllib.parse import urlsplit

import pymysql

from backend.knowledge.knowledge import Document, prepare_document, store_document


DATA_DIR = Path(os.getenv("WORKBENCH_STANDARDS") or Path(__file__).resolve().parents[2] / "knowledge_data")
ROOT = DATA_DIR / "supplements"
MANIFEST = "9be4015e7805121446075f0dc5e4cb0219b0ba8efa811c7ca5bd50980c0adc7c"


def verified_supplements(categories):
    manifest = (ROOT / "SHA256SUMS").read_bytes().replace(b"\r\n", b"\n")
    if sha256(manifest).hexdigest() != MANIFEST:
        raise ValueError("补充资料清单有变更，请先复核。")
    entries = []
    for line in manifest.decode("utf-8").splitlines():
        digest, name = line.split("  ")
        raw = (ROOT / name).read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError(f"{name} 与核对记录不符。")
        if not name.endswith(".json"):
            continue
        doc = Document.model_validate_json(raw)
        origin = urlsplit(doc.source_url)
        if (not doc.verified or doc.kind in {"case", "checklist"} or origin.scheme != "https"
                or not (origin.hostname or "").endswith(".gov.cn")):
            raise ValueError(f"{name} 缺少已核对的官方出处。")
        clauses, fingerprint = prepare_document(doc, categories)
        entries.append((doc, fingerprint, len(clauses)))
    return entries


def install(cur, categories, *, apply=False):
    result = {"新增": 0, "新增条文": 0, "已存在": 0, "待安装": 0}
    for doc, fingerprint, count in verified_supplements(categories):
        cur.execute("SELECT id FROM knowledge_document WHERE import_sha256=%s", (fingerprint,))
        if cur.fetchone():
            result["已存在"] += 1
            continue
        if not apply:
            result["待安装"] += 1
            continue
        # 0 表示系统预置，不以某个人的身份确认核验。
        entry = store_document(cur, doc, 0, categories)
        if entry["clause_count"] != count:
            raise RuntimeError("预检与安装的条文数量不一致。")
        result["新增"] += 1
        result["新增条文"] += count
    return result


def main():
    import backend.api.ai as ai

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="在空闲时以单个事务安装已核对的摘录")
    parser.add_argument("--database", required=True, help="明确指定本次目标库")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", args.database):
        parser.error("无法确认目标库。")
    with ai.open_hazard_db() as db, db.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute("SELECT DATABASE() db")
        if cur.fetchone()["db"] != args.database:
            parser.error("连接与指定的数据库不一致。")
        cur.execute("START TRANSACTION" if args.apply else "START TRANSACTION READ ONLY")
        if args.apply:
            cur.execute("SELECT EXISTS(SELECT 1 FROM task WHERE status=1) OR EXISTS("
                        "SELECT 1 FROM inspection_schedule WHERE enabled=1 AND "
                        "next_run_at<=UTC_TIMESTAMP(3)+INTERVAL 2 MINUTE) busy")
            if cur.fetchone()["busy"]:
                parser.error("有巡检正在执行或即将启动，请在空闲时安装。")
        result = install(cur, ai.CATEGORIES, apply=args.apply)
        db.commit()
        print(args.database, "安装" if args.apply else "预检", result)


if __name__ == "__main__":
    main()
