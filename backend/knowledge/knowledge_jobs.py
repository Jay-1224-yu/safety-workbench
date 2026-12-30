"""按账号保存可恢复的文件分片和分页解析结果。只有显式的资料提交才会入库。"""
import json
import logging
import os
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from uuid import uuid4

import pymysql
from fastapi import Depends, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from backend.knowledge.knowledge_files import PdfReader, docx_text, page_text, scan_pdf
from backend.knowledge.knowledge_sections import MAX_TEXT, SplitRequest, split_source

CHUNK = 1024 * 1024
LIMITS = {".pdf": 128 * CHUNK, ".docx": 128 * CHUNK, ".json": 8 * CHUNK}
MAX_PAGES = 5000
COLUMNS = ("id,filename,extension,file_size,received,state,first_page,last_page,total_pages,"
           "processed,error_message,updated_at")
log = logging.getLogger(__name__)


class FileInfo(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=1, le=128 * CHUNK)
    digest: str = Field(pattern="^[0-9a-f]{64}$")


class PageRange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first: int = Field(default=1, ge=1, le=MAX_PAGES)
    last: int | None = Field(default=None, ge=1, le=MAX_PAGES)


def owned(cur, key, uid, lock=False):
    cur.execute(f"SELECT {COLUMNS} FROM knowledge_upload WHERE id=%s AND owner_id=%s" +
                (" FOR UPDATE" if lock else ""), (key, uid))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "任务不存在或已过期，请重新选择文件。")
    return row


@contextmanager
def cursor(connect):
    with connect() as db, db.cursor(pymysql.cursors.DictCursor) as cur:
        yield cur
        db.commit()


def restore(connect, job, path):
    digest = sha256()
    with path.open("wb") as out, connect() as db, db.cursor(pymysql.cursors.SSCursor) as cur:
        cur.execute("SELECT offset_bytes,data FROM knowledge_upload_chunk WHERE upload_id=%s ORDER BY offset_bytes",
                    (job["id"],))
        for offset, data in cur:
            if out.tell() != offset:
                raise ValueError("文件分片不连续，请移除任务后重新上传。")
            out.write(data)
            digest.update(data)
        if out.tell() != job["file_size"] or digest.hexdigest() != job["file_sha256"]:
            raise ValueError("文件完整性校验失败，请移除任务后重新上传。")


def batches(path, job):
    """每批只做一段 OCR，保留页界。进程退出后从最后提交的整页继续。"""
    first = job["first_page"]
    start = first + job["processed"]
    if job["extension"] == ".pdf":
        with path.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise ValueError("PDF 文件格式错误。")
            stream.seek(0)
            reader = PdfReader(stream)
            if reader.is_encrypted:
                raise ValueError("请先解除 PDF 密码保护。")
            total = len(reader.pages)
            last = job["last_page"] or total
            if not first <= last <= total or last > MAX_PAGES:
                raise ValueError(f"文件共 {total} 页，请在前 {MAX_PAGES} 页内选择有效范围。")
            yield total, []
            for left in range(start, last + 1, 6):
                right = min(left + 5, last)
                texts = []
                for n in range(left, right+1):
                    try:
                        texts.append(page_text(reader.pages[n-1]))
                    except Exception:
                        texts.append("")
                scans = [len(re.sub(r"\s+", "", t)) < 12 for t in texts]
                if any(scans):
                    results = scan_pdf(path, left, right)
                    for i, use in enumerate(scans):
                        if use and len(results[i].strip()) > len(texts[i].strip()):
                            texts[i] = results[i]
                yield total, [(left+i, t.strip(), scans[i]) for i, t in enumerate(texts)]
    else:
        if job["extension"] == ".json":
            try:
                text = path.read_text(encoding="utf-8-sig")
                if not isinstance(json.loads(text), dict):
                    raise ValueError()
            except (ValueError, UnicodeError):
                raise ValueError("JSON 格式有误，请检查文件后重试。") from None
        else:
            text = docx_text(path.read_bytes()).strip()
        yield 1, [(1, text, False)]


def parse_job(connect, job):
    key = job["id"]
    with TemporaryDirectory(prefix="workbench-kb-") as tmp:
        path = Path(tmp, "source" + job["extension"])
        restore(connect, job, path)
        with cursor(connect) as cur:
            cur.execute("SELECT COALESCE(SUM(CHAR_LENGTH(content)),0) n FROM knowledge_upload_page WHERE upload_id=%s", (key,))
            size = int(cur.fetchone()["n"]) + job["processed"] * 2
        processed = job["processed"]
        for total, pages in batches(path, job):
            size += sum(len(p[1])+2 for p in pages)
            if size-2 > MAX_TEXT and job["extension"] != ".json":
                raise ValueError("提取文字超过 300 万字，请缩小页码范围。")
            with cursor(connect) as cur:
                cur.execute("SELECT state FROM knowledge_upload WHERE id=%s FOR UPDATE", (key,))
                if (cur.fetchone() or {}).get("state") != "processing":
                    return
                if pages:
                    cur.executemany("INSERT INTO knowledge_upload_page(upload_id,page_number,content,ocr) "
                                    "VALUES(%s,%s,%s,%s)", [(key, *p) for p in pages])
                    processed += len(pages)
                cur.execute("UPDATE knowledge_upload SET total_pages=%s,processed=%s WHERE id=%s",
                            (total, processed, key))
        if size <= 2 * processed:
            raise ValueError("没有识别到文字。请检查原文件，图片版 Word 可转为 PDF。")
        with cursor(connect) as cur:
            cur.execute("UPDATE knowledge_upload SET state='ready' WHERE id=%s AND state='processing'", (key,))


def process_pending(connect):
    # 两个工作台进程共享命名锁。独占连接退出后，下一进程可以安全地接手 processing。
    with connect() as db, db.cursor(pymysql.cursors.DictCursor) as cur:
        db.autocommit(True)
        cur.execute("SELECT GET_LOCK(CONCAT('kb-parse-',MD5(DATABASE())),0) acquired")
        if not cur.fetchone()["acquired"]:
            return
        cur.execute("DELETE FROM knowledge_upload WHERE updated_at<NOW()-INTERVAL 7 DAY")
        while True:
            cur.execute("SELECT * FROM knowledge_upload WHERE state IN ('queued','processing') "
                        "ORDER BY updated_at,id LIMIT 1")
            job = cur.fetchone()
            if not job:
                return
            cur.execute("UPDATE knowledge_upload SET state='processing' WHERE id=%s", (job["id"],))
            try:
                parse_job(connect, job)
            except Exception as exc:
                message = "解析失败，请检查文件格式和页码后重试。"
                if isinstance(exc, HTTPException):
                    message = str(exc.detail)
                elif type(exc) is ValueError and re.search("[\u4e00-\u9fff]", str(exc)):
                    message = str(exc)
                log.warning("知识库解析失败 %s %s", job["id"], type(exc).__name__)
                cur.execute("UPDATE knowledge_upload SET state='failed',error_message=%s WHERE id=%s",
                            (message[:300], job["id"]))


_jobs_lock = Lock()
_running = set()
_wake = set()


def kick(connect):
    def run():
        while True:
            try:
                process_pending(connect)
            except Exception as exc:
                log.warning("知识库任务等待下次恢复 %s", type(exc).__name__)
            with _jobs_lock:
                if connect not in _wake:
                    _running.discard(connect)
                    return
                _wake.discard(connect)
    with _jobs_lock:
        if connect in _running:
            _wake.add(connect)
            return
        _running.add(connect)
    Thread(target=run, name="knowledge-parse", daemon=True).start()


def register_jobs(router, queue, admin):
    from backend.platform.workflow_access import transaction

    @router.post("/split")
    def split(body: SplitRequest, actor=Depends(admin)):
        try:
            return {"parts": split_source(body), "method": body.method}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/uploads")
    def begin(body: FileInfo, actor=Depends(admin)):
        ext = Path(body.filename).suffix.lower()
        if ext not in LIMITS or body.size > LIMITS[ext]:
            raise HTTPException(422, "请选择不超过 128 MB 的 PDF、DOCX 或不超过 8 MB 的 JSON。")
        with transaction(queue) as cur:
            uid = actor["id"]
            cur.execute("DELETE FROM knowledge_upload WHERE owner_id=%s AND updated_at<NOW()-INTERVAL 7 DAY "
                        "AND state NOT IN ('queued','processing')", (uid,))
            cur.execute("INSERT INTO knowledge_upload(id,owner_id,filename,extension,file_sha256,file_size) "
                        "VALUES(%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE updated_at=NOW(3)",
                        (uuid4().hex, uid, body.filename, ext, body.digest, body.size))
            cur.execute(f"SELECT {COLUMNS} FROM knowledge_upload WHERE owner_id=%s AND file_sha256=%s AND extension=%s",
                        (uid, body.digest, ext))
            row = cur.fetchone()
            if row["file_size"] != body.size:
                raise HTTPException(409, "原文件尺寸不一致。")
            return {**row, "chunk_size": CHUNK}

    @router.get("/uploads")
    def pending(actor=Depends(admin)):
        with transaction(queue) as cur:
            cur.execute(f"SELECT {COLUMNS} FROM knowledge_upload WHERE owner_id=%s AND "
                        "updated_at>=NOW()-INTERVAL 7 DAY ORDER BY updated_at DESC", (actor["id"],))
            rows = cur.fetchall()
        if any(r["state"] in ("queued", "processing") for r in rows):
            kick(queue.connect)
        return rows

    @router.get("/uploads/{key}")
    def status(key: str, actor=Depends(admin)):
        with transaction(queue) as cur:
            row = owned(cur, key, actor["id"])
        if row["state"] == "queued":
            kick(queue.connect)
        return row

    @router.put("/uploads/{key}/chunk")
    def receive(key: str, file: UploadFile, offset: int = Query(ge=0),
                digest: str = Query(pattern="^[a-f0-9]{64}$"), actor=Depends(admin)):
        data = file.file.read(CHUNK+1)
        if not 0 < len(data) <= CHUNK or sha256(data).hexdigest() != digest:
            raise HTTPException(422, "文件分片长度或校验值错误。")
        with transaction(queue) as cur:
            row = owned(cur, key, actor["id"], True)
            if offset < row["received"]:
                cur.execute("SELECT SHA2(data,256) digest FROM knowledge_upload_chunk "
                            "WHERE upload_id=%s AND offset_bytes=%s", (key, offset))
                if (cur.fetchone() or {}).get("digest") == digest:
                    return row
                raise HTTPException(409, "该位置已接收不同的分片，请核对原文件。")
            if row["state"] != "uploading" or offset != row["received"]:
                raise HTTPException(409, "上传位置已变化，请重新选择原文件继续。")
            if len(data) != min(CHUNK, row["file_size"]-offset):
                raise HTTPException(422, "分片大小和文件剩余长度不符。")
            cur.execute("INSERT INTO knowledge_upload_chunk(upload_id,offset_bytes,data) VALUES(%s,%s,%s)",
                        (key, offset, data))
            end = offset + len(data)
            state = "uploaded" if end == row["file_size"] else "uploading"
            cur.execute("UPDATE knowledge_upload SET received=%s,state=%s WHERE id=%s", (end, state, key))
            return {**row, "received": end, "state": state}

    @router.post("/uploads/{key}/parse")
    def parse(key: str, body: PageRange, actor=Depends(admin)):
        if body.last and body.last < body.first:
            raise HTTPException(422, "结束页不能早于起始页。")
        with transaction(queue) as cur:
            row = owned(cur, key, actor["id"], True)
            if row["received"] != row["file_size"]:
                raise HTTPException(409, "文件尚未上传完整。")
            if row["extension"] != ".pdf" and (body.first != 1 or body.last):
                raise HTTPException(422, "仅 PDF 支持指定页码。")
            same = (body.first, body.last) == (row["first_page"], row["last_page"])
            if row["state"] in ("queued", "processing"):
                if not same:
                    raise HTTPException(409, "正在解析，完成后可重新选择页码。")
            elif not (row["state"] == "ready" and same):
                if not same:
                    cur.execute("DELETE FROM knowledge_upload_page WHERE upload_id=%s", (key,))
                cur.execute("UPDATE knowledge_upload SET state='queued',error_message=NULL,first_page=%s,"
                            "last_page=%s,processed=%s WHERE id=%s",
                            (body.first, body.last, row["processed"] if same else 0, key))
                row = owned(cur, key, actor["id"])
        if row["state"] != "ready":
            kick(queue.connect)
        return row

    @router.get("/uploads/{key}/result")
    def result(key: str, actor=Depends(admin)):
        with transaction(queue) as cur:
            job = owned(cur, key, actor["id"])
            if job["state"] != "ready":
                raise HTTPException(409, "请等待文件解析完成。")
            cur.execute("SELECT page_number,content,ocr FROM knowledge_upload_page WHERE upload_id=%s "
                        "ORDER BY page_number", (key,))
            rows = cur.fetchall()
        if job["extension"] == ".json":
            return {"document": json.loads(rows[0]["content"])}
        pdf = job["extension"] == ".pdf"
        offsets, pos = [], 0
        for row in rows:
            offsets.append(pos)
            pos += len(row["content"]) + 2
        return {"source_text": "\n\n".join(r["content"] for r in rows),
                "first": job["first_page"], "last": job["last_page"] or job["total_pages"],
                "total": job["total_pages"] if pdf else None, "page_offsets": offsets if pdf else [],
                "ocr": any(r["ocr"] for r in rows),
                "empty_pages": [r["page_number"] for r in rows if not r["content"]]}

    @router.delete("/uploads/{key}")
    def remove(key: str, actor=Depends(admin)):
        with transaction(queue) as cur:
            owned(cur, key, actor["id"], True)
            cur.execute("DELETE FROM knowledge_upload WHERE id=%s AND owner_id=%s", (key, actor["id"]))
        return {"removed": True}
