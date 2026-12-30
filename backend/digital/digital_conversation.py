"""数字员工历史会话。消息先落库再处理，业务执行沿用现有岗位、权限和幂等规则。"""
from __future__ import annotations

from base64 import urlsafe_b64decode, urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import logging
import re
import threading
import unicodedata
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import Field

import backend.digital.digital_employee as de
import backend.digital.digital_tools as tools
from backend.digital.digital_employee import ROLES
from backend.inspection.inspection_tasks import InspectionRequest, TASK_STATES
from backend.knowledge.knowledge import case_visible
from backend.inspection.project_inspection import inspection_route
from backend.platform.project_names import project_label
from backend.inspection.remediation import LIST_SOURCE, flow_scope
from backend.platform.role_permissions import can_use_digital, is_operations
from backend.platform.workflow_access import (Input, Name, PROFILE, identity, project_access,
                             task_scope, transaction)

logger = logging.getLogger(__name__)
SUPPORTED_CONTEXT = 1
PAYLOAD_SCHEMA = 1
LIST_LIMIT = 20
LIST_LIMIT_MAX = 50
MESSAGE_LIMIT = 50
MESSAGE_LIMIT_MAX = 100
ACTION_TTL = timedelta(minutes=30)
RECHECK_WINDOW = timedelta(minutes=5)
LEASE = timedelta(minutes=5)
BEIJING = timezone(timedelta(hours=8))
REQUEST_RE = r"^[A-Za-z0-9_.:-]{8,64}$"
ACTION_RE = r"^[A-Za-z0-9_-]{8,36}$"
MISSING_NAME = "项目名称未登记"
RESTRICTED_TITLE = "受限会话"
_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="de-chat")


class ConversationPost(Input):
    message: str = Field(min_length=1, max_length=500)
    request_id: str = Field(min_length=8, max_length=64, pattern=REQUEST_RE)
    use_model: bool = True


class MessagePost(Input):
    request_id: str = Field(min_length=8, max_length=64, pattern=REQUEST_RE)
    kind: str = Field("message", pattern=r"^(message|select_project|select_category|confirm|cancel|recheck)$")
    message: str = Field("", max_length=500)
    display: str | None = Field(None, max_length=500)
    project_id: Name | None = None
    category: str | None = Field(None, max_length=80)
    action_id: str | None = Field(None, min_length=8, max_length=36, pattern=ACTION_RE)
    action_version: int | None = Field(None, ge=1)
    context_version: int | None = Field(None, ge=1)
    retry_of: str | None = Field(None, min_length=8, max_length=64, pattern=REQUEST_RE)
    use_model: bool = True


class RenameConversation(Input):
    title: str = Field(min_length=1, max_length=50)
    revision: int = Field(ge=1)


class DeleteConversation(Input):
    revision: int = Field(ge=1)


def _utcnow():
    value = datetime.now(timezone.utc).replace(tzinfo=None)
    return value.replace(microsecond=(value.microsecond // 1000) * 1000)


def _iso(value):
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat(timespec="milliseconds") + "Z"


def _load(value, default=None):
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def _json_default(value):
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"无法保存类型 {type(value).__name__}")


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                      default=_json_default)


def _fit(text, limit):
    return text if len(text) <= limit else text[:max(0, limit - 1)] + "…"


def _canonical(value):
    return _dump(value)


def _next_local_day(now):
    local = now.replace(tzinfo=timezone.utc).astimezone(BEIJING)
    tomorrow = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return tomorrow.astimezone(timezone.utc).replace(tzinfo=None)


def _expires(now):
    return min(now + ACTION_TTL, _next_local_day(now))


def _like(text):
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _title_problem(title):
    if not title or not title.strip():
        return "标题不能为空。"
    if len(title) > 50:
        return "标题最多 50 个字。"
    if any(unicodedata.category(ch) == "Cc" for ch in title):
        return "标题不能包含换行或控制字符。"
    return None


def _actor_by_id(queue, owner_id, org_id):
    with transaction(queue) as cur:
        cur.execute(PROFILE + "WHERE u.id=%s AND u.enabled=1", (owner_id,))
        actor = cur.fetchone()
    if not actor or actor.get("org_id") != org_id or is_operations(actor) or not can_use_digital(actor):
        raise HTTPException(403, "数字员工仅限业务主账号使用。")
    return actor


def _reidentify(queue, owner_id, org_id):
    return lambda: _actor_by_id(queue, owner_id, org_id)


class Access:
    """在一次请求内复用当前项目范围、标题名称和来源校验结果。"""

    def __init__(self, cur, actor):
        self.cur = cur
        self.actor = actor
        scope = project_access(cur, actor, "projects")
        self.scope = None if scope is None else set(scope)
        self.snapshot = {"all": self.scope is None,
                         "projects": sorted(self.scope) if self.scope is not None else []}
        self._projects = {}
        self._flows = {}
        self._tasks = {}
        self._documents = {}
        self._people = {}

    def project_rows(self, ids):
        ids = [str(pid) for pid in ids if pid]
        missing = [pid for pid in ids if pid not in self._projects]
        if missing:
            self.cur.execute("SELECT project_id,project_name FROM project WHERE project_id IN %s",
                             (tuple(missing),))
            rows = {r["project_id"]: r for r in self.cur.fetchall()}
            for pid in missing:
                self._projects[pid] = rows.get(pid)
        return {pid: self._projects.get(pid) for pid in ids}

    def project_visible(self, ids):
        ids = [str(pid) for pid in ids if pid]
        if self.scope is not None and not set(ids) <= self.scope:
            return False
        rows = self.project_rows(ids)
        return all(rows.get(pid) for pid in ids)

    def scope_visible(self, snapshot):
        if not isinstance(snapshot, dict):
            return False
        if self.scope is None:
            return True
        if snapshot.get("all"):
            return False
        return set(str(pid) for pid in snapshot.get("projects") or []) <= {str(pid) for pid in self.scope}

    def project_name(self, project_id):
        rows = self.project_rows([project_id])
        row = rows.get(str(project_id))
        return project_label(project_id, (row or {}).get("project_name"))

    def flows_visible(self, ids):
        ids = [int(value) for value in ids]
        missing = [value for value in ids if value not in self._flows]
        if missing:
            clause, args = flow_scope(self.actor)
            self.cur.execute("SELECT l.id FROM rectification_list l" + LIST_SOURCE + clause +
                             " AND t.deleted_at IS NULL AND l.id IN %s", (*args, tuple(missing)))
            found = {int(row["id"]) for row in self.cur.fetchall()}
            for value in missing:
                self._flows[value] = value in found
        return all(self._flows.get(value) for value in ids)

    def tasks_visible(self, ids):
        ids = [str(value) for value in ids]
        missing = [value for value in ids if value not in self._tasks]
        if missing:
            clause, args = task_scope(self.cur, self.actor, "reports")
            self.cur.execute("SELECT t.task_id id FROM task t WHERE t.deleted_at IS NULL AND t.task_id IN %s" +
                             clause, (tuple(missing), *args))
            found = {str(row["id"]) for row in self.cur.fetchall()}
            for value in missing:
                self._tasks[value] = value in found
        return all(self._tasks.get(value) for value in ids)

    def documents_visible(self, ids):
        ids = [int(value) for value in ids]
        missing = [value for value in ids if value not in self._documents]
        if missing:
            self.cur.execute(
                "SELECT d.id FROM knowledge_document d WHERE d.id IN %s AND d.enabled=1 AND d.verified=1"
                " AND d.effective_from<=CURDATE() AND (d.effective_to IS NULL OR d.effective_to>=CURDATE())"
                " AND (d.org_id IS NULL OR d.org_id=%s) AND " + case_visible("d"),
                (tuple(missing), self.actor["org_id"]))
            found = {int(row["id"]) for row in self.cur.fetchall()}
            for value in missing:
                self._documents[value] = value in found
        return all(self._documents.get(value) for value in ids)

    def people_visible(self, ids, projects):
        ids = sorted({int(value) for value in ids})
        if not ids:
            return True
        if not projects:
            return False
        pid = str(projects[0])
        if not self.project_visible([pid]):
            return False
        key = (pid, tuple(ids))
        if key not in self._people:
            try:
                rows = tools.candidates(self.cur, self.actor, pid)
                available = {int(row["user_id"]) for row in rows if row.get("independent")}
                self._people[key] = set(ids) <= available
            except HTTPException:
                self._people[key] = False
        return self._people[key]

    def refs_visible(self, refs):
        if not isinstance(refs, dict):
            return False
        mode = refs.get("mode")
        if mode == "public":
            return True
        if mode == "scope":
            return self.scope_visible(refs.get("scope"))
        if mode != "entities":
            return False
        checked = False
        if refs.get("projects"):
            checked = True
            if not self.project_visible(refs["projects"]):
                return False
        if refs.get("flows"):
            checked = True
            if not self.flows_visible(refs["flows"]):
                return False
        if refs.get("tasks"):
            checked = True
            if not self.tasks_visible(refs["tasks"]):
                return False
        if refs.get("documents"):
            checked = True
            if not self.documents_visible(refs["documents"]):
                return False
        if refs.get("people"):
            checked = True
            if not self.people_visible(refs["people"], refs.get("projects") or []):
                return False
        return checked

    def scope_ref(self):
        return {"mode": "scope", "scope": self.snapshot}

    def public_ref(self):
        return {"mode": "public"}

    def entity_ref(self, *, projects=(), flows=(), tasks=(), documents=(), people=()):
        projects = sorted({str(value) for value in projects if value})
        flows = sorted({int(value) for value in flows if value is not None})
        tasks = sorted({str(value) for value in tasks if value})
        documents = sorted({int(value) for value in documents if value is not None})
        people = sorted({int(value) for value in people if value is not None})
        if not (projects or flows or tasks or documents or people):
            return self.scope_ref()
        if people and not projects:
            return self.scope_ref()
        return {"mode": "entities", "projects": projects, "flows": flows, "tasks": tasks,
                "documents": documents, "people": people}

    def title_view(self, row):
        refs = _load(row.get("visibility_scope_json"), {})
        if not self.refs_visible(refs):
            return RESTRICTED_TITLE, True
        if row.get("title_source") == "manual":
            return _fit(str(row.get("title") or ""), 50), False
        title = str(row.get("title_template") or row.get("title") or "")
        for ref in sorted(_load(row.get("title_refs_json"), []), key=lambda value: len(str(value.get("name") or "")),
                          reverse=True):
            project_id, old = ref.get("project_id"), ref.get("name")
            if not project_id or not old:
                continue
            if not self.project_visible([project_id]):
                return RESTRICTED_TITLE, True
            current = self.project_name(project_id)
            title = title.replace(str(old), current)
        return _fit(title, 24), False


def _auto_title(cur, actor, access, message):
    text = " ".join(str(message or "").split())
    base = _fit(text, 24)
    refs = []
    if base:
        rows = de._chat_projects(cur, actor)
        seen = set()
        for row in sorted(rows, key=lambda value: len(str(value.get("project_name") or "")), reverse=True):
            project_id = row["project_id"]
            name = str(row.get("project_name") or "").strip()
            if project_id in seen or not name or name == project_id or name == MISSING_NAME:
                continue
            if name in base:
                refs.append({"project_id": project_id, "name": name})
                seen.add(project_id)
            if len(refs) >= 5:
                break
    return base or "新会话", refs


def _run_refs(cur, owner_id, org_id, run_ids):
    ids = sorted({int(value) for value in run_ids if value})
    if not ids:
        return None
    cur.execute("SELECT id,scope_json FROM digital_run WHERE owner_id=%s AND org_id=%s AND id IN %s",
                (owner_id, org_id, tuple(ids)))
    rows = cur.fetchall()
    projects, flows, tasks, documents, people = set(), set(), set(), set(), set()
    for row in rows:
        refs = _load(row.get("scope_json"), {})
        projects.update(str(value) for value in refs.get("projects") or [])
        flows.update(int(value) for value in refs.get("flows") or [])
        tasks.update(str(value) for value in refs.get("tasks") or [])
        documents.update(int(value) for value in refs.get("documents") or [])
        people.update(int(value) for value in refs.get("people") or [])
    if len(rows) != len(ids) or not (projects or flows or tasks or documents or people):
        return None
    return {"projects": sorted(projects), "flows": sorted(flows), "tasks": sorted(tasks),
            "documents": sorted(documents), "people": sorted(people)}


def _source_refs(cur, access, actor, result, *, kind=None, content="", payload=None, previous_refs=None):
    if previous_refs is not None:
        return previous_refs
    run_ids = set()
    items = (result or {}).get("items") or []
    if isinstance((result or {}).get("run"), dict) and result["run"].get("run_id"):
        run_ids.add(result["run"]["run_id"])
    for item in items:
        if isinstance(item, dict) and item.get("run_id"):
            run_ids.add(item["run_id"])
    run_refs = _run_refs(cur, actor["id"], actor["org_id"], run_ids)
    top = result or {}
    context = top.get("context") or {}
    explicit = set()
    for value in (top.get("project_id"), context.get("project_id"),
                  (top.get("pending_action") or {}).get("project_id")):
        if value:
            explicit.add(str(value))
    top_task = top.get("task") if isinstance(top.get("task"), dict) else {}
    explicit.update(str(value) for value in top_task.get("project_ids") or [] if value)
    if top_task.get("project_id"):
        explicit.add(str(top_task["project_id"]))
    if run_refs:
        projects = set(run_refs["projects"]) | explicit
        if run_refs.get("people") and not projects:
            return access.scope_ref()
        return access.entity_ref(projects=projects, flows=run_refs["flows"],
                                 tasks=run_refs["tasks"], documents=run_refs["documents"],
                                 people=run_refs["people"])
    projects, flows, tasks, documents, people = explicit, set(), set(), set(), set()
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("project_id"):
            projects.add(item["project_id"])
        if item.get("list_id"):
            flows.add(item["list_id"])
        if item.get("task_id"):
            tasks.add(item["task_id"])
    if top.get("task"):
        for value in (top["task"].get("project_ids") or []):
            projects.add(value)
        if top["task"].get("project_id"):
            projects.add(top["task"]["project_id"])
    if top.get("pending_action") or (context.get("mode") == "category" and context.get("project_id")):
        return access.entity_ref(projects=projects, flows=flows, tasks=tasks, documents=documents, people=people)
    if top.get("code") == "DE-07" and not projects:
        return access.public_ref()
    if projects or flows or tasks or documents or people:
        return access.entity_ref(projects=projects, flows=flows, tasks=tasks, documents=documents, people=people)
    if kind == "message" and payload and payload.get("display"):
        return access.scope_ref()
    return access.scope_ref()


def _stringify(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(item, int) and not isinstance(item, bool) and (key.endswith("_id") or key == "human_by"):
                out[key] = str(item)
            else:
                out[key] = _stringify(item)
        return out
    if isinstance(value, list):
        return [_stringify(item) for item in value]
    return value


def _conversation(cur, actor, conversation_id, *, lock=False, include_deleted=False):
    query = ("SELECT * FROM digital_conversation WHERE id=%s AND owner_id=%s AND org_id=%s" +
             (" FOR UPDATE" if lock else ""))
    cur.execute(query, (conversation_id, *de.principal(actor)))
    row = cur.fetchone()
    if not row or (row.get("deleted_at") and not include_deleted):
        raise HTTPException(404, "会话不存在或已删除。")
    return row


def _request_by_id(cur, actor, request_id, *, lock=False):
    cur.execute("SELECT * FROM digital_conversation_request WHERE owner_id=%s AND org_id=%s AND request_id=%s" +
                (" FOR UPDATE" if lock else ""), (*de.principal(actor), request_id))
    return cur.fetchone()


def _action_by_id(cur, actor, action_id, *, lock=False):
    cur.execute("SELECT * FROM digital_conversation_action WHERE owner_id=%s AND org_id=%s AND action_id=%s" +
                (" FOR UPDATE" if lock else ""), (*de.principal(actor), action_id))
    return cur.fetchone()


def _employee_active(cur, actor, code):
    cur.execute("SELECT status FROM digital_employee WHERE owner_id=%s AND org_id=%s AND code=%s",
                (*de.principal(actor), code))
    row = cur.fetchone()
    return bool(row and row["status"] == "active")


def _inspection_source(cur, actor, project_id):
    try:
        allowed, rows = de._available_inspection_projects(cur, actor)
    except HTTPException:
        return None
    if not any(row["project_id"] == project_id for row in rows):
        return None
    cur.execute("SELECT project_status,inspection_enabled FROM project WHERE project_id=%s", (project_id,))
    row = cur.fetchone()
    if not row:
        return None
    return {"project_id": project_id, "project_status": row["project_status"],
            "inspection_enabled": bool(row["inspection_enabled"])}


def _action_status(cur, actor, action, now):
    status = action["status"]
    if status != "pending":
        return status
    if now > action["expires_at"]:
        cur.execute("UPDATE digital_conversation_action SET status='expired',updated_at=%s "
                    "WHERE action_id=%s AND status='pending'", (now, action["action_id"]))
        return "expired"
    source = _inspection_source(cur, actor, action["project_id"]) if action.get("project_id") else None
    if source != _load(action.get("source_version_json"), {}):
        cur.execute("UPDATE digital_conversation_action SET status='expired',updated_at=%s "
                    "WHERE action_id=%s AND status='pending'", (now, action["action_id"]))
        return "expired"
    return status


def _project_option(row):
    project_id = row["project_id"]
    return {"project_id": project_id, "project_name": project_label(project_id, row.get("project_name")),
            "city": row.get("city"), "district": row.get("district")}


def _pending_view(cur, actor, access, conv, now):
    context = _load(conv.get("context_json"), {})
    if not context:
        return None
    if int(conv.get("context_schema_version") or 0) > SUPPORTED_CONTEXT:
        return {"state": "unsupported", "message": "会话上下文来自暂不支持的版本，请重新说明要办的事。",
                "controls": []}
    mode = context.get("mode")
    code = context.get("code")
    if mode == "confirm":
        action = _action_by_id(cur, actor, context.get("action_id"))
        if not action or action.get("conversation_id") != conv["id"]:
            return None
        status = _action_status(cur, actor, action, now)
        project_id = action.get("project_id")
        visible = bool(project_id) and access.project_visible([project_id])
        project_name = access.project_name(project_id) if visible else None
        base = {"mode": "confirm", "action_id": action["action_id"],
                "action_version": action["version"], "project_id": project_id if visible else None,
                "project_name": project_name, "expires_at": _iso(action.get("expires_at"))}
        if status == "pending" and not _employee_active(cur, actor, "DE-01"):
            return {**base, "state": "paused",
                    "message": "数字巡检员当前未值班，暂时不能发起新的巡检。", "controls": []}
        if status == "pending" and visible:
            return {**base, "state": "pending",
                    "message": f"待确认：为「{project_name}」发起巡检。",
                    "controls": ["confirm", "cancel"]}
        if status == "expired":
            if not visible:
                return {**base, "state": "expired", "project_name": None,
                        "message": "原项目的巡检授权或条件已变化，请重新说明要办的事。", "controls": []}
            return {**base, "state": "expired",
                    "message": "原待执行操作已失效，请重新核对后再确认。",
                    "controls": ["recheck", "cancel"]}
        if status == "executing":
            return {**base, "state": "executing", "message": "该操作正在执行，请稍后查看结果。", "controls": []}
        if status == "unconfirmed":
            return {**base, "state": "unconfirmed", "message": "操作结果尚未确认，请刷新核对。",
                    "controls": ["recheck"]}
        return None
    if mode == "project":
        if code not in ROLES:
            return {"state": "unsupported", "message": "会话上下文来自暂不支持的岗位，请重新说明要办的事。",
                    "controls": []}
        if code == "DE-01":
            try:
                _, rows = de._available_inspection_projects(cur, actor)
            except HTTPException:
                rows = []
        else:
            rows = de._chat_projects(cur, actor)
        if not rows:
            return {"state": "empty", "mode": "project", "code": code, "role_name": ROLES[code].name,
                    "message": "当前没有可选择的项目，请重新说明要办的事。", "projects": [],
                    "projects_total": 0, "controls": []}
        options = [_project_option(row) for row in rows[:8]]
        message = "请选择项目，数字员工会在当前授权范围内继续办理。"
        if context.get("category"):
            message = "请先确定项目，再继续选择隐患类别。"
        return {"state": "project", "mode": "project", "code": code, "role_name": ROLES[code].name,
                "message": message, "projects": options, "project_total": len(rows),
                "controls": ["project"]}
    if mode == "category":
        if code not in ROLES:
            return {"state": "unsupported", "message": "会话上下文来自暂不支持的岗位，请重新说明要办的事。",
                    "controls": []}
        project_id = context.get("project_id")
        if not project_id or not access.project_visible([project_id]):
            return {"state": "expired", "mode": "category", "code": code,
                    "role_name": ROLES[code].name,
                    "message": "原项目授权已变化，请重新说明要办的事。", "controls": []}
        groups = {}
        for key, value in _categories.items():
            groups.setdefault(value[1], []).append(key)
        group = context.get("category")
        codes = groups.get(group) if group else None
        if group and not codes:
            codes = None
        options = [{"value": key, "label": value[2], "group": value[1]}
                   for key, value in _categories.items() if codes is None or key in codes]
        if group:
            message = f"「{group}」下有多类隐患，请选择具体类别，便于{ROLES[code].name}匹配。"
        else:
            message = "还需要隐患类别。请选择具体类别，或直接说出类别名称。"
        return {"state": "category", "mode": "category", "code": code, "role_name": ROLES[code].name,
                "project_id": project_id, "project_name": access.project_name(project_id),
                "message": message, "options": options, "controls": ["category"]}
    return None


_categories = {}


def _message_view(cur, actor, access, row, *, hydrate=True):
    base = {"id": str(row["id"]), "sequence": row["sequence"], "role": row["role"],
            "create_date": _iso(row.get("create_date")), "request_id": row.get("request_id")}
    refs = _load(row.get("source_refs_json"), {})
    if not access.refs_visible(refs):
        base["restricted"] = True
        return base
    content = row.get("content") or ""
    payload = _load(row.get("payload_json"), {})
    version = int(row.get("payload_schema_version") or 0)
    base.update(content=content, emp_code=row.get("emp_code"), restricted=False,
                payload_schema_version=version)
    base["run_id"] = str(row["run_id"]) if row.get("run_id") else None
    base["task_id"] = row.get("task_id")
    if version > PAYLOAD_SCHEMA:
        base.update(payload=None, payload_unsupported=True)
        return base
    if row["role"] == "assistant" and payload and hydrate:
        payload = _hydrate_payload(cur, actor, payload)
        if payload is None:
            return {**base, "content": "", "payload": None, "restricted": True}
    base.update(payload=_stringify(payload), payload_unsupported=False)
    return base


def _hydrate_payload(cur, actor, payload):
    run = payload.get("run")
    if isinstance(run, dict) and run.get("run_id"):
        try:
            current = de.lookup(cur, actor, int(run["run_id"]))
        except HTTPException:
            return None
        current = dict(current)
        current["output"] = payload.get("run", {}).get("output", current.get("output", ""))
        payload = dict(payload)
        payload["run"] = current
    items = payload.get("items")
    if isinstance(items, list) and not run:
        kept = []
        for item in items:
            if not isinstance(item, dict) or not item.get("run_id"):
                kept.append(item)
                continue
            try:
                current = de.lookup(cur, actor, int(item["run_id"]))
            except HTTPException:
                continue
            fresh = dict(item)
            fresh["stale"] = current.get("stale", False)
            fresh["human_action"] = current.get("human_action")
            kept.append(fresh)
        payload = dict(payload)
        payload["items"] = kept
    task = payload.get("task")
    if isinstance(task, dict) and task.get("task_id"):
        cur.execute("SELECT task_id,status,total_count,success_count,fail_count,hazard_count,inspection_mode,"
                    "project_id,project_count FROM task WHERE task_id=%s AND deleted_at IS NULL",
                    (task["task_id"],))
        current_task = cur.fetchone()
        payload = dict(payload)
        if current_task:
            status = int(current_task["status"])
            task = dict(task)
            task.update(status=status, status_name=TASK_STATES[status], finished=status in (2, 3, 4),
                        total_count=int(current_task.get("total_count") or 0),
                        success_count=int(current_task.get("success_count") or 0),
                        fail_count=int(current_task.get("fail_count") or 0),
                        hazard_count=int(current_task.get("hazard_count") or 0),
                        inspection_mode=current_task.get("inspection_mode"))
            payload["task"] = task
        else:
            task = dict(task)
            task["missing"] = True
            payload["task"] = task
    return payload


def _conversation_view(cur, actor, access, conv, now, *, pending=True):
    title, restricted = access.title_view(conv)
    view = {"id": str(conv["id"]), "title": title, "title_restricted": restricted,
            "title_source": conv["title_source"], "revision": conv["revision"],
            "context_version": conv["context_version"],
            "last_message_at": _iso(conv["last_message_at"]),
            "create_date": _iso(conv["create_date"]), "updated_at": _iso(conv["updated_at"])}
    if pending:
        view["pending"] = _pending_view(cur, actor, access, conv, now)
    return view


def _active_request(cur, actor, conversation_id):
    cur.execute("SELECT * FROM digital_conversation_request WHERE owner_id=%s AND org_id=%s "
                "AND conversation_id=%s ORDER BY id DESC LIMIT 1", (*de.principal(actor), conversation_id))
    row = cur.fetchone()
    if row and row["status"] in ("received", "processing", "reconciling", "unconfirmed"):
        return row
    return None


def _request_view(cur, actor, access, req, now):
    conv = _conversation(cur, actor, req["conversation_id"], include_deleted=True)
    conv_view = _conversation_view(cur, actor, access, conv, now, pending=True)
    cur.execute("SELECT * FROM digital_conversation_message WHERE conversation_id=%s AND request_id=%s "
                "ORDER BY sequence", (conv["id"], req["request_id"]))
    messages = [_message_view(cur, actor, access, row) for row in cur.fetchall()]
    user_ids = [message["id"] for message in messages if message["role"] == "user"]
    assistant_ids = [message["id"] for message in messages if message["role"] == "assistant"]
    status = req["status"]
    return {
        "accepted": True,
        "request_id": req["request_id"],
        "conversation_id": str(req["conversation_id"]),
        "kind": req["kind"],
        "status": status,
        "retry_of": req.get("retry_of"),
        "retryable": status in ("failed", "unconfirmed") and req["kind"] != "confirm",
        "error_code": req.get("error_code"),
        "error_message": req.get("error_message"),
        "action_id": req.get("action_id"),
        "action_version": req.get("action_version"),
        "run_id": str(req["run_id"]) if req.get("run_id") else None,
        "task_id": req.get("task_id"),
        "create_date": _iso(req["create_date"]),
        "updated_at": _iso(req["updated_at"]),
        "messages": messages,
        "conversation": conv_view,
        "pending": conv_view.get("pending"),
        "user_message_id": user_ids[-1] if user_ids else None,
        "assistant_message_id": assistant_ids[-1] if assistant_ids else None,
    }


def _fingerprint(actor, conversation_id, payload, *, first):
    value = {"owner_id": actor["id"], "org_id": actor["org_id"],
             "conversation_id": None if first else conversation_id,
             "payload": payload, "first": bool(first)}
    return sha256(_canonical(value).encode()).hexdigest()


def _lock_request(cur, request_id):
    cur.execute("SELECT GET_LOCK(SHA2(CONCAT(DATABASE(),'.de.request.',%s),256),10) acquired",
                (request_id,))
    if cur.fetchone()["acquired"] != 1:
        raise HTTPException(409, "同一请求正在处理，请稍后重试。")


def _next_sequence(cur, conversation_id):
    cur.execute("SELECT COALESCE(MAX(sequence),0)+1 next_sequence FROM digital_conversation_message "
                "WHERE conversation_id=%s", (conversation_id,))
    return cur.fetchone()["next_sequence"]


def _effective_kind(context, kind, message):
    if kind != "message" or not context:
        return kind
    if de._is_cancel(message):
        return "cancel"
    if context.get("mode") == "confirm" and de._is_confirm(message):
        return "confirm"
    return kind


def _validate_operation(cur, actor, access, conv, context, categories, kind, message, *,
                        project_id=None, category=None, action_id=None, action_version=None,
                        now, allow_executing=False):
    if kind == "message":
        message = str(message or "").strip()
        if not message:
            raise HTTPException(422, "消息不能为空。")
        return ({"kind": "message", "message": message}, message, access.scope_ref())
    if kind == "select_project":
        if context.get("mode") != "project":
            raise HTTPException(409, "当前没有等待选择的项目，请刷新后重试。")
        if not project_id:
            raise HTTPException(422, "请选择项目。")
        code = context.get("code")
        if code not in ROLES:
            raise HTTPException(409, "当前会话上下文已失效，请重新说明要办的事。")
        rows = de._available_inspection_projects(cur, actor)[1] if code == "DE-01" else de._chat_projects(cur, actor)
        row = next((item for item in rows if item["project_id"] == project_id), None)
        if not row:
            raise HTTPException(404, "项目不存在或授权已变更，请重新选择项目。")
        return ({"kind": "select_project", "message": project_id, "project_id": project_id},
                "选择项目：" + project_label(project_id, row.get("project_name")),
                access.entity_ref(projects=[project_id]))
    if kind == "select_category":
        if context.get("mode") != "category":
            raise HTTPException(409, "当前没有等待选择的隐患类别，请刷新后重试。")
        if not category or category not in categories:
            raise HTTPException(422, "请选择有效的隐患类别。")
        if context.get("category") and categories[category][1] != context["category"]:
            raise HTTPException(422, "请选择当前追问范围内的隐患类别。")
        pid = context.get("project_id")
        rows = de._chat_projects(cur, actor)
        if not pid or not any(row["project_id"] == pid for row in rows):
            raise HTTPException(404, "项目不存在或授权已变更，请重新选择项目。")
        return ({"kind": "select_category", "message": category, "category": category},
                "选择隐患类别：" + categories[category][2],
                access.entity_ref(projects=[pid]))
    if kind == "confirm":
        if context.get("mode") != "confirm":
            raise HTTPException(409, "当前没有等待确认的操作，请刷新后重试。")
        expected = context.get("action_id")
        if action_id and expected and action_id != expected:
            raise HTTPException(409, "操作标识与当前上下文不一致，请刷新后重试。")
        action_id = action_id or expected
        if not action_id:
            raise HTTPException(409, "当前没有等待确认的操作，请刷新后重试。")
        action = _action_by_id(cur, actor, action_id)
        if not action or action.get("conversation_id") != conv["id"]:
            raise HTTPException(404, "操作不存在或已失效，请刷新后重试。")
        version = action_version or context.get("action_version")
        if version is not None and int(version) != action["version"]:
            raise HTTPException(409, "操作版本已变化，请刷新后重新核对。")
        if action["status"] in ("cancelled", "expired", "unconfirmed"):
            raise HTTPException(409, "该操作已失效或已取消，请重新核对。")
        if action["status"] == "executing" and not allow_executing:
            raise HTTPException(409, "该操作正在执行，请稍后查看结果。")
        if not action.get("project_id") or not access.project_visible([action["project_id"]]):
            raise HTTPException(409, "原项目授权已变化，请重新说明要办的事。")
        if not _employee_active(cur, actor, "DE-01"):
            raise HTTPException(409, "数字巡检员当前未值班，不能发起新的巡检。")
        if action["status"] == "pending":
            source = _inspection_source(cur, actor, action["project_id"])
            if source is None or source != _load(action.get("source_version_json"), {}) or now > action["expires_at"]:
                raise HTTPException(409, "该操作已失效，请重新核对。")
        return ({"kind": "confirm", "message": "执行", "action_id": action["action_id"],
                 "action_version": action["version"], "project_id": action["project_id"]},
                "执行", access.entity_ref(projects=[action["project_id"]]))
    if kind == "cancel":
        action = _action_by_id(cur, actor, action_id or context.get("action_id"))
        if action and action.get("conversation_id") == conv["id"]:
            project_id = action.get("project_id")
            if project_id and not access.project_visible([project_id]):
                raise HTTPException(409, "原项目授权已变化，无法取消当前操作。")
            return ({"kind": "cancel", "message": "取消", "action_id": action["action_id"],
                     "action_version": action["version"], "project_id": project_id},
                    "取消", access.entity_ref(projects=[project_id]) if project_id else access.scope_ref())
        if context.get("mode") not in ("project", "category"):
            raise HTTPException(409, "当前没有可取消的操作。")
        project_id = context.get("project_id")
        if project_id and not access.project_visible([project_id]):
            return ({"kind": "cancel", "message": "取消"}, "取消", access.scope_ref())
        return ({"kind": "cancel", "message": "取消"}, "取消",
                access.entity_ref(projects=[project_id]) if project_id else access.scope_ref())
    if kind == "recheck":
        if context.get("mode") != "confirm" and not action_id:
            raise HTTPException(409, "当前没有可重新核对的操作。")
        expected = context.get("action_id")
        action_id = action_id or expected
        if not action_id:
            raise HTTPException(409, "当前没有可重新核对的操作。")
        action = _action_by_id(cur, actor, action_id)
        if not action or action.get("conversation_id") != conv["id"]:
            raise HTTPException(404, "操作不存在或已失效，请刷新后重试。")
        if action["status"] == "executing":
            raise HTTPException(409, "该操作正在执行，请稍后查看结果。")
        if action["status"] == "executed":
            raise HTTPException(409, "该操作已执行，无需重新核对。")
        if not action.get("project_id") or not access.project_visible([action["project_id"]]):
            raise HTTPException(409, "原项目授权已变化，请重新说明要办的事。")
        if not _employee_active(cur, actor, "DE-01"):
            raise HTTPException(409, "数字巡检员当前未值班，不能发起新的巡检。")
        if _inspection_source(cur, actor, action["project_id"]) is None:
            raise HTTPException(409, "当前项目不满足发起巡检条件，请重新说明要办的事。")
        return ({"kind": "recheck", "message": "重新核对", "action_id": action["action_id"]},
                "重新核对", access.entity_ref(projects=[action["project_id"]]))
    raise HTTPException(422, "不支持的发送类型。")


def _retry_source_refs(cur, actor, conversation_id, request_id):
    cur.execute("SELECT source_refs_json FROM digital_conversation_message WHERE conversation_id=%s "
                "AND request_id=%s AND role='user' ORDER BY sequence LIMIT 1", (conversation_id, request_id))
    row = cur.fetchone()
    return _load(row["source_refs_json"]) if row else None


def _prepare_operation(cur, actor, access, conv, body, categories, now):
    context = _load(conv.get("context_json"), {})
    unsupported = int(conv.get("context_schema_version") or 0) > SUPPORTED_CONTEXT
    original = None
    previous_refs = None
    reset_context = False
    if body.retry_of:
        if body.request_id == body.retry_of:
            raise HTTPException(409, "不能使用原请求标识重新处理。")
        original = _request_by_id(cur, actor, body.retry_of)
        if not original or original["conversation_id"] != conv["id"]:
            raise HTTPException(404, "原发送记录不存在，无法重新处理。")
        if original["status"] not in ("failed", "unconfirmed"):
            raise HTTPException(409, "只有失败或结果未确认的请求可以重新处理。")
        source_payload = _load(original.get("payload_json"), {})
        previous_refs = _retry_source_refs(cur, actor, conv["id"], original["request_id"])
        if body.context_version is None:
            raise HTTPException(422, "缺少上下文版本，请刷新后重试。")
        kind = source_payload.get("kind") or "message"
        message = source_payload.get("message") or ""
        project_id = source_payload.get("project_id")
        category = source_payload.get("category")
        action_id = source_payload.get("action_id")
        action_version = source_payload.get("action_version")
        use_model = bool(source_payload.get("use_model", True))
        allow_executing = True
    else:
        kind = body.kind
        message = body.message
        project_id = body.project_id
        category = body.category
        action_id = body.action_id
        action_version = body.action_version
        use_model = bool(body.use_model)
        allow_executing = False
        if unsupported:
            if _effective_kind(context, kind, message) != "message":
                raise HTTPException(409, "会话上下文来自暂不支持的版本，请重新说明要办的事。")
            reset_context = True
            context = {}
            kind = "message"
        else:
            kind = _effective_kind(context, kind, message)
        if body.context_version is not None and int(body.context_version) != int(conv["context_version"]):
            raise HTTPException(409, "会话上下文已更新，请刷新后重试。")
        if kind != "message" and body.context_version is None:
            raise HTTPException(422, "缺少上下文版本，请刷新后重试。")
    if body.context_version is not None and int(body.context_version) != int(conv["context_version"]):
        raise HTTPException(409, "会话上下文已更新，请刷新后重试。")
    if unsupported and not reset_context:
        if kind != "message":
            raise HTTPException(409, "会话上下文来自暂不支持的版本，请重新说明要办的事。")
        reset_context = True
        context = {}
    payload, display, refs = _validate_operation(
        cur, actor, access, conv, context, categories, kind, message,
        project_id=project_id, category=category, action_id=action_id,
        action_version=action_version, now=now, allow_executing=allow_executing)
    if body.retry_of:
        payload["retry_of"] = body.retry_of
        if previous_refs is not None:
            refs = previous_refs
    payload["display"] = display
    payload["use_model"] = use_model
    if reset_context:
        payload["reset_context"] = True
    return payload, display, refs, original


def _insert_user_message(cur, conversation_id, request_id, content, refs, payload, now):
    sequence = _next_sequence(cur, conversation_id)
    cur.execute("INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                "VALUES(%s,%s,'user',NULL,%s,%s,%s,%s,%s,NULL,NULL,%s)",
                (conversation_id, sequence, content, _dump({"kind": payload.get("kind")}), PAYLOAD_SCHEMA,
                 _dump(refs), request_id, now))
    return cur.lastrowid, sequence


def _insert_request(cur, actor, request_id, conversation_id, fingerprint, kind, payload, *,
                    retry_of, now):
    cur.execute("INSERT INTO digital_conversation_request(owner_id,org_id,request_id,conversation_id,"
                "request_fingerprint,kind,payload_json,status,retry_of,attempt,lease_until,action_id,"
                "action_version,run_id,task_id,error_code,error_message,create_date,updated_at) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,'received',%s,0,NULL,%s,%s,NULL,NULL,NULL,NULL,%s,%s)",
                (*de.principal(actor), request_id, conversation_id, fingerprint, kind, _dump(payload),
                 retry_of, payload.get("action_id"), payload.get("action_version"), now, now))
    return cur.lastrowid


def _accept_first(queue, actor, body):
    spawn = False
    with transaction(queue) as cur:
        _lock_request(cur, body.request_id)
        existing = _request_by_id(cur, actor, body.request_id)
        if existing:
            payload = _load(existing.get("payload_json"), {})
            if not payload.get("first") or _fingerprint(actor, existing["conversation_id"], payload,
                                                         first=True) != existing["request_fingerprint"]:
                raise HTTPException(409, "请求标识已用于其他消息，请刷新后重试。")
            conv = _conversation(cur, actor, existing["conversation_id"])
            cur.execute("SELECT id,sequence,create_date FROM digital_conversation_message WHERE conversation_id=%s "
                        "AND request_id=%s AND role='user' ORDER BY sequence LIMIT 1",
                        (conv["id"], existing["request_id"]))
            message = cur.fetchone()
            spawn = existing["status"] == "received"
            return ({"accepted": True, "duplicate": True, "request_id": existing["request_id"],
                     "conversation_id": str(conv["id"]), "status": existing["status"],
                     "kind": existing["kind"],
                     "revision": conv["revision"], "context_version": conv["context_version"],
                     "title": Access(cur, actor).title_view(conv)[0],
                     "user_message_id": str(message["id"]) if message else None,
                     "sequence": message["sequence"] if message else None}, spawn)
        access = Access(cur, actor)
        now = _utcnow()
        title, title_refs = _auto_title(cur, actor, access, body.message)
        refs = access.scope_ref()
        cur.execute("INSERT INTO digital_conversation(owner_id,org_id,title,title_source,title_template,"
                    "title_refs_json,visibility_scope_json,context_json,context_schema_version,context_version,"
                    "revision,last_message_at,deleted_at,create_date,updated_at) "
                    "VALUES(%s,%s,%s,'auto',%s,%s,%s,%s,%s,1,1,%s,NULL,%s,%s)",
                    (*de.principal(actor), title, title, _dump(title_refs), _dump(refs), _dump({}),
                     SUPPORTED_CONTEXT, now, now, now))
        conversation_id = cur.lastrowid
        payload = {"first": True, "kind": "message", "message": body.message,
                   "display": body.message, "use_model": bool(body.use_model)}
        fingerprint = _fingerprint(actor, conversation_id, payload, first=True)
        _insert_request(cur, actor, body.request_id, conversation_id, fingerprint, "message", payload,
                        retry_of=None, now=now)
        message_id, sequence = _insert_user_message(cur, conversation_id, body.request_id, body.message,
                                                    refs, payload, now)
        spawn = True
        return ({"accepted": True, "duplicate": False, "request_id": body.request_id,
                 "conversation_id": str(conversation_id), "status": "received", "kind": "message",
                 "revision": 1, "context_version": 1, "title": title, "user_message_id": str(message_id),
                 "sequence": sequence}, spawn)


def _accept_message(queue, actor, conversation_id, body, categories):
    spawn = False
    with transaction(queue) as cur:
        _lock_request(cur, body.request_id)
        access = Access(cur, actor)
        existing = _request_by_id(cur, actor, body.request_id)
        if existing:
            payload = _load(existing.get("payload_json"), {})
            if existing["conversation_id"] != conversation_id:
                raise HTTPException(409, "请求标识属于其他会话，请刷新后重试。")
            if _fingerprint(actor, conversation_id, payload, first=False) != existing["request_fingerprint"]:
                raise HTTPException(409, "请求标识已用于其他消息，请刷新后重试。")
            conv = _conversation(cur, actor, conversation_id)
            cur.execute("SELECT id,sequence FROM digital_conversation_message WHERE conversation_id=%s "
                        "AND request_id=%s AND role='user' ORDER BY sequence LIMIT 1",
                        (conversation_id, existing["request_id"]))
            message = cur.fetchone()
            spawn = existing["status"] == "received"
            return ({"accepted": True, "duplicate": True, "request_id": existing["request_id"],
                     "conversation_id": str(conversation_id), "status": existing["status"],
                     "kind": existing["kind"],
                     "revision": conv["revision"], "context_version": conv["context_version"],
                     "title": access.title_view(conv)[0],
                     "user_message_id": str(message["id"]) if message else None,
                     "sequence": message["sequence"] if message else None}, spawn)
        conv = _conversation(cur, actor, conversation_id, lock=True)
        cur.execute("SELECT request_id,status FROM digital_conversation_request WHERE conversation_id=%s "
                    "AND status IN ('received','processing','reconciling') ORDER BY id DESC LIMIT 1",
                    (conversation_id,))
        active = cur.fetchone()
        if active:
            raise HTTPException(409, "该会话正在处理上一条消息，请稍后重试。")
        now = _utcnow()
        payload, display, refs, original = _prepare_operation(cur, actor, access, conv, body, categories, now)
        if payload.get("action_id"):
            cur.execute("SELECT request_id,status FROM digital_conversation_request WHERE conversation_id=%s "
                        "AND action_id=%s AND status='unconfirmed' ORDER BY id DESC LIMIT 1",
                        (conversation_id, payload["action_id"]))
            stale = cur.fetchone()
            if stale and (not body.retry_of or stale["request_id"] != body.retry_of):
                raise HTTPException(409, "该操作结果尚未确认，请先刷新核对。")
        payload["first"] = False
        if original:
            payload["retry_of"] = original["request_id"]
        fingerprint = _fingerprint(actor, conversation_id, payload, first=False)
        cur.execute("UPDATE digital_conversation SET last_message_at=%s,updated_at=%s WHERE id=%s",
                    (now, now, conversation_id))
        _insert_request(cur, actor, body.request_id, conversation_id, fingerprint, payload["kind"], payload,
                        retry_of=body.retry_of, now=now)
        message_id, sequence = _insert_user_message(cur, conversation_id, body.request_id, display, refs,
                                                    payload, now)
        spawn = True
        return ({"accepted": True, "duplicate": False, "request_id": body.request_id,
                 "conversation_id": str(conversation_id), "status": "received",
                 "kind": payload["kind"],
                 "revision": conv["revision"], "context_version": conv["context_version"],
                 "title": access.title_view(conv)[0], "user_message_id": str(message_id),
                 "sequence": sequence}, spawn)


def _action_task_id(action_id):
    return "chat" + sha256(("inspection:" + action_id).encode()).hexdigest()


def _task_row(cur, task_id):
    cur.execute("SELECT task_id,status,total_count,success_count,fail_count,hazard_count,inspection_mode,"
                "project_id,project_count,start_time,end_time,ai_model FROM task WHERE task_id=%s "
                "AND deleted_at IS NULL", (task_id,))
    return cur.fetchone()


def _task_result(action, task, project_name, *, reused):
    status = int(task["status"])
    total = int(task.get("total_count") or 0)
    task_view = {
        "task_id": task["task_id"], "inspection_mode": task.get("inspection_mode"),
        "project_ids": [task["project_id"]] if task.get("project_id") else [],
        "project_count": int(task.get("project_count") or 0),
        "total_count": total, "success_count": int(task.get("success_count") or 0),
        "fail_count": int(task.get("fail_count") or 0),
        "hazard_count": int(task.get("hazard_count") or 0),
        "status": status, "status_name": TASK_STATES[status], "finished": status in (2, 3, 4),
    }
    if status in (2, 3, 4):
        tail = f"{TASK_STATES[status]}，共 {total} 台设备。"
    elif status == 1:
        tail = f"正在检查 {total} 台设备。"
    else:
        tail = f"共 {total} 台设备，尚未开始。"
    prefix = "已沿用原操作，未重复创建任务。" if reused else ""
    return {"code": "DE-01", "role_name": ROLES["DE-01"].name,
            "message": f"{prefix}已为“{project_name}”发起巡检，{tail}",
            "started": True, "project_id": action["project_id"], "project_name": project_name,
            "task": task_view, "action_id": action["action_id"]}


def _execute_inspection_action(queue, actor, action_id, now):
    """以 action_id 的派生任务号执行巡检；重复确认和中断恢复复用同一个任务。"""
    lock_key = "de.action." + action_id
    with transaction(queue) as lock:
        lock.execute("SELECT GET_LOCK(SHA2(CONCAT(DATABASE(),'.de.action.',%s),256),10) acquired",
                     (action_id,))
        if lock.fetchone()["acquired"] != 1:
            raise HTTPException(409, "该操作正在执行，请稍后查看结果。")
        problem = None
        reused = False
        task_id = _action_task_id(action_id)
        with transaction(queue) as cur:
            action = _action_by_id(cur, actor, action_id, lock=True)
            if not action or action["kind"] != "start_inspection":
                raise HTTPException(404, "操作不存在或已失效，请刷新后重试。")
            if not action.get("project_id") or not Access(cur, actor).project_visible([action["project_id"]]):
                raise HTTPException(404, "原项目已不可访问，无法继续操作。")
            if not _employee_active(cur, actor, "DE-01"):
                raise HTTPException(409, "数字巡检员当前未值班，不能发起新的巡检。")
            status = action["status"]
            if status in ("cancelled", "expired", "unconfirmed"):
                problem = "该操作已失效或已取消，请重新核对。"
            elif status == "executed":
                task_row = _task_row(cur, action.get("task_id") or task_id)
                if task_row:
                    return _task_result(action, task_row, Access(cur, actor).project_name(
                        action["project_id"]), reused=True), action_id
                if action.get("result_json"):
                    return _load(action["result_json"], {}), action_id
                problem = "原巡检任务已不可查看，请到工作台账核对。"
            elif status == "pending":
                source = _inspection_source(cur, actor, action["project_id"])
                if now > action["expires_at"] or source is None or \
                        source != _load(action.get("source_version_json"), {}):
                    cur.execute("UPDATE digital_conversation_action SET status='expired',updated_at=%s "
                                "WHERE action_id=%s AND status='pending'", (now, action["action_id"]))
                    problem = "该操作已失效，请重新核对。"
                else:
                    cur.execute("UPDATE digital_conversation_action SET status='executing',updated_at=%s "
                                "WHERE action_id=%s AND status='pending'", (now, action_id))
                    action["status"] = "executing"
            elif status == "executing":
                pass
            else:
                problem = "该操作状态异常，请刷新后重试。"
        if problem:
            raise HTTPException(409, problem)
        with transaction(queue) as cur:
            row = _task_row(cur, task_id)
            source = _inspection_source(cur, actor, action["project_id"])
            existing = row
        if existing:
            reused = True
            if int(existing["status"]) == 0:
                queue.start(task_id, inspection_route(actor), actor["id"])
        else:
            if source is None or source != _load(action.get("source_version_json"), {}):
                with transaction(queue) as cur:
                    cur.execute("UPDATE digital_conversation_action SET status='expired',updated_at=%s "
                                "WHERE action_id=%s AND status='executing'", (now, action_id))
                raise HTTPException(409, "项目巡检条件已变化，请重新核对。")
            with transaction(queue) as cur:
                allowed, _ = de._available_inspection_projects(cur, actor)
            request = InspectionRequest(project_ids=[action["project_id"]], task_type="project")
            queue.create(request, actor["id"], allowed, task_id=task_id)
            queue.start(task_id, inspection_route(actor), actor["id"])
        with transaction(queue) as cur:
            task_row = _task_row(cur, task_id)
            if not task_row:
                raise HTTPException(503, "巡检任务未找到，请稍后核对。")
            project_name = Access(cur, actor).project_name(action["project_id"])
            result = _task_result(action, task_row, project_name, reused=reused)
        return result, action_id


def _process_confirm(queue, actor, req, conv, payload, now):
    action_id = payload.get("action_id") or req.get("action_id")
    if not action_id:
        raise HTTPException(409, "当前没有等待确认的操作。")
    result, action_id = _execute_inspection_action(queue, actor, action_id, now)
    return result, action_id


def _process_cancel(queue, actor, req, conv, payload, now):
    context = _load(conv.get("context_json"), {})
    action_id = payload.get("action_id") or context.get("action_id")
    if not action_id:
        return {"message": "已取消，没有执行任何操作。", "cancelled": True}, None
    with transaction(queue) as cur:
        action = _action_by_id(cur, actor, action_id, lock=True)
        if not action or action.get("conversation_id") != conv["id"]:
            return {"message": "已取消，没有执行任何操作。", "cancelled": True}, None
        project_name = None
        if action.get("project_id") and Access(cur, actor).project_visible([action["project_id"]]):
            project_name = Access(cur, actor).project_name(action["project_id"])
        if action["status"] == "pending":
            cur.execute("UPDATE digital_conversation_action SET status='cancelled',updated_at=%s "
                        "WHERE action_id=%s AND status='pending'", (now, action_id))
            return {"message": "已取消，没有执行任何操作。", "cancelled": True}, action_id
        if action["status"] in ("cancelled", "expired"):
            return {"message": "没有待执行的巡检操作，当前追问已关闭。", "cancelled": True}, action_id
        task = _task_row(cur, action.get("task_id") or _action_task_id(action_id))
        if action["status"] == "executed" and action.get("result_json"):
            stored = dict(_load(action["result_json"], {}))
            stored["message"] = "该操作已完成，未重复执行。"
            return stored, action_id
        if task:
            return _task_result(action, task, project_name or MISSING_NAME, reused=True), action_id
        if action["status"] == "executing":
            return {"message": "操作正在执行，暂时无法取消，请稍后查看结果。",
                    "cancelled": False}, action_id
        return {"message": "操作结果尚未确认，请刷新核对。", "cancelled": False}, action_id


def _process_recheck(queue, actor, req, conv, payload, now):
    action_id = payload.get("action_id")
    with transaction(queue) as cur:
        action = _action_by_id(cur, actor, action_id)
        if not action or action.get("conversation_id") != conv["id"]:
            raise HTTPException(404, "操作不存在或已失效，请重新核对。")
        if action["status"] == "executing":
            raise HTTPException(409, "该操作正在执行，请稍后查看结果。")
        if action["status"] == "executed":
            raise HTTPException(409, "该操作已执行，无需重新核对。")
        if not action.get("project_id") or not Access(cur, actor).project_visible([action["project_id"]]):
            raise HTTPException(409, "原项目授权已变化，请重新说明要办的事。")
        if not _employee_active(cur, actor, "DE-01"):
            raise HTTPException(409, "数字巡检员当前未值班，不能发起新的巡检。")
        if _inspection_source(cur, actor, action["project_id"]) is None:
            raise HTTPException(409, "当前项目不满足发起巡检条件，请重新说明要办的事。")
        project_name = Access(cur, actor).project_name(action["project_id"])
        result = {
            "code": "DE-01", "role_name": ROLES["DE-01"].name,
            "message": f"已重新核对：准备为「{project_name}」发起巡检。确认后回复「执行」，我才会创建并启动任务。",
            "requires_confirmation": True,
            "project": {"project_id": action["project_id"], "project_name": project_name},
            "pending_action": {"action": "start_inspection", "project_id": action["project_id"],
                               "project_name": project_name},
            "context": {"mode": "confirm", "code": "DE-01", "action": "start_inspection",
                        "project_id": action["project_id"]},
        }
        return result, action_id


def _assistant_content(result, fallback=""):
    run = result.get("run")
    if isinstance(run, dict) and run.get("output"):
        return str(run["output"])
    return str(result.get("message") or fallback or "")


def _ensure_new_action(cur, actor, access, conversation_id, result, now):
    context = result.get("context")
    pending = result.get("pending_action")
    if not isinstance(context, dict) or context.get("mode") != "confirm" or not isinstance(pending, dict):
        return
    if context.get("action_id"):
        return
    project_id = pending.get("project_id") or context.get("project_id")
    if not project_id:
        return
    de.ensure_staff(cur, actor, ["DE-01"])
    source = _inspection_source(cur, actor, project_id)
    status = "pending" if source else "expired"
    expires = _expires(now)
    action_id = uuid4().hex
    cur.execute("INSERT INTO digital_conversation_action(action_id,owner_id,org_id,conversation_id,kind,"
                "project_id,payload_json,status,version,source_version_json,expires_at,task_id,result_json,"
                "create_date,updated_at) VALUES(%s,%s,%s,%s,'start_inspection',%s,%s,%s,1,%s,%s,NULL,NULL,%s,%s)",
                (action_id, *de.principal(actor), conversation_id, project_id, _dump(pending), status,
                 _dump(source or {}), expires, now, now))
    context["project_id"] = project_id
    context["action_id"] = action_id
    context["action_version"] = 1
    pending["project_id"] = project_id
    pending["action_id"] = action_id
    pending["action_version"] = 1
    pending["expires_at"] = _iso(expires)
    result["context"] = context
    result["pending_action"] = pending


def _finalize_success(queue, actor, req, result, *, action_done=None, expire_action=None):
    now = _utcnow()
    with transaction(queue) as cur:
        cur.execute("SELECT * FROM digital_conversation_request WHERE id=%s FOR UPDATE", (req["id"],))
        current = cur.fetchone()
        if not current or current["status"] not in ("processing", "reconciling") or \
                current["attempt"] != req["attempt"]:
            return
        cur.execute("SELECT * FROM digital_conversation WHERE id=%s FOR UPDATE",
                    (current["conversation_id"],))
        conv = cur.fetchone()
        if not conv:
            return
        access = Access(cur, actor)
        old_context = _load(conv.get("context_json"), {})
        result = dict(result or {})
        _ensure_new_action(cur, actor, access, conv["id"], result, now)
        if action_done:
            task_id = (result.get("task") or {}).get("task_id") or current.get("task_id")
            cur.execute("UPDATE digital_conversation_action SET status='executed',task_id=%s,result_json=%s,"
                        "updated_at=%s WHERE action_id=%s AND owner_id=%s AND org_id=%s",
                        (task_id, _dump(result), now, action_done, *de.principal(actor)))
        if expire_action and expire_action != action_done:
            cur.execute("UPDATE digital_conversation_action SET status='expired',updated_at=%s "
                        "WHERE action_id=%s AND owner_id=%s AND org_id=%s AND status IN ('pending','unconfirmed')",
                        (now, expire_action, *de.principal(actor)))
        new_context = result.get("context")
        if not isinstance(new_context, dict):
            new_context = {}
        new_action = new_context.get("action_id")
        if new_action:
            cur.execute("UPDATE digital_conversation_action SET status='cancelled',updated_at=%s "
                        "WHERE conversation_id=%s AND status='pending' AND action_id<>%s",
                        (now, conv["id"], new_action))
        else:
            cur.execute("UPDATE digital_conversation_action SET status='cancelled',updated_at=%s "
                        "WHERE conversation_id=%s AND status='pending'", (now, conv["id"]))
        version = int(conv["context_version"])
        if _canonical(old_context) != _canonical(new_context):
            version += 1
        content = _assistant_content(result)
        refs = _source_refs(cur, access, actor, result, kind=current["kind"], content=content)
        run = result.get("run") if isinstance(result.get("run"), dict) else {}
        task = result.get("task") if isinstance(result.get("task"), dict) else {}
        run_id = run.get("run_id")
        task_id = task.get("task_id") or result.get("task_id")
        code = result.get("code") or run.get("code")
        if code not in ROLES:
            code = None
        sequence = _next_sequence(cur, conv["id"])
        cur.execute("INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                    "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                    "VALUES(%s,%s,'assistant',%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (conv["id"], sequence, code, content, _dump(result), PAYLOAD_SCHEMA, _dump(refs),
                     current["request_id"], int(run_id) if run_id else None, task_id, now))
        cur.execute("UPDATE digital_conversation SET context_json=%s,context_schema_version=%s,"
                    "context_version=%s,last_message_at=%s,updated_at=%s WHERE id=%s",
                    (_dump(new_context), SUPPORTED_CONTEXT, version, now, now, conv["id"]))
        action_id = action_done or new_action or current.get("action_id")
        action_version = (new_context.get("action_version") if new_action else
                          (current.get("action_version") or (1 if new_action else None)))
        cur.execute("UPDATE digital_conversation_request SET status='completed',lease_until=NULL,run_id=%s,"
                    "task_id=%s,action_id=%s,action_version=%s,error_code=NULL,error_message=NULL,updated_at=%s "
                    "WHERE id=%s",
                    (int(run_id) if run_id else None, task_id, action_id, action_version, now, current["id"]))


def _finalize_failure(queue, actor, req, code, message, now=None):
    now = now or _utcnow()
    message = str(message or "处理失败，请稍后重试。")
    with transaction(queue) as cur:
        cur.execute("SELECT * FROM digital_conversation_request WHERE id=%s FOR UPDATE", (req["id"],))
        current = cur.fetchone()
        if not current or current["status"] not in ("processing", "reconciling") or \
                current["attempt"] != req["attempt"]:
            return
        cur.execute("SELECT * FROM digital_conversation WHERE id=%s FOR UPDATE",
                    (current["conversation_id"],))
        conv = cur.fetchone()
        if not conv:
            return
        access = Access(cur, actor)
        refs = _retry_source_refs(cur, actor, conv["id"], current["request_id"]) or access.scope_ref()
        payload = {"error": True, "message": message, "status": code,
                   "request_id": current["request_id"], "kind": current["kind"],
                   "retryable": current["kind"] != "confirm"}
        sequence = _next_sequence(cur, conv["id"])
        cur.execute("INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                    "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                    "VALUES(%s,%s,'assistant',NULL,%s,%s,%s,%s,%s,NULL,NULL,%s)",
                    (conv["id"], sequence, message, _dump(payload), PAYLOAD_SCHEMA, _dump(refs),
                     current["request_id"], now))
        cur.execute("UPDATE digital_conversation SET last_message_at=%s,updated_at=%s WHERE id=%s",
                    (now, now, conv["id"]))
        cur.execute("UPDATE digital_conversation_request SET status='failed',lease_until=NULL,"
                    "error_code=%s,error_message=%s,updated_at=%s WHERE id=%s",
                    (str(code)[:64] if code is not None else None, message[:500], now, current["id"]))
        if current.get("action_id"):
            action = _action_by_id(cur, actor, current["action_id"])
            if action:
                if action["status"] == "pending":
                    cur.execute("UPDATE digital_conversation_action SET status='expired',updated_at=%s "
                                "WHERE action_id=%s AND status='pending'", (now, action["action_id"]))
                elif action["status"] == "executing":
                    task = _task_row(cur, action.get("task_id") or _action_task_id(action["action_id"]))
                    if not task:
                        cur.execute("UPDATE digital_conversation_action SET status='expired',updated_at=%s "
                                    "WHERE action_id=%s AND status='executing'", (now, action["action_id"]))


def _mark_status(queue, actor, req, status, message=None):
    now = _utcnow()
    with transaction(queue) as cur:
        cur.execute("SELECT * FROM digital_conversation_request WHERE id=%s FOR UPDATE", (req["id"],))
        current = cur.fetchone()
        if not current or current["status"] not in ("processing", "reconciling"):
            return
        if req.get("attempt") is not None and current["attempt"] != req["attempt"]:
            return
        cur.execute("UPDATE digital_conversation_request SET status=%s,lease_until=NULL,error_code=%s,"
                    "error_message=%s,updated_at=%s WHERE id=%s",
                    (status, "unconfirmed" if status == "unconfirmed" else "reconciling",
                     (message or "")[:500] or None, now, current["id"]))
        if current.get("action_id"):
            action = _action_by_id(cur, actor, current["action_id"])
            if action and action["status"] in ("pending", "executing", "unconfirmed"):
                cur.execute("UPDATE digital_conversation_action SET status=%s,updated_at=%s "
                            "WHERE action_id=%s AND status IN ('pending','executing','unconfirmed')",
                            ("unconfirmed" if status == "unconfirmed" else "executing", now,
                             action["action_id"]))


def _claim_request(queue, actor, request_id):
    with transaction(queue) as cur:
        req = _request_by_id(cur, actor, request_id, lock=True)
        if not req or req["status"] != "received":
            return None
        conv = _conversation(cur, actor, req["conversation_id"], include_deleted=True)
        now = _utcnow()
        if conv.get("deleted_at"):
            cur.execute("UPDATE digital_conversation_request SET status='cancelled',updated_at=%s WHERE id=%s",
                        (now, req["id"]))
            return None
        cur.execute("UPDATE digital_conversation_request SET status='processing',attempt=attempt+1,"
                    "lease_until=%s,updated_at=%s WHERE id=%s AND status='received'",
                    (now + LEASE, now, req["id"]))
        req["status"] = "processing"
        req["attempt"] = int(req["attempt"]) + 1
        req["lease_until"] = now + LEASE
        return req, conv


def _claim_recovery(queue, actor, request_id):
    with transaction(queue) as cur:
        req = _request_by_id(cur, actor, request_id, lock=True)
        if not req or not req.get("action_id") or req["status"] not in ("processing", "reconciling"):
            return None
        now = _utcnow()
        if req.get("lease_until") and req["lease_until"] > now:
            return None
        if req["status"] == "reconciling" and now - req["updated_at"] > RECHECK_WINDOW:
            return None
        conv = _conversation(cur, actor, req["conversation_id"], include_deleted=True)
        cur.execute("UPDATE digital_conversation_request SET status='reconciling',attempt=attempt+1,"
                    "lease_until=%s,updated_at=%s WHERE id=%s",
                    (now + LEASE, now, req["id"]))
        req["status"] = "reconciling"
        req["attempt"] = int(req["attempt"]) + 1
        req["lease_until"] = now + LEASE
        return req, conv


def _dispatch(queue, categories, actor, request_id, recovery=False):
    _EXECUTOR.submit(_run_request, queue, categories, actor["id"], actor["org_id"], request_id, recovery)


def _heartbeat(queue, actor, request_id, attempt, stop):
    while not stop.wait(60):
        try:
            with transaction(queue) as cur:
                cur.execute("UPDATE digital_conversation_request SET lease_until=%s,updated_at=%s "
                            "WHERE owner_id=%s AND org_id=%s AND request_id=%s AND attempt=%s "
                            "AND status IN ('processing','reconciling')",
                            (_utcnow() + LEASE, _utcnow(), *de.principal(actor), request_id, attempt))
        except Exception:
            logger.warning("数字员工会话请求续租失败 request=%s", request_id, exc_info=True)


def _fail_unusable(queue, owner_id, org_id, request_id, message):
    now = _utcnow()
    with transaction(queue) as cur:
        cur.execute("SELECT * FROM digital_conversation_request WHERE owner_id=%s AND org_id=%s "
                    "AND request_id=%s FOR UPDATE", (owner_id, org_id, request_id))
        req = cur.fetchone()
        if not req or req["status"] not in ("received", "processing", "reconciling"):
            return
        cur.execute("SELECT * FROM digital_conversation WHERE id=%s FOR UPDATE", (req["conversation_id"],))
        conv = cur.fetchone()
        if not conv:
            return
        cur.execute("SELECT source_refs_json FROM digital_conversation_message WHERE conversation_id=%s "
                    "AND request_id=%s AND role='user' ORDER BY sequence LIMIT 1",
                    (conv["id"], req["request_id"]))
        found = cur.fetchone()
        refs = _load(found["source_refs_json"]) if found else {"mode": "scope", "scope": {"all": True,
                                                                                           "projects": []}}
        payload = {"error": True, "message": message, "status": 403,
                   "request_id": req["request_id"], "kind": req["kind"], "retryable": False}
        sequence = _next_sequence(cur, conv["id"])
        cur.execute("INSERT INTO digital_conversation_message(conversation_id,sequence,role,emp_code,content,"
                    "payload_json,payload_schema_version,source_refs_json,request_id,run_id,task_id,create_date) "
                    "VALUES(%s,%s,'assistant',NULL,%s,%s,%s,%s,%s,NULL,NULL,%s)",
                    (conv["id"], sequence, message, _dump(payload), PAYLOAD_SCHEMA, _dump(refs),
                     req["request_id"], now))
        cur.execute("UPDATE digital_conversation SET last_message_at=%s,updated_at=%s WHERE id=%s",
                    (now, now, conv["id"]))
        cur.execute("UPDATE digital_conversation_request SET status='failed',lease_until=NULL,"
                    "error_code='forbidden',error_message=%s,updated_at=%s WHERE id=%s",
                    (message[:500], now, req["id"]))
        if req.get("action_id"):
            cur.execute("UPDATE digital_conversation_action SET status='unconfirmed',updated_at=%s "
                        "WHERE action_id=%s AND status IN ('pending','executing','unconfirmed')",
                        (now, req["action_id"]))


def _run_request(queue, categories, owner_id, org_id, request_id, recovery=False):
    stop = threading.Event()
    req = None
    actor = None
    heartbeat = None
    try:
        try:
            actor = _actor_by_id(queue, owner_id, org_id)
        except HTTPException:
            _fail_unusable(queue, owner_id, org_id, request_id, "当前账号已不能使用数字员工，本次请求未继续处理。")
            return
        claimed = _claim_recovery(queue, actor, request_id) if recovery else _claim_request(queue, actor, request_id)
        if not claimed:
            return
        req, conv = claimed
        cache = {}
        heartbeat = threading.Thread(target=_heartbeat, args=(queue, actor, req["request_id"], req["attempt"], stop),
                                     daemon=True, name="de-chat-heartbeat")
        heartbeat.start()
        _process_request(queue, categories, actor, req, conv, cache)
    except HTTPException as exc:
        if req:
            try:
                _mark_status(queue, actor, req, "unconfirmed", str(exc.detail))
            except Exception:
                logger.exception("数字员工会话无法标记为待核对 request=%s", request_id)
    except Exception:
        logger.exception("数字员工会话请求处理异常 request=%s", request_id)
        if req:
            try:
                _mark_status(queue, actor, req, "unconfirmed", "处理异常，结果未确认，请刷新核对。")
            except Exception:
                logger.exception("数字员工会话无法标记为待核对 request=%s", request_id)
    finally:
        stop.set()
        if heartbeat:
            heartbeat.join(timeout=1)


def _process_request(queue, categories, actor, req, conv, cache):
    payload = _load(req.get("payload_json"), {})
    kind = req["kind"]
    now = _utcnow()
    try:
        if kind == "confirm":
            result, action_done = _process_confirm(queue, actor, req, conv, payload, now)
            _finalize_success(queue, actor, req, result, action_done=action_done)
            return
        if kind == "cancel":
            result, _ = _process_cancel(queue, actor, req, conv, payload, now)
            _finalize_success(queue, actor, req, result)
            return
        if kind == "recheck":
            result, old_action = _process_recheck(queue, actor, req, conv, payload, now)
            _finalize_success(queue, actor, req, result, expire_action=old_action)
            return
        context = _load(conv.get("context_json"), {})
        if payload.get("reset_context") or int(conv.get("context_schema_version") or 0) > SUPPORTED_CONTEXT:
            context = {}
        context = {key: value for key, value in context.items()
                   if key in ("mode", "code", "action", "project_id", "category", "query")}
        ctx = de.ChatContext.model_validate(context) if context else None
        if kind == "select_project":
            message = payload.get("project_id") or payload.get("message") or ""
            project_id = payload.get("project_id")
        elif kind == "select_category":
            message = payload.get("category") or payload.get("message") or ""
            project_id = None
        else:
            message = payload.get("message") or ""
            project_id = None
        chat = de.Chat(message=message, project_id=project_id, context=ctx,
                       use_model=bool(payload.get("use_model", True)))
        result = de.chat_employee(queue, categories, actor, chat,
                                  _reidentify(queue, actor["id"], actor["org_id"]))
        _finalize_success(queue, actor, req, result)
    except HTTPException as exc:
        code = exc.status_code
        message = str(exc.detail)
        fresh_actor = actor
        try:
            fresh_actor = _actor_by_id(queue, actor["id"], actor["org_id"])
        except HTTPException:
            fresh_actor = actor
        _finalize_failure(queue, fresh_actor, req, code, message, _utcnow())
    except Exception:
        logger.exception("数字员工会话处理失败 request=%s", req["request_id"])
        _mark_status(queue, actor, req, "unconfirmed", "处理异常，结果未确认，请刷新核对。")


def _request_brief(req):
    if not req:
        return None
    return {"request_id": req["request_id"], "conversation_id": str(req["conversation_id"]),
            "kind": req["kind"], "status": req["status"], "retry_of": req.get("retry_of"),
            "retryable": req["status"] in ("failed", "unconfirmed") and req["kind"] != "confirm",
            "action_id": req.get("action_id"), "create_date": _iso(req["create_date"])}


def _recover_on_read(queue, categories, actor, req, now):
    status = req["status"]
    if status == "received":
        _dispatch(queue, categories, actor, req["request_id"])
        return
    if status not in ("processing", "reconciling"):
        return
    lease = req.get("lease_until")
    if lease and lease > now:
        return
    if req.get("action_id"):
        if status == "reconciling" and now - req["updated_at"] > RECHECK_WINDOW:
            with transaction(queue) as cur:
                current = _request_by_id(cur, actor, req["request_id"], lock=True)
                if not current or current["status"] != "reconciling":
                    return
                if current.get("lease_until") and current["lease_until"] > now:
                    return
                if now - current["updated_at"] <= RECHECK_WINDOW:
                    return
                cur.execute("UPDATE digital_conversation_request SET status='unconfirmed',lease_until=NULL,"
                            "error_code='unconfirmed',error_message=%s,updated_at=%s WHERE id=%s",
                            ("处理中断，结果未确认。请刷新核对或重新处理。", now, current["id"]))
                if current.get("action_id"):
                    cur.execute("UPDATE digital_conversation_action SET status='unconfirmed',updated_at=%s "
                                "WHERE action_id=%s AND status IN ('pending','executing','unconfirmed')",
                                (now, current["action_id"]))
            return
        _dispatch(queue, categories, actor, req["request_id"], recovery=True)
        return
    with transaction(queue) as cur:
        current = _request_by_id(cur, actor, req["request_id"], lock=True)
        if not current or current["status"] not in ("processing", "reconciling"):
            return
        if current.get("lease_until") and current["lease_until"] > now:
            return
        if current["status"] == "processing":
            cur.execute("UPDATE digital_conversation_request SET status='reconciling',lease_until=NULL,"
                        "error_code='reconciling',error_message=%s,updated_at=%s WHERE id=%s AND status='processing'",
                        ("处理中，正在核对结果。", now, current["id"]))
        elif now - current["updated_at"] > RECHECK_WINDOW:
            cur.execute("UPDATE digital_conversation_request SET status='unconfirmed',lease_until=NULL,"
                        "error_code='unconfirmed',error_message=%s,updated_at=%s WHERE id=%s AND status='reconciling'",
                        ("处理中断，结果未确认。请刷新核对或重新处理。", now, current["id"]))


def _snippet(content, query):
    match = re.search(re.escape(query), content, re.IGNORECASE)
    if not match:
        return _fit(" ".join(content.split()), 100)
    start = max(0, match.start() - 30)
    end = min(len(content), match.end() + 50)
    return ("…" if start else "") + " ".join(content[start:end].split()) + ("…" if end < len(content) else "")


def _encode_cursor(snapshot, sort_at, conversation_id, query):
    value = {"v": 1,
             "s": int(snapshot.replace(tzinfo=timezone.utc).timestamp() * 1000),
             "k": int(sort_at.replace(tzinfo=timezone.utc).timestamp() * 1000),
             "i": conversation_id, "q": sha256((query or "").casefold().encode()).hexdigest()[:16]}
    return urlsafe_b64encode(_dump(value).encode()).decode().rstrip("=")


def _decode_cursor(cursor, query):
    try:
        value = json.loads(urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode())
        snapshot = datetime.fromtimestamp(value["s"] / 1000, tz=timezone.utc).replace(tzinfo=None)
        sort_at = datetime.fromtimestamp(value["k"] / 1000, tz=timezone.utc).replace(tzinfo=None)
        conversation_id = int(value["i"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(422, "分页游标无效，请重新加载列表。")
    if value.get("v") != 1:
        raise HTTPException(422, "分页游标版本不受支持，请重新加载列表。")
    if value.get("q") != sha256((query or "").casefold().encode()).hexdigest()[:16]:
        raise HTTPException(409, "搜索条件已更新，请重新搜索。")
    return snapshot, sort_at, conversation_id


def _latest_request(cur, actor, conversation_id):
    cur.execute("SELECT * FROM digital_conversation_request WHERE owner_id=%s AND org_id=%s "
                "AND conversation_id=%s ORDER BY id DESC LIMIT 1", (*de.principal(actor), conversation_id))
    return cur.fetchone()


def _conversation_list(cur, actor, access, query, cursor, limit, now):
    cursor_values = _decode_cursor(cursor, query) if cursor else None
    snapshot = cursor_values[0] if cursor_values else now
    cur.execute("SELECT * FROM digital_conversation WHERE owner_id=%s AND org_id=%s AND deleted_at IS NULL "
                "AND create_date<=%s ORDER BY id", (*de.principal(actor), snapshot))
    rows = cur.fetchall()
    if not rows:
        return {"items": [], "next_cursor": None}
    sort_at = {}
    needing = []
    for row in rows:
        if row["last_message_at"] <= snapshot:
            sort_at[row["id"]] = row["last_message_at"]
        else:
            needing.append(row["id"])
    if needing:
        cur.execute("SELECT conversation_id,MAX(create_date) last_at FROM digital_conversation_message "
                    "WHERE conversation_id IN %s AND create_date<=%s GROUP BY conversation_id",
                    (tuple(needing), snapshot))
        found = {row["conversation_id"]: row["last_at"] for row in cur.fetchall()}
        for row in rows:
            if row["id"] in needing:
                sort_at[row["id"]] = found.get(row["id"]) or row["create_date"]
    q = (query or "").strip()
    titles = {}
    for row in rows:
        title, restricted = access.title_view(row)
        titles[row["id"]] = (title, restricted)
    candidates = {}
    if q:
        qf = q.casefold()
        for row in rows:
            title, restricted = titles[row["id"]]
            if not restricted and qf in title.casefold():
                candidates[row["id"]] = {"source": "title", "preview": title,
                                         "message_id": None, "role": None}
        cur.execute(
            "SELECT m.id,m.conversation_id,m.sequence,m.role,m.content,m.source_refs_json,m.create_date "
            "FROM digital_conversation_message m JOIN digital_conversation c ON c.id=m.conversation_id "
            "WHERE c.owner_id=%s AND c.org_id=%s AND c.deleted_at IS NULL AND c.create_date<=%s "
            "AND m.create_date<=%s AND m.content LIKE %s ORDER BY m.create_date DESC,m.sequence DESC",
            (*de.principal(actor), snapshot, snapshot, _like(q)))
        for row in cur.fetchall():
            cid = row["conversation_id"]
            if cid in candidates and candidates[cid]["message_id"]:
                continue
            content = row.get("content") or ""
            if qf not in content.casefold():
                continue
            if not access.refs_visible(_load(row.get("source_refs_json"), {})):
                continue
            candidates[cid] = {"source": "message", "preview": _snippet(content, q),
                               "message_id": str(row["id"]), "role": row["role"]}
        rows = [row for row in rows if row["id"] in candidates]
    if cursor_values:
        _, before_sort, before_id = cursor_values
        rows = [row for row in rows
                if (sort_at[row["id"]], row["id"]) < (before_sort, before_id)]
    rows.sort(key=lambda row: (sort_at[row["id"]], row["id"]), reverse=True)
    page = rows[:limit + 1]
    more = len(page) > limit
    page = page[:limit]
    items = []
    for row in page:
        title, restricted = titles[row["id"]]
        latest = _latest_request(cur, actor, row["id"])
        active = latest if latest and latest["status"] in ("received", "processing", "reconciling", "unconfirmed") else None
        item = {"id": str(row["id"]), "title": title, "title_restricted": restricted,
                "title_source": row["title_source"], "revision": row["revision"],
                "last_message_at": _iso(row["last_message_at"]),
                "create_date": _iso(row["create_date"]),
                "active_request": _request_brief(active)}
        if q:
            item.update(candidates[row["id"]])
        items.append(item)
    next_cursor = None
    if more and page:
        last = page[-1]
        next_cursor = _encode_cursor(snapshot, sort_at[last["id"]], last["id"], q)
    return {"items": items, "next_cursor": next_cursor}


def _message_window(cur, actor, access, conversation_id, before, after, around_message_id, limit):
    cur.execute("SELECT MIN(sequence) min_sequence,MAX(sequence) latest_sequence "
                "FROM digital_conversation_message WHERE conversation_id=%s", (conversation_id,))
    bounds = cur.fetchone() or {}
    latest_sequence = bounds.get("latest_sequence") or 0
    min_sequence = bounds.get("min_sequence") or 1
    around = None
    if around_message_id:
        cur.execute("SELECT * FROM digital_conversation_message WHERE id=%s AND conversation_id=%s",
                    (around_message_id, conversation_id))
        around = cur.fetchone()
        if not around or not access.refs_visible(_load(around.get("source_refs_json"), {})):
            raise HTTPException(404, "消息不可查看，可能已超出当前授权范围。")
        older_limit = limit // 2 + 1
        newer_limit = limit - older_limit
        cur.execute("SELECT * FROM digital_conversation_message WHERE conversation_id=%s "
                    "AND sequence<=%s ORDER BY sequence DESC LIMIT %s",
                    (conversation_id, around["sequence"], older_limit + 1))
        older = cur.fetchall()
        has_more_before = len(older) > older_limit
        older = older[:older_limit][::-1]
        cur.execute("SELECT * FROM digital_conversation_message WHERE conversation_id=%s "
                    "AND sequence>%s ORDER BY sequence ASC LIMIT %s",
                    (conversation_id, around["sequence"], newer_limit + 1))
        newer = cur.fetchall()
        has_more_after = len(newer) > newer_limit
        newer = newer[:newer_limit]
        rows = older + newer
    elif before is not None:
        cur.execute("SELECT * FROM digital_conversation_message WHERE conversation_id=%s "
                    "AND sequence<%s ORDER BY sequence DESC LIMIT %s", (conversation_id, before, limit + 1))
        rows = cur.fetchall()
        has_more_before = len(rows) > limit
        rows = rows[:limit][::-1]
        last_sequence = rows[-1]["sequence"] if rows else before
        has_more_after = last_sequence < latest_sequence
    elif after is not None:
        cur.execute("SELECT * FROM digital_conversation_message WHERE conversation_id=%s "
                    "AND sequence>%s ORDER BY sequence ASC LIMIT %s", (conversation_id, after, limit + 1))
        rows = cur.fetchall()
        has_more_after = len(rows) > limit
        rows = rows[:limit]
        has_more_before = bool(rows) and rows[0]["sequence"] > min_sequence
    else:
        cur.execute("SELECT * FROM digital_conversation_message WHERE conversation_id=%s "
                    "ORDER BY sequence DESC LIMIT %s", (conversation_id, limit + 1))
        rows = cur.fetchall()
        has_more_before = len(rows) > limit
        rows = rows[:limit][::-1]
        has_more_after = False
    views = [_message_view(cur, actor, access, row) for row in rows]
    return {"items": views, "before_cursor": views[0]["sequence"] if views else None,
            "after_cursor": views[-1]["sequence"] if views else None,
            "has_more_before": has_more_before, "has_more_after": has_more_after,
            "latest_sequence": latest_sequence}


def _request_status(queue, categories, actor, request_id, conversation_id=None):
    with transaction(queue) as cur:
        req = _request_by_id(cur, actor, request_id)
        if not req or (conversation_id and req["conversation_id"] != conversation_id):
            raise HTTPException(404, "未找到该发送记录。")
        conv = _conversation(cur, actor, req["conversation_id"], include_deleted=True)
        if conv.get("deleted_at"):
            raise HTTPException(404, "会话已删除，请新开一个会话。")
    _recover_on_read(queue, categories, actor, req, _utcnow())
    with transaction(queue) as cur:
        req = _request_by_id(cur, actor, request_id)
        if not req:
            raise HTTPException(404, "未找到该发送记录。")
        return _request_view(cur, actor, Access(cur, actor), req, _utcnow())


def conversation_router(queue, categories):
    global _categories
    _categories = categories

    def no_store(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/ai/de", tags=["数字员工历史会话"], dependencies=[Depends(no_store)])
    current = identity(queue)

    def require_user(actor=Depends(current)):
        if not can_use_digital(actor):
            raise HTTPException(403, "数字员工仅限业务主账号使用，请在原业务页面处理本人事项。")
        return actor

    @router.get("/conversations")
    def conversations(q: str | None = Query(None, max_length=100), cursor: str | None = Query(None, max_length=1024),
                      limit: int = Query(LIST_LIMIT, ge=1, le=LIST_LIMIT_MAX), actor=Depends(require_user)):
        query = (q or "").strip()
        if q is not None and not query:
            query = ""
        with transaction(queue) as cur:
            access = Access(cur, actor)
            return _conversation_list(cur, actor, access, query or None, cursor, limit, _utcnow())

    @router.post("/conversations", status_code=202)
    def create_conversation(body: ConversationPost, actor=Depends(require_user)):
        result, spawn = _accept_first(queue, actor, body)
        if spawn:
            _dispatch(queue, categories, actor, body.request_id)
        return result

    @router.post("/conversations/{conversation_id}/messages", status_code=202)
    def post_message(conversation_id: int, body: MessagePost, actor=Depends(require_user)):
        if conversation_id <= 0:
            raise HTTPException(422, "会话编号无效。")
        result, spawn = _accept_message(queue, actor, conversation_id, body, categories)
        if spawn:
            _dispatch(queue, categories, actor, body.request_id)
        return result

    @router.get("/conversation-requests/{request_id}")
    def request_lookup(request_id: str, actor=Depends(require_user)):
        return _request_status(queue, categories, actor, request_id)

    @router.get("/conversations/{conversation_id}/requests/{request_id}")
    def request_in_conversation(conversation_id: int, request_id: str, actor=Depends(require_user)):
        return _request_status(queue, categories, actor, request_id, conversation_id)

    @router.get("/conversations/{conversation_id}")
    def conversation_detail(conversation_id: int, actor=Depends(require_user)):
        if conversation_id <= 0:
            raise HTTPException(422, "会话编号无效。")
        with transaction(queue) as cur:
            conv = _conversation(cur, actor, conversation_id)
            access = Access(cur, actor)
            now = _utcnow()
            view = _conversation_view(cur, actor, access, conv, now, pending=True)
            view["context_schema_version"] = conv["context_schema_version"]
            active = _active_request(cur, actor, conversation_id)
            view["active_request"] = _request_brief(active)
            return view

    @router.get("/conversations/{conversation_id}/messages")
    def conversation_messages(conversation_id: int, before: int | None = Query(None, gt=0),
                              after: int | None = Query(None, gt=0),
                              around_message_id: int | None = Query(None, gt=0),
                              limit: int = Query(MESSAGE_LIMIT, ge=1, le=MESSAGE_LIMIT_MAX),
                              actor=Depends(require_user)):
        if conversation_id <= 0:
            raise HTTPException(422, "会话编号无效。")
        if sum(value is not None for value in (before, after, around_message_id)) > 1:
            raise HTTPException(422, "每次只能按一个消息位置读取。")
        with transaction(queue) as cur:
            conv = _conversation(cur, actor, conversation_id)
            access = Access(cur, actor)
            return _message_window(cur, actor, access, conv["id"], before, after, around_message_id, limit)

    @router.patch("/conversations/{conversation_id}")
    def rename_conversation(conversation_id: int, body: RenameConversation, actor=Depends(require_user)):
        problem = _title_problem(body.title)
        if problem:
            raise HTTPException(422, problem)
        with transaction(queue) as cur:
            conv = _conversation(cur, actor, conversation_id, lock=True)
            if body.revision != conv["revision"]:
                raise HTTPException(409, "标题已被其他页面修改，请刷新后重试。")
            access = Access(cur, actor)
            now = _utcnow()
            cur.execute("UPDATE digital_conversation SET title=%s,title_source='manual',title_template=NULL,"
                        "title_refs_json=%s,visibility_scope_json=%s,revision=revision+1,updated_at=%s WHERE id=%s",
                        (body.title, _dump([]), _dump(access.scope_ref()), now, conversation_id))
            cur.execute("SELECT * FROM digital_conversation WHERE id=%s", (conversation_id,))
            updated = cur.fetchone()
            view = _conversation_view(cur, actor, access, updated, _utcnow(), pending=True)
            view["context_schema_version"] = updated["context_schema_version"]
            active = _active_request(cur, actor, conversation_id)
            view["active_request"] = _request_brief(active)
            return view

    @router.delete("/conversations/{conversation_id}")
    def delete_conversation(conversation_id: int, body: DeleteConversation, actor=Depends(require_user)):
        with transaction(queue) as cur:
            cur.execute("SELECT * FROM digital_conversation WHERE id=%s AND owner_id=%s AND org_id=%s FOR UPDATE",
                        (conversation_id, *de.principal(actor)))
            conv = cur.fetchone()
            if not conv:
                raise HTTPException(404, "会话不存在或已删除。")
            if conv.get("deleted_at"):
                return {"id": str(conversation_id), "deleted": True, "revision": conv["revision"]}
            if body.revision != conv["revision"]:
                raise HTTPException(409, "会话已被其他页面修改，请刷新后重试。")
            now = _utcnow()
            cur.execute("UPDATE digital_conversation SET deleted_at=%s,updated_at=%s,revision=revision+1,"
                        "context_json=%s,context_version=context_version+1 WHERE id=%s",
                        (now, now, _dump({}), conversation_id))
            cur.execute("UPDATE digital_conversation_request SET status='cancelled',updated_at=%s "
                        "WHERE conversation_id=%s AND status='received'", (now, conversation_id))
            cur.execute("UPDATE digital_conversation_action SET status='cancelled',updated_at=%s "
                        "WHERE conversation_id=%s AND status='pending'", (now, conversation_id))
            return {"id": str(conversation_id), "deleted": True, "revision": conv["revision"] + 1}

    return router
