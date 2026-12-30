"""条款知识库、按类别检索和可持久化的引用快照。"""

import json
import logging
import math
import os
import re
from collections import Counter
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

import pymysql
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, UploadFile, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from backend.equipment.equipment_media import AnalysisError
from backend.knowledge.knowledge_sections import MAX_PARTS, MAX_TEXT
import backend.knowledge.knowledge_vectors as knowledge_vectors

Kind = Literal["national_standard", "industry_standard", "local_standard", "judgment_standard", "checklist", "case", "law"]
KINDS = {"law": "法律法规", "national_standard": "国家标准", "industry_standard": "行业标准", "local_standard": "地方标准",
         "judgment_standard": "重大隐患判定标准", "checklist": "企业检查表", "case": "历史整改案例"}
SITE_TYPES = {"房建施工", "市政施工", "其他施工"}
KNOWLEDGE_ORGANIZATION = ContextVar("knowledge_organization", default=None)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Clause(Strict):
    article: str = Field(min_length=1, max_length=120)
    original_text: str = Field(min_length=1, max_length=6000)
    locator: str = Field(min_length=1, max_length=160, description="原文页码、章节或案例档案位置")
    hazard_codes: list[str] = Field(min_length=1, max_length=60)
    verify: str = Field(min_length=1, max_length=1000)


class Document(Strict):
    kind: Kind
    title: str = Field(min_length=1, max_length=255)
    standard_code: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=80)
    source_url: str = Field(min_length=1, max_length=1000)
    source_text: str = Field(min_length=1, max_length=MAX_TEXT)
    effective_from: date
    effective_to: date | None = None
    site_types: list[str] = Field(min_length=1, max_length=3)
    project_id: str | None = Field(default=None, max_length=255)
    org_id: int | None = Field(default=None, gt=0)
    city: str | None = Field(default=None, max_length=100)
    district: str | None = Field(default=None, max_length=100)
    verified: bool = False
    clauses: list[Clause] = Field(default_factory=list, max_length=MAX_PARTS)
    # 整篇导入时按条号切片，类别和现场核查条件由导入人明确指定。
    hazard_codes: list[str] = Field(default_factory=list, max_length=60)
    verify: str = Field(default="", max_length=1000)

    @field_validator("source_url")
    @classmethod
    def safe_url(cls, value):
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc or parts.username or parts.password:
            raise ValueError("出处须为可追溯的 HTTP/HTTPS 原文或档案地址")
        return value

    @field_validator("site_types")
    @classmethod
    def valid_sites(cls, values):
        if not set(values) <= SITE_TYPES:
            raise ValueError("适用场景不正确")
        return list(dict.fromkeys(values))

    @model_validator(mode="after")
    def check_scope(self):
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("失效日期不能早于生效日期")
        if self.kind in {"checklist", "case"} and not self.project_id:
            raise ValueError("企业检查表和整改案例必须指定所属项目")
        if self.kind == "local_standard" and not self.city:
            raise ValueError("地方标准必须指定适用市，可进一步限定区县")
        if self.district and not self.city:
            raise ValueError("指定区县时必须指定市")
        return self


CLAUSE_START = re.compile(
    r"(?m)^[ \t　]*(第[零〇一二三四五六七八九十百千0-9.．]+条|"
    r"\d+(?:[.．]\d+){2,5}(?![\d.．]))"
)


def split_clauses(document):
    if document.clauses:
        return document.clauses
    starts = list(CLAUSE_START.finditer(document.source_text))
    if not starts or not document.hazard_codes or not document.verify:
        raise ValueError("整篇导入需有独立条号、类别编码和现场核查条件，也可提交逐条 clauses")
    clauses = []
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(document.source_text)
        text = document.source_text[match.start():end].strip()
        clauses.append(Clause(article=match[1], original_text=text, locator=f"条款 {match[1]}",
                              hazard_codes=document.hazard_codes, verify=document.verify))
    return clauses


def prepare_document(document, categories):
    clauses = split_clauses(document)
    seen = set()
    for clause in clauses:
        if not set(clause.hazard_codes) <= set(categories):
            raise ValueError(f"条款 {clause.article} 含未知隐患类别")
        if clause.original_text not in document.source_text:
            raise ValueError(f"条款 {clause.article} 的原文片段不在来源原文中")
        identity = clause.article, clause.locator
        if identity in seen:
            raise ValueError(f"条款 {clause.article} 的位置重复")
        seen.add(identity)
    if len(clauses) > MAX_PARTS:
        raise ValueError(f"单次导入最多 {MAX_PARTS} 条，请按章节拆分")
    # 核验状态是可变的审核属性。保留旧版已核验资料的指纹格式。
    payload = document.model_dump(mode="json")
    payload["verified"] = True
    payload["clauses"] = [c.model_dump() for c in clauses]
    fingerprint = sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return clauses, fingerprint


class Chunk(Strict):
    chunk_id: str
    document_id: int
    kind: str
    name: str
    standard_code: str
    version: str
    article: str
    original_text: str
    source_url: str
    source_locator: str
    source_sha256: str
    verify: str
    score: float = 0


class Trace(Strict):
    status: Literal["已检索", "待核实"] = "待核实"
    reason: str = "未检索到适用的已核验原文条款"
    retrieved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    query: str = ""
    algorithm: str = "BM25中文二元分词-v1"
    embedding_model: str | None = None
    citation_model: str | None = None
    warning: str = ""
    candidates: list[Chunk] = Field(default_factory=list)
    selected_ids: list[str] = Field(default_factory=list)
    rejected_ids: list[str] = Field(default_factory=list)


class Citation(Strict):
    chunk_id: str = Field(max_length=120)
    article: str = Field(max_length=120)


class Choice(Strict):
    hazard_index: int = Field(ge=0)
    citations: list[Citation] = Field(max_length=6)


class Choices(Strict):
    selections: list[Choice] = Field(max_length=20)


def tokens(text):
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text.lower())
    return [token for word in words for token in ([word] if not re.fullmatch(r"[\u4e00-\u9fff]{2,}", word)
                                                 else [word[i:i+2] for i in range(len(word)-1)])]


def ranked(chunks, query, top_k):
    """类别先过滤，BM25 只排序有实际词项命中的条款，固定最多 8 条。"""
    if not chunks:
        return []
    counts = [Counter(tokens(c.original_text + " " + c.verify)) for c in chunks]
    average = sum(sum(c.values()) for c in counts) / len(counts) or 1
    terms = set(tokens(query))
    frequency = {t: sum(t in c for c in counts) for t in terms}
    scored = []
    for chunk, count in zip(chunks, counts):
        length = sum(count.values())
        score = sum(math.log(1 + (len(chunks)-frequency[t]+0.5)/(frequency[t]+0.5)) *
                    count[t]*2.2/(count[t]+1.2*(0.25+0.75*length/average)) for t in terms if count[t])
        if score > 0:
            scored.append(chunk.model_copy(update={"score": round(score, 6)}))
    return sorted(scored, key=lambda c: (-c.score, c.chunk_id))[:max(1, min(top_k, 8))]


def matches_context(chunk, evidence):
    """专用摘录需要现场证据支持。施工类型和隐患类别不能单独证明这些条件。"""
    if chunk.standard_code == "公路法" and chunk.article == "第三十九条第一款":
        return bool(re.search(r"公路(?:日常|维修|道路)?养护", evidence)) and not re.search(
            r"(?:非|不是|并非|未见|无法确认).{0,5}公路养护", evidence)
    if chunk.standard_code == "道路交通安全法" and chunk.article in {"第三十六条", "第五十六条第二款"}:
        if re.search(r"封闭|内部道路|场内道路|未开放|禁止通行|无法确认", evidence):
            return False
        return bool(re.search(r"开放交通|开放通行|社会车辆通行|公共道路|社会道路", evidence)) and (
            chunk.article == "第三十六条" or bool(re.search(r"临时停|临停", evidence)))
    if chunk.standard_code == "国务院令第393号" and chunk.article == "第三十条第三款":
        return "市区" in evidence and not re.search(r"非市区|市区外|郊区|无法确认", evidence)
    if chunk.standard_code == "JGJ/T 46-2024" and chunk.article == "第7.5.1条":
        return bool(re.search(r"电焊|电弧焊|弧焊机", evidence)) and not re.search(r"未见电焊|非电焊|无法确认", evidence)
    if chunk.standard_code == "JGJ 80-2016" and chunk.article == "第5.1.11条":
        return "深基坑" in evidence and not re.search(r"非深基坑|无法确认", evidence)
    return True


def as_chunk(r):
    return Chunk(chunk_id=f"K{r['id']}", document_id=r["document_id"], kind=KINDS[r["kind"]],
                 name=r["title"], standard_code=r["standard_code"], version=r["version"],
                 article=r["article"], original_text=r["original_text"], source_locator=r["locator"],
                 source_url=r["source_url"], source_sha256=r["source_sha256"], verify=r["verify"])


def retrieve(connect, site, code, query, project_id=None, top_k=5, organization_id=None, *, evidence=None, config=None):
    trace = Trace(query=query)
    try:
        with connect() as db, db.cursor(pymysql.cursors.DictCursor) as cur:
            config = config or knowledge_vectors.settings(cur)
            city = district = None
            if project_id:
                cur.execute("SELECT city,district FROM project WHERE project_id=%s", (project_id,))
                project = cur.fetchone()
                if not project:
                    trace.reason = "项目档案缺失，依据待核实"
                    return trace
                city, district = project["city"], project["district"]
            cur.execute(
                "SELECT c.id,c.article,c.original_text,c.locator,c.verify,d.id document_id,d.kind,d.title,"
                "d.standard_code,d.version,d.source_url,d.source_sha256 FROM knowledge_clause c "
                "JOIN knowledge_document d ON d.id=c.document_id "
                "WHERE d.enabled=1 AND d.verified=1 AND d.effective_from<=%s "
                "AND (d.effective_to IS NULL OR d.effective_to>=%s) "
                "AND JSON_CONTAINS(d.site_types,JSON_QUOTE(%s)) "
                "AND (%s IS NULL OR JSON_CONTAINS(c.hazard_codes,JSON_QUOTE(%s))) "
                "AND (d.project_id IS NULL OR d.project_id=%s) AND (d.org_id IS NULL OR d.org_id=%s) "
                "AND (d.city IS NULL OR d.city=%s) AND (d.district IS NULL OR d.district=%s) "
                "AND " + case_visible("d") + " ORDER BY c.id",
                (date.today(), date.today(), site, code, code, project_id,
                 organization_id or KNOWLEDGE_ORGANIZATION.get(), city, district))
            chunks = [as_chunk(r) for r in cur.fetchall()]
        chunks = [c for c in chunks if matches_context(c, query if evidence is None else evidence)]
        trace.candidates = knowledge_vectors.rank(connect, chunks, trace, config, top_k)
        if trace.candidates:
            trace.status, trace.reason = "已检索", "已检索适用原文，等待选择依据"
    except (pymysql.MySQLError, OSError, RuntimeError, AnalysisError) as exc:
        logging.getLogger(__name__).warning("知识库查询失败 %s", type(exc).__name__)
        trace.reason = "知识库暂不可用，依据待核实，请联系管理员"
    return trace


def validate_choices(trace, citations):
    candidates = {c.chunk_id: c for c in trace.candidates}
    selected, rejected = [], []
    for citation in citations:
        chunk = candidates.get(citation.chunk_id)
        if not chunk or citation.article != chunk.article:
            rejected.append(f"{citation.chunk_id} {citation.article}")
        elif citation.chunk_id not in selected:
            selected.append(citation.chunk_id)
    trace.selected_ids, trace.rejected_ids = selected, rejected
    trace.status = "待核实" if rejected or not selected else "已检索"
    trace.reason = ("模型引用超出本次检索结果或条文号不一致，已降级为待核实" if rejected else
                    "引用已与本次检索原文核对，适用条件需现场复核" if selected else "本次检索条款未获匹配，依据待核实")
    return [candidates[key] for key in selected]


def store_document(cur, body, actor_id, categories, *, feedback_id=None):
    try:
        clauses, fingerprint = prepare_document(body, categories)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if body.project_id:
        cur.execute("SELECT project_id FROM project WHERE project_id=%s", (body.project_id,))
        if not cur.fetchone():
            raise HTTPException(422, "资料所属项目不存在。")
    if body.org_id:
        cur.execute("SELECT id FROM organization WHERE id=%s", (body.org_id,))
        if not cur.fetchone():
            raise HTTPException(422, "资料所属单位不存在。")
    source_sha = sha256(body.source_text.encode()).hexdigest()
    try:
        cur.execute(
            "INSERT INTO knowledge_document(kind,title,standard_code,version,source_url,source_sha256,source_text,"
            "effective_from,effective_to,site_types,project_id,org_id,city,district,verified,import_sha256,created_by,"
            "verified_by,verified_at,case_feedback_id) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,IF(%s,NOW(3),NULL),%s)",
            (body.kind, body.title, body.standard_code, body.version, body.source_url,
             source_sha, body.source_text, body.effective_from, body.effective_to,
             json.dumps(body.site_types, ensure_ascii=False), body.project_id, body.org_id, body.city, body.district,
             body.verified, fingerprint, actor_id, actor_id if body.verified and actor_id else None,
             body.verified, feedback_id))
    except pymysql.IntegrityError as exc:
        if exc.args[0] == 1062:
            raise HTTPException(409, "相同资料和条款已导入。请在原记录上核验或启用。") from None
        raise
    document_id = cur.lastrowid
    cur.executemany("INSERT INTO knowledge_clause(document_id,article,original_text,locator,hazard_codes,verify) "
                    "VALUES(%s,%s,%s,%s,%s,%s)",
                    [(document_id, c.article, c.original_text, c.locator,
                      json.dumps(list(dict.fromkeys(c.hazard_codes))), c.verify) for c in clauses])
    return {"id": document_id, "clause_count": len(clauses), "verified": body.verified, "source_sha256": source_sha,
            "status": document_status(body.model_dump() | {"enabled": True})}


def document_status(row):
    if not row["enabled"]:
        return "已停用"
    if not row["verified"]:
        return "原文待核验"
    today = date.today()
    if row["effective_from"] > today:
        return "未生效"
    if row.get("effective_to") and row["effective_to"] < today:
        return "已过期"
    return "可检索"


def case_visible(alias):
    """从原整改归档的案例仅在来源仍有效时展示和检索。保留历史引用快照。"""
    return (
        f"({alias}.case_feedback_id IS NULL OR EXISTS (SELECT 1 FROM rectification_feedback cf "
        "JOIN rectification_detail cd ON cd.id=cf.detail_id AND cd.round_no=cf.round_no "
        "JOIN rectification cr ON cr.id=cd.rectification_id JOIN rectification_list cl ON cl.id=cr.list_id "
        "JOIN inspection_task ci ON ci.inspection_id=cl.inspection_id JOIN task ct ON ct.task_id=ci.task_id "
        "LEFT JOIN workflow_user cu ON cu.id=COALESCE(ct.inspection_started_by,ct.creator_id) "
        "LEFT JOIN organization co ON co.id=cu.org_id "
        f"WHERE cf.id={alias}.case_feedback_id AND cd.current_node='done' AND cd.completed_at IS NOT NULL "
        f"AND cr.project_id={alias}.project_id AND cl.deleted_at IS NULL AND ct.deleted_at IS NULL "
        "AND IF(ct.rectification_route='construction' OR co.org_type='施工企业',"
        f"{alias}.org_id=cu.org_id, TRUE)))"
    )


# 案例只从本轮已完成的人工审批取材，原图路径与人员信息不进入检索语料。
CLOSED_CASE_SOURCE = (
    " FROM rectification_detail d JOIN rectification r ON r.id=d.rectification_id "
    "JOIN rectification_list l ON l.id=r.list_id JOIN inspection_task it ON it.inspection_id=l.inspection_id "
    "JOIN task t ON t.task_id=it.task_id JOIN rectification_list_item li ON li.id=d.item_id "
    "LEFT JOIN workflow_user origin ON origin.id=COALESCE(t.inspection_started_by,t.creator_id) "
    "LEFT JOIN organization origin_unit ON origin_unit.id=origin.org_id "
    "JOIN ai_hazard h ON h.id=li.hazard_id JOIN project p ON p.project_id=r.project_id "
    "JOIN rectification_feedback f ON f.detail_id=d.id AND f.round_no=d.round_no "
    "WHERE d.current_node='done' AND d.completed_at IS NOT NULL AND l.deleted_at IS NULL AND t.deleted_at IS NULL "
    "AND EXISTS (SELECT 1 FROM approval_record rv WHERE rv.feedback_id=f.id AND rv.approved=1) "
)


def case_document(cur, row, base_url, categories):
    from backend.inspection.remediation import status_name

    private = row.get("origin_type") == "施工企业" or row.get("rectification_route") == "construction"
    if private and not row.get("origin_org_id"):
        raise HTTPException(409, "自查案例缺少发起单位档案，暂不能导入。")
    cur.execute("SELECT node_code,opinion FROM approval_record WHERE feedback_id=%s AND approved=1 ORDER BY id",
                (row["feedback_id"],))
    opinions = []
    for record in cur.fetchall():
        node = record["node_code"]
        label = status_name(node, row.get("rectification_route")).removeprefix("待") if node in {
            "safety", "manager", "contractor", "supervisor", "regulator"
        } else "人工审核"
        opinions.append(f"{label}意见：{record['opinion'] or '未填写'}")
    text = (f"已销项整改案例 {row['id']}，第{row['round_no']}轮\n"
            f"隐患：{row['title']}\n原始证据描述：{row['evidence'] or '未填写'}\n"
            f"处置建议：{row['recommendation'] or '未填写'}\n整改要求：{row['rectification'] or '未填写'}\n"
            f"整改反馈：{row['description'] or '未填写'}\n" + "\n".join(opinions))
    return Document(kind="case", title=f"已销项整改案例 · {row['title'][:240]}",
                    standard_code=f"RECT-{row['id']}", version=f"第{row['round_no']}轮",
                    source_url=base_url.rstrip("/") + f"/workbench#detail/{row['id']}",
                    source_text=text, effective_from=row["completed_at"].date(),
                    site_types=sorted(SITE_TYPES), project_id=row["project_id"],
                    org_id=row.get("origin_org_id") if private else None, verified=True,
                    clauses=[Clause(article=f"整改明细 {row['id']}", original_text=text[:6000],
                                    locator=f"第{row['round_no']}轮反馈 {row['feedback_id']}",
                                    hazard_codes=[row["hazard_code"] if row["hazard_code"] in categories else "OTH001"],
                                    verify="核查现场条件与案例是否相同，整改效果仍须独立人工审核。")])


def archive_cases(cur, ids, actor_id, categories, *, automatic=False):
    """反馈主键唯一对应明细与整改轮次，访问地址不参与案例身份判断。"""
    ids = tuple(dict.fromkeys(ids))
    if not ids:
        return []
    cur.execute("SELECT d.id,d.completed_at,d.round_no,h.title,h.hazard_code,h.evidence,"
                "h.recommendation,COALESCE(NULLIF(TRIM(r.requirement),''),h.rectification) rectification,"
                "r.project_id,f.description,f.id feedback_id,"
                "origin.org_id origin_org_id,origin_unit.org_type origin_type,t.rectification_route" + CLOSED_CASE_SOURCE +
                "AND d.id IN %s ORDER BY d.id FOR SHARE", (ids,))
    rows = cur.fetchall()
    if not automatic and len(rows) != len(ids):
        raise HTTPException(409, "部分明细尚未完成有效人工销项或已删除，请刷新案例列表。")
    result = []
    for row in rows:
        cur.execute("SELECT id FROM knowledge_document WHERE case_feedback_id=%s", (row["feedback_id"],))
        if cur.fetchone():
            if automatic:
                continue
            raise HTTPException(409, "选中案例已归档，请刷新后重新选择。")
        case = case_document(cur, row, "http://127.0.0.1:" + os.getenv("WORKBENCH_PORT", "18080"), categories)
        result.append(store_document(cur, case, actor_id, categories, feedback_id=row["feedback_id"]))
    return result


def archive_after_review(queue, results, actor_id, categories):
    # 审核已提交，归档故障不得把已生效的审核返回为失败。未归档记录可在知识库补录。
    from backend.platform.workflow_access import transaction
    ids = [item["detail_id"] for item in results if item["finished"]]
    if not ids:
        return
    try:
        with transaction(queue) as cur:
            archive_cases(cur, ids, actor_id, categories, automatic=True)
    except (HTTPException, ValueError, pymysql.MySQLError, OSError, RuntimeError, AnalysisError) as exc:
        logging.getLogger(__name__).warning("销项案例待补录，明细 %s，原因 %s", ids, type(exc).__name__)


def knowledge_router(queue, check_local, categories):
    from backend.platform.workflow_access import identity, transaction
    from backend.knowledge.knowledge_jobs import kick, register_jobs

    @asynccontextmanager
    async def lifespan(app):
        # Recovery cannot make progress without an explicit database credential.
        # In particular, do not race the API-only test clients' mock cursors on startup.
        if os.getenv("HAZARD_DB_PASSWORD") and not os.getenv("INSPECTION_TEST_DB"):
            kick(queue.connect)
        yield

    router = APIRouter(prefix="/ai/knowledge", tags=["规范知识库"], lifespan=lifespan)

    def admin(request: Request, actor=Depends(identity(queue, allow_operations=True))):
        if actor["account_level"] != 0:
            raise HTTPException(403, "仅平台管理员可维护规范知识库。")
        check_local(request)
        return actor

    register_jobs(router, queue, admin)
    knowledge_vectors.register_retrieval(router, queue, admin, categories)

    @router.get("/categories")
    def category_options(actor=Depends(admin)):
        return [{"code": code, "name": value[2]} for code, value in categories.items()]

    @router.get("/scopes")
    def scopes(actor=Depends(admin)):
        with transaction(queue) as cur:
            cur.execute("SELECT project_id,project_name,city,district FROM project ORDER BY project_name,project_id")
            projects = cur.fetchall()
            cur.execute("SELECT id,name FROM organization ORDER BY name,id")
            return {"projects": projects, "organizations": cur.fetchall(), "sites": sorted(SITE_TYPES)}

    @router.post("/parse")
    def parse_file(file: UploadFile, first: int = Query(1, ge=1), last: int | None = Query(None, ge=1),
                   actor=Depends(admin)):
        from backend.knowledge.knowledge_files import parse_source
        return parse_source(file.filename or "", file.file, first, last)

    @router.get("/documents")
    def documents(q: str = Query("", max_length=120), actor=Depends(admin)):
        query = q.strip()
        match, params = "", []
        if query:
            # 不暴露整库原文。按资料聚合，返回首个命中条文，原文仍由详情接口读取。
            codes = [code for code, entry in categories.items() if query.casefold() in entry[2].casefold()]
            kinds = [code for code, label in KINDS.items() if query in label]
            params = [query, json.dumps(codes), query, tuple(kinds or [""])]
            match = (
                "LEFT JOIN (SELECT document_id,MIN(id) mid FROM knowledge_clause WHERE "
                "LOCATE(%s,CONCAT_WS(' ',article,original_text,locator,verify,CAST(hazard_codes AS CHAR)))>0 "
                "OR JSON_OVERLAPS(hazard_codes,%s) GROUP BY document_id) hit ON hit.document_id=d.id "
                "LEFT JOIN knowledge_clause found ON found.id=hit.mid "
            )
        where = (" AND (hit.mid IS NOT NULL OR LOCATE(%s,CONCAT_WS(' ',d.title,d.standard_code,d.version,"
                 "p.project_name,o.name,d.city,d.district))>0 OR d.kind IN %s)" if query else "")
        with transaction(queue) as cur:
            # 目录先展示可作为规范依据的资料，整改案例集中排在后面，避免新案例淹没法规和标准。
            cur.execute("SELECT d.id,d.kind,d.title,d.standard_code,d.version,d.source_url,d.source_sha256,"
                        "d.effective_from,d.effective_to,d.verified,d.enabled,d.project_id,d.org_id,o.name org_name,d.city,d.district,d.created_at,"
                        "d.case_feedback_id IS NOT NULL archived,d.verified_at,d.created_by=0 system_import,"
                        "u.real_name verified_by_name,"
                        + ("found.article matched_article," if query else "") +
                        "p.project_name,(SELECT COUNT(*) FROM knowledge_clause c WHERE c.document_id=d.id) clause_count "
                        "FROM knowledge_document d LEFT JOIN project p ON p.project_id=d.project_id "
                        "LEFT JOIN organization o ON o.id=d.org_id LEFT JOIN workflow_user u ON u.id=d.verified_by "
                        + match + "WHERE " + case_visible("d") + where + " ORDER BY "
                        "CASE d.kind "
                        "WHEN 'law' THEN 0 "
                        "WHEN 'national_standard' THEN 1 "
                        "WHEN 'industry_standard' THEN 1 "
                        "WHEN 'local_standard' THEN 1 "
                        "WHEN 'judgment_standard' THEN 1 "
                        "WHEN 'checklist' THEN 2 "
                        "ELSE 3 END, d.id DESC", params)
            return [{**row, "status": document_status(row)} for row in cur.fetchall()]

    @router.get("/documents/{document_id}")
    def document_content(document_id: int, actor=Depends(admin)):
        with transaction(queue) as cur:
            cur.execute("SELECT d.id,d.kind,d.title,d.standard_code,d.version,d.source_url,d.source_sha256,"
                        "d.source_text,d.site_types,d.effective_from,d.effective_to,d.verified,d.enabled,"
                        "d.project_id,d.org_id,o.name org_name,d.city,d.district,p.project_name "
                        "FROM knowledge_document d LEFT JOIN project p ON p.project_id=d.project_id "
                        "LEFT JOIN organization o ON o.id=d.org_id WHERE d.id=%s AND " + case_visible("d"), (document_id,))
            document = cur.fetchone()
            if not document:
                raise HTTPException(404, "资料不存在，请刷新知识库列表。")
            document["site_types"] = json.loads(document["site_types"])
            cur.execute("SELECT id,article,original_text,locator,hazard_codes,verify FROM knowledge_clause "
                        "WHERE document_id=%s ORDER BY id", (document_id,))
            clauses = cur.fetchall()
            for clause in clauses:
                clause["chunk_id"] = f"K{clause['id']}"
                clause["hazard_codes"] = json.loads(clause["hazard_codes"])
            return {**document, "status": document_status(document), "clause_count": len(clauses), "clauses": clauses}

    @router.post("/documents", status_code=201)
    def import_document(body: Document, background: BackgroundTasks,
                        upload_id: str | None = Query(None, pattern="^[a-f0-9]{32}$"),
                        actor=Depends(admin)):
        with transaction(queue) as cur:
            if upload_id:
                from backend.knowledge.knowledge_jobs import owned
                if owned(cur, upload_id, actor["id"], True)["state"] != "ready":
                    raise HTTPException(409, "文件尚未解析完成。")
            saved = store_document(cur, body, actor["id"], categories)
            if upload_id:
                cur.execute("DELETE FROM knowledge_upload WHERE id=%s AND owner_id=%s", (upload_id, actor["id"]))
        if saved["verified"]:
            background.add_task(knowledge_vectors.prepare_index, queue.connect, saved["id"])
        return saved

    class Verification(Strict):
        source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
        confirmed: Literal[True]

    @router.post("/documents/{document_id}/verify")
    def verify(document_id: int, body: Verification, background: BackgroundTasks, actor=Depends(admin)):
        with transaction(queue) as cur:
            cur.execute("SELECT * FROM knowledge_document WHERE id=%s FOR UPDATE", (document_id,))
            doc = cur.fetchone()
            if not doc:
                raise HTTPException(404, "资料不存在。")
            if doc["verified"]:
                raise HTTPException(409, "资料已经核验，请刷新。")
            if doc["source_sha256"] != body.source_sha256 or sha256(doc["source_text"].encode()).hexdigest() != body.source_sha256:
                raise HTTPException(409, "来源文本已变化，请重新核对。")
            cur.execute("SELECT original_text,hazard_codes FROM knowledge_clause WHERE document_id=%s FOR SHARE",
                        (document_id,))
            rows = cur.fetchall()
            if not rows or any(row["original_text"] not in doc["source_text"] or
                               not set(json.loads(row["hazard_codes"])) <= categories.keys() for row in rows):
                raise HTTPException(409, "条款与原文或现行类别不符，请核对后重新导入。")
            cur.execute("UPDATE knowledge_document SET verified=1,verified_at=NOW(3),verified_by=%s,updated_by=%s "
                        "WHERE id=%s", (actor["id"], actor["id"], document_id))
        background.add_task(knowledge_vectors.prepare_index, queue.connect, document_id)
        return {"id": document_id, "status": document_status(doc | {"verified": True})}

    @router.get("/closed-cases")
    def closed_cases(actor=Depends(admin)):
        with transaction(queue) as cur:
            cur.execute("SELECT d.id,d.completed_at,h.title,p.project_name,r.project_id" + CLOSED_CASE_SOURCE +
                        "AND NOT EXISTS(SELECT 1 FROM knowledge_document kd WHERE kd.case_feedback_id=f.id) "
                        "ORDER BY d.completed_at DESC,d.id DESC LIMIT 100")
            return cur.fetchall()

    class CaseImport(Strict):
        detail_ids: list[int] = Field(min_length=1, max_length=50)

    @router.post("/closed-cases/import", status_code=201)
    def import_cases(body: CaseImport, actor=Depends(admin)):
        with transaction(queue) as cur:
            return {"documents": archive_cases(cur, body.detail_ids, actor["id"], categories)}

    class Availability(Strict):
        enabled: bool

    @router.patch("/documents/{document_id}")
    def availability(document_id: int, body: Availability, actor=Depends(admin)):
        with transaction(queue) as cur:
            cur.execute("SELECT id FROM knowledge_document WHERE id=%s FOR UPDATE", (document_id,))
            if not cur.fetchone():
                raise HTTPException(404, "资料不存在。")
            cur.execute("UPDATE knowledge_document SET enabled=%s,updated_by=%s WHERE id=%s",
                        (body.enabled, actor["id"], document_id))
        return {"id": document_id, "enabled": body.enabled}

    return router
