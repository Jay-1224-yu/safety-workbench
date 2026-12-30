"""Permissions for workbench pages and the project operations they expose."""

from typing import Literal


Role = Literal[
    "owner_lead", "owner_staff", "manager", "technical_lead", "safety", "site_staff", "quality_staff",
    "subcontract_lead", "chief_supervisor", "professional_supervisor", "site_supervisor", "regulator",
    "dispatcher", "worker", "contractor", "supervisor",
]
BUREAU = "住建局"

WORKERS = ("technical_lead", "safety", "site_staff", "quality_staff", "subcontract_lead", "worker")
DISPATCHERS = ("manager", "chief_supervisor", "supervisor", "dispatcher")
TRACK_ORDERS = (
    *DISPATCHERS, "owner_lead", "owner_staff", "professional_supervisor", "site_supervisor", "contractor", "regulator",
)
ROLE_ACCESS = {
    "owner_lead": ("projects", "lists", "progress", "inbox"),
    "owner_staff": ("projects", "progress"),
    "manager": ("projects", "lists", "progress", "reviews", "inbox", "dispatch"),
    "technical_lead": ("orders", "inbox", "rectify"),
    "safety": ("lists", "orders", "reviews", "inbox", "rectify"),
    "site_staff": ("orders", "inbox", "rectify"),
    "quality_staff": ("orders", "inbox", "rectify"),
    "subcontract_lead": ("orders", "inbox", "rectify"),
    "chief_supervisor": ("projects", "lists", "progress", "reviews", "inbox", "dispatch"),
    "professional_supervisor": ("projects", "progress", "opinions"),
    "site_supervisor": ("projects", "progress", "logs"),
    "dispatcher": ("projects", "lists", "progress", "inbox", "dispatch"),
    "worker": ("orders", "inbox", "rectify"),
    "contractor": ("progress", "reviews", "inbox"),
}
ROLE_ACCESS["supervisor"] = ROLE_ACCESS["chief_supervisor"]
PROJECT_PARTIES = ("建设单位", "施工企业", "监理单位")
NETWORK_INSPECTION_PARTIES = ("建设单位", "施工企业")
OVERVIEW_ACCESS = ("overview-screen", "overview-safety", "overview-risks", "overview-devices", "monitor")
ADMIN_ACCESS = (
    *OVERVIEW_ACCESS,
    "tasks", "random", "network", "projects", "configs", "lists", "orders", "progress", "reviews", "reports", "logs",
    "opinions", "inbox", "people", "inspect", "dispatch", "notify", "manage", "digital",
)
ROLE_ORG = {
    "manager": "施工企业",
    "safety": "施工企业",
    "worker": "施工企业",
    "contractor": "施工企业",
    "supervisor": "监理单位",
    "regulator": BUREAU,
    "owner_lead": "建设单位",
    "owner_staff": "建设单位",
    "technical_lead": "施工企业",
    "site_staff": "施工企业",
    "quality_staff": "施工企业",
    "subcontract_lead": "施工企业",
    "chief_supervisor": "监理单位",
    "professional_supervisor": "监理单位",
    "site_supervisor": "监理单位",
}


def is_bureau_owner(actor):
    return (actor.get("account_level") == 1 and actor.get("role_type") == BUREAU
            and bool(actor.get("org_id")))


def is_operations(actor):
    return actor.get("account_level") == 0


def can_use_digital(actor):
    return (actor.get("account_level") == 1 and bool(actor.get("org_id"))
            and actor.get("role_type") in (BUREAU, *PROJECT_PARTIES))


def manages_accounts(actor):
    return is_operations(actor) or is_bureau_owner(actor)


def can_create_project(actor):
    return (
        actor.get("account_level") in (1, 2)
        and bool(actor.get("org_id"))
        and actor.get("role_type") in PROJECT_PARTIES
    )


def can_schedule_unit_inspections(actor):
    return (actor.get("account_level") in (1, 2) and bool(actor.get("org_id"))
            and actor.get("role_type") in NETWORK_INSPECTION_PARTIES)


def permissions(actor, memberships, organization_projects=()):
    # Legacy membership rows must never turn an operations account into a project actor.
    if is_operations(actor):
        return {"global": ["ai-models", "knowledge", "operations", "ops-devices", "ops-tasks", "people", "sms"],
                "projects": {}}
    global_access = set(ADMIN_ACCESS if is_bureau_owner(actor) else ())
    if is_bureau_owner(actor):
        global_access.difference_update(("lists", "orders", "progress", "reviews", "dispatch", "notify", "inbox"))
        global_access.add("manage_equipment")
    if can_create_project(actor):
        global_access.add("create_project")
        global_access.update(OVERVIEW_ACCESS)
    if actor["account_level"] == 1 and not is_bureau_owner(actor):
        global_access.add("people")
    if can_use_digital(actor):
        global_access.add("digital")
    personal = actor["account_level"] == 2
    inspection_access = {"tasks", "inspect", "reports"}
    if can_schedule_unit_inspections(actor):
        inspection_access.add("network")
    projects = {}
    for membership in memberships:
        role = membership["role_code"]
        expected_org = ROLE_ORG.get(role)
        if expected_org and actor.get("role_type") != expected_org:
            continue
        if role in ROLE_ACCESS:
            access = projects.setdefault(membership["project_id"], set())
            role_access = set(ROLE_ACCESS[role])
            if personal and role not in DISPATCHERS:
                role_access.discard("progress")
                if role != "safety":
                    role_access.discard("lists")
            access.update(role_access)
            if personal and actor.get("org_id") and actor.get("role_type") in PROJECT_PARTIES:
                access.add("projects")
                access.update(inspection_access)
    if actor.get("org_id") and actor.get("role_type") in PROJECT_PARTIES:
        for project_id in organization_projects:
            access = projects.setdefault(project_id, set())
            access.add("projects")
            if not personal:
                access.update(inspection_access)
    return {"global": sorted(global_access), "projects": {key: sorted(value) for key, value in projects.items()}}
