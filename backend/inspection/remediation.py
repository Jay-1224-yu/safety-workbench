"""整改清单、按条派单、反馈、AI复核和逐级审批。"""

from backend.platform.project_names import name_sql
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4
import json
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import Field, NonNegativeInt, PositiveInt, TypeAdapter, ValidationError

from backend.platform.ai_models import ModelChoice, ModelId, defaults
from backend.equipment.equipment_media import AnalysisError, IMAGES, parse_paths, resolve_media, last_video_frame
from backend.inspection.rectification import BOX_COLUMNS, HAZARD_SOURCE, VIDEO_SOURCE, attach_report_context, evidence_path
from backend.inspection.inspection_tasks import db_errors
from backend.inspection.rectification_verification import Verdict, compare_images, render_evidence, unpack_verification
from backend.inspection.project_inspection import (
    ACTIVE,
    RECTIFICATION_REVIEW, SUPERVISION_HANDOFF, ensure_list, notify, notify_participants,
    participant_args, participant_query,
)
from backend.platform.role_permissions import (
    BUREAU, DISPATCHERS, ROLE_ORG, TRACK_ORDERS, WORKERS, is_bureau_owner, permissions,
)
from backend.platform.workflow_access import (
    ORG_PROJECT_ROLES, Input, authorize, authorize_page, authorize_task, identity, memberships,
    project_access, transaction,
)
from backend.platform.workflow_visibility import self_inspection_visibility

REVIEW = ("safety", "manager", "contractor", "supervisor")
UPLOAD_NODES = ("worker", "rejected")
REVIEW_ALIASES = {"supervisor": ("supervisor", "chief_supervisor")}
DISPATCH_ITEMS = "((d.id IS NULL AND i.duplicate_of IS NULL) OR %s IN (r.creator_id,r.responsible_id))"
LIST_SOURCE = (
    " JOIN inspection_task p ON p.inspection_id=l.inspection_id"
    " JOIN task t ON t.task_id=p.task_id"
    " LEFT JOIN project project_record ON project_record.project_id=l.project_id"
)
PROJECT_NAME = name_sql("l.project_id", "project_record.project_name", "p.project_name")
NODE_NAMES = {
    "worker": "待整改",
    "recheck": "待AI复核",
    "safety": "待安全员审核",
    "manager": "待项目经理审核",
    "contractor": "待施工单位审核",
    "supervisor": "待总监理工程师审核",
    "regulator": "待住建局审核",
    "rejected": "已驳回",
    "done": "已销项",
}


class Order(Input):
    item_ids: list[PositiveInt] | None = Field(
        None, min_length=1, description="清单条目编号，省略时派发所有未分配条目"
    )
    responsible_id: PositiveInt
    requirement: str = Field(min_length=1, max_length=1000)
    deadline: datetime


class FeedbackItem(Input):
    detail_id: PositiveInt
    description: str = Field(min_length=1, max_length=1500)
    round_no: NonNegativeInt | None = None


BATCH_FEEDBACK = TypeAdapter(Annotated[list[FeedbackItem], Field(min_length=2, max_length=20)])


class ReviewVersion(Input):
    feedback_id: PositiveInt
    node: Literal["safety", "manager", "contractor", "supervisor", "regulator"]


class ReviewDecision(Input):
    approved: bool = Field(strict=True)
    opinion: str = Field(min_length=1, max_length=1000)


class Approval(ReviewVersion, ReviewDecision):
    pass


class BatchReviewItem(ReviewVersion):
    detail_id: PositiveInt


class BatchApproval(ReviewDecision):
    items: list[BatchReviewItem] = Field(min_length=2, max_length=20)


class Merge(Input):
    keep_item_id: PositiveInt
    duplicate_item_id: PositiveInt
    reason: str = Field(min_length=1, max_length=500)


class Claim(Input):
    item_ids: list[PositiveInt] = Field(min_length=1)


class DeleteFlows(Input):
    ids: set[PositiveInt] = Field(min_length=1)


def latest_capture(queue, ai, row):
    """仅接受该项目设备依旧绑定且在本轮反馈后更新过的同一路媒体。"""
    with transaction(queue) as cur:
        cur.execute(
            f"SELECT equipment_url FROM equipment e WHERE equipment_id=%s AND project_id=%s AND {ACTIVE}",
            (row["equipment_id"], row["project_id"]),
        )
        media = cur.fetchall()
    for record in media:
        try:
            for value in parse_paths(record["equipment_url"]):
                path = resolve_media(value)
                if path != Path(row["media_path"]) or path.stat().st_mtime <= float(row["submitted"]):
                    continue
                if path.suffix.lower() in IMAGES:
                    with path.open("rb") as f:
                        data = f.read(ai.MAX_BYTES + 1)
                else:
                    data = last_video_frame(path)
                _, ext, _ = ai.prepare_image(data)
                return str(ai.write_new(ai.UPLOAD_DIR / f"capture_{uuid4().hex}{ext}", data))
        except (OSError, AnalysisError):
            continue
    return None


def fetch(cur, sql, args):
    cur.execute(sql, args)
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "未找到对应记录。")
    return row


def status_name(node, route):
    if route and node in ("contractor", "supervisor"):
        return "待建工单位负责人审核" if node == "contractor" else "待监理单位负责人审核"
    if route and node in ("done", "rejected"):
        return "整改完成" if node == "done" else "待重新提交"
    return NODE_NAMES[node]


def participant_ids(cur, project, role):
    cur.execute(participant_query(), participant_args(project, role))
    return {row["user_id"] for row in cur.fetchall()}


def participant_profiles(cur, project, role):
    params = participant_args(project, role)
    cur.execute(
        "SELECT u.id,u.real_name,o.name org_name,MIN(m.role_code) role_code "
        "FROM workflow_user u JOIN organization o ON o.id=u.org_id "
        "JOIN project_member m ON m.user_id=u.id AND m.project_id=%s AND m.enabled=1 AND m.role_code IN %s "
        "WHERE u.id IN (" + participant_query() + ") GROUP BY u.id,u.real_name,o.name ORDER BY u.real_name,u.id",
        (project, params[2], *params),
    )
    return {person.pop("id"): person for person in cur.fetchall()}


def workflow_people(cur, flow, items, *, reviewers=None):
    """Attach the recorded actor to each human step, with current project roles when available."""
    starter = flow.pop("inspection_actor_id", None)
    route = flow["rectification_route"]
    reviewer = RECTIFICATION_REVIEW.get(route)
    project = flow["project_id"]
    person_keys = {
        "handoff_person": "workflow_dispatcher_id", "worker_person": "workflow_responsible_id",
        "upload_person": "workflow_submitter_id", "reviewed_by": "workflow_approver_id",
    }
    actor_ids = {starter, *(item.get(key) for item in items for key in person_keys.values())} - {None}
    records = {}
    if actor_ids:
        cur.execute(
            "SELECT u.id,u.real_name,u.account_level,o.name org_name,o.org_type,m.role_code "
            "FROM workflow_user u LEFT JOIN organization o ON o.id=u.org_id "
            "LEFT JOIN project_member m ON m.user_id=u.id AND m.project_id=%s AND m.enabled=1 "
            "WHERE u.id IN %s ORDER BY u.id,m.role_code", (project, tuple(actor_ids)),
        )
        for person in cur.fetchall():
            record = records.setdefault(person["id"], {
                "real_name": person["real_name"], "org_name": person["org_name"],
                "account_level": person["account_level"], "role_codes": [],
            })
            code = person["role_code"]
            if code and ROLE_ORG.get(code, person["org_type"]) == person["org_type"]:
                record["role_codes"].append(code)

    if starter in records:
        flow["inspection_person"] = records[starter]
    if reviewer and reviewers is None:
        reviewers = participant_profiles(cur, project, reviewer)
    if route and any(item.get("workflow_responsible_id") is None for item in items):
        flow["eligible_workers"] = list(participant_profiles(cur, project, "safety").values())
        if route in SUPERVISION_HANDOFF:
            flow["eligible_handoff"] = list(reviewers.values())

    for item in items:
        responsible = item.get("workflow_responsible_id")
        if reviewer:
            item["eligible_reviewers"] = [person for uid, person in reviewers.items() if uid != responsible]
        review_role = item.pop("workflow_review_role", None) or reviewer
        for step, key in person_keys.items():
            uid = item.pop(key, None)
            if uid not in records:
                continue
            person = records[uid]
            if step == "reviewed_by":
                item["reviewed_node"] = review_role
            if step == "reviewed_by" and (reviewers or {}).get(uid) and review_role == reviewer:
                item[step] = reviewers[uid]
                continue
            preferred_roles, fallback = {
                "handoff_person": (REVIEW_ALIASES["supervisor"], "supervisor") if route in SUPERVISION_HANDOFF else
                (DISPATCHERS, "dispatcher"),
                "worker_person": (("safety",), "safety") if route else (WORKERS, "worker"),
                "upload_person": (("safety",), "safety") if route else (WORKERS, "worker"),
                "reviewed_by": (REVIEW_ALIASES.get(review_role, (review_role,)), review_role),
            }[step]
            roles = [code for code in person["role_codes"] if code in preferred_roles]
            item[step] = {**person, "role_codes": roles or ([fallback] if fallback else person["role_codes"])}


def eligible_reviewer(user_id, responsible_id, participants):
    return user_id != responsible_id and user_id in participants


def can_open_detection(cur, actor, row, source):
    from backend.inspection.hazard_learning import can_review
    if not source or not can_review(cur, actor, row["project_id"], row["rectification_route"]):
        return False
    try:
        authorize_task(cur, actor, source["task_id"])
    except HTTPException as exc:
        if exc.status_code == 404:
            return False
        raise
    return True


def authorize_list_visibility(cur, actor, list_id):
    visibility, params = self_inspection_visibility(actor)
    if visibility != "TRUE":
        fetch(cur, "SELECT l.id FROM rectification_list l" + LIST_SOURCE
              + " WHERE l.id=%s AND (" + visibility + ")", (list_id, *params))


def list_record(cur, list_id, *, actor, lock=False):
    authorize_list_visibility(cur, actor, list_id)
    if lock:
        fetch(cur, "SELECT id FROM rectification_list WHERE id=%s AND deleted_at IS NULL FOR UPDATE", (list_id,))
    return fetch(
        cur, "SELECT l.*,t.ai_model," + PROJECT_NAME + " project_name,p.end_time inspected_at,p.start_time inspection_started_at,t.rectification_route,"
        "COALESCE(t.inspection_started_by,t.creator_id) inspection_actor_id FROM rectification_list l"
        + LIST_SOURCE + " WHERE l.id=%s AND l.deleted_at IS NULL", (list_id,),
    )


def list_actions(cur, actor, row):
    route, pid = row["rectification_route"], row["project_id"]
    if not route:
        dispatch = project_access(cur, actor, "dispatch")
        return dispatch is None or pid in dispatch, False
    if route in SUPERVISION_HANDOFF:
        return actor["id"] in participant_ids(cur, pid, "supervisor"), False
    return False, actor["id"] in participant_ids(cur, pid, "safety")


def safety_profile(staff):
    return {"real_name": staff["real_name"], "org_name": staff["org_name"], "role_code": "safety"}


def flow_scope(actor):
    """Visibility of workflow metadata, independent of report and evidence permissions."""
    visibility, visibility_params = self_inspection_visibility(actor)
    active = " WHERE l.deleted_at IS NULL AND (" + visibility + ")"
    if is_bureau_owner(actor):
        return active, visibility_params
    unit, unit_type = actor.get("org_id"), actor.get("role_type")
    if unit_type not in ("施工企业", "监理单位") or not unit:
        return active + " AND t.rectification_route IN %s AND %s IN (t.creator_id,t.inspection_started_by)", (
            *visibility_params, tuple(RECTIFICATION_REVIEW), actor["id"],
        )
    return (
        active + " AND ("
        "EXISTS (SELECT 1 FROM project_party party WHERE party.project_id=l.project_id AND party.org_id=%s)"
        " OR (NOT EXISTS (SELECT 1 FROM project_party party WHERE party.project_id=l.project_id AND party.org_type=%s)"
        " AND EXISTS (SELECT 1 FROM project_member m JOIN workflow_user u ON u.id=m.user_id "
        "WHERE m.project_id=l.project_id AND m.enabled=1 AND u.enabled=1 AND u.org_id=%s AND m.role_code IN %s))"
        " OR EXISTS (SELECT 1 FROM workflow_user u WHERE u.org_id=%s "
        "AND u.id IN (t.creator_id,t.inspection_started_by))"
        " OR EXISTS (SELECT 1 FROM rectification r JOIN workflow_user u ON u.id IN (r.creator_id,r.responsible_id) "
        "WHERE r.list_id=l.id AND u.org_id=%s)"
        " OR EXISTS (SELECT 1 FROM rectification r JOIN rectification_detail d ON d.rectification_id=r.id "
        "JOIN rectification_feedback f ON f.detail_id=d.id "
        "LEFT JOIN approval_record a ON a.feedback_id=f.id "
        "JOIN workflow_user u ON u.id IN (f.submitter_id,a.approver_id) WHERE r.list_id=l.id AND u.org_id=%s)"
        ")",
        (*visibility_params, unit, unit_type, unit, tuple(sorted(ORG_PROJECT_ROLES[unit_type])), unit, unit, unit),
    )


def flow_delete_permission(actor):
    if is_bureau_owner(actor):
        return "TRUE", ()
    reviewer_roles = {
        "监理单位": ("supervisor", ("bureau", "supervision", "platform")),
        "施工企业": ("contractor", ("construction",)),
    }
    role = reviewer_roles.get(actor.get("role_type"))
    if not role or not actor.get("org_id"):
        return "FALSE", ()
    reviewer, routes = role
    return (
        "(%s IN (" + participant_query("l.project_id") + ") AND (t.rectification_route IN %s "
        "OR (t.rectification_route IS NULL AND ("
        "NOT EXISTS (SELECT 1 FROM rectification r WHERE r.list_id=l.id) "
        "OR EXISTS (SELECT 1 FROM rectification r WHERE r.list_id=l.id AND JSON_CONTAINS(r.stages,JSON_QUOTE(%s)))"
        "))))",
        (actor["id"], *participant_args(None, reviewer)[1:], routes, reviewer),
    )


def report_rectification(cur, actor, task_ids):
    """Summarize authorized reports and expose links only to scopes the actor can open."""
    uid = actor["id"]
    list_scope = project_access(cur, actor, "lists")
    dispatch_scope = project_access(cur, actor, "dispatch")
    visibility, visibility_params = self_inspection_visibility(actor)
    cur.execute(
        "SELECT p.task_id,p.project_id,p.hazard_count,t.rectification_route,l.id list_id,"
        "COUNT(CASE WHEN i.id IS NOT NULL AND i.duplicate_of IS NULL THEN 1 END) total,"
        "COUNT(d.id) assigned,COUNT(CASE WHEN d.current_node='done' THEN 1 END) completed,"
        "COUNT(CASE WHEN i.id IS NOT NULL AND i.duplicate_of IS NULL AND d.id IS NULL THEN 1 END) pending,"
        "COUNT(CASE WHEN r.responsible_id=%s AND d.current_node<>'done' THEN 1 END) own_open,"
        "COUNT(CASE WHEN r.creator_id=%s OR r.responsible_id=%s THEN 1 END) own_items,"
        "COUNT(CASE WHEN d.current_node IN %s THEN 1 END) review_total,"
        "COUNT(CASE WHEN r.responsible_id<>%s AND d.current_node="
        "CASE WHEN t.rectification_route='construction' THEN 'contractor' ELSE 'supervisor' END THEN 1 END) review_open "
        "FROM inspection_task p JOIN task t ON t.task_id=p.task_id "
        "LEFT JOIN rectification_list l ON l.inspection_id=p.inspection_id "
        "LEFT JOIN rectification_list_item i ON i.list_id=l.id "
        "LEFT JOIN rectification_detail d ON d.item_id=i.id "
        "LEFT JOIN rectification r ON r.id=d.rectification_id "
        "WHERE p.task_id IN %s AND p.status IN (2,3) AND p.hazard_count>0 AND l.deleted_at IS NULL "
        "AND (" + visibility + ") "
        "GROUP BY p.task_id,p.project_id,p.hazard_count,t.rectification_route,l.id",
        (uid, uid, uid, (*REVIEW, "regulator"), uid, task_ids, *visibility_params),
    )
    rows = cur.fetchall()
    visible_flows = set()
    if any(row["list_id"] for row in rows):
        scope, params = flow_scope(actor)
        cur.execute(
            "SELECT l.id FROM rectification_list l" + LIST_SOURCE + scope + " AND p.task_id IN %s",
            (*params, task_ids),
        )
        visible_flows = {entry["id"] for entry in cur.fetchall()}
    assigned_lists = tuple(row["list_id"] for row in rows if row["rectification_route"] and row["assigned"])
    assigned_staff = {}
    if assigned_lists:
        cur.execute(
            "SELECT DISTINCT r.list_id,u.id,u.real_name,o.name org_name FROM rectification r "
            "JOIN workflow_user u ON u.id=r.responsible_id LEFT JOIN organization o ON o.id=u.org_id "
            "WHERE r.list_id IN %s "
            "ORDER BY r.list_id,u.real_name,u.id",
            (assigned_lists,),
        )
        for staff in cur.fetchall():
            assigned_staff.setdefault(staff["list_id"], []).append(safety_profile(staff))
    result = {}
    participants = {}
    for row in rows:
        pid, route = row["project_id"], row["rectification_route"]

        def people(role):
            key = (pid, role)
            if key not in participants:
                if role == "safety":
                    cur.execute(
                        "SELECT u.id,u.real_name,o.name org_name FROM workflow_user u "
                        "JOIN organization o ON o.id=u.org_id WHERE u.id IN (" + participant_query() + ") "
                        "ORDER BY u.real_name,u.id",
                        participant_args(pid, role),
                    )
                    participants[key] = {staff["id"]: safety_profile(staff) for staff in cur.fetchall()}
                else:
                    participants[key] = dict.fromkeys(participant_ids(cur, pid, role))
            return participants[key]

        dispatch = uid in people("supervisor") if route in SUPERVISION_HANDOFF else (
            not route and (dispatch_scope is None or pid in dispatch_scope)
        )
        claim = bool(route and route not in SUPERVISION_HANDOFF and uid in people("safety"))
        can_read = list_scope is None or pid in list_scope
        if actor["account_level"] == 2:
            can_read = can_read and (dispatch or claim) and bool(row["pending"] or row["own_items"])
        elif route:
            can_read = can_read and (dispatch or claim)
        list_id = row["list_id"]
        if list_id and actor.get("role_type") in ("施工企业", "监理单位") and list_id not in visible_flows:
            continue
        actions = []
        if list_id and row["pending"] and can_read and (dispatch or claim):
            actions.append("handoff" if route and dispatch else "claim" if claim else "dispatch")
        if route and row["review_open"] and uid in people(RECTIFICATION_REVIEW[route]):
            actions.append("review")
        if route and row["own_open"] and uid in people("safety"):
            actions.append("work")
        if not actions and list_id and can_read:
            actions.append("view")
        if not list_id:
            state = "missing"
        elif row["total"] and row["total"] == row["completed"]:
            state = "done"
        elif row["pending"]:
            state = "handoff" if route in SUPERVISION_HANDOFF else "claim" if route else "dispatch"
        else:
            state = "review" if row["review_total"] else "working"
        assigned = assigned_staff.get(list_id, [])
        eligible = list(people("safety").values()) if state == "claim" else None
        result.setdefault(row["task_id"], {})[pid] = {
            "state": state, "actions": actions, "list_id": list_id if can_read else None, "route": route,
            "assigned_safety_names": [staff["real_name"] for staff in assigned],
            "eligible_safety_names": None if eligible is None else [staff["real_name"] for staff in eligible],
            "assigned_safety_staff": assigned,
            "eligible_safety_staff": eligible,
            "flow_id": list_id if list_id in visible_flows else None,
        }
    return result


def detail(cur, detail_id, lock=False):
    # Start with the checklist so deletion and processing cannot cross in flight.
    if lock:
        fetch(
            cur, "SELECT l.id FROM rectification_list l WHERE l.deleted_at IS NULL AND l.id=("
            "SELECT r.list_id FROM rectification r JOIN rectification_detail d ON d.rectification_id=r.id "
            "WHERE d.id=%s) FOR UPDATE", (detail_id,),
        )
        fetch(
            cur,
            "SELECT id FROM rectification WHERE id=(SELECT rectification_id FROM rectification_detail "
            "WHERE id=%s) FOR UPDATE",
            (detail_id,),
        )
    return fetch(
        cur,
        "SELECT d.*,r.list_id,r.project_id,r.responsible_id,r.creator_id,r.stages,r.requirement,r.deadline,"
        + PROJECT_NAME + " project_name,"
        "r.created_at assigned_at,l.created_at listed_at,p.end_time inspected_at,p.start_time inspection_started_at,"
        "t.rectification_route,t.ai_model,COALESCE(t.inspection_started_by,t.creator_id) inspection_actor_id,"
        "u.real_name responsible_name, handoff.real_name handoff_name,"
        "h.id hazard_id,h.equipment_id,h.original_path,h.title,h.location,h.severity,h.evidence,h.rectification," + HAZARD_SOURCE +
        "f.id feedback_id,f.description,f.after_image,f.camera_image,f.camera_source,f.recheck_model,h.media_path,"
        "UNIX_TIMESTAMP(f.created_at) submitted "
        "FROM rectification_detail d JOIN rectification r ON r.id=d.rectification_id "
        "JOIN rectification_list l ON l.id=r.list_id" + LIST_SOURCE + " "
        "JOIN workflow_user u ON u.id=r.responsible_id JOIN workflow_user handoff ON handoff.id=r.creator_id "
        "JOIN rectification_list_item i ON i.id=d.item_id JOIN ai_hazard h ON h.id=i.hazard_id "
        "LEFT JOIN rectification_feedback f ON f.detail_id=d.id AND f.round_no=d.round_no "
        "WHERE d.id=%s AND l.deleted_at IS NULL" + (" FOR UPDATE OF d" if lock else ""),
        (detail_id,),
    )


def worker(cur, actor, row):
    authorize_list_visibility(cur, actor, row["list_id"])
    if row["rectification_route"]:
        if row["responsible_id"] == actor["id"] and actor["id"] in participant_ids(cur, row["project_id"], "safety"):
            return
        raise HTTPException(403, "仅本条指定的建工单位安全员可提交整改证据。")
    if row["responsible_id"] != actor["id"] or not any(
        m["project_id"] == row["project_id"] and m["role_code"] in WORKERS for m in memberships(cur, actor)
    ):
        raise HTTPException(403, "仅指定整改负责人可提交和发起复核。")


def read_order(cur, actor, row):
    authorize_list_visibility(cur, actor, row["list_id"])
    grants = memberships(cur, actor)
    if "progress" in permissions(actor, grants)["global"]:
        return
    if row["rectification_route"]:
        pid, uid = row["project_id"], actor["id"]
        reviewer = RECTIFICATION_REVIEW[row["rectification_route"]]
        if (uid == row["responsible_id"] and uid in participant_ids(cur, pid, "safety")
                or uid != row["responsible_id"] and uid in participant_ids(cur, pid, reviewer)
                or actor["account_level"] == 1 and any(
                    m["project_id"] == pid and m["role_code"] in ("owner_lead", "owner_staff") for m in grants
                )):
            return
        raise HTTPException(403, "未获该整改明细的查看权限。")
    node = row["current_node"]
    reviewers = REVIEW_ALIASES.get(node, (node,)) if node in (*REVIEW, "regulator") else ()
    responsible = row["responsible_id"] == actor["id"]
    tracking = TRACK_ORDERS if actor["account_level"] != 2 else (
        DISPATCHERS if row["creator_id"] == actor["id"] else ()
    )
    if any(m["project_id"] == row["project_id"] and (
        m["role_code"] in tracking or (not responsible and m["role_code"] in reviewers) or
        (responsible and m["role_code"] in WORKERS)
    ) for m in grants):
        return
    raise HTTPException(403, "未获该整改明细的查看权限。")


def advance(cur, row, node):
    cur.execute(
        "UPDATE rectification_detail SET current_node=%s,completed_at=IF(%s='done',NOW(3),NULL) "
        "WHERE id=%s",
        (node, node, row["id"]),
    )
    pid = row["project_id"]
    if node in (*REVIEW, "regulator"):
        message = f"整改明细 {row['id']} 已提交证据，请审核。"
        if row["rectification_route"]:
            notify_participants(cur, pid, "review", row["id"], message, node, exclude=row["responsible_id"])
        else:
            notify(cur, pid, "review", row["id"], message, role=node)
    elif node == "rejected":
        notify(
            cur,
            pid,
            node,
            row["id"],
            f"整改明细 {row['id']} 已退回，请查看意见并重新提交。",
            user=row["responsible_id"],
        )
    elif node == "done":
        cur.execute(
            "UPDATE rectification SET completed_at=NOW(3) WHERE id=%s AND NOT EXISTS "
            "(SELECT 1 FROM rectification_detail WHERE rectification_id=%s AND current_node<>'done')",
            (row["rectification_id"], row["rectification_id"]),
        )
        users = {row["responsible_id"]}
        if not row["rectification_route"] or row["rectification_route"] in SUPERVISION_HANDOFF:
            users.add(row["creator_id"])
        for user in users:
            notify(cur, pid, "done", row["id"], f"整改明细 {row['id']} 已销项。", user=user)


def remediation_router(queue, ai):
    router = APIRouter(tags=["整改与审核"])
    current = identity(queue)

    @router.get("/rectification-flows", summary="按监管或单位权限查看整改流程")
    def flows(page: Annotated[int, Query(ge=1)] = 1, actor=Depends(current)):
        scope, params = flow_scope(actor)
        delete_permission, delete_params = flow_delete_permission(actor)
        with transaction(queue) as cur:
            cur.execute(
                "SELECT l.id,l.project_id," + PROJECT_NAME + " project_name,p.task_id,t.rectification_route,l.created_at,"
                "COUNT(i.id) item_count,COUNT(d.completed_at) completed_count,"
                "MAX(" + delete_permission + ") can_delete "
                "FROM rectification_list l" + LIST_SOURCE + " "
                "JOIN rectification_list_item i ON i.list_id=l.id AND i.duplicate_of IS NULL "
                "LEFT JOIN rectification_detail d ON d.item_id=i.id" + scope +
                " GROUP BY l.id,p.project_name,project_record.project_name,p.task_id,t.rectification_route ORDER BY l.id DESC LIMIT 21 OFFSET %s",
                (*delete_params, *params, (page - 1) * 20),
            )
            rows = cur.fetchall()
            cur.execute(
                "SELECT EXISTS(SELECT 1 FROM rectification_list l" + LIST_SOURCE + scope
                + " AND " + delete_permission + ") has_deletable",
                (*params, *delete_params),
            )
            return {"items": rows[:20], "has_next": len(rows) > 20,
                    "has_deletable": bool(cur.fetchone()["has_deletable"])}

    @router.get("/rectification-flows/deletable", summary="列出可全选删除的整改流程")
    def deletable_flows(actor=Depends(current)):
        scope, params = flow_scope(actor)
        permission, permission_params = flow_delete_permission(actor)
        with transaction(queue) as cur:
            cur.execute(
                "SELECT l.id,l.project_id," + PROJECT_NAME + " project_name,p.task_id FROM rectification_list l" + LIST_SOURCE + scope
                + " AND " + permission + " ORDER BY l.id DESC", (*params, *permission_params),
            )
            return cur.fetchall()

    @router.post("/rectification-flows/delete", summary="删除选中的整改流程")
    def delete_flows(body: DeleteFlows, actor=Depends(current)):
        scope, params = flow_scope(actor)
        permission, permission_params = flow_delete_permission(actor)
        ids = tuple(sorted(body.ids))
        if permission == "FALSE":
            raise HTTPException(403, "当前账号无权删除整改流程。")
        with transaction(queue) as cur:
            cur.execute(
                "SELECT id FROM rectification_list WHERE id IN %s AND deleted_at IS NULL ORDER BY id FOR UPDATE",
                (ids,),
            )
            if len(cur.fetchall()) != len(ids):
                raise HTTPException(409, "部分流程已删除或不存在，请刷新列表。")
            cur.execute(
                "SELECT l.id FROM rectification_list l" + LIST_SOURCE + scope
                + " AND l.id IN %s AND " + permission, (*params, ids, *permission_params),
            )
            if len(cur.fetchall()) != len(ids):
                raise HTTPException(403, "选中的流程中有超出删除权限的记录。")
            count = cur.execute(
                "UPDATE rectification_list SET deleted_at=NOW(3),deleted_by=%s WHERE id IN %s",
                (actor["id"], ids),
            )
        return {"deleted": count}

    @router.get("/rectification-flows/{list_id}", summary="共享整改流程及各隐患当前节点")
    def flow(list_id: int, actor=Depends(current)):
        scope, params = flow_scope(actor)
        with transaction(queue) as cur:
            row = fetch(
                cur, "SELECT l.id,p.task_id,p.project_id," + PROJECT_NAME + " project_name,p.end_time inspected_at,"
                "p.start_time inspection_started_at,l.created_at,t.rectification_route,t.ai_model,"
                "COALESCE(t.inspection_started_by,t.creator_id) inspection_actor_id FROM rectification_list l" + LIST_SOURCE
                + scope + " AND l.id=%s", (*params, list_id),
            )
            reviewer = RECTIFICATION_REVIEW.get(row["rectification_route"])
            reviewers = participant_profiles(cur, row["project_id"], reviewer) if reviewer else {}
            cur.execute(
                "SELECT i.id item_id,h.title,h.equipment_id,h.location,h.severity,h.evidence,h.rectification," + HAZARD_SOURCE +
                "d.id detail_id,d.current_node,d.completed_at,r.created_at assigned_at,"
                "r.responsible_id workflow_responsible_id,r.creator_id workflow_dispatcher_id,r.stages,"
                "u.real_name responsible_name,dispatcher.real_name handoff_name,"
                "f.id feedback_id,f.description,f.round_no,f.after_image IS NOT NULL has_after,"
                "f.camera_image IS NOT NULL has_camera,f.submitter_id workflow_submitter_id,f.created_at submitted_at,"
                "f.recheck_model,a.result,a.reason,a.verification,a.created_at rechecked_at,"
                "ar.approver_id workflow_approver_id,ar.node_code workflow_review_role,ar.approved,ar.created_at reviewed_at "
                "FROM rectification_list_item i JOIN ai_hazard h ON h.id=i.hazard_id "
                "LEFT JOIN rectification_detail d ON d.item_id=i.id "
                "LEFT JOIN rectification r ON r.id=d.rectification_id "
                "LEFT JOIN workflow_user u ON u.id=r.responsible_id "
                "LEFT JOIN workflow_user dispatcher ON dispatcher.id=r.creator_id "
                "LEFT JOIN rectification_feedback f ON f.detail_id=d.id AND f.round_no=d.round_no "
                "LEFT JOIN ai_recheck a ON a.feedback_id=f.id "
                "LEFT JOIN approval_record ar ON ar.id=(SELECT MAX(a2.id) FROM approval_record a2 WHERE a2.feedback_id=f.id) "
                "WHERE i.list_id=%s AND i.duplicate_of IS NULL ORDER BY i.id", (list_id,),
            )
            row["items"] = cur.fetchall()
            attach_report_context(cur, row["items"])
            row["can_review_detection"] = can_open_detection(cur, actor, row, {"task_id": row["task_id"]})
            for item in row["items"]:
                unpack_verification(item)
                did = item.pop("detail_id")
                item["stages"] = json.loads(item["stages"]) if item["stages"] is not None else None
                if reviewer and item["current_node"] == reviewer and item["feedback_id"] and eligible_reviewer(
                    actor["id"], item["workflow_responsible_id"], reviewers
                ):
                    item["review_detail_id"] = did
            workflow_people(cur, row, row["items"], reviewers=reviewers)
            return row

    @router.get("/rectification-flows/{list_id}/items/{item_id}/evidence/{kind}",
                summary="在所属流程中查看隐患或本轮整改照片")
    def flow_evidence(list_id: int, item_id: int,
                      kind: Literal["before", "after", "camera", "before_marked", "after_marked", "difference"],
                      feedback_id: int | None = None, frame: int | None = None, actor=Depends(current)):
        scope, params = flow_scope(actor)
        with transaction(queue) as cur:
            fetch(cur, "SELECT l.id FROM rectification_list l" + LIST_SOURCE + scope + " AND l.id=%s",
                  (*params, list_id))
            row = fetch(
                cur, "SELECT h.original_path,f.id feedback_id,f.after_image,f.camera_image,a.verification," + VIDEO_SOURCE + "h.id hazard_id "
                "FROM rectification_list_item i JOIN ai_hazard h ON h.id=i.hazard_id "
                "LEFT JOIN rectification_detail d ON d.item_id=i.id "
                "LEFT JOIN rectification_feedback f ON f.detail_id=d.id AND f.round_no=d.round_no "
                "LEFT JOIN ai_recheck a ON a.feedback_id=f.id "
                "WHERE i.id=%s AND i.list_id=%s AND i.duplicate_of IS NULL", (item_id, list_id),
            )
            if kind != "before" and feedback_id != row["feedback_id"]:
                raise HTTPException(409, "整改照片已更新，请刷新流程。")
            if kind in ("before_marked", "after_marked", "difference"):
                return Response(render_evidence(ai, row, kind), media_type="image/png",
                                headers={"Cache-Control": "private, no-store"})
            value = row["original_path"] if kind == "before" else row[kind + "_image"]
            if kind == "before" and frame is not None:
                from backend.api.console_routes import report_image_path
                attach_report_context(cur, [row])
                value = report_image_path(evidence_path(cur, row, frame), ai.UPLOAD_DIR)
                return FileResponse(value, headers={"Cache-Control": "private, no-store"})
            if not value or not Path(value).is_file() or not Path(value).resolve().is_relative_to(ai.UPLOAD_DIR.resolve()):
                raise HTTPException(404, "未找到该证据。")
            return FileResponse(value, headers={"Cache-Control": "private, no-store"})

    @router.post("/inspection/tasks/{task_id}/rectification-list", summary="7. 按项目生成或获取整改清单")
    def generate(task_id: str, actor=Depends(current)):
        if actor.get("role_type") == BUREAU:
            raise HTTPException(403, "项目隐患清单由系统自动生成并交接。")
        # 自动生成和外部调用共用同一项目锁与唯一约束。
        with transaction(queue) as cur:
            authorize_task(cur, actor, task_id, "inspect")
        with db_errors(), queue.connect() as db, db.cursor() as cur:
            cur.execute("SELECT status,project_count FROM task WHERE task_id=%s FOR UPDATE", (task_id,))
            task = cur.fetchone()
            if not task:
                raise HTTPException(404, "任务不存在。")
            if task[0] not in (2, 3):
                raise HTTPException(409, "巡检未完成或所有设备失败。")
            if not task[1]:
                raise HTTPException(409, "未保存项目归属，请使用原 GET 接口查看历史清单。")
            cur.execute(
                "SELECT inspection_id,project_id,status FROM inspection_task WHERE task_id=%s "
                "ORDER BY project_id FOR UPDATE",
                (task_id,),
            )
            lists = [
                {
                    "project_id": pid,
                    "inspection_id": iid,
                    "status": status,
                    "list_id": ensure_list(cur, iid, pid) if status in (2, 3) else None,
                }
                for iid, pid, status in cur.fetchall()
            ]
            db.commit()
            return {"task_id": task_id, "projects": lists}

    @router.get("/rectification-lists", summary="本人项目的清单与派单统计")
    def lists(actor=Depends(current)):
        with transaction(queue) as cur:
            scope = project_access(cur, actor, "lists")
            if scope == ():
                return []
            personal = actor["account_level"] == 2
            source = "p.task_id,p.fail_count"
            visibility, visibility_params = self_inspection_visibility(actor)
            clauses, params = ["l.deleted_at IS NULL", "(" + visibility + ")"], []
            if personal:
                source = "CASE WHEN t.creator_id=%s THEN p.task_id END AS task_id,NULL AS fail_count"
                params.append(actor["id"])
            params.extend(visibility_params)
            if scope is not None:
                clauses.append("l.project_id IN %s")
                params.append(scope)
                role = actor.get("role_type")
                scoped = ["t.rectification_route IS NULL"]
                if personal:
                    scoped[0] = "(t.rectification_route IS NULL AND l.project_id IN %s)"
                    params.append(project_access(cur, actor, "dispatch") or ("",))
                allowed_roles = {
                    "监理单位": ("t.rectification_route IN ('bureau','platform')", "supervisor"),
                    "施工企业": ("t.rectification_route IN ('supervision','construction')", "safety"),
                }
                if role in allowed_roles:
                    condition, participant = allowed_roles[role]
                    scoped.append(
                        "(" + condition + " AND %s IN (" + participant_query("l.project_id") + "))"
                    )
                    params.extend((actor["id"], *participant_args(None, participant)[1:]))
                clauses.append("(" + " OR ".join(scoped) + ")")
            if personal:
                clauses.append(DISPATCH_ITEMS)
                params.append(actor["id"])
            cur.execute(
                "SELECT l.id,l.project_id," + PROJECT_NAME + " project_name,l.inspection_id,t.rectification_route," + source + ",COUNT(i.id) raw_count,"
                "SUM(i.duplicate_of IS NULL) item_count,"
                "COUNT(d.id) assigned_count,COUNT(d.completed_at) completed_count FROM rectification_list l "
                + LIST_SOURCE + " "
                "JOIN rectification_list_item i ON i.list_id=l.id "
                "LEFT JOIN rectification_detail d ON d.item_id=i.id "
                + ("LEFT JOIN rectification r ON r.id=d.rectification_id "
                   if personal else "")
                + ("WHERE " + " AND ".join(clauses) + " " if clauses else "")
                + "GROUP BY l.id,p.project_name,project_record.project_name,p.task_id,p.fail_count,t.rectification_route" + (",t.creator_id" if personal else "")
                + " ORDER BY l.id DESC", params,
            )
            return cur.fetchall()

    @router.get("/rectification-lists/{list_id}", summary="清单条目、原始隐患和处理状态")
    def list_detail(list_id: int, actor=Depends(current)):
        with transaction(queue) as cur:
            row = list_record(cur, list_id, actor=actor)
            authorize_page(cur, actor, "lists", row["project_id"])
            row["can_dispatch"], row["can_claim"] = list_actions(cur, actor, row)
            personal = actor["account_level"] == 2
            if (row["rectification_route"] or personal) and not (
                row["can_dispatch"] or row["can_claim"]
            ):
                raise HTTPException(403, "仅本流程的交接岗位和整改岗位可以查看该清单。")
            reviewer = RECTIFICATION_REVIEW.get(row["rectification_route"])
            cur.execute(
                "SELECT i.id item_id,i.hazard_id,i.duplicate_of,i.confirmed_by,i.confirmed_at,i.merge_reason,"
                "h.equipment_id,h.title,h.location,h.severity,h.evidence,"
                "h.recommendation,h.rectification,h.original_path,h.annotated_path,h.frame_index," + HAZARD_SOURCE +
                "d.rectification_id,d.id detail_id,d.current_node,d.completed_at,r.created_at assigned_at,"
                "r.creator_id workflow_dispatcher_id,r.responsible_id workflow_responsible_id,"
                "f.id feedback_id,f.description,f.round_no,f.after_image IS NOT NULL has_after,"
                "f.camera_image IS NOT NULL has_camera,f.created_at submitted_at,f.submitter_id workflow_submitter_id,"
                "f.recheck_model,a.result,a.reason,a.verification,a.created_at rechecked_at,"
                "ar.approver_id workflow_approver_id,ar.approved,ar.created_at reviewed_at "
                "FROM rectification_list_item i "
                "JOIN ai_hazard h ON h.id=i.hazard_id LEFT JOIN rectification_detail d ON d.item_id=i.id "
                "LEFT JOIN rectification r ON r.id=d.rectification_id "
                "LEFT JOIN rectification_feedback f ON f.detail_id=d.id AND f.round_no=d.round_no "
                "LEFT JOIN ai_recheck a ON a.feedback_id=f.id "
                "LEFT JOIN approval_record ar ON ar.feedback_id=f.id AND ar.node_code=%s "
                "WHERE i.list_id=%s" + (" AND " + DISPATCH_ITEMS if personal else "")
                + " ORDER BY FIELD(h.severity,'高','中','低'),i.id",
                (reviewer, list_id, actor["id"]) if personal else (reviewer, list_id),
            )
            row["items"] = cur.fetchall()
            attach_report_context(cur, row["items"])
            if personal and not row["items"]:
                raise HTTPException(404, "没有可查看的清单条目。")
            for item in row["items"]:
                unpack_verification(item)
            workflow_people(cur, row, row["items"])
            return row

    @router.post(
        "/rectification-lists/{list_id}/merge", summary="人工确认合并同设备、同类重复条目，保留原记录"
    )
    def merge(list_id: int, body: Merge, actor=Depends(current)):
        with transaction(queue) as cur:
            row = list_record(cur, list_id, actor=actor, lock=True)
            if not any(list_actions(cur, actor, row)):
                raise HTTPException(403, "仅有权处理该清单的岗位可以合并隐患。")
            cur.execute(
                "SELECT i.id,h.equipment_id,h.hazard_code FROM rectification_list_item i "
                "JOIN ai_hazard h ON h.id=i.hazard_id WHERE i.list_id=%s AND i.id IN (%s,%s) "
                "AND i.duplicate_of IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM rectification_detail d WHERE d.item_id=i.id) "
                "AND NOT EXISTS(SELECT 1 FROM rectification_list_item m WHERE m.duplicate_of=%s)",
                (list_id, body.keep_item_id, body.duplicate_item_id, body.duplicate_item_id),
            )
            rows = cur.fetchall()
            if len(rows) != 2 or len({(r["equipment_id"], r["hazard_code"]) for r in rows}) != 1:
                raise HTTPException(
                    409, "仅可合并同一清单内同设备、同编码且未派发的两条隐患，不允许链式合并。"
                )
            cur.execute(
                "UPDATE rectification_list_item SET duplicate_of=%s,confirmed_by=%s,merge_reason=%s,"
                "confirmed_at=NOW(3) WHERE id=%s",
                (body.keep_item_id, actor["id"], body.reason, body.duplicate_item_id),
            )
            return body

    def create_order(list_id, actor, item_ids, responsible_id, requirement, deadline, *, claim=False):
        with transaction(queue) as cur:
            row = list_record(cur, list_id, actor=actor, lock=True)
            pid = row["project_id"]
            dispatch, eligible_claim = list_actions(cur, actor, row)
            if (claim and not eligible_claim) or (not claim and not dispatch):
                raise HTTPException(403, "当前岗位无权交接或领取这份清单。")
            project = fetch(cur, "SELECT is_eav,NOW(3) now_time FROM project WHERE project_id=%s", (pid,))
            if deadline and deadline <= project["now_time"]:
                raise HTTPException(422, "截止时间应晚于当前时间。")
            if row["rectification_route"]:
                if responsible_id not in participant_ids(cur, pid, "safety"):
                    raise HTTPException(422, "请选择该项目的建工单位安全员。")
                reviewer = RECTIFICATION_REVIEW[row["rectification_route"]]
                if not participant_ids(cur, pid, reviewer) - {responsible_id}:
                    label = "监理单位负责人" if reviewer == "supervisor" else "建工单位负责人"
                    raise HTTPException(409, f"请为该项目配置可独立审核的{label}。")
                stages = [reviewer]
            else:
                cur.execute(
                    "SELECT m.role_code,m.user_id FROM project_member m JOIN workflow_user u ON u.id=m.user_id "
                    "WHERE m.project_id=%s AND m.enabled=1 AND u.enabled=1", (pid,),
                )
                members = cur.fetchall()
                if not any(m["role_code"] in WORKERS and m["user_id"] == responsible_id for m in members):
                    raise HTTPException(422, "负责人必须是该项目已授权的整改人员。")
                independent_roles = {m["role_code"] for m in members if m["user_id"] != responsible_id}
                required = ("manager", "supervisor") if project["is_eav"] else ("supervisor",)
                available = {role for role in REVIEW if independent_roles.intersection(REVIEW_ALIASES.get(role, (role,)))}
                if not set(required) <= available:
                    raise HTTPException(409, "请先配置独立于整改负责人的审核岗位。")
                stages = [role for role in REVIEW if role in available and (role != "manager" or project["is_eav"])]
            cur.execute(
                "SELECT i.id FROM rectification_list_item i LEFT JOIN rectification_detail d ON d.item_id=i.id "
                "WHERE i.list_id=%s AND i.duplicate_of IS NULL AND d.id IS NULL ORDER BY i.id",
                (list_id,),
            )
            usable = {r["id"] for r in cur.fetchall()}
            chosen = set(item_ids) if item_ids else usable
            if not chosen or not chosen <= usable:
                raise HTTPException(409, "条目已派发、无待分配项或条目不属于本清单。")
            cur.execute(
                "INSERT INTO rectification(list_id,project_id,creator_id,responsible_id,requirement,deadline,"
                "stages) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (
                    list_id,
                    pid,
                    actor["id"],
                    responsible_id,
                    requirement,
                    deadline,
                    json.dumps(stages),
                ),
            )
            order_id = cur.lastrowid
            cur.executemany(
                "INSERT INTO rectification_detail(rectification_id,item_id) VALUES(%s,%s)",
                [(order_id, item) for item in sorted(chosen)],
            )
            if not claim:
                notify(cur, pid, "order", order_id, f"收到整改任务 {order_id}，共 {len(chosen)} 项。", user=responsible_id)
            cur.execute(
                "SELECT id detail_id,item_id FROM rectification_detail WHERE rectification_id=%s",
                (order_id,),
            )
            return {"order_id": order_id, "details": cur.fetchall(), "stages": stages}

    @router.get("/rectification-lists/{list_id}/assignees", summary="可接收清单交接的安全员")
    def assignees(list_id: int, actor=Depends(current)):
        with transaction(queue) as cur:
            row = list_record(cur, list_id, actor=actor)
            if row["rectification_route"] not in SUPERVISION_HANDOFF or not list_actions(cur, actor, row)[0]:
                raise HTTPException(403, "仅负责交接的监理单位负责人可查看。")
            cur.execute(
                "SELECT id user_id,real_name FROM workflow_user WHERE id IN (" + participant_query() + ") "
                "ORDER BY real_name,id", participant_args(row["project_id"], "safety"),
            )
            return cur.fetchall()

    @router.post("/rectification-lists/{list_id}/orders", status_code=201, summary="交接给整改人员")
    def assign(list_id: int, body: Order, actor=Depends(current)):
        deadline = body.deadline
        if deadline.tzinfo:
            deadline = deadline.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
        return create_order(list_id, actor, body.item_ids, body.responsible_id, body.requirement, deadline)

    @router.post("/rectification-lists/{list_id}/claim", status_code=201, summary="安全员领取整改任务")
    def claim(list_id: int, body: Claim, actor=Depends(current)):
        return create_order(list_id, actor, body.item_ids, actor["id"], "提交整改说明和整改后的现场照片。", None, claim=True)

    @router.get("/rectifications", summary="我的整改任务与待审核明细")
    def orders(view: Literal["all", "assigned", "progress", "reviews"] = "all",
               task_id: str | None = None, actor=Depends(current)):
        with transaction(queue) as cur:
            grants = memberships(cur, actor)
            global_access = permissions(actor, grants)["global"]
            global_progress = "progress" in global_access
            personal = actor["account_level"] == 2
            tracking_roles = DISPATCHERS if personal else TRACK_ORDERS
            tracking = tuple(sorted({m["project_id"] for m in grants if m["role_code"] in tracking_roles}))
            assigned = tuple(sorted({m["project_id"] for m in grants if m["role_code"] in WORKERS}))
            review_pairs = [(m["project_id"], "supervisor" if m["role_code"] == "chief_supervisor" else m["role_code"])
                            for m in grants if m["role_code"] in (*REVIEW, "chief_supervisor")]
            conditions, params = [], []
            if view in ("all", "progress"):
                if global_progress:
                    conditions.append("TRUE")
                elif tracking:
                    conditions.append("(r.project_id IN %s AND r.creator_id=%s)" if personal else "r.project_id IN %s")
                    params.append(tracking)
                    if personal:
                        params.append(actor["id"])
            if view in ("all", "assigned") and assigned:
                conditions.append("(r.responsible_id=%s AND r.project_id IN %s)")
                params.extend((actor["id"], assigned))
            if view in ("all", "reviews"):
                review_conditions, review_params = [], []
                if "reviews" in global_access:
                    review_conditions.append("d.current_node IN %s")
                    review_params.append((*REVIEW, "regulator"))
                if review_pairs:
                    review_conditions.append("(r.project_id,d.current_node) IN %s")
                    review_params.append(tuple(review_pairs))
                if review_conditions:
                    conditions.append("(r.responsible_id<>%s AND (" + " OR ".join(review_conditions) + "))")
                    params.extend((actor["id"], *review_params))
            if not conditions:
                return []
            condition = "l.deleted_at IS NULL AND (" + " OR ".join(conditions) + ")"
            visibility, visibility_params = self_inspection_visibility(actor)
            condition += " AND (" + visibility + ")"
            params.extend(visibility_params)
            if task_id:
                condition += " AND p.task_id=%s"
                params.append(task_id)
            review_columns = (
                "," + BOX_COLUMNS + "f.id feedback_id,f.description review_description,f.recheck_model,a.result review_result,a.reason review_reason,a.verification"
            ) if view == "reviews" else ""
            review_joins = (
                " LEFT JOIN rectification_feedback f ON f.detail_id=d.id AND f.round_no=d.round_no"
                " LEFT JOIN ai_recheck a ON a.feedback_id=f.id"
            ) if view == "reviews" else ""
            cur.execute(
                "SELECT r.id order_id,d.id detail_id,r.project_id,r.responsible_id,r.deadline,r.requirement,"
                + PROJECT_NAME + " project_name,"
                "r.completed_at order_completed_at,d.item_id,d.current_node,d.round_no,d.completed_at,t.rectification_route,t.ai_model,"
                + VIDEO_SOURCE + "h.title,COALESCE(d.completed_at IS NULL AND r.deadline<NOW(3),FALSE) overdue"
                + review_columns + " FROM rectification r "
                "JOIN rectification_detail d ON d.rectification_id=r.id "
                "JOIN rectification_list_item i ON i.id=d.item_id JOIN ai_hazard h ON h.id=i.hazard_id "
                "JOIN rectification_list l ON l.id=r.list_id" + LIST_SOURCE
                + review_joins + " WHERE "
                + condition + " ORDER BY r.id DESC,d.id", params,
            )
            rows = cur.fetchall()
            eligibility = {}

            def is_participant(pid, role):
                key = (pid, role)
                if key not in eligibility:
                    eligibility[key] = actor["id"] in participant_ids(cur, pid, role)
                return eligibility[key]

            visible = []
            for entry in rows:
                unpack_verification(entry)
                route = entry["rectification_route"]
                pid = entry["project_id"]
                if route:
                    reviewer = RECTIFICATION_REVIEW[route]
                    role = "safety" if entry["responsible_id"] == actor["id"] else reviewer
                    if not is_participant(pid, role) and not (
                        view in ("all", "progress") and not personal and any(
                            m["project_id"] == pid and m["role_code"] in ("owner_lead", "owner_staff")
                            for m in grants
                        )
                    ):
                        continue
                if view == "reviews":
                    node = entry["current_node"]
                    allowed = (node == RECTIFICATION_REVIEW[route] and is_participant(pid, node)) if route else (
                        (pid, node) in review_pairs
                    )
                    entry["can_review"] = bool(
                        entry["feedback_id"] and allowed and actor.get("role_type") != BUREAU
                        and actor["id"] != entry["responsible_id"]
                    )
                entry["status_name"] = status_name(entry["current_node"], route)
                visible.append(entry)
            attach_report_context(cur, visible)
            return visible

    @router.get("/rectification-details/{detail_id}", summary="隐患与历次反馈、复核及审核意见")
    def history(detail_id: int, actor=Depends(current)):
        with transaction(queue) as cur:
            row = detail(cur, detail_id)
            read_order(cur, actor, row)
            attach_report_context(cur, [row])
            row["can_review_detection"] = can_open_detection(cur, actor, row, row.get("report_source"))
            row["stages"] = json.loads(row["stages"])
            node = row["current_node"]
            row["status_name"] = status_name(node, row["rectification_route"])
            if row["rectification_route"]:
                expected = RECTIFICATION_REVIEW[row["rectification_route"]]
                row["can_review"] = node == expected and eligible_reviewer(
                    actor["id"], row["responsible_id"], participant_ids(cur, row["project_id"], expected)
                )
            cur.execute(
                "SELECT f.*,a.result,a.reason,a.verification,a.created_at AS rechecked_at FROM rectification_feedback f "
                "LEFT JOIN ai_recheck a ON a.feedback_id=f.id WHERE f.detail_id=%s ORDER BY f.round_no",
                (detail_id,),
            )
            row["feedback"] = cur.fetchall()
            for entry in row["feedback"]:
                unpack_verification(entry)
            cur.execute(
                "SELECT a.*,u.real_name approval_name,o.name approval_org FROM approval_record a "
                "JOIN rectification_feedback f ON f.id=a.feedback_id "
                "LEFT JOIN workflow_user u ON u.id=a.approver_id LEFT JOIN organization o ON o.id=u.org_id "
                "WHERE f.detail_id=%s ORDER BY a.id",
                (detail_id,),
            )
            row["approvals"] = cur.fetchall()
            for approval in row["approvals"]:
                approval["person"] = {"real_name": approval.pop("approval_name"),
                                      "org_name": approval.pop("approval_org"), "role_code": approval["node_code"]}
            current_feedback = row["feedback"][-1] if row["feedback"] else {}
            latest_review = next((a for a in reversed(row["approvals"])
                                  if a["feedback_id"] == row["feedback_id"]), {})
            row.update(
                workflow_dispatcher_id=row["creator_id"], workflow_responsible_id=row["responsible_id"],
                workflow_submitter_id=current_feedback.get("submitter_id"),
                workflow_approver_id=latest_review.get("approver_id"),
                workflow_review_role=latest_review.get("node_code"),
            )
            workflow_people(cur, row, [row])
            if latest_review and row.get("reviewed_by"):
                latest_review["person"] = row["reviewed_by"]
            return row

    @router.get(
        "/rectification-details/{detail_id}/evidence/{kind}", summary="查看本条隐患的原图或某轮整改证据"
    )
    def evidence(
        detail_id: int,
        kind: Literal["before", "after", "camera", "before_marked", "after_marked", "difference"],
        round_no: int | None = None,
        frame: int | None = None,
        actor=Depends(current),
    ):
        with transaction(queue) as cur:
            row = detail(cur, detail_id)
            read_order(cur, actor, row)
            path = row["original_path"]
            if kind == "before" and frame is not None:
                from backend.api.console_routes import report_image_path
                attach_report_context(cur, [row])
                return FileResponse(report_image_path(evidence_path(cur, row, frame), ai.UPLOAD_DIR),
                                    headers={"Cache-Control": "private, no-store"})
            if kind != "before":
                data = fetch(
                    cur,
                    "SELECT f.after_image,f.camera_image,a.verification FROM rectification_feedback f "
                    "LEFT JOIN ai_recheck a ON a.feedback_id=f.id WHERE f.detail_id=%s AND f.round_no=%s",
                    (detail_id, round_no or row["round_no"]),
                )
                if kind in ("before_marked", "after_marked", "difference"):
                    return Response(render_evidence(ai, {**data, "original_path": row["original_path"]}, kind),
                                    media_type="image/png", headers={"Cache-Control": "private, no-store"})
                path = data[kind + "_image"]
            if (
                not path
                or not Path(path).is_file()
                or not Path(path).resolve().is_relative_to(ai.UPLOAD_DIR.resolve())
            ):
                raise HTTPException(404, "未找到该证据。")
            return FileResponse(path, headers={"Cache-Control": "private, no-store"})

    @router.post(
        "/rectification-details/{detail_id}/feedback",
        status_code=201,
        summary="提交整改说明、照片和可选的最新抓拍",
    )
    def feedback(
        detail_id: PositiveInt,
        background: BackgroundTasks,
        description: Annotated[str, Form(min_length=1, max_length=1500)],
        after: Annotated[UploadFile, File()],
        camera: UploadFile | None = None,
        model: Annotated[ModelId | None, Form()] = None,
        actor=Depends(current),
    ):
        item = FeedbackItem(detail_id=detail_id, description=description)
        result = submit_feedback([(item, after, camera)], actor, background, model)
        return {key: value for key, value in result[0].items() if key != "detail_id"}

    @router.post("/rectification-feedback/batch", status_code=201, summary="一次提交多条隐患的整改证据")
    def batch_feedback(
        background: BackgroundTasks,
        entries: Annotated[str, Form()],
        after: Annotated[list[UploadFile], File()],
        model: Annotated[ModelId | Literal["inspection"] | None, Form()] = None,
        actor=Depends(current),
    ):
        try:
            items = BATCH_FEEDBACK.validate_json(entries)
        except ValidationError as exc:
            raise HTTPException(422, "请选择 2 至 20 条隐患，并填写每条不超过 1500 字的整改说明。") from exc
        if len(items) != len(after) or len({item.detail_id for item in items}) != len(items):
            raise HTTPException(422, "每条隐患须对应一张整改后照片，且同一条隐患只能提交一次。")
        return {"items": submit_feedback([(item, photo, None) for item, photo in zip(items, after)],
                                         actor, background, model)}

    def submit_feedback(submissions, actor, background, model):
        snapshots = {}
        with transaction(queue) as cur:
            config = defaults(cur)
            for item, _, _ in submissions:
                row = detail(cur, item.detail_id)
                worker(cur, actor, row)
                if not item.description.strip():
                    raise HTTPException(422, f"请填写整改明细 #{item.detail_id} 的整改说明。")
                if row["current_node"] not in UPLOAD_NODES or (
                    item.round_no is not None and item.round_no != row["round_no"]
                ):
                    raise HTTPException(409, f"整改明细 #{item.detail_id} 的状态已更新，请刷新工单后重试。")
                # 同一批上传可能包含来自不同巡检批次的工单，逐条决定复核模型。
                row["recheck_model"] = (
                    (row["ai_model"] or config.inspection_model) if model == "inspection"
                    else model or config.review_for(row["ai_model"])
                )
                snapshots[item.detail_id] = row

        def save(upload, detail_id, cleanup):
            content = upload.file.read(ai.MAX_BYTES + 1)
            try:
                _, ext, _ = ai.prepare_image(content)
            except AnalysisError as exc:
                raise HTTPException(exc.status, f"整改明细 #{detail_id} 的照片：{exc}") from exc
            ai.UPLOAD_DIR.mkdir(exist_ok=True, parents=True)
            target = ai.UPLOAD_DIR / f"feedback_{uuid4().hex}{ext}"
            cleanup.callback(target.unlink, missing_ok=True)
            return str(ai.write_new(target, content))

        results = {}
        with ExitStack() as cleanup:
            files = {
                item.detail_id: (save(after, item.detail_id, cleanup),
                                 save(camera, item.detail_id, cleanup) if camera else None)
                for item, after, camera in submissions
            }
            # Lock parent orders in a stable order across overlapping batch and single-item submissions.
            with transaction(queue) as cur:
                for item, _, _ in sorted(submissions, key=lambda entry: (
                    snapshots[entry[0].detail_id]["list_id"],
                    snapshots[entry[0].detail_id]["rectification_id"], entry[0].detail_id,
                )):
                    did = item.detail_id
                    previous = snapshots[did]
                    latest = detail(cur, did, True)
                    worker(cur, actor, latest)
                    if (latest["round_no"], latest["current_node"]) != (previous["round_no"], previous["current_node"]):
                        raise HTTPException(409, f"整改明细 #{did} 的状态已更新，请刷新工单后重试。")
                    version = latest["round_no"] + 1
                    after, camera = files[did]
                    cur.execute(
                        "INSERT INTO rectification_feedback(detail_id,round_no,submitter_id,description,after_image,"
                        "camera_image,camera_source,recheck_model) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                        (did, version, actor["id"], item.description.strip(), after, camera,
                         "manual" if camera else None, previous["recheck_model"]),
                    )
                    results[did] = {"detail_id": did, "feedback_id": cur.lastrowid,
                                    "round_no": version, "current_node": "recheck",
                                    "recheck_model": previous["recheck_model"]}
                    cur.execute("UPDATE rectification_detail SET round_no=%s WHERE id=%s", (version, did))
                    advance(cur, latest, "recheck")
                # Commit failures can leave an unknown outcome. Keep referenced files in that case.
                cleanup.pop_all()
        for did, result in results.items():
            if snapshots[did]["rectification_route"]:
                background.add_task(run_advisory_review, did, result["feedback_id"])
        return [results[item.detail_id] for item, _, _ in submissions]

    def run_advisory_review(detail_id, feedback_id):
        try:
            perform_recheck(detail_id, feedback_id)
        except HTTPException as exc:
            if exc.status_code not in (404, 409):
                logging.getLogger(__name__).exception("整改 AI 复核未能完成，反馈编号 %s", feedback_id)
        except Exception:
            logging.getLogger(__name__).exception("整改 AI 复核未能完成，反馈编号 %s", feedback_id)

    @router.post(
        "/rectification-details/{detail_id}/recheck", summary="校验本轮照片、定位证据与隐患消除状态"
    )
    def recheck(detail_id: int, feedback_id: int, body: ModelChoice | None = None, actor=Depends(current)):
        return perform_recheck(detail_id, feedback_id, actor, body.model if body else None)

    def perform_recheck(detail_id, feedback_id, actor=None, model=None):
        # 连接级锁阻止同一轮重复付费，不在模型调用期间持有业务行锁。
        with db_errors(), queue.connect() as guard, guard.cursor() as lock:
            lock.execute("SELECT GET_LOCK(CONCAT(DATABASE(),'.review.',%s),0)", (feedback_id,))
            if lock.fetchone()[0] != 1:
                raise HTTPException(409, "正在复核，请稍后查看结果。")
            with transaction(queue) as cur:
                row = detail(cur, detail_id)
                if actor is not None:
                    worker(cur, actor, row)
                if row["feedback_id"] != feedback_id:
                    raise HTTPException(409, "此轮未提交或已完成复核。")
                cur.execute("SELECT result,reason,verification FROM ai_recheck WHERE feedback_id=%s", (feedback_id,))
                saved = cur.fetchone()
                if saved:
                    unpack_verification(saved)
                    if not row["rectification_route"]:
                        raise HTTPException(409, "此轮未提交或已完成复核。")
                    return {**saved, "current_node": row["current_node"], "recheck_model": row["recheck_model"]}
                if row["current_node"] != "recheck":
                    raise HTTPException(409, "此轮未提交或已完成复核。")
                row["recheck_model"] = model or row["recheck_model"] or defaults(cur).review_for(row["ai_model"])
            try:
                verdict = compare_images(ai, row, capture=lambda: latest_capture(queue, ai, row))
            except Exception as exc:
                if not row["rectification_route"]:
                    if isinstance(exc, AnalysisError):
                        raise HTTPException(exc.status, str(exc)) from exc
                    raise
                logging.getLogger(__name__).warning("AI 复核不可用，反馈编号 %s，错误类型 %s",
                                                    feedback_id, type(exc).__name__)
                verdict = Verdict(result="uncertain", reason="AI 复核暂不可用，请依据现场证据审核。")
            with transaction(queue) as cur:
                latest = detail(cur, detail_id, True)
                if actor is not None:
                    worker(cur, actor, latest)
                if latest["feedback_id"] != feedback_id or latest["current_node"] != "recheck":
                    raise HTTPException(409, "反馈版本已变更。")
                cur.execute("UPDATE rectification_feedback SET recheck_model=%s WHERE id=%s",
                            (row["recheck_model"], feedback_id))
                if not row["camera_source"] and row["camera_image"]:
                    cur.execute(
                        "UPDATE rectification_feedback SET camera_image=%s,camera_source='device' WHERE id=%s",
                        (row["camera_image"], feedback_id),
                    )
                cur.execute(
                    "INSERT INTO ai_recheck(feedback_id,result,reason,verification) VALUES(%s,%s,%s,%s)",
                    (feedback_id, verdict.result, verdict.reason,
                     json.dumps(verdict.verification, ensure_ascii=False) if verdict.verification else None),
                )
                node = json.loads(latest["stages"])[0]
                advance(cur, latest, node)
                return {**verdict.model_dump(), "current_node": node, "recheck_model": row["recheck_model"]}

    @router.post("/rectification-details/{detail_id}/approve", summary="按当前审核岗位通过或驳回")
    def approve(detail_id: int, body: Approval, actor=Depends(current)):
        from backend.knowledge.knowledge import archive_after_review
        with transaction(queue) as cur:
            row = detail(cur, detail_id, True)
            require_pending_review(cur, actor, row, body)
            result = save_review(cur, actor, row, body, body.approved, body.opinion)
        archive_after_review(queue, [result], actor["id"], ai.CATEGORIES)
        return result

    @router.post("/rectification-reviews/batch", summary="批量通过或驳回本人待审的整改证据")
    def approve_batch(body: BatchApproval, actor=Depends(current)):
        detail_ids = tuple(item.detail_id for item in body.items)
        if len(detail_ids) != len(set(detail_ids)) or not body.opinion.strip():
            raise HTTPException(422, "请填写审核意见，同一条整改明细只能审核一次。")
        with transaction(queue) as cur:
            cur.execute(
                "SELECT d.id FROM rectification_detail d JOIN rectification r ON r.id=d.rectification_id "
                "WHERE d.id IN %s ORDER BY r.list_id,r.id,d.id",
                (detail_ids,),
            )
            ordered_ids = [row["id"] for row in cur.fetchall()]
        if len(ordered_ids) != len(detail_ids):
            raise HTTPException(404, "部分整改明细已不存在，请刷新待审核列表。")
        versions = {item.detail_id: item for item in body.items}
        results = {}
        with transaction(queue) as cur:
            # Use the same parent-before-detail lock order as single review and batch upload.
            locked = [detail(cur, did, True) for did in ordered_ids]
            for row in locked:
                require_pending_review(cur, actor, row, versions[row["id"]])
            for row in locked:
                did = row["id"]
                results[did] = save_review(cur, actor, row, versions[did], body.approved, body.opinion.strip())
        from backend.knowledge.knowledge import archive_after_review
        archive_after_review(queue, results.values(), actor["id"], ai.CATEGORIES)
        return {"items": [results[did] for did in detail_ids]}

    def require_pending_review(cur, actor, row, version):
        authorize_list_visibility(cur, actor, row["list_id"])
        if actor.get("role_type") == BUREAU:
            raise HTTPException(403, "住建局账号只负责发起巡检。")
        if row["rectification_route"]:
            reviewer = RECTIFICATION_REVIEW[row["rectification_route"]]
            if version.node != reviewer or actor["id"] not in participant_ids(cur, row["project_id"], reviewer):
                raise HTTPException(403, "仅本流程对应单位的负责人可审核。")
        else:
            authorize(cur, actor, row["project_id"], REVIEW_ALIASES.get(version.node, (version.node,)))
        if row["responsible_id"] == actor["id"]:
            raise HTTPException(403, "整改负责人不能审核自己的反馈。")
        if row["feedback_id"] != version.feedback_id or row["current_node"] != version.node:
            raise HTTPException(409, f"整改明细 #{row['id']} 的反馈轮次或审核节点已变更，请刷新列表。")

    def save_review(cur, actor, row, version, approved, opinion):
        if approved:
            cur.execute("SELECT verification FROM ai_recheck WHERE feedback_id=%s", (version.feedback_id,))
            checked = cur.fetchone()
            if checked and (unpack_verification(checked).get("verification") or {}).get("approval_blocked"):
                raise HTTPException(409, f"整改明细 #{row['id']} 复用了巡检原图，不能审核通过。请驳回并要求重新拍摄。")
        cur.execute(
            "INSERT INTO approval_record(feedback_id,node_code,approver_id,approved,opinion) "
            "VALUES(%s,%s,%s,%s,%s)",
            (version.feedback_id, version.node, actor["id"], approved, opinion),
        )
        stages = json.loads(row["stages"]) + ["done"]
        node = stages[stages.index(version.node) + 1] if approved else "rejected"
        advance(cur, row, node)
        return {"detail_id": row["id"], "current_node": node, "finished": node == "done"}

    return router
