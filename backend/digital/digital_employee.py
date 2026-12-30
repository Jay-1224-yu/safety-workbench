"""业务主账号的数字员工。业务表只读，名册、台账和收件箱独立落库。"""
from dataclasses import dataclass
from datetime import date, timedelta
from difflib import SequenceMatcher
from hashlib import sha256
import json
import re
from time import perf_counter
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import Field, ValidationError, model_validator

import backend.digital.digital_tools as tools
from backend.digital.digital_results import compose, plain
from backend.digital.digital_model import VERSION as MODEL_VERSION, enrich
from backend.platform.ai_models import DEEPSEEK_MODEL
from backend.digital.draft_exports import download
from backend.knowledge.knowledge import case_visible
from backend.platform.project_names import project_label
from backend.inspection.remediation import LIST_SOURCE, flow_scope
from backend.platform.role_permissions import can_use_digital
from backend.inspection.inspection_tasks import InspectionRequest
from backend.inspection.project_inspection import inspection_route
from backend.platform.workflow_access import Input, Name, authorize_page, bearer, identity, project_access, task_scope, transaction

MAX_STEPS = 3
KB_RELEVANCE_VERSION = "kb-topic-v4-plain"
FORBIDDEN_TOOLS = {
    "approve": "审批签字", "delete": "删除数据", "set_permission": "变更权限",
    "set_threshold": "更改阈值", "assign_to_self": "给自己派活",
}


@dataclass(frozen=True)
class Role:
    name: str
    purpose: str
    level: str
    inputs: type[Input]
    pipeline: tuple[str, ...]


ROLES = {
    "DE-06": Role("数字报告员", "汇总巡检趋势、高频隐患和证据，提供简报与文件下载。", "L0", tools.Brief, ("stats", "report")),
    "DE-04": Role("数字催办员", "按期限和办理轮次生成分级催办话术。", "L1", tools.ProjectFilter, ("urge_plan",)),
    "DE-03": Role("数字资料员", "检查整改照片、说明和施工许可材料是否齐全。", "L1", tools.ProjectFilter, ("rect_materials",)),
    "DE-02": Role("数字复核员", "整理待审明细，提取本轮复核依据与置信度。", "L1", tools.ProjectFilter, ("rect_review_queue",)),
    "DE-01": Role("数字巡检员", "按项目风险和近期巡检情况推荐设备与抽检量。", "L1", tools.Ranking, ("risk_rank",)),
    "DE-05": Role("数字调度员", "按隐患类别、岗位、工种和当班区域推荐负责人。", "L1", tools.DispatchRequest, ("dispatch_suggest",)),
    "DE-07": Role("数字讲解员", "按现场场景和读者查找已核验的规范原文。", "L0", tools.Question, ("kb_ask",)),
}

# 只接受内置函数，不将用户文字当工具名、SQL、URL 或计划。
TOOLS = {
    "stats": ("读取巡检统计", "L0", "批次"),
    "report": ("生成简报与证据索引", "L0", "条目"),
    "urge_plan": ("整理临期与逾期工单", "L1", "组"),
    "rect_materials": ("核对本轮材料登记", "L1", "组"),
    "rect_review_queue": ("读取待复核与待审记录", "L1", "组"),
    "risk_rank": ("计算风险与点位排序", "L1", "个项目"),
    "dispatch_suggest": ("匹配可办理人员", "L1", "组"),
    "kb_ask": ("检索已核验条款", "L0", "条"),
}
TOOL_IMPL = {
    "stats": tools.stats, "report": tools.write_report, "risk_rank": tools.risk_rank,
    "urge_plan": lambda job: tools.flow_work(job, "reminder"),
    "rect_materials": lambda job: tools.flow_work(job, "materials"),
    "rect_review_queue": lambda job: tools.flow_work(job, "review"),
    "dispatch_suggest": tools.dispatch_suggest, "kb_ask": tools.kb_ask,
}


class Run(Input):
    code: str = Field(min_length=1, max_length=24)
    input: dict = Field(default_factory=dict)
    supersedes: int | None = Field(None, gt=0, strict=True)
    use_model: bool = Field(True, strict=True)


class Decision(Input):
    run_id: int = Field(gt=0, strict=True)
    action: Literal["accepted", "modified", "rejected", "采纳", "修改", "驳回"]
    text: str = Field("", max_length=16000)
    manual_seconds: int | None = Field(None, ge=1, le=86400, strict=True)
    review_seconds: int | None = Field(None, ge=0, le=86400, strict=True)

    @model_validator(mode="after")
    def validate_decision(self):
        self.action = {"采纳": "accepted", "修改": "modified", "驳回": "rejected"}.get(self.action, self.action)
        if self.action == "modified" and not self.text:
            raise ValueError("请填写修改后的建议。")
        if self.action == "accepted" and self.text:
            raise ValueError("填写了修改内容，请选择修改后采纳。")
        if (self.manual_seconds is None) != (self.review_seconds is None):
            raise ValueError("请同时填写人工原耗时和本次确认耗时，或都留空。")
        return self


class RunFeedback(Input):
    run_id: int = Field(gt=0, strict=True)
    feedback_type: Literal["helpful", "irrelevant", "incomplete", "incorrect"]
    comment: str = Field("", max_length=500)


class Duty(Input):
    status: Literal["active", "rest", "disabled"]


class InspectionConversation(Input):
    """自然语言发起一次指定项目的巡检。"""
    message: str = Field(min_length=1, max_length=500)
    project_id: Name | None = None


EmployeeCode = Literal["DE-01", "DE-02", "DE-03", "DE-04", "DE-05", "DE-06", "DE-07"]


class EmployeeConversation(Input):
    """把对话消息交给指定的数字员工岗位。"""
    code: EmployeeCode
    message: str = Field(min_length=1, max_length=1000)
    project_id: Name | None = None


class ChatContext(Input):
    """上一轮页面带回的续接信息，只用于补参数和确认；服务端仍会重新鉴权。"""
    mode: Literal["confirm", "project", "category"] | None = None
    code: EmployeeCode | None = None
    action: Literal["start_inspection"] | None = None
    project_id: Name | None = None
    category: str | None = Field(None, max_length=80)
    query: str | None = Field(None, max_length=1000)


class Chat(Input):
    """一个入口接待七个数字岗位，写入业务数据前先请本人确认。"""
    message: str = Field(min_length=1, max_length=1000)
    project_id: Name | None = None
    context: ChatContext | None = None
    use_model: bool = True


CHAT_ROLES = ("DE-01", "DE-02", "DE-03", "DE-04", "DE-05", "DE-06", "DE-07")
CHAT_INBOX = re.compile(r"(?:还有什么|有哪些|哪些|多少|查看|看看).{0,8}(?:等我|要我|待我)?确认|"
                        r"(?:待|等)我确认|待确认.{0,4}(?:建议|列表|事项)")
CHAT_CONFIRM = re.compile(r"(?:确认执行|确认巡检|确认发起|确认|执行巡检|执行|开始吧|开始|可以|好的|好|继续|发起吧|发起|巡吧|就这样)[。！!，,\s]*")
CHAT_CANCEL = re.compile(r"(?:取消|不用了|算了|停止|不执行|先不|不要了)[。！!，,\s]*")
CHAT_DIRECT_INSPECTION = re.compile(r"发起|开始(?:巡检|检查)?|执行巡检|现在(?:就)?巡|直接巡|去巡检|巡一下|检查.{0,6}(?:项目|隐患)")
CHAT_INTENTS = {
    "DE-06": ((r"简报|日报|周报|月报", 4), (r"报告", 3), (r"统计|汇总|趋势|销项率|多少台|多少批", 2)),
    "DE-04": ((r"催办|催一下|催一催|督办", 4), (r"拖着|没改|还没.{0,4}(?:改|处理|完成)|逾期|超期|快到期|临近截止", 3)),
    "DE-03": ((r"材料|资料|照片|许可证", 3), (r"缺项|不全|不齐|待补", 2)),
    "DE-02": ((r"复核|待复核|待审|待审核|初判|置信度|审核清单", 4), (r"审哪些|哪些.{0,4}审", 2)),
    "DE-05": ((r"派谁|派个|派单|指派|分配|调度", 4), (r"负责人|谁负责", 4)),
    "DE-07": ((r"规范|标准|条款|原文|依据|讲解|什么意思|适用|为什么|为何|作用|原因|安全帽|安全带|安全网|临时用电|脚手架|基坑|洞口", 3),
              (r"项目(?:概况|介绍|情况|信息|详情)", 3), (r"怎么|如何", 2)),
    "DE-01": ((r"巡检|巡查|抽检|先巡|巡哪|巡一下|风险最高|哪个项目|隐患", 2),),
}
CHAT_CATEGORY_ALIASES = {"临时用电": "施工用电", "临电": "施工用电"}
CHAT_PROJECT_OVERVIEW = re.compile(r"(?:讲解|介绍|概述|了解).{0,6}项目|项目(?:概况|介绍|情况|信息|详情)")


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def principal(actor):
    return actor["id"], actor["org_id"]


def get_role(code):
    if code not in ROLES:
        raise HTTPException(404, f"没有工号为 {code} 的数字员工。")
    return ROLES[code]


def validate_input(role, payload):
    try:
        data = role.inputs.model_validate(payload)
    except ValidationError as exc:
        err = exc.errors()[0]
        key = str(err["loc"][0]) if err["loc"] else ""
        labels = {"top": "项目数", "capacity": "设备上限", "days": "报告天数", "category": "隐患类别",
                  "project_id": "项目", "question": "问题", "staff": "当班人员", "site": "作业场景",
                  "subject": "专题关键词", "audience": "讲解对象"}
        if err["type"] == "extra_forbidden":
            raise HTTPException(422, "包含岗位未开放的参数。") from None
        raise HTTPException(422, f"请正确填写{labels.get(key, '岗位参数')}。") from None
    if isinstance(data, tools.DispatchRequest):
        data.staff.sort(key=lambda p: p.user_id)
    return data


def ensure_staff(cur, actor, codes):
    # 安装脚本只建表，各主账号首次打开时按固定岗位登记。切换状态不会被刷新覆盖。
    cur.execute("SELECT code FROM digital_employee WHERE owner_id=%s AND org_id=%s", principal(actor))
    present = {r["code"] for r in cur.fetchall()}
    for code in codes:
        if code not in present:
            role = get_role(code)
            cur.execute("INSERT INTO digital_employee(owner_id,org_id,code,role_name,level,tools_json) "
                        "VALUES(%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE code=code",
                        (*principal(actor), code, role.name, role.level, encoded(role.pipeline)))


def guard(role, employee):
    plan = role.pipeline
    if not plan or len(plan) > MAX_STEPS or len(set(plan)) != len(plan):
        return "工具步骤超限或重复，已停用该岗位，请人工排查。"
    if (employee["level"] != role.level or role.level not in ("L0", "L1")
            or json.loads(employee["tools_json"]) != list(plan)):
        return "岗位权限或工具清单不一致，已停用该岗位，请人工排查。"
    for name in plan:
        if (name in FORBIDDEN_TOOLS or name not in TOOLS or name not in TOOL_IMPL
                or TOOLS[name][1] not in ("L0", role.level)):
            return "检测到越权工具，已停用该岗位，请人工排查。"


def _role_pipeline(job, role):
    job.project_name = job.project()
    steps = []
    for name in role.pipeline:
        start = perf_counter()
        count = TOOL_IMPL[name](job)
        label, _, unit = TOOLS[name]
        steps.append(dict(tool=name, label=label, ok=True, count=count, unit=unit,
                          duration_ms=round((perf_counter() - start)*1000)))
    if not job.result.get("summary"):
        raise HTTPException(503, "工具没有返回可核实的结果，请人工检查。")
    if job.project_name:
        job.result["project_name"] = job.project_name
    return steps


def conditions(actor, code=None):
    query = "r.owner_id=%s AND r.org_id=%s"
    args = principal(actor)
    if code:
        get_role(code)
        query += " AND r.emp_code=%s"
        args += (code,)
    return query, args


def visible(cur, actor, rows):
    """按当前授权批查台账引用。任一来源失效时整条隐藏，避免从历史汇总反推私有记录。"""
    if not rows:
        return []
    for row in rows:
        row["refs"] = json.loads(row.pop("scope_json"))
    def ids(name):
        return {v for row in rows for v in row["refs"].get(name, [])}
    def available(sql, args):
        cur.execute(sql, args)
        return {r["id"] for r in cur.fetchall()}
    allowed = {}
    pids = ids("projects")
    if pids:
        scope = project_access(cur, actor, "projects")
        allowed["projects"] = pids if scope is None else pids.intersection(scope)
    lists = ids("flows")
    if lists:
        clause, args = flow_scope(actor)
        allowed["flows"] = available("SELECT l.id FROM rectification_list l" + LIST_SOURCE + clause +
                                     " AND t.deleted_at IS NULL AND l.id IN %s", (*args, tuple(lists)))
    tasks = ids("tasks")
    if tasks:
        clause, args = task_scope(cur, actor, "reports")
        allowed["tasks"] = available("SELECT t.task_id id FROM task t WHERE t.deleted_at IS NULL AND t.task_id IN %s"
                                     + clause, (tuple(tasks), *args))
    docs = ids("documents")
    if docs:
        allowed["documents"] = available(
            "SELECT d.id FROM knowledge_document d WHERE d.id IN %s AND d.enabled=1 AND d.verified=1"
            " AND d.effective_from<=CURDATE() AND (d.effective_to IS NULL OR d.effective_to>=CURDATE())"
            " AND (d.org_id IS NULL OR d.org_id=%s) AND " + case_visible("d"), (tuple(docs), actor["org_id"]))
    people = {}
    current_details = {}
    if lists:
        cur.execute("SELECT d.id,r.list_id,d.current_node,d.round_no,f.id feedback,r.deadline,d.completed_at "
                    "FROM rectification_detail d JOIN rectification r ON r.id=d.rectification_id "
                    "LEFT JOIN rectification_feedback f ON f.detail_id=d.id AND f.round_no=d.round_no "
                    "WHERE r.list_id IN %s ORDER BY d.id", (tuple(lists),))
        current_details = {d['id']: d for d in cur.fetchall()}
    result = []
    for row in rows:
        refs = row["refs"]
        row['stale'] = False
        row['source_revision'] = None
        if refs.get('flows') and row.get('output_type') == 'pending_confirm' and not row.get('human_action'):
            row['source_revision'] = sha256(encoded([
                {**detail, 'deadline': str(detail['deadline']), 'completed_at': str(detail['completed_at'])}
                for detail in current_details.values() if detail['list_id'] in refs['flows']]).encode()).hexdigest()
            row['stale'] = not bool(refs.get('workflow'))
            for snapshot in refs.get('workflow', []):
                current = current_details.get(snapshot['id'])
                if not current or current['completed_at'] or snapshot != dict(
                        id=current['id'], node=current['current_node'], round=current['round_no'],
                        feedback=current['feedback'], deadline=str(current['deadline'])):
                    row['stale'] = True
        if any(not set(refs.get(name, ())) <= values for name, values in allowed.items()):
            continue
        if refs.get("people"):
            pid = refs["projects"][0]
            if pid not in people:
                people[pid] = {r["user_id"] for r in tools.candidates(cur, actor, pid) if r["independent"]}
            if not set(refs["people"]) <= people[pid]:
                continue
        result.append(row)
    return result


def present(cur, rows):
    pids = {pid for r in rows for pid in r["refs"]["projects"]}
    names = {}
    if pids:
        cur.execute("SELECT project_id,project_name FROM project WHERE project_id IN %s", (tuple(pids),))
        names = {r["project_id"]: r["project_name"] for r in cur.fetchall()}
    for row in rows:
        row.pop("refs")
        for key in ("input", "steps", "output"):
            row[key] = json.loads(row.pop(key + "_json"))
        data = row.pop("output")
        row["result"] = data
        pid = row["input"].get("project_id")
        if pid:
            data["project_name"] = project_label(pid, names.get(pid), data.get("project_name"))
        lines = [data["title"], data.get("project_name"), data["summary"]]
        for item in data["items"]:
            pid = item.get("project_id")
            if pid:
                item["project_name"] = project_label(pid, names.get(pid), item.get("project_name"))
            lines.append(" · ".join(filter(None, [item.get("project_name"), item["title"]])))
            lines.append(item["text"])
        for paragraph in data.get("analysis", []):
            ref = paragraph.get("reference", {})
            index = ref.get("item_index")
            source = data["items"][index] if index is not None else {}
            paragraph["source_label"] = " · ".join(filter(None, (
                source.get("project_name"), source.get("title"), ref.get("detail"))))
        row["original"] = "\n".join(x for x in lines if x)
        data["final"] = compose(row["code"], data)
        row["output"] = plain(data["final"], data.get("project_name"))
        if row.get("human_action") == "modified" and row.get("human_text"):
            row["output"] = row["human_text"]
    return rows


COLUMNS = ("r.id run_id,r.owner_id,r.emp_code code,r.role_name,r.level,r.trigger_type,r.input_json,"
           "r.steps_json,r.scope_json,r.output_json,r.output_type,r.duration_ms,r.cost,r.tokens,"
           "r.human_action,r.human_by,r.human_text,r.handled_at,r.manual_seconds,r.review_seconds,r.create_date")


def feedback_rows(cur, actor, run_id):
    try:
        cur.execute("SELECT feedback_type,comment,create_date,updated_at FROM digital_run_feedback "
                    "WHERE owner_id=%s AND org_id=%s AND run_id=%s", (*principal(actor), run_id))
        return cur.fetchall()
    except Exception as exc:
        if "digital_run_feedback" in str(exc) and ("exist" in str(exc) or "1146" in str(exc)):
            return []
        raise


def lookup(cur, actor, rid, lock=False):
    where, args = conditions(actor)
    cur.execute("SELECT " + COLUMNS + " FROM digital_run r WHERE " + where + " AND r.id=%s" +
                (" FOR UPDATE" if lock else ""), (*args, rid))
    rows = visible(cur, actor, cur.fetchall())
    if not rows:
        raise HTTPException(404, "记录不存在，或原始数据已无权查看。")
    result = present(cur, rows)[0]
    result["feedback"] = feedback_rows(cur, actor, rid)
    return result


def history(cur, actor, code, before, pending):
    where, args = conditions(actor, code)
    join = " JOIN digital_inbox b ON b.run_id=r.id AND b.handled_at IS NULL" if pending else ""
    if before:
        where += " AND r.id<%s"
        args += (before,)
    cur.execute("SELECT " + COLUMNS + " FROM digital_run r" + join + " WHERE " + where +
                " ORDER BY r.id DESC LIMIT 21", args)
    block = cur.fetchall()
    cursor = block[19]["run_id"] if len(block) > 20 else None
    return dict(items=present(cur, visible(cur, actor, block[:20])), next_before=cursor)


def metrics(cur, actor, now):
    today = now.date()
    where, args = conditions(actor)
    cur.execute("SELECT r.emp_code code,r.output_type,r.human_action,r.duration_ms,r.create_date,"
                "r.manual_seconds,r.review_seconds,r.scope_json FROM digital_run r WHERE " + where +
                " AND (r.create_date>=%s OR (r.output_type='pending_confirm' AND r.human_action IS NULL))",
                (*args, today - timedelta(days=13)))
    rows = visible(cur, actor, cur.fetchall())
    for code in ROLES:
        mine = [r for r in rows if r["code"] == code]
        samples = [r for r in mine if r["create_date"].date() >= today - timedelta(days=13)
                   and r["output_type"] == "pending_confirm" and not r['stale']]
        accepted = sum(r["human_action"] in ("accepted", "modified") for r in samples)
        modified = sum(r["human_action"] == "modified" for r in samples)
        timing = [r for r in samples if r["manual_seconds"] is not None]
        saved = sum(r["manual_seconds"] - r["duration_ms"]/1000 - r["review_seconds"] for r in timing)
        yield code, dict(today=sum(r["create_date"].date() == today for r in mine),
                         pending=sum(r["output_type"] == "pending_confirm" and not r["human_action"] for r in mine),
                         samples=len(samples), accepted=accepted, modified=modified, timed=len(timing),
                         adoption=round(100*accepted/len(samples), 1) if samples else None,
                         rework=round(100*modified/len(samples), 1) if samples else None,
                         saved_seconds=round(saved, 2) if timing else None)


def moment(cur):
    cur.execute("SELECT CONVERT_TZ(UTC_TIMESTAMP(3),'+00:00','+08:00') moment")
    return cur.fetchone()["moment"]


def _current_actor(actor, reidentify):
    if not reidentify:
        return actor
    refreshed = reidentify()
    if (principal(refreshed) != principal(actor) or actor["role_type"] != refreshed["role_type"]
            or not can_use_digital(refreshed)):
        raise HTTPException(403, "调用期间账号权限已变化，请刷新后重新核对。")
    return refreshed


def _normalized_project_text(value):
    return ''.join(ch.casefold() for ch in str(value) if ch.isalnum() or '\u4e00' <= ch <= '\u9fff')


def _project_name_variants(value):
    normalized = _normalized_project_text(value)
    variants = {normalized} if normalized else set()
    for suffix in ('项目施工现场', '施工现场', '项目', '工程', '工地'):
        if normalized.endswith(suffix) and len(normalized) > len(suffix) + 1:
            variants.add(normalized[:-len(suffix)])
    return variants


def _project_match_candidates(message, projects):
    text = _normalized_project_text(message)
    if not text:
        return []
    scored = []
    for project in projects:
        name = str(project.get("project_name") or '').strip()
        variants = _project_name_variants(name)
        score = 0.0
        for variant in variants:
            if not variant:
                continue
            if variant in text:
                score = 1.0
                break
            # 比较项目名称附近的连续文字，兼容用户省略“项目”、错一个字或少写后缀。
            low = max(2, len(variant) - 2)
            high = min(len(text), len(variant) + 2)
            for size in range(low, high + 1):
                for start in range(0, len(text) - size + 1):
                    score = max(score, SequenceMatcher(None, variant, text[start:start + size]).ratio())
        if score >= (0.78 if max(map(len, variants), default=0) <= 3 else 0.62):
            scored.append((score, max(map(len, variants)), project))
    scored.sort(key=lambda item: (-item[0], -item[1], str(item[2].get("project_id", ""))))
    exact = [item for item in scored if item[0] == 1.0]
    return exact or scored


def match_inspection_projects(message, projects):
    """按当前授权项目名称做精确和模糊匹配，返回候选项目，不执行任何写入。"""
    return [project for _, _, project in _project_match_candidates(message, projects)]


def _available_inspection_projects(cur, actor):
    allowed = authorize_page(cur, actor, "inspect")
    sql = ("SELECT project_id,project_name,city,district FROM project "
           "WHERE project_status='在建' AND inspection_enabled=1")
    args = []
    if allowed is not None:
        if not allowed:
            return allowed, []
        sql += " AND project_id IN %s"
        args.append(allowed)
    sql += " ORDER BY project_name,project_id"
    cur.execute(sql, args)
    return allowed, cur.fetchall()


def conversational_inspection(queue, actor, message, project_id=None):
    """识别一个授权项目，并立即创建、发起其巡检任务。"""
    with transaction(queue) as cur:
        allowed, projects = _available_inspection_projects(cur, actor)
        if allowed is not None and not allowed:
            raise HTTPException(403, "当前账号没有可发起巡检的授权项目。")
    if project_id:
        project = next((row for row in projects if row["project_id"] == project_id), None)
        if not project:
            raise HTTPException(404, "项目不存在或授权已变更，请重新选择项目。")
    else:
        candidates = _project_match_candidates(message, projects)
        if not candidates:
            names = [str(row["project_name"]).strip() for row in projects if row.get("project_name")]
            if not names:
                raise HTTPException(422, "当前没有可发起巡检的在建项目。")
            raise HTTPException(422, "没有识别到项目名称，请说出项目名称。可选项目：" + "、".join(names[:20]))
        if len(candidates) > 1:
            return {
                "requires_selection": True,
                "message": "找到多个可能的项目，请选择后再发起巡检。",
                "projects": [dict(project_id=row["project_id"], project_name=row["project_name"])
                             for _, _, row in candidates[:8]],
            }
        project = candidates[0][2]
    request = InspectionRequest(project_ids=[project["project_id"]], task_type="project")
    task = queue.create(request, actor["id"], allowed)
    started = queue.start(task["task_id"], inspection_route(actor), actor["id"])
    return {
        "message": f"已为“{project['project_name']}”发起巡检，正在检查 {task['total_count']} 台设备。",
        "project_id": project["project_id"],
        "project_name": project["project_name"],
        "task": {**task, **started},
    }


def _project_option(row):
    pid = row["project_id"]
    return dict(project_id=pid, project_name=project_label(pid, row.get("project_name")),
                city=row.get("city"), district=row.get("district"))


def _chat_projects(cur, actor):
    scope = project_access(cur, actor, "projects")
    if scope == ():
        return []
    sql = "SELECT project_id,project_name,city,district FROM project"
    args = ()
    if scope is not None:
        sql += " WHERE project_id IN %s"
        args = (scope,)
    cur.execute(sql + " ORDER BY project_name,project_id", args)
    return cur.fetchall()


def _project_options(rows, limit=8):
    return [_project_option(row) for row in rows[:limit]]


def _chat_project_slot(rows, message, project_id, stored_id=None, missing="项目不存在或授权已变更，请重新选择项目。"):
    """优先使用本轮明确指定或识别到的项目；没有新选择时才采用上文已选项目。"""
    if project_id:
        row = next((item for item in rows if item["project_id"] == project_id), None)
        if not row:
            raise HTTPException(404, missing)
        return dict(state="one", row=row, new=True)
    matches = _project_match_candidates(message, rows) if message else []
    if matches:
        matched = [row for _, _, row in matches]
        if len(matched) == 1:
            return dict(state="one", row=matched[0], new=True)
        return dict(state="many", rows=matched, new=True)
    if stored_id:
        row = next((item for item in rows if item["project_id"] == stored_id), None)
        if row:
            return dict(state="one", row=row, new=False)
    return dict(state="none", row=None, new=False)


def _need_project(code, rows, message, query, category=None, limit=8):
    context = {"mode": "project", "code": code}
    if category:
        context["category"] = category
    if query:
        context["query"] = query
    return {
        "code": code,
        "role_name": ROLES[code].name,
        "message": message,
        "requires_input": True,
        "fields": ["project"],
        "projects": _project_options(rows, limit),
        "project_total": len(rows),
        "context": context,
    }


def _category_groups(categories):
    groups = {}
    for code, value in categories.items():
        groups.setdefault(value[1], []).append(code)
    return groups


def _chat_category(message, categories):
    """只在已登记的细类、类别组和配置别名中识别，不把任意文字当类别。"""
    text = str(message or "")
    folded = text.casefold()
    if not folded:
        return dict(state="none")
    hits = [code for code, value in categories.items()
            if code.casefold() in folded or value[2] in text]
    if len(hits) == 1:
        return dict(state="one", value=hits[0])
    if len(hits) > 1:
        return dict(state="many", codes=hits, group=None)
    groups = _category_groups(categories)
    matched = [name for name in groups if name in text or name.casefold() in folded]
    for alias, name in CHAT_CATEGORY_ALIASES.items():
        if alias.casefold() in folded and name in groups and name not in matched:
            matched.append(name)
    if not matched:
        return dict(state="none")
    codes = [code for name in matched for code in groups[name]]
    if len(matched) == 1 and len(codes) == 1:
        return dict(state="one", value=codes[0])
    return dict(state="many", codes=codes, group=matched[0] if len(matched) == 1 else None)


def _category_value(options):
    return options["value"] if options["state"] == "one" else (
        options.get("group") if options["state"] == "many" and options.get("group") else None)


def _need_category(code, categories, project_id, group, codes, query):
    context = {"mode": "category", "code": code, "project_id": project_id}
    if group:
        context["category"] = group
    if query:
        context["query"] = query
    if group:
        message = f"「{group}」下有多类隐患，请选择具体类别，便于{ROLES[code].name}匹配。"
    else:
        message = "还需要隐患类别。请选择具体类别，或直接说出类别名称。"
    selected = set(codes) if codes else None
    options = [dict(value=key, label=value[2], group=value[1]) for key, value in categories.items()
               if selected is None or key in selected]
    return {
        "code": code,
        "role_name": ROLES[code].name,
        "message": message,
        "requires_input": True,
        "fields": ["category"],
        "options": options,
        "context": context,
    }


def _chat_category_choice(message, categories, stored=None):
    current = _chat_category(message, categories)
    if current["state"] != "none":
        return current, True
    previous = _chat_category(stored, categories) if stored else dict(state="none")
    return previous, False


def classify_chat_intent(message):
    """返回岗位、置信度和候选项；不调用外部模型，也不信任用户文本作为工具。"""
    text = message.casefold()
    for code in CHAT_ROLES:
        role = ROLES[code]
        if role.name in text or role.name.removeprefix("数字") in text:
            return dict(code=code, confidence=1.0, options=[], reason="用户明确提到岗位")
    if CHAT_INBOX.search(text):
        return dict(code="INBOX", confidence=1.0, options=[], reason="用户明确询问待确认事项")
    scores = []
    for code, rules in CHAT_INTENTS.items():
        score = sum(weight for pattern, weight in rules if re.search(pattern, text))
        if score:
            scores.append((score, -CHAT_ROLES.index(code), code))
    if not scores:
        return dict(code=None, confidence=0.0, options=[], reason="没有命中岗位意图")
    scores.sort(reverse=True)
    top_score = scores[0][0]
    tied = [code for score, _, code in scores if score == top_score]
    if len(tied) > 1:
        options = [dict(code=code, role_name=ROLES[code].name) for code in tied]
        return dict(code=None, confidence=0.45, options=options, reason="多个岗位命中同等强度")
    gap = top_score - (scores[1][0] if len(scores) > 1 else 0)
    confidence = 0.92 if top_score >= 4 and gap >= 2 else 0.82 if top_score >= 3 and gap >= 2 else 0.7
    return dict(code=scores[0][2], confidence=confidence, options=[], reason="业务关键词命中")


def classify_chat_message(message):
    """兼容旧调用的岗位代码判断。"""
    return classify_chat_intent(message)["code"]


def _is_confirm(message):
    return bool(CHAT_CONFIRM.fullmatch(message))


def _is_cancel(message):
    return bool(CHAT_CANCEL.fullmatch(message))


def _confirmation(project, role_name, message):
    name = project_label(project["project_id"], project.get("project_name"))
    return {
        "code": "DE-01",
        "role_name": role_name,
        "message": message.format(name=name),
        "requires_confirmation": True,
        "project": dict(project_id=project["project_id"], project_name=name),
        "pending_action": dict(action="start_inspection", project_id=project["project_id"],
                               project_name=name),
        "context": dict(mode="confirm", code="DE-01", action="start_inspection",
                        project_id=project["project_id"]),
    }


def _chat_role_result(queue, categories, actor, code, payload, use_model, reidentify):
    result = start(queue, categories, actor, Run(code=code, input=payload, use_model=use_model), reidentify)
    return {
        "code": code,
        "role_name": ROLES[code].name,
        "message": result["result"].get("summary") or "已生成结果。",
        "run": result,
    }


def _chat_inspection(queue, categories, actor, body, context, reidentify, from_context=False):
    with transaction(queue) as cur:
        _, rows = _available_inspection_projects(cur, actor)
    stored = context.project_id if from_context and context else None
    slot = _chat_project_slot(rows, body.message, body.project_id, stored,
                              "项目不存在、授权已变更，或当前不能发起巡检，请重新选择。")
    if slot["state"] == "many":
        return _need_project("DE-01", slot["rows"], "找到多个可能的项目，请选择后再发起巡检。",
                             body.message)
    if slot["state"] == "one":
        return _confirmation(slot["row"], ROLES["DE-01"].name,
                             "准备为「{name}」发起巡检。这会创建并立即执行一次巡检任务；确认后回复「执行」。")
    if from_context:
        return None
    if not rows:
        return dict(code="DE-01", role_name=ROLES["DE-01"].name,
                    message="当前没有可发起巡检的在建项目。请先确认项目处于在建状态并已开启巡检。")
    if CHAT_DIRECT_INSPECTION.search(body.message):
        return _need_project("DE-01", rows, "准备发起巡检，请先选择或告诉我具体项目名称。", body.message)
    result = start(queue, categories, actor, Run(code="DE-01", input={}, use_model=body.use_model), reidentify)
    reply = dict(code="DE-01", role_name=ROLES["DE-01"].name,
                 message=result["result"].get("summary") or "已生成巡检建议。", run=result)
    items = result["result"].get("items") or []
    if items and items[0].get("project_id"):
        reply.update(_confirmation(items[0], ROLES["DE-01"].name,
                                   "建议先巡「{name}」。要现在为它发起巡检吗？确认后回复「执行」，我才会创建并启动任务。"))
    return reply


def _chat_dispatch(queue, categories, actor, body, context, reidentify, from_context=False):
    with transaction(queue) as cur:
        rows = _chat_projects(cur, actor)
    stored_project = context.project_id if from_context and context else None
    slot = _chat_project_slot(rows, body.message, body.project_id, stored_project)
    current, new_category = _chat_category_choice(
        body.message, categories, context.category if from_context and context else None)
    if from_context and not slot["new"] and not new_category:
        return None
    query = (context.query if context and context.query else body.message)
    if slot["state"] == "many":
        return _need_project("DE-05", slot["rows"], "找到多个可能的项目，请选择后再匹配负责人。",
                             query, _category_value(current))
    if slot["state"] == "none":
        if not rows:
            return dict(code="DE-05", role_name=ROLES["DE-05"].name,
                        message="当前账号没有可选择项目的授权，无法匹配负责人。")
        return _need_project("DE-05", rows, "调度员需要先确定项目。请选择或说出项目名称。",
                             query, _category_value(current))
    project_id = slot["row"]["project_id"]
    if current["state"] == "none":
        return _need_category("DE-05", categories, project_id, None, None, query)
    if current["state"] == "many":
        return _need_category("DE-05", categories, project_id, current.get("group"),
                              current["codes"], query)
    payload = dict(project_id=project_id, category=current["value"])
    return _chat_role_result(queue, categories, actor, "DE-05", payload, body.use_model, reidentify)


def _chat_other(queue, categories, actor, code, body, context, reidentify, from_context=False):
    with transaction(queue) as cur:
        rows = _chat_projects(cur, actor)
    stored = context.project_id if from_context and context else None
    slot = _chat_project_slot(rows, body.message, body.project_id, stored)
    if slot["state"] == "many":
        return _need_project(code, slot["rows"], "找到多个可能的项目，请选择后再继续。",
                             context.query if context and context.query else body.message)
    if from_context and not slot["new"]:
        return None
    query = context.query if context and context.query else body.message
    payload = {}
    project_id = slot["row"]["project_id"] if slot["state"] == "one" else None
    if project_id:
        payload["project_id"] = project_id
    if code in ("DE-02", "DE-03", "DE-04"):
        pass
    elif code == "DE-06":
        payload["days"] = _report_days(query)
    elif code == "DE-07":
        if _is_project_overview(query):
            if slot["state"] == "none":
                if not rows:
                    return dict(code="DE-07", role_name=ROLES["DE-07"].name,
                                message="当前账号没有可查看的授权项目。请先确认项目授权。")
                if len(rows) > 1:
                    return _need_project("DE-07", rows, "请先选择要讲解的项目，我会读取该项目的授权概况。", query)
                project_id = rows[0]["project_id"]
                payload["project_id"] = project_id
            payload.update(mode="project_overview", question=_kb_question(query),
                           audience=_kb_audience(query), site=_kb_site(query))
        else:
            question = _kb_question(query)
            if len(question) > 400:
                raise HTTPException(422, "问题请控制在 400 个字以内。")
            payload.update(question=question, audience=_kb_audience(query), site=_kb_site(query))
    return _chat_role_result(queue, categories, actor, code, payload, body.use_model, reidentify)


def _report_days(message):
    if re.search(r"今天|今日", message):
        return 1
    match = re.search(r"([0-9]{1,2})\s*天", message)
    if match and 1 <= int(match.group(1)) <= 31:
        return int(match.group(1))
    if re.search(r"本周|一周|七天|7天", message):
        return 7
    return 7


def _kb_question(message):
    question = re.sub(r"^\s*(?:请|让|叫|帮我|麻烦)?(?:数字)?讲解员[，,：:\s]*", "", message)
    question = re.sub(r"^(?:给我|帮忙|帮我|请)?(?:讲讲|讲解一下|讲解|说说|解释一下|回答一下|回答)[，,：:\s]*", "", question)
    return question.strip(" ，,。？?") or message


def _is_project_overview(message):
    return bool(CHAT_PROJECT_OVERVIEW.search(str(message or "")))


def _kb_audience(message):
    if "监理" in message:
        return "监理人员"
    if "管理" in message:
        return "管理人员"
    return "工人"


def _kb_site(message):
    if "市政" in message:
        return "市政施工"
    if "其他" in message:
        return "其他施工"
    return "房建施工"


def _chat_inbox(queue, actor):
    with transaction(queue) as cur:
        total = sum(row["pending"] for _, row in metrics(cur, actor, moment(cur)))
        page = history(cur, actor, None, None, True)
    items = [dict(run_id=row["run_id"], code=row["code"], role_name=row["role_name"],
                  title=row["result"].get("title"), summary=row["result"].get("summary"),
                  stale=row.get("stale", False)) for row in page["items"][:5]]
    if not total:
        message = "现在没有等你确认的建议。"
    elif len(items) < total:
        message = f"还有 {total} 条建议等你确认，先列出最新的 {len(items)} 条。"
    else:
        message = f"还有 {total} 条建议等你确认。"
    return dict(message=message, items=items, count=total)


def _chat_inspection_confirm(queue, actor, context):
    if context.action != "start_inspection" or not context.project_id:
        raise HTTPException(422, "当前没有等待确认的巡检操作。")
    result = conversational_inspection(queue, actor, "", context.project_id)
    if result.get("requires_selection"):
        raise HTTPException(409, "项目选择已失效，请重新说出项目名称。")
    return {"code": "DE-01", "role_name": ROLES["DE-01"].name,
            "message": result["message"], "started": True, **result}


def _chat_unrecognized():
    return {
        "message": "没太听明白要办哪件事。可以这样说：「今晚先巡哪个项目」「谁还拖着没改」"
                   "「哪些整改材料不齐」「给体育馆项目的临时用电派个负责人」「出今天的简报」，"
                   "也可以说「讲解一下项目」查看授权范围内的项目概况，或直接问规范要求。",
    }


def _chat_ambiguous(intent, message):
    return {
        "message": "这句话可能对应多个数字岗位，请选择要接手的岗位后继续。",
        "requires_input": True,
        "intent_query": message,
        "intent_confidence": intent["confidence"],
        "intent_options": intent["options"],
    }


def chat_employee(queue, categories, actor, body, reidentify=None):
    """一个对话入口接待七个岗位。巡检写入先确认，其余岗位只生成建议或只读结果。"""
    message = body.message
    context = body.context
    if context and _is_cancel(message):
        return {"message": "已取消，没有执行任何操作。", "cancelled": True}
    if context and context.mode == "confirm" and _is_confirm(message):
        return _chat_inspection_confirm(queue, actor, context)
    if context and context.mode in ("project", "category") and context.code:
        if context.code == "DE-01":
            response = _chat_inspection(queue, categories, actor, body, context, reidentify, True)
        elif context.code == "DE-05":
            response = _chat_dispatch(queue, categories, actor, body, context, reidentify, True)
        else:
            response = _chat_other(queue, categories, actor, context.code, body, context, reidentify, True)
        if response is not None:
            return response
    intent = classify_chat_intent(message)
    code = intent["code"]
    if code == "INBOX":
        response = _chat_inbox(queue, actor)
        response["intent_confidence"] = intent["confidence"]
        response["intent_reason"] = intent["reason"]
        return response
    if intent["options"]:
        return _chat_ambiguous(intent, message)
    if not code:
        response = _chat_unrecognized()
        response["intent_confidence"] = intent["confidence"]
        response["intent_reason"] = intent["reason"]
        return response
    if code == "DE-01":
        response = _chat_inspection(queue, categories, actor, body, None, reidentify)
    elif code == "DE-05":
        response = _chat_dispatch(queue, categories, actor, body, None, reidentify)
    else:
        response = _chat_other(queue, categories, actor, code, body, None, reidentify)
    if isinstance(response, dict):
        response.setdefault("intent_confidence", intent["confidence"])
        response.setdefault("intent_reason", intent["reason"])
    return response


def conversational_employee(queue, categories, actor, body, reidentify=None, use_model=False):
    """将岗位对话转换成现有数字员工任务，数字巡检员沿用正式巡检入口。"""
    if body.code == "DE-01":
        actor = _current_actor(actor, reidentify)
        return conversational_inspection(queue, actor, body.message, body.project_id)
    payload = {}
    if body.code == "DE-07":
        payload = dict(question=body.message)
        if body.project_id:
            payload["project_id"] = body.project_id
    elif body.code == "DE-06":
        payload = dict(days=7)
        if body.project_id:
            payload["project_id"] = body.project_id
    elif body.code in ("DE-02", "DE-03", "DE-04"):
        if body.project_id:
            payload["project_id"] = body.project_id
    elif body.code == "DE-05":
        category = next((code for code, value in categories.items()
                         if code.casefold() in body.message.casefold() or value[2] in body.message), None)
        if not body.project_id or not category:
            return {"requires_input": True,
                    "message": "调度员需要项目和隐患类别。请先选择项目，并在消息中写明类别。",
                    "fields": ["project_id", "category"]}
        payload = dict(project_id=body.project_id, category=category)
    result = start(queue, categories, actor, Run(code=body.code, input=payload, use_model=use_model), reidentify)
    return {"employee": True, "code": body.code, "role_name": ROLES[body.code].name,
            "message": result["output"], **result}


def _active_employee(cur, staff_key):
    cur.execute("SELECT * FROM digital_employee WHERE owner_id=%s AND org_id=%s AND code=%s FOR UPDATE",
                staff_key)
    employee = cur.fetchone()
    if not employee or employee["status"] != "active":
        raise HTTPException(409, "该岗位未值班，请先恢复值班。")
    return employee


def _latest_attempt(cur, actor, row):
    # 旧台账始终可回溯，任务重复提交时只展示最近一次重试结果。
    while True:
        next_id = row["result"].get("model", {}).get("replaced_by")
        if not next_id:
            return row
        if not isinstance(next_id, int) or next_id <= row["run_id"]:
            raise HTTPException(409, "重试记录关联异常，请核对工作台账。")
        row = lookup(cur, actor, next_id)


def _finish_retry(cur, actor, previous_id, new_id, now):
    previous = lookup(cur, actor, previous_id, lock=True)
    if previous["human_action"] or previous["result"]["model"].get("replaced_by"):
        raise HTTPException(409, "原记录已处理，请刷新工作台账。")
    cur.execute("UPDATE digital_run SET output_type='text',"
                "output_json=JSON_SET(output_json,'$.model.replaced_by',%s) WHERE id=%s", (new_id, previous_id))
    cur.execute("UPDATE digital_inbox SET handled_at=%s WHERE run_id=%s AND handled_at IS NULL",
                (now, previous_id))


def start(queue, categories, actor, request, reidentify=None):
    code = request.code
    role = get_role(code)
    params = validate_input(role, request.input)
    payload = params.model_dump(mode="json")
    # 普通规范问答沿用旧台账的参数形状，只有项目概览才把模式写入幂等键和运行记录。
    if payload.get("mode") == "norm":
        payload.pop("mode", None)
    staff_key = (*principal(actor), code)
    saved = {k: v for k, v in payload.items() if k != "staff"}
    if "staff" in payload:
        saved["staff_count"] = len(payload["staff"])
    fingerprint = sha256(encoded(payload).encode()).hexdigest()
    # 连接锁随连接关闭释放。推理期间不持有名册行锁，停用操作可以立即生效。
    with transaction(queue) as lock:
        lock.execute("SELECT GET_LOCK(SHA2(CONCAT(DATABASE(),'.digital.',%s),256),5) acquired",
                     (encoded(staff_key),))
        if lock.fetchone()["acquired"] != 1:
            raise HTTPException(409, "该岗位正在处理任务，请稍后查看工作台账。")
        actor = _current_actor(actor, reidentify)
        with transaction(queue) as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            ensure_staff(cur, actor, [code])
            problem = guard(role, _active_employee(cur, staff_key))
            if problem:
                cur.execute("UPDATE digital_employee SET status='disabled',blocked_count=blocked_count+1,"
                            "last_blocked_at=NOW(3) WHERE owner_id=%s AND org_id=%s AND code=%s", staff_key)
        if problem:
            raise HTTPException(403, problem)
        retry_id = None
        with transaction(queue) as cur:
            now = moment(cur)
            identity_parts = [code, payload, str(now.date())]
            if code == "DE-07":
                identity_parts.append(KB_RELEVANCE_VERSION)
            if request.use_model:
                identity_parts.append(MODEL_VERSION)
            if request.supersedes:
                previous = lookup(cur, actor, request.supersedes)
                model = previous["result"].get("model", {})
                if previous["code"] != code or previous["input"] != saved:
                    raise HTTPException(409, "请使用原任务的参数重试，或重新安排任务。")
                if model.get("replaced_by"):
                    return dict(_latest_attempt(cur, actor, previous), duplicate=True)
                if not previous["stale"]:
                    if not request.use_model or model.get("status") not in ("unavailable", "invalid"):
                        raise HTTPException(409, "仅可重新核对已过时的建议或重试失败的分析。")
                    if previous["human_action"]:
                        raise HTTPException(409, "原建议已处理，请查看工作台账。")
                    if payload.get("staff"):
                        cur.execute("SELECT scope_json FROM digital_run WHERE id=%s", (request.supersedes,))
                        old_digest = json.loads(cur.fetchone()["scope_json"]).get("input_digest")
                        if old_digest and old_digest != fingerprint:
                            raise HTTPException(409, "当班资料已变化，请按新资料重新安排任务。")
                    retry_id = request.supersedes
                identity_parts.extend([request.supersedes, previous['source_revision']])
            key = sha256(encoded(identity_parts).encode()).digest()
            cur.execute("SELECT id FROM digital_run WHERE owner_id=%s AND org_id=%s AND emp_code=%s AND io_key=%s",
                        (*staff_key, key))
            previous = cur.fetchone()
            if previous:
                return dict(_latest_attempt(cur, actor, lookup(cur, actor, previous["id"])), duplicate=True)
        started = perf_counter()
        with transaction(queue) as reader:
            reader.execute("START TRANSACTION READ ONLY")
            job = tools.Work(reader, actor, now, params, queue, categories)
            steps = _role_pipeline(job, role)
        if request.use_model and len(steps) >= MAX_STEPS:
            raise HTTPException(409, "本次工具步骤已达上限，无法调用 DeepSeek。")
        analysis_step = enrich(job, code, request.use_model)
        if analysis_step:
            steps.append(analysis_step)
        actor = _current_actor(actor, reidentify)
        if payload.get("staff"):
            job.refs["input_digest"] = fingerprint
        if retry_id:
            job.result["model"]["retry_of"] = retry_id
        with transaction(queue) as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            if guard(role, _active_employee(cur, staff_key)):
                raise HTTPException(409, "岗位配置已变化，请重新核对。")
            elapsed = round((perf_counter() - started)*1000)
            pending = role.level == "L1" and bool(job.result["items"])
            token_count = job.result["model"]["usage"].get("total_tokens", 0)
            cur.execute(
                "INSERT INTO digital_run(owner_id,org_id,emp_code,role_name,level,io_key,input_json,"
                "steps_json,scope_json,output_json,output_type,duration_ms,create_date,tokens) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (*staff_key, role.name, role.level, key, encoded(saved), encoded(steps), encoded(job.refs),
                 encoded(job.result), "pending_confirm" if pending else "text", elapsed, now, token_count))
            rid = cur.lastrowid
            if retry_id:
                _finish_retry(cur, actor, retry_id, rid, moment(cur))
            if pending:
                cur.execute("INSERT INTO digital_inbox(run_id,owner_id,org_id,emp_code,create_date) "
                            "VALUES(%s,%s,%s,%s,%s)", (rid, *staff_key, now))
            return dict(lookup(cur, actor, rid), duplicate=False)


def digital_router(queue, categories):
    def no_store(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/ai/de", tags=["数字员工"], dependencies=[Depends(no_store)])
    current = identity(queue)

    def require_user(actor=Depends(current)):
        if not can_use_digital(actor):
            raise HTTPException(403, "数字员工仅限业务主账号使用，请在原业务页面处理本人事项。")
        return actor

    @router.get("/roster")
    def roster(actor=Depends(require_user)):
        with transaction(queue) as cur:
            ensure_staff(cur, actor, ROLES)
            cur.execute("SELECT code,status,blocked_count,last_blocked_at FROM digital_employee "
                        "WHERE owner_id=%s AND org_id=%s", principal(actor))
            staff = {r["code"]: r for r in cur.fetchall()}
            return [dict(**staff[code], role_name=ROLES[code].name, purpose=ROLES[code].purpose,
                         level=ROLES[code].level, tools=ROLES[code].pipeline, **values)
                    for code, values in metrics(cur, actor, moment(cur))]

    @router.patch("/roster/{code}")
    def change_status(code: str, body: Duty, actor=Depends(require_user)):
        role = get_role(code)
        with transaction(queue) as cur:
            ensure_staff(cur, actor, [code])
            key = (*principal(actor), code)
            cur.execute("SELECT * FROM digital_employee WHERE owner_id=%s AND org_id=%s AND code=%s FOR UPDATE", key)
            if guard(role, cur.fetchone()) and body.status != "disabled":
                raise HTTPException(409, "岗位配置异常，请先由维护人员排查。")
            cur.execute("UPDATE digital_employee SET status=%s WHERE owner_id=%s AND org_id=%s AND code=%s",
                        (body.status, *key))
            return dict(code=code, status=body.status)

    @router.get("/tools")
    def available_tools(project_id: Name | None = None, actor=Depends(require_user)):
        people = []
        if project_id:
            with transaction(queue) as cur:
                people = tools.candidates(cur, actor, project_id)
        return dict(max_steps=MAX_STEPS, forbidden=FORBIDDEN_TOOLS,
                    model={"id": DEEPSEEK_MODEL, "label": "DeepSeek 辅助分析", "default_enabled": True},
                    tools=[dict(name=k, label=v[0], level=v[1], idempotent=True,
                                parameters=list(next(r.inputs.model_fields for r in ROLES.values() if k in r.pipeline)))
                           for k, v in TOOLS.items()],
                    categories=[dict(code=k, name=v[2], category=v[1]) for k, v in categories.items()],
                    staff=people)

    @router.post("/inspect", status_code=202)
    def conversational_inspect(body: InspectionConversation, actor=Depends(require_user), auth=Depends(bearer)):
        """从一句项目请求中识别授权项目，并立即发起该项目的巡检。"""
        actor = _current_actor(actor, lambda: current(auth))
        return conversational_inspection(queue, actor, body.message, body.project_id)

    @router.get("/inspect/projects")
    def inspection_projects(actor=Depends(require_user)):
        with transaction(queue) as cur:
            _, projects = _available_inspection_projects(cur, actor)
            return {"projects": [dict(project_id=row["project_id"], project_name=row["project_name"])
                                 for row in projects]}

    @router.post("/chat")
    def chat(body: Chat, actor=Depends(require_user), auth=Depends(bearer)):
        actor = _current_actor(actor, lambda: current(auth))
        return chat_employee(queue, categories, actor, body, lambda: current(auth))

    @router.post("/run")
    def run(body: Run, actor=Depends(require_user), auth=Depends(bearer)):
        return start(queue, categories, actor, body, reidentify=lambda: current(auth))

    @router.get("/runs")
    def runs(code: str | None = None, before: int | None = Query(None, gt=0), actor=Depends(require_user)):
        with transaction(queue) as cur:
            return history(cur, actor, code, before, False)

    @router.get("/inbox")
    def inbox(code: str | None = None, before: int | None = Query(None, gt=0), actor=Depends(require_user)):
        with transaction(queue) as cur:
            return history(cur, actor, code, before, True)

    @router.get('/runs/{run_id}')
    def run_detail(run_id: int, actor=Depends(require_user)):
        with transaction(queue) as cur:
            return lookup(cur, actor, run_id)

    @router.post("/feedback")
    def feedback(body: RunFeedback, actor=Depends(require_user)):
        with transaction(queue) as cur:
            item = lookup(cur, actor, body.run_id)
            now = moment(cur)
            try:
                cur.execute(
                    "INSERT INTO digital_run_feedback(run_id,owner_id,org_id,feedback_type,comment,create_date,updated_at) "
                    "VALUES(%s,%s,%s,%s,%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE feedback_type=VALUES(feedback_type),comment=VALUES(comment),updated_at=VALUES(updated_at)",
                    (body.run_id, *principal(actor), body.feedback_type, body.comment or None, now, now),
                )
                saved = feedback_rows(cur, actor, body.run_id)
            except Exception as exc:
                if "digital_run_feedback" in str(exc) and ("exist" in str(exc) or "1146" in str(exc)):
                    raise HTTPException(503, "结果反馈功能尚未完成数据库升级，请先执行数字员工表结构更新。") from None
                raise
            saved = saved[0] if saved else None
            return {"run_id": body.run_id, "feedback": saved,
                    "message": "反馈已记录，不改变业务数据。"}

    @router.post("/action")
    def action(body: Decision, actor=Depends(require_user)):
        with transaction(queue) as cur:
            item = lookup(cur, actor, body.run_id, lock=True)
            if item["output_type"] != "pending_confirm" or item["human_action"]:
                raise HTTPException(409, "该记录无需确认，或已经处理。")
            if item['stale'] and body.action != 'rejected':
                raise HTTPException(409, '原工单已变化，请重新核对或驳回归档。')
            if body.action == 'modified' and body.text in (item['output'].strip(), item['original'].strip()):
                raise HTTPException(422, '建议内容没有变化，请选择采纳。')
            now = moment(cur)
            cur.execute("UPDATE digital_inbox SET handled_at=%s WHERE run_id=%s AND owner_id=%s "
                        "AND org_id=%s AND handled_at IS NULL", (now, body.run_id, *principal(actor)))
            if cur.rowcount != 1:
                raise HTTPException(409, "建议状态已变化，请刷新待确认列表。")
            cur.execute("UPDATE digital_run SET human_action=%s,human_by=%s,human_text=%s,handled_at=%s,"
                        "manual_seconds=%s,review_seconds=%s WHERE id=%s AND human_action IS NULL",
                        (body.action, actor["id"], body.text or None, now, body.manual_seconds,
                         body.review_seconds, body.run_id))
            return {"run_id": body.run_id, "human_action": body.action, "message": "已记录人工意见，未变更业务数据。"}

    @router.get("/runs/{run_id}/report/{fmt}")
    def export(run_id: int, fmt: Literal["pdf", "docx"], actor=Depends(require_user)):
        with transaction(queue) as cur:
            cur.execute("START TRANSACTION READ ONLY")
            row = lookup(cur, actor, run_id)
            old = row["result"]
            if row["code"] != "DE-06" or not old.get("revision"):
                raise HTTPException(404, "此记录没有可下载的报告。")
            report = tools.build_report(cur, actor, tools.Brief(**row["input"]), moment(cur),
                                        day=date.fromisoformat(old["day"]))
            if old["revision"] != report["revision"]:
                raise HTTPException(409, "报告数据或权限已变化，请到监管报表重新生成。")
        # 数字员工的导出与结果弹窗共用统计与建议，保留趋势、明细和证据。
        report['employee_result'] = old['final']
        return download(report, '', fmt)

    return router
