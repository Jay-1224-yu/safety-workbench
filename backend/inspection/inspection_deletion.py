"""Deletion permission for complete inspection batches."""
from backend.inspection.project_inspection import participant_args, participant_query
from backend.platform.role_permissions import is_bureau_owner
from backend.platform.workflow_visibility import self_inspection_visibility


def task_delete_permission(actor):
    visibility, visibility_params = self_inspection_visibility(actor)
    if is_bureau_owner(actor):
        return visibility, visibility_params
    role = {"监理单位": "supervisor", "施工企业": "contractor"}.get(actor.get("role_type"))
    if not role or not actor.get("org_id"):
        return "FALSE", ()
    return (
        "(" + visibility + ") AND EXISTS(SELECT 1 FROM inspection_task inspected WHERE inspected.task_id=t.task_id)"
        " AND NOT EXISTS(SELECT 1 FROM task_detail snapshot WHERE snapshot.task_id=t.task_id AND "
        "(snapshot.project_id IS NULL OR NOT EXISTS(SELECT 1 FROM inspection_task inspected "
        "WHERE inspected.task_id=t.task_id AND inspected.project_id=snapshot.project_id)))"
        " AND NOT EXISTS(SELECT 1 FROM inspection_task inspected WHERE inspected.task_id=t.task_id AND NOT("
        "%s IN (" + participant_query("inspected.project_id") + ")))",
        (*visibility_params, actor["id"], *participant_args(None, role)[1:]),
    )
