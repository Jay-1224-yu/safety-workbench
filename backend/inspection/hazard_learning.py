"""Feedback on AI detections and auditable links between completed inspection tasks."""

import json
from datetime import timedelta
from hashlib import sha256
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, model_validator

from backend.inspection.hazard_aggregation import FIXED_HAZARDS, fixed_match
from backend.inspection.project_inspection import participant_args, participant_query
from backend.platform.role_permissions import is_bureau_owner
from backend.platform.workflow_access import Input, authorize_task, identity, transaction

Index = Annotated[int, Field(ge=0, strict=True)]
Positive = Annotated[int, Field(gt=0, strict=True)]
Coordinate = Annotated[int, Field(ge=0, le=1000, strict=True)]
Box = tuple[Coordinate, Coordinate, Coordinate, Coordinate]
WINDOW = timedelta(hours=12)


def register_observations(cur, job, report):
    """Keep the observation index in the same transaction as the report and work items."""
    cur.execute("SELECT id,original_path,`index` FROM ai_hazard WHERE task_detail_id=%s", (job.id,))
    stored = {(path, ordinal): hid for hid, path, ordinal in cur.fetchall()}
    values = []
    for j, image in enumerate(report.results):
        for i, hazard in enumerate(image.report.hazards):
            captured = image.captured_at
            values.append((
                stored[image.report.original_path, i + 1], job.id, j, i, job.project_id, job.equipment_id,
                image.view_key, captured.replace(tzinfo=None) if captured else None, image.scene_hash,
                image.content_sha, json.dumps(hazard.bbox), hazard.observation_count,
            ))
    if values:
        cur.executemany(
            "INSERT INTO hazard_event_observation(hazard_id,detail_id,image_index,hazard_index,project_id,"
            "equipment_id,view_key,captured_at,scene_hash,content_sha,capture_box,observations)"
            " VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", values,
        )


class Feedback(Input):
    image_index: Index
    hazard_index: Index | None = None
    label: Literal["accepted", "false_positive", "missed", "clear"]
    hazard_code: str | None = Field(default=None, max_length=16)
    bbox: Box | None = None
    note: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def target(self):
        if self.label in ("accepted", "false_positive"):
            if self.hazard_index is None or self.hazard_code or self.bbox:
                raise ValueError("请指定报告里的隐患。")
        elif self.label == "missed":
            if self.hazard_index is not None or not self.hazard_code or not self.bbox or not self.note:
                raise ValueError("请标出漏报位置，选择类别并描述现场证据。")
            x1, y1, x2, y2 = self.bbox
            if x1 >= x2 or y1 >= y2:
                raise ValueError("标注范围无效。")
        elif self.hazard_index is not None or self.hazard_code or self.bbox:
            raise ValueError("请指定一张没有模型命中的画面。")
        return self


class LinkDecision(Input):
    decision: Literal["link", "different", "unlink"]
    peer_id: Positive | None = None

    @model_validator(mode="after")
    def peer_required(self):
        if (self.decision == "unlink") != (self.peer_id is None):
            raise ValueError("请选择另一条隐患。")
        return self


class ExportTasks(Input):
    task_ids: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(min_length=1, max_length=50)


def can_review(cur, actor, project_id, route):
    if not project_id:
        return False
    if is_bureau_owner(actor):
        return True
    role = "contractor" if route == "construction" else "supervisor"
    if not route:
        role = "contractor" if actor.get("role_type") == "施工企业" else "supervisor"
    cur.execute(participant_query(), participant_args(project_id, role))
    return any(row["user_id"] == actor["id"] for row in cur.fetchall())


def task_context(cur, actor, task_id, *, lock=False):
    authorize_task(cur, actor, task_id)
    cur.execute(
        "SELECT status,ai_model,rectification_route FROM task WHERE task_id=%s AND deleted_at IS NULL"
        + (" FOR UPDATE" if lock else ""), (task_id,),
    )
    task = cur.fetchone()
    if not task:
        raise HTTPException(404, "任务不存在或无权访问。")
    return task


def reviewable_projects(cur, actor, task_id, task):
    if task["status"] not in (2, 3):
        return []
    cur.execute("SELECT DISTINCT project_id FROM task_detail WHERE task_id=%s AND status=2", (task_id,))
    return [pid for row in cur.fetchall() if (pid := row["project_id"])
            and can_review(cur, actor, pid, task["rectification_route"])]


def source_image(cur, task_id, detail_id, image_index):
    cur.execute("SELECT project_id,equipment_id,result FROM task_detail WHERE task_id=%s AND id=%s AND status=2",
                (task_id, detail_id))
    detail = cur.fetchone()
    if detail and detail["result"]:
        report = json.loads(detail.pop("result"))
        if 0 <= image_index < len(report["results"]):
            return detail, report, report["results"][image_index]
    raise HTTPException(404, "未找到该巡检画面。")


def feedback_target(body, image, categories):
    shown = image["report"]["hazards"]
    hazard = None
    if body.hazard_index is not None:
        if body.hazard_index >= len(shown):
            raise HTTPException(404, "未找到该隐患。")
        hazard = shown[body.hazard_index]
        identity_key = f"hazard:{body.hazard_index}"
    elif body.label == "clear":
        if image["report"].get("visibility") in ("unjudgeable", "partial"):
            raise HTTPException(422, "画面无法完整判定，不能复核为无隐患。请补充清晰原始画面。")
        if shown or image.get("predictions") or image.get("evidence_only"):
            raise HTTPException(422, "这张画面有模型命中，请逐条复核。")
        identity_key = "clear"
    else:
        if body.hazard_code not in categories:
            raise HTTPException(422, "请选择有效的隐患类别。")
        identity_key = f"missed:{body.hazard_code}:{body.bbox}"
    human = {
        "hazard_index": body.hazard_index, "code": body.hazard_code or (hazard and hazard["hazard_code"]),
        "bbox": body.bbox or (hazard and hazard.get("bbox")), "note": body.note,
    }
    return sha256(identity_key.encode()).hexdigest(), human, hazard


EVENT_QUERY = (
    "SELECT o.*,td.task_id,t.rectification_route,h.hazard_code,h.title,h.location,h.evidence,h.severity,"
    "TIMESTAMPADD(SECOND,TIMESTAMPDIFF(SECOND,NOW(3),UTC_TIMESTAMP(3)),"
    "IF(d.current_node='done',d.completed_at,NULL)) completed_at "
    "FROM hazard_event_observation o JOIN ai_hazard h ON h.id=o.hazard_id "
    "JOIN task_detail td ON td.id=o.detail_id JOIN task t ON t.task_id=td.task_id "
    "LEFT JOIN rectification_list_item li ON li.hazard_id=o.hazard_id "
    "LEFT JOIN rectification_list l ON l.id=li.list_id "
    "LEFT JOIN rectification_detail d ON d.item_id=li.id "
    "WHERE t.deleted_at IS NULL AND t.status IN (2,3) AND li.duplicate_of IS NULL AND l.deleted_at IS NULL"
)


def visible(cur, actor, event):
    try:
        authorize_task(cur, actor, event["task_id"])
        return True
    except HTTPException as exc:
        if exc.status_code == 404:
            return False
        raise


def event_by_id(cur, hazard_id):
    cur.execute(EVENT_QUERY + " AND o.hazard_id=%s", (hazard_id,))
    return cur.fetchone()


def similar_event(current, peer):
    if peer["task_id"] == current["task_id"] or peer["hazard_code"] != current["hazard_code"]:
        return False
    dates = sorted([current["captured_at"], peer["captured_at"]])
    if any(event["completed_at"] and dates[0] <= event["completed_at"] <= dates[1] for event in (current, peer)):
        return False
    a, b = current["scene_hash"], peer["scene_hash"]
    if current["content_sha"] != peer["content_sha"] and (a is None or b is None or (a ^ b).bit_count() > 10):
        return False
    return fixed_match(json.loads(current["capture_box"]), current["location"], current["evidence"],
                       json.loads(peer["capture_box"]), peer["location"], peer["evidence"])


def candidates(cur, actor, event):
    if event["hazard_code"] not in FIXED_HAZARDS or not event["view_key"] or not event["captured_at"]:
        return []
    start, end = event["captured_at"] - WINDOW, event["captured_at"] + WINDOW
    cur.execute(
        EVENT_QUERY + " AND o.project_id=%s AND o.equipment_id=%s AND o.view_key=%s "
        "AND o.captured_at BETWEEN %s AND %s AND td.task_id<>%s AND h.hazard_code=%s "
        "AND (o.canonical_id IS NULL OR o.canonical_id<>%s) "
        "AND COALESCE((SELECT ed.decision FROM hazard_event_decision ed "
        "WHERE ed.hazard_id=LEAST(o.hazard_id,%s) AND ed.peer_id=GREATEST(o.hazard_id,%s) ORDER BY ed.id DESC LIMIT 1),'')<> 'different' "
        "ORDER BY ABS(TIMESTAMPDIFF(SECOND,o.captured_at,%s)),o.hazard_id LIMIT 100",
        (event["project_id"], event["equipment_id"], event["view_key"], start, end, event["task_id"],
         event["hazard_code"], event["canonical_id"] or 0, event["hazard_id"], event["hazard_id"], event["captured_at"]),
    )
    return [peer for peer in cur.fetchall() if similar_event(event, peer) and visible(cur, actor, peer)]


def public_peer(event):
    return {k: event[k] for k in ("hazard_id", "detail_id", "task_id", "image_index", "captured_at", "severity", "title", "location")}


def group(cur, event):
    if event["canonical_id"] is None:
        return [event]
    cur.execute(EVENT_QUERY + " AND o.canonical_id=%s ORDER BY o.hazard_id", (event["canonical_id"],))
    return list(cur.fetchall())


def active_link_group(cur, actor, event, peer):
    events = group(cur, event) + group(cur, peer)
    if len({p["task_id"] for p in events}) != len(events):
        raise HTTPException(409, "此关联会在同一任务内包含两个不同隐患。")
    if not all(visible(cur, actor, p) and can_review(cur, actor, p["project_id"], p["rectification_route"]) for p in events):
        raise HTTPException(403, "部分关联记录超出初筛复核范围。")
    dates = [p["captured_at"] for p in events]
    if any(p["completed_at"] and min(dates) <= p["completed_at"] <= max(dates) for p in events):
        raise HTTPException(409, "两次观测之间已有整改销项，请保留为不同事件。")
    if max(dates) - min(dates) > WINDOW:
        raise HTTPException(409, "该关联超出本类隐患的 12 小时观察窗口。")
    return events


def learning_router(queue, categories, uploads):
    router = APIRouter(prefix="/inspection", tags=["巡检初筛反馈"])
    current = identity(queue)

    @router.get("/tasks/{task_id}/detection-feedback")
    def feedback_state(task_id: str, actor=Depends(current)):
        with transaction(queue) as cur:
            task = task_context(cur, actor, task_id)
            projects = reviewable_projects(cur, actor, task_id, task)
            if not projects:
                return {"reviewable_projects": [], "feedback": [], "event_index": [], "categories": []}
            cur.execute(
                "SELECT id,detail_id,image_index,label,human FROM hazard_detection_feedback "
                "WHERE task_id=%s AND actor_id=%s AND project_id IN %s AND withdrawn_at IS NULL ORDER BY id",
                (task_id, actor["id"], tuple(projects)),
            )
            marks = [dict(row, human=json.loads(row["human"])) for row in cur.fetchall()]
            cur.execute(
                "SELECT o.hazard_id,o.detail_id,o.image_index,o.hazard_index,o.captured_at,o.canonical_id "
                "FROM hazard_event_observation o JOIN ai_hazard h ON h.id=o.hazard_id "
                "JOIN task_detail td ON td.id=o.detail_id WHERE td.task_id=%s AND o.project_id IN %s "
                "AND o.view_key IS NOT NULL AND h.hazard_code IN %s",
                (task_id, tuple(projects), tuple(sorted(FIXED_HAZARDS))),
            )
            event_index = [{k: row[k] for k in ("hazard_id", "detail_id", "image_index", "hazard_index")}
                           for row in cur.fetchall()]
        return {"reviewable_projects": projects, "feedback": marks, "event_index": event_index,
                "categories": [{"code": code, "name": value[2]} for code, value in categories.items()]}

    @router.post("/tasks/{task_id}/detection-feedback/{detail_id}")
    def save_feedback(task_id: str, detail_id: int, body: Feedback, actor=Depends(current)):
        with transaction(queue) as cur:
            task = task_context(cur, actor, task_id, lock=True)
            if task["status"] not in (2, 3):
                raise HTTPException(409, "巡检完成后才能反馈。")
            detail, equipment, image = source_image(cur, task_id, detail_id, body.image_index)
            if not can_review(cur, actor, detail["project_id"], task["rectification_route"]):
                raise HTTPException(403, "仅有初筛复核权限的项目人员可以反馈。")
            key, human, hazard = feedback_target(body, image, categories)
            # Resolve through the same allowlist as the report image endpoint.
            from backend.api.console_routes import report_image_path
            original = report_image_path(image["report"]["original_path"], uploads())
            try:
                checksum = sha256(original.read_bytes()).hexdigest()
            except OSError as exc:
                raise HTTPException(404, "原始证据已无法读取。") from exc
            if image.get("content_sha") and image["content_sha"] != checksum:
                raise HTTPException(409, "原始证据已变更，请重新巡检后反馈。")
            report = image["report"]
            predictions = image.get("predictions")
            snapshot = {
                "image_url": f"/inspection/tasks/{task_id}/images/{detail_id}/{body.image_index}",
                "sha256": checksum, "equipment_id": detail["equipment_id"], "media_type": image["media_type"],
                "frame_index": image["frame_index"], "frame_time_ms": image.get("frame_time_ms"),
                "captured_at": image.get("captured_at"), "audit_sample": image.get("audit_sample", False),
                "image_width": report["image_width"], "image_height": report["image_height"],
                "model": task["ai_model"], "prompt_revision": equipment.get("prompt_revision"), "prediction": hazard,
                "predictions": predictions if predictions is not None else report["hazards"],
                "prediction_source": "original" if predictions is not None else "legacy_report",
                "visibility": report.get("visibility"), "quality": report.get("quality"),
            }
            cur.execute(
                "SELECT id FROM hazard_detection_feedback WHERE detail_id=%s AND image_index=%s AND actor_id=%s AND withdrawn_at IS NULL AND "
                "((label='clear' AND %s='missed') OR (label='missed' AND %s='clear'))",
                (detail_id, body.image_index, actor["id"], body.label, body.label),
            )
            if cur.fetchone():
                raise HTTPException(409, "本画面已有相反的复核结论，请先撤回原反馈。")
            cur.execute(
                "INSERT INTO hazard_detection_feedback(task_id,project_id,detail_id,image_index,target_key,actor_id,label,human,snapshot) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE "
                "id=LAST_INSERT_ID(id),label=%s,human=%s,snapshot=%s,withdrawn_at=NULL",
                (task_id, detail["project_id"], detail_id, body.image_index, key, actor["id"], body.label,
                 json.dumps(human, ensure_ascii=False), json.dumps(snapshot, ensure_ascii=False), body.label,
                 json.dumps(human, ensure_ascii=False), json.dumps(snapshot, ensure_ascii=False)),
            )
            feedback_id = cur.lastrowid
        return {"id": feedback_id, "detail_id": detail_id, "image_index": body.image_index, "label": body.label, "human": human}

    @router.post("/tasks/{task_id}/detection-feedback/withdraw/{feedback_id}")
    def withdraw_feedback(task_id: str, feedback_id: int, actor=Depends(current)):
        with transaction(queue) as cur:
            task = task_context(cur, actor, task_id, lock=True)
            projects = reviewable_projects(cur, actor, task_id, task)
            if not projects or not cur.execute(
                "SELECT id FROM hazard_detection_feedback WHERE id=%s AND task_id=%s AND actor_id=%s AND project_id IN %s",
                (feedback_id, task_id, actor["id"], tuple(projects)),
            ):
                raise HTTPException(404, "未找到可撤回的反馈。")
            cur.execute("UPDATE hazard_detection_feedback SET withdrawn_at=COALESCE(withdrawn_at,NOW(3)) WHERE id=%s",
                        (feedback_id,))
        return {"saved": True}

    @router.post("/detection-feedback/export")
    def export_samples(body: ExportTasks, actor=Depends(current)):
        result, withdrawn = [], []
        with transaction(queue) as cur:
            for task_id in dict.fromkeys(body.task_ids):
                task = task_context(cur, actor, task_id)
                projects = reviewable_projects(cur, actor, task_id, task)
                if not projects:
                    raise HTTPException(403, "仅有初筛复核权限的项目人员可以导出样本。")
                cur.execute(
                    "SELECT id,task_id,project_id,detail_id,image_index,actor_id,label,human,snapshot,updated_at "
                    "FROM hazard_detection_feedback WHERE task_id=%s AND project_id IN %s AND withdrawn_at IS NULL ORDER BY id LIMIT 5001",
                    (task_id, tuple(projects)),
                )
                for row in cur.fetchall():
                    result.append(dict(row, human=json.loads(row["human"]), snapshot=json.loads(row["snapshot"])))
                    if len(result) > 5000:
                        raise HTTPException(422, "样本超过单次 5000 条，请分批导出。")
                cur.execute("SELECT id,task_id,updated_at FROM hazard_detection_feedback WHERE task_id=%s AND "
                            "project_id IN %s AND withdrawn_at IS NOT NULL ORDER BY id", (task_id, tuple(projects)))
                withdrawn.extend(cur.fetchall())
        return {"version": 1, "samples": result, "withdrawn": withdrawn}

    def readable_event(cur, actor, task_id, hazard_id):
        task = task_context(cur, actor, task_id)
        event = event_by_id(cur, hazard_id)
        if not event or event["task_id"] != task_id:
            raise HTTPException(404, "未找到隐患事件。")
        if not can_review(cur, actor, event["project_id"], task["rectification_route"]):
            raise HTTPException(403, "仅初筛复核人员可以处理跨任务关联。")
        return event

    @router.get("/tasks/{task_id}/hazard-events/{hazard_id}")
    def related(task_id: str, hazard_id: int, actor=Depends(current)):
        with transaction(queue) as cur:
            event = readable_event(cur, actor, task_id, hazard_id)
            linked = [p for p in group(cur, event) if p["hazard_id"] != hazard_id and visible(cur, actor, p)]
            observed = [p["captured_at"] for p in [event, *linked] if p["captured_at"] is not None]
            summary = {"first_seen": min(observed), "last_seen": max(observed),
                       "observations": sum(p["observations"] for p in [event, *linked])} if observed else None
            return {"linked": [public_peer(p) for p in linked],
                    "can_unlink": bool(linked), "summary": summary,
                    "candidates": [public_peer(p) for p in candidates(cur, actor, event)[:8]]}

    @router.post("/tasks/{task_id}/hazard-events/{hazard_id}")
    def link(task_id: str, hazard_id: int, body: LinkDecision, actor=Depends(current)):
        with transaction(queue) as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            event = readable_event(cur, actor, task_id, hazard_id)
            cur.execute("SELECT hazard_id,canonical_id FROM hazard_event_observation WHERE project_id=%s "
                        "AND equipment_id=%s AND view_key=%s ORDER BY hazard_id FOR UPDATE",
                        (event["project_id"], event["equipment_id"], event["view_key"]))
            live = {row["hazard_id"]: row["canonical_id"] for row in cur.fetchall()}
            if hazard_id not in live:
                raise HTTPException(409, "该事件缺少同视角抓拍信息。")
            if event["canonical_id"] != live[hazard_id]:
                raise HTTPException(409, "关联已由其他审核人更新，请刷新。")
            if body.decision == "unlink":
                if not event["canonical_id"]:
                    return {"saved": True}
                members = group(cur, event)
                if not all(visible(cur, actor, p) and can_review(cur, actor, p["project_id"], p["rectification_route"]) for p in members):
                    raise HTTPException(403, "部分关联记录超出初筛复核范围。")
                cur.execute("UPDATE hazard_event_observation SET canonical_id=NULL WHERE hazard_id=%s", (hazard_id,))
                remaining = sorted(member["hazard_id"] for member in members if member["hazard_id"] != hazard_id)
                if remaining:
                    cur.execute("UPDATE hazard_event_observation SET canonical_id=%s WHERE hazard_id IN %s",
                                (min(remaining) if len(remaining) > 1 else None, tuple(remaining)))
                left, right = hazard_id, None
            else:
                left, right = sorted((hazard_id, body.peer_id))
                if body.decision == "link" and live[hazard_id] and live.get(body.peer_id) == live[hazard_id]:
                    return {"saved": True}
                cur.execute("SELECT decision FROM hazard_event_decision WHERE hazard_id=%s AND peer_id=%s "
                            "ORDER BY id DESC LIMIT 1", (left, right))
                previous = cur.fetchone()
                if body.decision == "different" and previous and previous["decision"] == "different":
                    return {"saved": True}
                peer = next((p for p in candidates(cur, actor, event) if p["hazard_id"] == body.peer_id), None)
                if not peer or peer["hazard_id"] not in live or live[peer["hazard_id"]] != peer["canonical_id"]:
                    raise HTTPException(409, "候选已失效或无权查看，请刷新。")
                if not can_review(cur, actor, peer["project_id"], peer["rectification_route"]):
                    raise HTTPException(403, "仅双方初筛复核人员可以确认关联。")
                if body.decision == "link":
                    ids = tuple(p["hazard_id"] for p in active_link_group(cur, actor, event, peer))
                    if not set(ids) <= live.keys():
                        raise HTTPException(409, "关联已发生变化，请刷新。")
                    cur.execute("UPDATE hazard_event_observation SET canonical_id=%s WHERE hazard_id IN %s", (min(ids), ids))
            cur.execute("INSERT INTO hazard_event_decision(hazard_id,peer_id,actor_id,decision) VALUES(%s,%s,%s,%s)",
                        (left, right, actor["id"], body.decision))
        return {"saved": True}

    return router
