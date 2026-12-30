"""数字岗位复用的只读业务工具。只接收服务端确定的账号、权限范围和参数。"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import Field

from backend.digital.draft_inspection import InspectionPlan, rank_projects
from backend.digital.draft_rectification import Availability, escalation, match_staff, roster
from backend.digital.draft_reports import ReportScope, report
from backend.knowledge.knowledge import retrieve
from backend.knowledge.knowledge_vectors import Settings
from backend.inspection.project_inspection import inspection_route
from backend.platform.project_names import project_label
from backend.inspection.rectification_verification import unpack_verification
from backend.inspection.remediation import LIST_SOURCE, PROJECT_NAME, UPLOAD_NODES, flow_scope, status_name
from backend.platform.workflow_access import Input, Name, authorize_page, project_access


class Ranking(Input):
    top: int = Field(5, ge=1, le=20, strict=True)
    capacity: int = Field(20, ge=1, le=500, strict=True)


class ProjectFilter(Input):
    project_id: Name | None = None


class DispatchRequest(Input):
    project_id: Name
    category: str = Field(min_length=1, max_length=80)
    location: str = Field("", max_length=100)
    staff: list[Availability] = Field(default_factory=list, max_length=100)


class Brief(ProjectFilter):
    days: int = Field(1, ge=1, le=31, strict=True)
    subject: str = Field("", max_length=60)


class Question(ProjectFilter):
    mode: Literal["norm", "project_overview"] = "norm"
    audience: Literal["工人", "管理人员", "监理人员"] = "工人"
    site: Literal["房建施工", "市政施工", "其他施工"] = "房建施工"
    question: str = Field(min_length=1, max_length=400)


@dataclass
class Work:
    cur: object
    actor: dict
    now: datetime
    params: Input
    queue: object
    categories: dict
    refs: dict = field(default_factory=lambda: {"projects": [], "flows": [], "tasks": [], "documents": []})
    result: dict = field(default_factory=dict)
    report_data: dict | None = None
    project_name: str | None = None
    model_facts: list = field(default_factory=list)
    model_refs: list = field(default_factory=list)

    def add_fact(self, fact, item_index=None, detail=""):
        # 引用对应的业务行只保留在本地，模型只接收脱敏后的 fact。
        self.model_facts.append(fact)
        self.model_refs.append({"item_index": item_index, "detail": detail})

    def set_result(self, title, summary, items, **extra):
        self.result = dict(title=title, summary=summary, items=items, **extra)
        self.refs["projects"] = sorted({i["project_id"] for i in items if i.get("project_id")} |
                                       set(self.refs["projects"]))
        return len(items)

    def project(self):
        pid = getattr(self.params, "project_id", None)
        if not pid:
            return None
        authorize_page(self.cur, self.actor, "projects", pid)
        self.cur.execute("SELECT project_name FROM project WHERE project_id=%s", (pid,))
        row = self.cur.fetchone()
        if not row:
            raise HTTPException(404, "项目不存在或授权已变更。")
        self.refs["projects"] = [pid]
        return project_label(pid, row["project_name"])


def risk_rank(job):
    p = job.params
    plan = rank_projects(job.cur, job.actor, InspectionPlan(capacity=p.capacity), job.now, limit=p.top)
    items = []
    for row in plan["projects"]:
        if not row["count"]:
            continue
        job.add_fact(dict(score=row["score"], reasons=row["reasons"], available=row["available"],
                          selected=row["count"]), len(items))
        equipment = "、".join(d["equipment_id"] + (f"（{d['position']}）" if d["position"] else "")
                              for d in row["devices"])
        items.append(dict(project_id=row["project_id"], project_name=row["project_name"],
                          title=f"{row['score']} 分 · {row['available']} 台中抽 {row['count']} 台",
                          equipment=equipment,
                          text="、".join(row["reasons"]) + "。建议点位：" + equipment))
    summary = (f"按风险和轮换规则，建议巡检 {len(items)} 个项目、{plan['total']} 台设备。" if items else
               "当前授权范围内没有可巡检的在建项目和有效设备。")
    return job.set_result("巡检顺序建议", summary, items)


def read_flows(job, kind):
    # 只读整改流程页已经公开的本轮字段。不能借助数字员工取得工单详情、照片或签字权限。
    scope, args = flow_scope(job.actor)
    ids = project_access(job.cur, job.actor, "projects")
    if ids == ():
        return []
    if ids is not None:
        scope += " AND l.project_id IN %s"
        args += (ids,)
    if job.params.project_id:
        scope += " AND l.project_id=%s"
        args += (job.params.project_id,)
    if kind == "reminder":
        scope += " AND d.current_node IN %s AND r.deadline<=%s + INTERVAL 24 HOUR"
        args += (tuple(UPLOAD_NODES), job.now)
    if kind == "review":
        scope += " AND f.id IS NOT NULL AND d.current_node NOT IN %s"
        args += (tuple(UPLOAD_NODES),)
    job.cur.execute(
        "SELECT l.id list_id,l.project_id," + PROJECT_NAME + " project_name,r.id order_id,r.deadline,"
        "u.real_name responsible_name,d.id detail_id,d.current_node,d.round_no,t.rectification_route,"
        "h.title,h.severity,f.description,f.id feedback_id,NULLIF(TRIM(f.after_image),'') IS NOT NULL has_after,"
        "a.result,a.reason,a.verification, NULLIF(TRIM(project_record.construction_permit),'') IS NOT NULL permit,"
        "EXISTS(SELECT 1 FROM project_permit_file pf WHERE pf.project_id=l.project_id) permit_file "
        "FROM rectification_list l" + LIST_SOURCE +
        " JOIN rectification r ON r.list_id=l.id AND r.project_id=l.project_id"
        " JOIN rectification_detail d ON d.rectification_id=r.id"
        " JOIN rectification_list_item i ON d.item_id=i.id AND i.list_id=l.id"
        " JOIN ai_hazard h ON h.id=i.hazard_id LEFT JOIN workflow_user u ON u.id=r.responsible_id"
        " LEFT JOIN rectification_feedback f ON f.detail_id=d.id AND f.round_no=d.round_no"
        " LEFT JOIN ai_recheck a ON a.feedback_id=f.id" + scope +
        " AND t.deleted_at IS NULL AND i.duplicate_of IS NULL AND d.completed_at IS NULL AND d.current_node<>'done'"
        " ORDER BY r.deadline IS NULL,r.deadline,l.project_id,r.id,d.current_node,d.round_no,d.id", args)
    return job.cur.fetchall()


def review_line(row):
    verification = unpack_verification(row).get("verification") or {}
    if verification.get("approval_blocked"):
        return "检测到复用巡检原图，请人工核实并要求重新拍摄"
    result = {"pass": "初判已整改", "fail": "初判未整改", "uncertain": "无法判断"}.get(row["result"], "暂无 AI 初判")
    score = verification.get("confidence")
    confidence = f"置信度 {score:.0%}" if isinstance(score, (int, float)) else "未提供置信度"
    return "，".join(filter(None, (result, confidence, row["reason"])))


def flow_fact(row, kind, now):
    fact = dict(node=status_name(row["current_node"], row["rectification_route"]),
                round=row["round_no"], severity=row["severity"])
    if kind == "reminder":
        hours = (now - row["deadline"]).total_seconds() / 3600
        # 精确截止时间和轮次保留在本地工单。避免负数或舍入到零使临期与逾期混淆。
        urgency = escalation(hours)[1]
        if hours >= 24:
            urgency = "已逾期，" + urgency
        return dict(node=fact["node"], severity=fact["severity"], urgency=urgency)
    elif kind == "review":
        verdict = unpack_verification(row).get("verification") or {}
        result = {"pass":"初判已整改", "fail":"初判未整改", "uncertain":"无法判断"}
        reused = verdict.get("approval_blocked", False)
        fact.update(result="整改照片与巡检原图相同，需补拍" if reused else result.get(row["result"], "暂无初判"),
                    confidence=verdict.get("confidence"), reused=reused)
    else:
        fact.update(photo=bool(row["has_after"]), description=bool((row["description"] or "").strip()),
                    permit=bool(row["permit"]), permit_file=bool(row["permit_file"]))
    return fact


def flow_work(job, kind):
    rows = read_flows(job, kind)
    job.refs['workflow'] = [dict(id=r['detail_id'], node=r['current_node'], round=r['round_no'],
                                feedback=r['feedback_id'], deadline=str(r['deadline'])) for r in rows]
    groups = defaultdict(list)
    for r in rows:
        groups[(r["project_id"], r["order_id"], r["current_node"], r["round_no"])].append(r)
    items, missing_count = [], 0
    for (pid, order, node, version), group in groups.items():
        r = group[0]
        stage = status_name(node, r["rectification_route"])
        title = f"工单 #{order} · {stage} · 第 {version} 轮" if version else f"工单 #{order} · {stage}"
        lines, details = [], []
        reminder = None
        if kind == "reminder":
            hours = (job.now - r["deadline"]).total_seconds() / 3600
            _, label, advice = escalation(hours)
            delay = f"逾期 {int(hours // 24)} 天 {int(hours % 24)} 小时" if hours > 0 else "24 小时内到期"
            title += " · " + label
            lines.append(f"{r['responsible_name'] or '整改负责人'}，本单有 {len(group)} 项待处理，"
                         f"截止时间 {r['deadline']:%Y-%m-%d %H:%M}（{delay}）。{advice}")
            reminder = dict(person=r["responsible_name"] or "整改负责人",
                            deadline=r["deadline"].strftime("%Y-%m-%d %H:%M"), advice=advice)
            # 一张工单同节点同轮次只需一条催办话术。保留全部明细的本地定位。
            if len(job.model_facts) < 40:
                highest = max(group, key=lambda x: {"高": 3, "中": 2, "低": 1}.get(x["severity"], 0))
                job.add_fact(flow_fact(highest, kind, job.now), len(items),
                             "、".join(f"明细 #{x['detail_id']}" for x in group))
        for row in group:
            if kind != "reminder" and len(job.model_facts) < 40:
                job.add_fact(flow_fact(row, kind, job.now), len(items), f"明细 #{row['detail_id']}")
            line = f"明细 #{row['detail_id']}　{row['title']}（{row['severity']}风险）"
            detail = dict(label=f"明细 #{row['detail_id']}")
            if kind == "review":
                outcome = review_line(row)
                detail.update(subject=line, outcome=outcome.split("，", 1)[0],
                              reused=bool((row.get("verification") or {}).get("approval_blocked")))
                line += "。 " + outcome
            if kind == "materials":
                missing = [name for name, present in (("整改后照片", row["has_after"]),
                           ("整改说明", (row["description"] or "").strip()), ("施工许可证编号", row["permit"]),
                           ("许可证原件", row["permit_file"])) if not present]
                missing_count += int(bool(missing))
                detail["missing"] = missing
                line += "。待补核：" + "、".join(missing) if missing else "。四项材料均有记录"
            details.append(detail)
            lines.append(line)
        items.append(dict(project_id=pid, project_name=r["project_name"], list_id=r["list_id"], order_id=order,
                          title=title, text="\n".join(lines), details=details, reminder=reminder))
    job.refs["flows"] = sorted({i["list_id"] for i in items})
    title, note, empty = {
        "review": ("待复核与审核清单", "沿用本轮已记录的 AI 结果，请核对前后照片和证据。", "当前没有已提交且等待复核或审核的整改明细。"),
        "materials": ("整改资料核对", f"{missing_count} 项需要补核。仅核对登记情况，不判断材料真实性。", "当前没有待核对的未销项工单。"),
        "reminder": ("分级催办草稿", "只列待整改或退回的事项，未发送通知。", "当前没有临期或逾期且仍待整改的工单。"),
    }[kind]
    summary = f"{len({r['order_id'] for r in rows})} 张工单，{len(rows)} 项明细。{note}" if rows else empty
    return job.set_result(title, summary, items)


def candidates(cur, actor, pid):
    authorize_page(cur, actor, "projects", pid)
    return roster(cur, actor, {"project_id": pid, "rectification_route": inspection_route(actor)}, False)


def dispatch_suggest(job):
    p = job.params
    code = next((k for k, v in job.categories.items() if p.category in (k, v[2], v[1])), None)
    if not code:
        raise HTTPException(422, "请选择项目隐患分类中的类别。")
    people = candidates(job.cur, job.actor, p.project_id)
    item = dict(hazard_code=code, location=p.location, title=job.categories[code][2])
    match_staff(people, p.staff, [item])
    ranked = item["candidates"]
    lines, choices = [], []
    for n, c in enumerate(ranked, 1):
        job.add_fact(dict(candidate=n, reasons=c["reasons"], trade=item["trade"]), 0, f"候选人 #{c['user_id']}")
        choices.append(dict(label=f"候选人 #{c['user_id']}", name=c["name"], reasons=c["reasons"]))
        lines.append(f"{c['name']}（人员 #{c['user_id']}） · " + ("、".join(c["reasons"]) or "仅岗位符合，需复核工种和当班区域"))
    if len(ranked) > 1:
        lines.append("多人并列，请人工核对后选择。")
    items = [dict(project_id=p.project_id, project_name=job.project_name,
                  title=f"{item['title']} · 建议由{item['trade']}协作", text="\n".join(lines), choices=choices)] if ranked else []
    job.refs["people"] = sorted(c["user_id"] for c in ranked)
    return job.set_result("负责人建议", "请由有权人员到原清单办理，核实当班情况和资质。" if ranked else
                          "当前没有符合岗位、在岗和独立审核条件的负责人，请检查项目人员授权。", items)


def build_report(cur, actor, params, now, day=None, sources=None):
    scope = ReportScope(kind="day" if params.days == 1 and not params.subject else "special",
                        day=day or now.date(), project_id=params.project_id, subject=params.subject)
    return report(cur, actor, scope, now, period_days=params.days, sources=sources)


KB_TOPIC_CODES = (
    ("安全帽", "PPE001"),
    ("安全带", "PPE003"),
    ("安全网", "PPE006"),
    ("配电箱", "ELE001"),
    ("临时用电", "ELE001"),
    ("脚手架", "SCA001"),
    ("基坑", "PIT001"),
    ("洞口", "EDG002"),
    ("临边", "EDG001"),
)
KB_TOPIC_TERMS = {
    "临边": ("临边", "护栏", "栏杆", "踢脚板"),
    "临时用电": ("临时用电", "施工用电", "配电箱"),
    "基坑": ("基坑", "坑", "槽", "临边", "边沿"),
}
KB_PLAIN_EXPLANATIONS = {
    "临边": "沿作业面边缘逐段核对护栏。照片能显示明显缺口，连接是否牢固还要到现场确认。",
    "安全帽": "安全帽用于降低施工现场头部受伤风险，适用条件需要结合人员所处高度和作业状态判断。",
    "安全带": "安全带用于降低高处作业人员坠落造成的伤害，系挂方式和使用条件需要现场核对。",
    "脚手架": "脚手架作业层铺设稳固并做好边缘防护，可以减少踩空、物料掉落和人员坠落风险。",
    "临时用电": "配电箱上锁并由专人管理，可以减少无关人员误开、误操作或误送电的风险。",
    "配电箱": "配电箱上锁并由专人管理，可以减少无关人员误开、误操作或误送电的风险。",
    "基坑": "坑、槽和临边设置连续可靠的防护，可以减少人员跌入危险区域的风险。",
}


def _kb_topic(question):
    """返回明确的规范主题和对应类别，避免泛化词把无关条款带进结果。"""
    for topic, code in KB_TOPIC_CODES:
        if topic in question:
            return topic, code
    return None, None


def _kb_relevant(candidates, topic):
    if not topic:
        return candidates
    terms = KB_TOPIC_TERMS.get(topic, (topic,))
    return [candidate for candidate in candidates
            if any(term in " ".join((candidate.name, candidate.original_text, candidate.verify))
                   for term in terms)]


def kb_plain_explanation(topic, original_text=""):
    """给规范结果提供不替代原文的白话说明。"""
    return KB_PLAIN_EXPLANATIONS.get(topic, "这条规范用于明确现场安全要求，具体适用条件请结合原文和现场情况核对。")


def stats(job):
    tasks = set()
    if project_access(job.cur, job.actor, "reports") == ():
        return 0
    job.report_data = build_report(job.cur, job.actor, job.params, job.now, sources=tasks)
    job.refs["tasks"] = sorted(tasks)
    return job.report_data["counts"]["batches"]


def write_report(job):
    r = job.report_data
    if not r:
        return job.set_result("巡检简报", "当前没有获授权的巡检项目。", [])
    c = r["counts"]
    if c['devices']:
        categories = {value[1] for value in job.categories.values()}
        top = [dict(name=t["name"] if t["name"] in categories else "其他类别", count=t["count"])
               for t in r["top"]]
        job.add_fact(dict(counts=c, top=top, trend=r["trend"]), detail=r["period"] + " · 巡检统计")
    ratio = f"销项率 {c['done'] / c['found']:.1%}。" if c["found"] else "本期没有匹配隐患，销项率不适用。"
    summary = f"{r['period']}，巡检 {c['batches']} 批、{c['devices']} 台次。" + r["summary"] + ratio
    items = [dict(title=f"高频隐患 · {t['name']}", text=f"{t['count']} 项") for t in r["top"]]
    for e in r["evidence"][:5]:
        items.append(dict(title=e["title"], text=f"{e['discovered']} · 设备 {e['equipment_id']} · {e['severity']}风险",
                          project_id=e['project_id'], project_name=e['project_name'],
                          task_id=e["task_id"], device_id=e["device_id"], image_index=e["image_index"],
                          hazard_index=e["hazard_index"]))
    return job.set_result(r["title"], summary, items, trend=r["trend"], counts=c, basis=r["basis"],
                          revision=r["revision"], day=str(job.now.date()))


def kb_ask(job):
    p = job.params
    if p.mode == "project_overview":
        return project_overview(job)
    # 只使用本机已核验条款和关键词排序，不触发外部模型或索引回写。
    topic, hazard_code = _kb_topic(p.question)
    search_question = str(p.question)
    if job.project_name:
        search_question = search_question.replace(job.project_name, " ")
    retrieval_query = f"{p.site}现场 {search_question}".strip()
    trace = retrieve(job.queue.connect, p.site, hazard_code, retrieval_query, p.project_id,
                     8 if topic else 4, job.actor["org_id"],
                     config=Settings(method="keyword", model="bge-m3:latest", revision=0))
    if "暂不可用" in trace.reason or "缺失" in trace.reason:
        raise HTTPException(503, trace.reason)
    trace.candidates = _kb_relevant(trace.candidates, topic)
    if topic and not trace.candidates:
        trace.status = "待核实"
        trace.reason = f"没有检索到包含“{topic}”的已核验原文"
    lead = {"工人": "作业前请核对", "管理人员": "请组织核查", "监理人员": "请现场复验"}[p.audience]
    items = []
    for c in trace.candidates:
        if c.kind not in ("历史整改案例", "企业检查表"):
            job.add_fact(dict(title=c.name, article=c.article, original_text=c.original_text, verify=c.verify),
                         len(items), c.source_locator)
        items.append(dict(title=f"{c.name} {c.standard_code} {c.version} · {c.article}",
                          text=lead + "：" + c.verify + "\n条文原文：" + c.original_text,
                          check=c.verify, check_text=c.verify, plain_explanation=kb_plain_explanation(topic, c.original_text),
                          original_text=c.original_text, locator=c.source_locator, source_url=c.source_url))
    job.refs["documents"] = sorted({c.document_id for c in trace.candidates})
    return job.set_result(p.audience + "版规范讲解", f"找到 {len(items)} 条相关原文。请结合现场条件核对适用性。" if items
                          else "没有检索到适用的已核验原文，暂不作判断。请补充作业场景或请专业人员核实。", items,
                          relevance_topic=topic)


def project_overview(job):
    """读取当前账号已授权项目的档案和流程概况，不创建任务也不改变业务状态。"""
    project_id = getattr(job.params, "project_id", None)
    if not project_id:
        return job.set_result("项目概览", "请先选择一个授权项目，再查看项目概览。", [])

    name = job.project()
    job.cur.execute(
        "SELECT project_name,project_address,project_type,process_status,project_status,"
        "inspection_enabled,construction_permit,is_az,start_date,end_date "
        "FROM project WHERE project_id=%s",
        (project_id,),
    )
    record = job.cur.fetchone() or {}

    job.cur.execute(
        "SELECT COUNT(DISTINCT equipment_id) equipment_count, "
        "COUNT(DISTINCT CASE WHEN COALESCE(equipment_status,'启用') NOT IN ('停用','离线') "
        "THEN equipment_id END) active_count FROM equipment WHERE project_id=%s",
        (project_id,),
    )
    equipment = job.cur.fetchone() or {}

    job.cur.execute(
        "SELECT COUNT(*) batches, COALESCE(SUM(hazard_count),0) hazards, "
        "MAX(end_time) last_inspection FROM inspection_task WHERE project_id=%s",
        (project_id,),
    )
    inspection = job.cur.fetchone() or {}

    job.cur.execute(
        "SELECT COUNT(*) pending FROM rectification_detail d "
        "JOIN rectification r ON r.id=d.rectification_id "
        "WHERE r.project_id=%s AND d.completed_at IS NULL",
        (project_id,),
    )
    rectification = job.cur.fetchone() or {}

    def text(value, fallback="未登记"):
        if value is None:
            return fallback
        value = str(value).strip()
        return value or fallback

    status = text(record.get("project_status"))
    process = text(record.get("process_status"))
    address = text(record.get("project_address"))
    project_type = text(record.get("project_type"))
    permit = "已登记" if record.get("construction_permit") else "未登记"
    insurance = "已登记" if record.get("is_az") else "未登记"
    inspection_enabled = "已开启" if record.get("inspection_enabled") else "已关闭"
    total_equipment = int(equipment.get("equipment_count") or 0)
    active_equipment = int(equipment.get("active_count") or 0)
    batches = int(inspection.get("batches") or 0)
    hazards = int(inspection.get("hazards") or 0)
    pending = int(rectification.get("pending") or 0)
    last_inspection = text(inspection.get("last_inspection"))

    profile = (
        f"项目状态：{status}\n工程类型：{project_type}\n施工阶段：{process}\n"
        f"项目地址：{address}\n计划开工：{text(record.get('start_date'))}\n"
        f"计划竣工：{text(record.get('end_date'))}\n施工许可证：{permit}\n安责险：{insurance}"
    )
    operations = (
        f"设备共 {total_equipment} 台，其中可用 {active_equipment} 台。\n"
        f"已记录巡检 {batches} 批，累计发现 {hazards} 项隐患，最近巡检：{last_inspection}。\n"
        f"当前未销项整改 {pending} 项，随机抽检：{inspection_enabled}。"
    )
    items = [
        dict(project_id=project_id, project_name=name, title="项目档案", text=profile),
        dict(project_id=project_id, project_name=name, title="巡检与整改概况", text=operations),
    ]
    summary = f"{name}当前为{status}，共有 {total_equipment} 台设备，记录巡检 {batches} 批，未销项整改 {pending} 项。"
    return job.set_result("项目概览", summary, items, mode="project_overview", basis="项目档案、设备台账、巡检批次和整改明细")
