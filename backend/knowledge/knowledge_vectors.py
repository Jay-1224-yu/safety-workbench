"""本机 Ollama 向量检索。候选由知识库完成权限、适用范围和现场条件过滤。"""
from hashlib import sha256
import json
import logging
import math
import time
from struct import pack, unpack
from typing import Literal
from urllib.request import ProxyHandler, Request, build_opener
from http.client import HTTPException as HttpError

import pymysql
from fastapi import BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.platform.ai_models import ModelId, MODELS

Model = Literal["bge-m3:latest", "nomic-embed-text:latest"]
Method = Literal["keyword", "vector", "hybrid"]
MODELS_LOCAL = {"bge-m3:latest": "BGE-M3", "nomic-embed-text:latest": "Nomic Embed Text"}
HOST = "http://127.0.0.1:11434/api/"
log = logging.getLogger(__name__)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    method: Method
    model: Model
    citation_model: ModelId | None = None
    revision: int = Field(ge=0)


class Trial(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=500)
    method: Method
    model: Model
    site: Literal["房建施工", "市政施工", "其他施工"]
    hazard_code: str | None = Field(default=None, max_length=20)
    project_id: str | None = Field(default=None, max_length=255)
    org_id: int | None = Field(default=None, gt=0)


class Offline(RuntimeError):
    pass


def local(path, payload=None):
    from backend.platform.settings import demo_enabled
    if demo_enabled():
        raise Offline("演示仅使用内置关键词检索。")
    req = Request(HOST + path, json.dumps(payload).encode() if payload else None,
                  headers={"Content-Type": "application/json"})
    for attempt in range(2):
        try:
            with build_opener(ProxyHandler({})).open(req, timeout=45 if payload else 4) as res:
                data = json.load(res)
                if not isinstance(data, dict):
                    raise ValueError()
                return data
        except (OSError, HttpError, ValueError) as exc:
            log.warning("本地向量服务 %s 请求失败 %s", path, type(exc).__name__)
            if attempt or isinstance(exc, (TimeoutError, ValueError)) or getattr(exc, "code", 0) in (400,404):
                raise Offline("本机 Ollama 未响应，请检查服务和模型。") from exc
            time.sleep(0.35)


def available():
    return {r["name"]: r["digest"] for r in local("tags").get("models", [])
            if r.get("name") in MODELS_LOCAL and r.get("digest")}


def normalized(values):
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 8192:
        raise Offline("向量长度异常。")
    if not all(type(x) in (int, float) and math.isfinite(x) for x in values):
        raise Offline("向量数值异常。")
    norm = math.sqrt(sum(x*x for x in values))
    if norm <= 0 or not math.isfinite(norm):
        raise Offline("模型返回了无效向量。")
    return [x/norm for x in values]


def embed(model, texts, *, query=False):
    if model not in MODELS_LOCAL:
        raise Offline("未配置该向量模型。")
    if model == "nomic-embed-text:latest":
        prefix = "search_query: " if query else "search_document: "
        texts = [prefix + t for t in texts]
    data = local("embed", {"model": model, "input": texts, "keep_alive": "5m", "truncate": True})
    rows = data.get("embeddings")
    if not isinstance(rows, list) or len(rows) != len(texts):
        raise Offline("模型没有返回完整向量。")
    return [normalized(row) for row in rows]


def settings(cur):
    try:
        cur.execute("SELECT method,model,citation_model,revision FROM knowledge_retrieval WHERE id=1")
    except pymysql.err.ProgrammingError as exc:
        if exc.args[0] != 1146:
            raise
        return Settings(method="keyword", model="bge-m3:latest", revision=0)
    row = cur.fetchone()
    return Settings(**row) if row else Settings(method="keyword", model="bge-m3:latest", revision=0)


def write_settings(cur, body, actor_id):
    args = (body.method, body.model, body.citation_model, actor_id)
    if body.revision:
        cur.execute("UPDATE knowledge_retrieval SET method=%s,model=%s,citation_model=%s,updated_by=%s,"
                    "revision=revision+1 WHERE id=1 AND revision=%s", (*args, body.revision))
    else:
        cur.execute("INSERT IGNORE INTO knowledge_retrieval(id,method,model,citation_model,updated_by,revision) "
                    "VALUES(1,%s,%s,%s,%s,1)", args)
    if not cur.rowcount:
        raise HTTPException(409, "检索配置已更新，请重新加载后再保存。")
    return settings(cur)


def encoded_text(c):
    return "\n".join((c.name, c.standard_code, c.source_locator, c.article, c.original_text, c.verify))


def vectors(connect, chunks, model, digest):
    """模型调用不占用 MySQL 连接。内容、模型权重或编码策略变化均重新计算。"""
    by_id = {int(c.chunk_id[1:]): encoded_text(c) for c in chunks}
    keys = {i: sha256(("v1\n"+digest+"\n"+text).encode()).hexdigest() for i, text in by_id.items()}
    found = {}
    with connect() as db, db.cursor() as cur:
        cur.execute("SELECT clause_id,fingerprint,embedding FROM knowledge_vector "
                    "WHERE clause_id IN %s AND model=%s", (tuple(by_id), model))
        for cid, fingerprint, data in cur.fetchall():
            if keys[cid] == fingerprint and data and len(data) % 4 == 0:
                found[cid] = unpack(f"<{len(data)//4}f", data)
    missing = [i for i in by_id if i not in found]
    for start in range(0, len(missing), 8):
        ids = missing[start:start+8]
        batch = embed(model, [by_id[i] for i in ids])
        with connect() as db, db.cursor() as cur:
            for i, row in zip(ids, batch):
                found[i] = row
                b = pack(f"<{len(row)}f", *row)
                cur.execute("INSERT INTO knowledge_vector(clause_id,model,fingerprint,embedding) VALUES(%s,%s,%s,%s) "
                            "ON DUPLICATE KEY UPDATE fingerprint=%s,embedding=%s", (i, model, keys[i], b, keys[i], b))
            db.commit()
    return found


def semantic(connect, chunks, query, model):
    digest = available().get(model)
    if not digest:
        raise Offline("本机没有找到所选向量模型。")
    q, = embed(model, [query], query=True)
    scored = []
    for start in range(0, len(chunks), 256):
        window = chunks[start:start+256]
        rows = vectors(connect, window, model, digest)
        for c in window:
            v = rows[int(c.chunk_id[1:])]
            if len(q) != len(v):
                raise Offline("向量维度不一致，请检查模型版本。")
            similarity = sum(x*y for x,y in zip(q, v))
            if math.isfinite(similarity) and similarity > 0:
                scored.append(c.model_copy(update={"score":round(similarity, 6)}))
    return sorted(scored, key=lambda c: (-c.score, c.chunk_id))


def fuse(words, meanings, limit):
    """按两个结果集的名次融合，避免将 BM25 分数与余弦相似度直接相加。"""
    scores, items = {}, {}
    for ordered in (words, meanings):
        for pos, item in enumerate(ordered[:max(limit*4, 20)], 1):
            key = item.chunk_id
            items[key] = item
            scores[key] = scores.get(key, 0.0) + 1/(60+pos)
    return [items[key].model_copy(update={"score": round(scores[key], 8)})
            for key in sorted(scores, key=lambda key: (-scores[key], key))[:limit]]


def rank(connect, chunks, trace, config, top_k):
    from backend.knowledge.knowledge import ranked
    limit = max(1, min(top_k, 8))
    trace.citation_model = config.citation_model
    if config.method == "keyword":
        return ranked(chunks, trace.query, limit)
    trace.embedding_model = config.model
    trace.algorithm = "向量余弦" if config.method == "vector" else "BM25 + 向量 · RRF"
    if not chunks:
        return []
    try:
        matches = semantic(connect, chunks, trace.query, config.model)
    except (Offline, pymysql.MySQLError, OSError) as exc:
        trace.warning = str(exc) if isinstance(exc, Offline) else "向量索引暂不可用。"
        if config.method == "vector":
            trace.reason = "向量检索未完成，依据待核实。"
            return []
        trace.algorithm = "BM25中文二元分词-v1"
        trace.warning += "本次已改用关键词检索。"
        return ranked(chunks, trace.query, limit)
    if config.method == "vector":
        return matches[:limit]
    return fuse(ranked(chunks, trace.query, limit*4), matches, limit)


def warm_index(connect, model, document_id=None):
    from backend.knowledge.knowledge import as_chunk, case_visible
    digest = available().get(model)
    if not digest:
        raise Offline("未找到所选本地模型。")
    last, count = 0, 0
    while True:
        with connect() as db, db.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute("SELECT c.id,c.article,c.original_text,c.locator,c.verify,d.id document_id,d.kind,d.title,"
                        "d.standard_code,d.version,d.source_url,d.source_sha256 FROM knowledge_clause c "
                        "JOIN knowledge_document d ON d.id=c.document_id WHERE d.verified=1 AND d.enabled=1 "
                        "AND d.effective_from<=CURRENT_DATE AND (d.effective_to IS NULL OR d.effective_to>=CURRENT_DATE) "
                        "AND c.id>%s AND (%s IS NULL OR d.id=%s) AND " + case_visible("d") + " ORDER BY c.id LIMIT 128",
                        (last, document_id, document_id))
            rows = cur.fetchall()
        if not rows:
            return count
        vectors(connect, [as_chunk(r) for r in rows], model, digest)
        last, count = rows[-1]["id"], count + len(rows)


def prepare_index(connect, document_id=None):
    # 资料审核、模型切换已提交。预计算失败时检索会重试，不能回滚已生效的业务操作。
    try:
        with connect() as db, db.cursor(pymysql.cursors.DictCursor) as cur:
            cfg = settings(cur)
        if cfg.method != "keyword":
            warm_index(connect, cfg.model, document_id)
    except Exception as exc:
        log.warning("向量预计算待重试 %s", type(exc).__name__)


def register_retrieval(router, queue, admin, categories):
    from backend.knowledge.knowledge import retrieve
    from backend.platform.workflow_access import transaction

    @router.get("/retrieval")
    def config(actor=Depends(admin)):
        with transaction(queue) as cur:
            value = settings(cur)
            cur.execute("SELECT model,COUNT(*) n FROM knowledge_vector GROUP BY model")
            counts = {r["model"]:r["n"] for r in cur.fetchall()}
        try:
            models = available()
        except Offline:
            models = {}
        options = [{"id": m, "name": name, "available": m in models, "cached": counts.get(m, 0)}
                   for m, name in MODELS_LOCAL.items()]
        return {**value.model_dump(), "models": options, "citation_models": MODELS}

    @router.put("/retrieval")
    def save(body: Settings, background: BackgroundTasks, actor=Depends(admin)):
        if body.method != "keyword":
            try:
                if body.model not in available():
                    raise Offline("没有在本机找到所选模型。")
                embed(body.model, ["施工安全"], query=True)
            except Offline as exc:
                raise HTTPException(503, str(exc)) from None
        with transaction(queue) as cur:
            saved = write_settings(cur, body, actor["id"])
        if body.method != "keyword":
            background.add_task(prepare_index, queue.connect)
        return saved

    @router.post("/search")
    def trial(body: Trial, actor=Depends(admin)):
        if body.hazard_code and body.hazard_code not in categories:
            raise HTTPException(422, "请选择有效隐患类别。")
        return retrieve(queue.connect, body.site, body.hazard_code, body.query, body.project_id,
                        organization_id=body.org_id, evidence=body.query,
                        config=Settings(method=body.method, model=body.model, revision=0))
