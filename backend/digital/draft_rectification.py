"""派单、领取和催办的只读推演。与正式办理共用清单 / 明细授权。"""
from collections import defaultdict
from typing import Annotated

from fastapi import HTTPException
from pydantic import Field, model_validator

from backend.inspection.project_inspection import RECTIFICATION_REVIEW
from backend.inspection.remediation import (UPLOAD_NODES, detail, list_actions, list_record, participant_ids,
                         participant_profiles, read_order, status_name)
from backend.platform.role_permissions import ROLE_ORG, WORKERS
from backend.platform.workflow_access import Input, authorize_page

Id = Annotated[int, Field(gt=0, strict=True)]
ItemIds = Annotated[list[Id], Field(min_length=1, max_length=20)]
TRADES = {
    "ELE": "电工", "SCA": "架子工", "HGT": "高处作业人员", "LFT": "起重作业人员",
    "PIT": "基坑作业人员", "FIR": "消防管理人员", "CIV": "现场管理人员",
    "PPE": "安全员", "EDG": "防护设施作业人员", "TOOL": "机具维修人员",
    "FRM": "模板工", "TRF": "交通疏导人员", "ACT": "安全员",
}


class Availability(Input):
    user_id: Id
    trade: str = Field("", max_length=48)
    area: str = Field("", max_length=100)
    unavailable: bool = False


class Dispatch(Input):
    list_id: Id
    item_ids: ItemIds
    staff: list[Availability] = Field(default_factory=list, max_length=200)


class Reminder(Input):
    detail_ids: ItemIds | None = None
    list_id: Id | None = None
    item_ids: ItemIds | None = None

    @model_validator(mode="after")
    def scope(self):
        if self.detail_ids:
            if not self.list_id and not self.item_ids:
                return self
        elif self.list_id and self.item_ids:
            return self
        raise ValueError("请选择工单明细，或同一清单中的待办理项。")


def pending(cur, actor, body):
    record = list_record(cur, body.list_id, actor=actor)
    authorize_page(cur, actor, "lists", record["project_id"])
    handoff, claim = list_actions(cur, actor, record)
    if not (handoff or claim):
        raise HTTPException(403, "当前岗位不能办理该清单。")
    cur.execute(
        "SELECT li.id item_id,h.title,h.severity,h.hazard_code,h.location,h.equipment_id,"
        "COALESCE(NULLIF(TRIM(h.rectification),''),h.recommendation) rectification "
        "FROM rectification_list_item li JOIN ai_hazard h ON h.id=li.hazard_id "
        "JOIN task t ON t.task_id=h.task_id LEFT JOIN rectification_detail d ON d.item_id=li.id "
        "WHERE t.deleted_at IS NULL AND li.list_id=%s AND li.id IN %s AND li.duplicate_of IS NULL "
        "AND d.id IS NULL ORDER BY li.id", (body.list_id, tuple(body.item_ids)))
    items = list(cur.fetchall())
    if len(items) != len(body.item_ids):
        raise HTTPException(409, "条目重复、已处理或不属于该清单，请刷新后重新选择。")
    return record, claim, items


def roster(cur, actor, record, claim):
    pid, route = record["project_id"], record["rectification_route"]
    if route:
        candidates = participant_profiles(cur, pid, "safety")
        reviews = [participant_ids(cur, pid, RECTIFICATION_REVIEW[route])]
    else:
        cur.execute(
            "SELECT u.id,u.real_name,m.role_code,o.org_type,p.is_eav FROM project_member m "
            "JOIN project p ON p.project_id=m.project_id JOIN workflow_user u ON u.id=m.user_id "
            "JOIN organization o ON o.id=u.org_id LEFT JOIN project_party pp ON pp.project_id=p.project_id "
            "AND pp.org_type=o.org_type WHERE p.project_id=%s AND m.enabled=1 AND u.enabled=1 "
            "AND u.account_level<>0 AND (pp.org_id IS NULL OR pp.org_id=u.org_id)", (pid,))
        candidates, by_role = {}, defaultdict(set)
        people = cur.fetchall()
        for person in people:
            role = person["role_code"]
            if ROLE_ORG.get(role) != person["org_type"]:
                continue
            by_role[role].add(person["id"])
            if role in WORKERS:
                candidates[person["id"]] = person
        reviews = [by_role["chief_supervisor"] | by_role["supervisor"]]
        if people and people[0]["is_eav"]:
            reviews.append(by_role["manager"])
    return [dict(user_id=uid, name=p["real_name"], independent=all(group - {uid} for group in reviews))
            for uid, p in sorted(candidates.items()) if not claim or uid == actor["id"]]


def dispatch(cur, actor, body, now):
    record, claim, items = pending(cur, actor, body)
    staff = roster(cur, actor, record, claim)
    match_staff(staff, body.staff, items, claim)
    return dict(project_name=record["project_name"], list_id=record["id"], claim=claim, staff=staff,
                items=items, title="领取建议" if claim else "派单建议")


def match_staff(staff, profiles, items, claim=False):
    """只对已按业务权限筛过的候选人排序，工种和区域来自本次填写。"""
    notes = {s.user_id: s for s in profiles}
    if len(notes) != len(profiles) or not notes.keys() <= {p["user_id"] for p in staff}:
        raise HTTPException(409, "候选岗位已变化或重复，请刷新清单。")
    for person in staff:
        profile = notes.get(person["user_id"])
        if not person["independent"]:
            person["blocked"] = "缺少独立审核人"
        elif profile and profile.unavailable:
            person["blocked"] = "不在岗"
    def label(person):
        # 同名人员必须能对应到正式交接名单。
        name = person["name"]
        return f"{name}（#{person['user_id']}）" if sum(p["name"] == name for p in staff) > 1 else name

    for item in items:
        trade = TRADES.get((item["hazard_code"] or "").rstrip("0123456789"), "现场管理人员")
        ranked = []
        for p in staff:
            if p.get("blocked"):
                continue
            person = notes.get(p["user_id"])
            reasons = []
            if person and trade in person.trade:
                reasons.append("工种匹配")
            if person and person.area and person.area in (item["location"] or ""):
                reasons.append("当班区域匹配")
            ranked.append(dict(user_id=p["user_id"], name=p["name"], reasons=reasons))
        top = max((len(p["reasons"]) for p in ranked), default=0)
        best = [p for p in ranked if len(p["reasons"]) == top]
        item.update(trade=trade, candidates=best, suggested_id=best[0]["user_id"] if len(best) == 1 else None)
        if "item_id" not in item:
            continue  # 仅按隐患类别预选负责人，尚未关联真实清单。
        if len(best) == 1:
            suggestion = ("建议本人领取" if claim else "建议负责人") + " " + label(best[0])
            suggestion += "（" + ("、".join(best[0]["reasons"]) or "当前唯一可选") + "）"
        elif best:
            suggestion = "候选并列，请核对工种与当班区域后选择 " + "、".join(label(p) for p in best)
        else:
            suggestion = "暂无可选负责人，请核对项目岗位、当班情况和独立审核人"
        measure = (item["rectification"] or "请核实现场情况并制定整改措施").rstrip("。")
        item["text"] = (f"条目 #{item['item_id']}　{item['title']}（{item['severity']}风险）\n"
                        f"{item['location'] or '位置待核实'}，设备 {item['equipment_id']}。{suggestion}。\n"
                        f"建议由{trade}协作，作业前核实资质。{measure}。"
                        "请提交整改说明和同位置照片。")


def escalation(hours):
    if hours >= 72:
        return 4, "建议督办", "请有权负责人核实风险并决定是否督办。"
    if hours >= 24:
        return 3, "建议协调", "建议请本项目有权的负责人协调，明确完成时间。"
    if hours > 0:
        return 2, "已逾期", "请反馈当前管控措施和预计完成时间。"
    if hours >= -24:
        return 1, "即将到期", "请在截止前提交整改说明和同位置照片。"
    return 0, "期限内", "请按期反馈整改进度。"


def _label(row, now):
    node = row["current_node"]
    if node == "recheck":
        return 0, "等待复核", row["responsible_name"], "请核对本轮 AI 复核进度，无需重复上传。"
    if node not in UPLOAD_NODES:
        role = status_name(node, row["rectification_route"]).removeprefix("待").removesuffix("审核")
        return 0, "待审核", role, "请核对本轮整改材料与现场证据，并记录审核意见。"
    target = row["responsible_name"]
    if not row["deadline"]:
        return 0, "未设期限", target, "请反馈当前整改进展和预计完成时间。"
    hours = (now - row["deadline"]).total_seconds() / 3600
    priority, label, advice = escalation(hours)
    if hours > 0:
        label += f"（逾期 {int(hours)} 小时 {int(hours * 60) % 60} 分钟）"
    return priority, label, target, advice


def reminders(cur, actor, body, now):
    if body.list_id:
        record, claim, items = pending(cur, actor, body)
        step = "领取" if claim else "交接" if record["rectification_route"] else "派发"
        target = "项目安全员" if claim else "监理单位负责人" if record["rectification_route"] else "派单人"
        names = "、".join(f"#{i['item_id']} {i['title']}" for i in items)
        title = f"{record['project_name']}　清单 #{record['id']}"
        return dict(groups=[dict(title=title, label="待" + step, target=target, priority=0,
                                 text=f"{title} 还有 {len(items)} 项待{step}（{names}）。请{target}核实后办理。")],
                    skipped=0)
    if len(set(body.detail_ids)) != len(body.detail_ids):
        raise HTTPException(422, "请勿重复选择明细。")
    grouped, skipped = {}, 0
    for did in body.detail_ids:
        row = detail(cur, did)
        read_order(cur, actor, row)
        node = row["current_node"]
        if row["completed_at"] or node == "done":
            skipped += 1
            continue
        priority, label, target, action = _label(row, now)
        if node in UPLOAD_NODES and row["rectification_route"] and row["responsible_id"] not in participant_ids(
                cur, row["project_id"], "safety"):
            target, action = "负责人岗位已失效", "请先核对当前项目的整改负责人。"
        elif node in ("contractor", "supervisor") and row["rectification_route"] and not (
                participant_ids(cur, row["project_id"], node) - {row["responsible_id"]}):
            target, action = "缺少独立审核人", "请先核对当前项目的审核岗位。"
        key = (row["project_id"], row["rectification_id"], node, row["round_no"])
        title = f"{row['project_name']}　工单 #{row['rectification_id']}"
        group = grouped.setdefault(key, dict(title=title, target=target, label=label, priority=priority,
                                             action=action, items=[], deadline=row["deadline"] if node in UPLOAD_NODES else None,
                                             node=node, round_no=row["round_no"]))
        entry = f"#{did} {row['title']}"
        if node == "rejected":
            cur.execute("SELECT opinion FROM approval_record WHERE feedback_id=%s AND approved=0 ORDER BY id DESC LIMIT 1",
                        (row["feedback_id"],))
            rejected = cur.fetchone()
            entry += "（已退回，请按意见补充" + ("「" + rejected["opinion"] + "」" if rejected and rejected["opinion"] else "材料") + "）"
        group["items"].append(entry)
    groups = sorted(grouped.values(), key=lambda g: -g["priority"])
    for g in groups:
        due = g.pop("deadline")
        limit = f"截止时间 {due:%Y-%m-%d %H:%M}。" if due else ""
        version = f"第 {g['round_no']} 轮，" if g["round_no"] else ""
        g["text"] = (f"{g['target']}，{g['title']} 有 {len(g['items'])} 项，{version}{g['label']}。"
                     f"{'、'.join(g.pop('items'))}。{limit}{g.pop('action')}")
    return dict(groups=groups, skipped=skipped)
