"""项目档案、抽检配置与站内账号。个人令牌仅在签发时返回。"""

import hashlib
import secrets
from contextlib import contextmanager
from datetime import date
from typing import Annotated, Literal
from unicodedata import normalize

import pymysql
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPBearer
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator, model_validator

from backend.inspection.inspection_tasks import db_errors
from backend.inspection.project_inspection import ACTIVE, add_inspection_warnings
from backend.platform.workflow_visibility import self_inspection_visibility, notification_visibility
from backend.platform.role_permissions import (
    PROJECT_PARTIES, ROLE_ORG, WORKERS, Role, can_schedule_unit_inspections, is_bureau_owner, is_operations, manages_accounts,
    permissions,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
OrgType = Literal["住建局", "建设单位", "监理单位", "施工企业"]
Phone = Annotated[str, StringConstraints(pattern=r"^1[3-9][0-9]{9}$")]
bearer = HTTPBearer(auto_error=False)
PENDING_PEOPLE = "待三方配置人员"

# GB 32100-2015，顺序对应字符的数值。仅作格式和校验位检查，不代替登记机关核验。
CREDIT_ALPHABET = "0123456789ABCDEFGHJKLMNPQRTUWXY"


def validate_credit_code(value: str) -> str:
    value = value.strip()
    if not value.isascii():
        raise ValueError("统一社会信用代码只能包含半角数字和英文字母。")
    value = value.upper()
    if (len(value) != 18 or not value[2:8].isdigit() or value == "0" * 18
            or any(c not in CREDIT_ALPHABET for c in value)):
        raise ValueError("请核对 18 位统一社会信用代码，不使用 I、O、Z、S、V。")
    total = sum(CREDIT_ALPHABET.index(c) * pow(3, i, 31) for i, c in enumerate(value[:17]))
    if CREDIT_ALPHABET[-total % 31] != value[-1]:
        raise ValueError("统一社会信用代码校验位不正确，请核对证照上的完整代码。")
    return value


CreditCode = Annotated[str, AfterValidator(validate_credit_code),
                       Field(description="18 位统一社会信用代码", json_schema_extra={"minLength": 18, "maxLength": 18})]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Project(Input):
    project_name: Name
    city: str | None = Field(None, min_length=1, max_length=100)
    district: str | None = Field(None, min_length=1, max_length=100)
    project_address: str | None = Field(None, max_length=500)
    project_type: str | None = Field(None, max_length=100)
    process_status: str | None = Field(None, max_length=100)
    project_status: Literal["未开工", "在建", "停工", "竣工"] = "在建"
    is_eav: bool = True
    inspection_enabled: bool = True
    construction_permit: str | None = Field(None, max_length=255)
    is_az: bool | None = None
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("construction_permit", mode="before")
    @classmethod
    def permit_number(cls, value):
        if isinstance(value, str):
            return "".join(normalize("NFKC", value).upper().split()) or None
        return value

    @model_validator(mode="after")
    def dates(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("竣工日期不能早于开工日期。")
        return self


class ProjectUpdate(Project):
    """未提交的字段沿用档案值，项目名称不能显式清空。"""
    project_name: Name | None = None

    @model_validator(mode="after")
    def changed_fields(self):
        if not self.model_fields_set:
            raise ValueError("请至少提交一个要修改的字段。")
        if "project_name" in self.model_fields_set and self.project_name is None:
            raise ValueError("项目名称不能为空。")
        return self


class Config(Input):
    config_name: str = Field(min_length=1, max_length=120)
    project_count: int = Field(gt=0, le=10000)
    device_count: int | None = Field(None, gt=0, le=10000)
    exclude_recent_days: int = Field(0, ge=0, le=3650)
    enabled: bool = True


class Organization(Input):
    name: Name
    org_type: OrgType
    credit_code: CreditCode | None = None

    @field_validator("org_type", mode="before")
    @classmethod
    def legacy_type(cls, value):
        return "施工企业" if value == "施工单位" else value


class Assignment(Input):
    project_id: Name
    role: Role
    receive_notice: bool = True


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Name | None = None
    real_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
    phone: Phone | None = None
    org_id: int | None = Field(None, gt=0)
    parent_user_id: int | None = Field(None, gt=0)
    password: SecretStr | None = None
    assignments: list[Assignment] = Field(default_factory=list, description="二级账号的项目岗位，可多选")


class Member(Input):
    user_id: int = Field(gt=0)
    role: Role
    receive_notice: bool = True
    enabled: bool = True


class ProjectNote(Input):
    kind: Literal["logs", "opinions"]
    content: str | None = Field(None, max_length=2000, description="巡查情况或核查意见，提交后不能修改")


class NotificationRead(Input):
    ids: list[Annotated[int, Field(gt=0, strict=True)]] | None = Field(default=None, min_length=1)


@contextmanager
def transaction(queue):
    with db_errors(), queue.connect() as db, db.cursor(pymysql.cursors.DictCursor) as cur:
        try:
            yield cur
            db.commit()
        except pymysql.err.IntegrityError as exc:
            if exc.args[0] == 1062:
                for key, message in (("uq_unit_credit", "该统一社会信用代码已登记。"),
                                     ("uq_pending_credit", "该统一社会信用代码已有待审核申请。"),
                                     ("uq_unit_owner", "该单位已有主账号。"),
                                     ("uq_pending_org", "该单位已有待审核的主账号申请。"),
                                     ("uq_project_permit_file", "该施工许可证文件已用于创建项目，请勿重复提交。"),
                                     ("uq_project_permit", "该施工许可证编号已登记，请勿重复创建项目。")):
                    if key in str(exc):
                        raise HTTPException(409, message) from exc
            raise HTTPException(409, "记录重复或所关联的项目、人员、单位不存在。") from exc


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def encode_password(password: str, salt=None):
    rounds = 600_000
    salt = salt or secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), rounds)
    return f"pbkdf2_sha256${rounds}${salt}${key.hex()}"


def ensure_no_owner(cur, org_id):
    cur.execute("SELECT id FROM workflow_user WHERE owner_org_id=%s", (org_id,))
    if cur.fetchone():
        raise HTTPException(409, "该单位已有主账号。请联系单位主账号创建二级账号。")


def issue(cur, username, real_name, level, org=None, parent=None, *, phone=None, password_hash=None):
    token = secrets.token_urlsafe(32)
    cur.execute(
        "INSERT INTO workflow_user(username,real_name,account_level,org_id,parent_user_id,token_hash,"
        "phone,password_hash) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
        (username, real_name, level, org, parent, digest(token), phone, password_hash),
    )
    return {"user_id": cur.lastrowid, "access_token": token, "account_level": level}


PROFILE = (
    "SELECT u.id,u.org_id,u.account_level,u.username,u.real_name,u.phone,u.parent_user_id,"
    "DATE(u.created_at) AS crate_date,u.login_date,u.password_hash IS NOT NULL AS has_password,"
    "o.name AS org_name,o.org_type AS role_type,o.credit_code FROM workflow_user u "
    "LEFT JOIN organization o ON u.org_id=o.id "
)


def identity(queue, optional=False, *, allow_operations=False):
    """Business endpoints exclude platform operations unless explicitly shared."""
    def identify(auth=Depends(bearer)):
        if optional and not auth:
            return None
        if auth:
            with transaction(queue) as cur:
                key = digest(auth.credentials)
                cur.execute(PROFILE + "WHERE u.enabled=1 AND (u.token_hash=%s OR "
                            "(u.session_hash=%s AND u.session_expires>NOW()))", (key, key))
                actor = cur.fetchone()
                if actor:
                    if is_operations(actor) and not allow_operations:
                        raise HTTPException(403, "平台管理员仅可使用系统运维功能。")
                    return actor
        raise HTTPException(401, "需要有效的个人访问令牌。", headers={"WWW-Authenticate": "Bearer"})

    return identify


def admin(actor):
    if not manages_accounts(actor):
        raise HTTPException(403, "需要管理权限。")


def memberships(cur, actor):
    if is_operations(actor):
        return []
    if not is_bureau_owner(actor) and (not actor.get("org_id") or actor.get("role_type") not in ORG_PROJECT_ROLES):
        return []
    cur.execute(
        "SELECT m.project_id,m.role_code,p.project_name FROM project_member m "
        "LEFT JOIN project p ON p.project_id=m.project_id WHERE m.user_id=%s AND m.enabled=1",
        (actor["id"],),
    )
    org = actor.get("role_type")
    return [row for row in cur.fetchall() if row["role_code"] != "regulator"
            and ROLE_ORG.get(row["role_code"], org) == org]


ORG_PROJECT_ROLES = {
    "建设单位": frozenset({"owner_lead", "owner_staff", "dispatcher"}),
    "施工企业": frozenset({
        "manager", "safety", "worker", "contractor", "technical_lead", "site_staff", "quality_staff",
        "subcontract_lead", "dispatcher",
    }),
    "监理单位": frozenset({"chief_supervisor", "supervisor", "professional_supervisor", "site_supervisor", "dispatcher"}),
}


def organization_projects(cur, actor):
    if is_operations(actor):
        return ()
    org_type = actor.get("role_type")
    roles = ORG_PROJECT_ROLES.get(org_type)
    if not actor.get("org_id") or not roles:
        return ()
    cur.execute(
        "SELECT DISTINCT m.project_id,m.role_code FROM project_member m "
        "JOIN workflow_user u ON u.id=m.user_id JOIN organization o ON o.id=u.org_id "
        "WHERE u.org_id=%s AND u.enabled=1 AND m.enabled=1 AND o.org_type=%s",
        (actor["org_id"], org_type),
    )
    return tuple(sorted({row["project_id"] for row in cur.fetchall() if row["role_code"] in roles}))


def project_access(cur, actor, capability):
    access = permissions(actor, memberships(cur, actor), organization_projects(cur, actor))
    if capability in access["global"]:
        return None
    if capability in ("projects", "manage_equipment"):
        add_onboarding_access(cur, actor, access)
    return tuple(pid for pid, keys in access["projects"].items() if capability in keys)


def add_onboarding_access(cur, actor, access):
    if manages_accounts(actor) or actor.get("role_type") not in PROJECT_PARTIES or not actor.get("org_id"):
        return
    cur.execute(
        "SELECT project_id FROM project WHERE created_by=%s "
        "UNION SELECT project_id FROM project_party WHERE org_id=%s",
        (actor["id"], actor["org_id"]),
    )
    ids = [row["project_id"] for row in cur.fetchall()]
    managed = set()
    if actor["account_level"] == 1:
        cur.execute("SELECT project_id FROM project_party WHERE org_id=%s AND org_type=%s",
                    (actor["org_id"], actor["role_type"]))
        managed = {row["project_id"] for row in cur.fetchall()}
    for pid in ids:
        keys = access["projects"].setdefault(pid, [])
        keys[:] = sorted(set(keys) | ({"projects", "configure_people", "manage_equipment"}
                                     if pid in managed else {"projects"}))


def locked_project(cur, pid):
    cur.execute("SELECT project_status,start_date,end_date FROM project WHERE project_id=%s FOR UPDATE", (pid,))
    project = cur.fetchone()
    if not project:
        raise HTTPException(404, "项目不存在。")
    return project


def lock_project(cur, pid):
    return locked_project(cur, pid)["project_status"]


def advance_project_after_staffing(cur, pid, status):
    if status == PENDING_PEOPLE:
        cur.execute(
            "UPDATE project SET project_status='在建' WHERE project_id=%s AND ("
            "SELECT COUNT(DISTINCT pp.org_id) FROM project_party pp "
            "JOIN workflow_user u ON u.org_id=pp.org_id AND u.enabled=1 AND u.account_level=2 "
            "JOIN project_member m ON m.project_id=pp.project_id AND m.user_id=u.id AND m.enabled=1 "
            "WHERE pp.project_id=%s)=3",
            (pid, pid),
        )


def authorize(cur, actor, pid, roles=()):
    if is_bureau_owner(actor):
        return
    grants = memberships(cur, actor)
    if any(row["project_id"] == pid and (not roles or row["role_code"] in roles) for row in grants):
        return
    raise HTTPException(403, "未获该项目岗位授权。")


def authorize_page(cur, actor, capability, pid=None):
    scope = project_access(cur, actor, capability)
    if scope is not None and (pid not in scope if pid is not None else not scope):
        raise HTTPException(403, "未获该项目岗位授权。")
    return scope


def task_scope(cur, actor, capability="tasks"):
    """A batch is readable only when every device snapshot belongs to the current scope.

    Never expose aggregate counts, exports or images from a partially authorized batch.
    Missing project snapshots fail closed for organization accounts.
    """
    scope = project_access(cur, actor, capability)
    visibility, visibility_params = self_inspection_visibility(actor)
    if scope is None:
        return ("", ()) if visibility == "TRUE" else (" AND " + visibility, visibility_params)
    if not scope:
        return " AND FALSE", ()
    modes = "t.inspection_mode IN ('project','equipment')"
    params = []
    if can_schedule_unit_inspections(actor):
        modes += (" OR (t.inspection_mode='network' AND EXISTS(SELECT 1 FROM workflow_user creator"
                  " WHERE creator.id=t.creator_id AND creator.org_id=%s))")
        params.append(actor["org_id"])
    clause = (
        " AND (" + modes + ")"
        " AND EXISTS(SELECT 1 FROM task_detail sd WHERE sd.task_id=t.task_id)"
        " AND NOT EXISTS(SELECT 1 FROM task_detail sd WHERE sd.task_id=t.task_id"
        " AND (sd.project_id IS NULL OR sd.project_id NOT IN %s))"
    )
    params.append(scope)
    if actor["account_level"] == 2:
        clause += " AND t.creator_id=%s"
        params.append(actor["id"])
    if visibility != "TRUE":
        clause += " AND " + visibility
        params.extend(visibility_params)
    return clause, tuple(params)


def authorize_task(cur, actor, task_id, capability="tasks"):
    clause, params = task_scope(cur, actor, capability)
    cur.execute("SELECT t.task_id FROM task t WHERE t.task_id=%s AND t.deleted_at IS NULL" + clause, (task_id, *params))
    if not cur.fetchone():
        if capability in ("tasks", "reports"):
            from backend.inspection.inspection_deletion import task_delete_permission
            permission, params = task_delete_permission(actor)
            if permission not in ("TRUE", "FALSE"):
                cur.execute("SELECT t.task_id FROM task t WHERE t.task_id=%s AND t.deleted_at IS NULL AND ("
                            + permission + ")", (task_id, *params))
                if cur.fetchone():
                    return
        raise HTTPException(404, "任务不存在或无权访问。")


def assignment_options(cur, actor, *, lock=False):
    """以本单位有效成员的项目、岗位组合为边界。提交时锁住授权来源，避免使用过期选项。"""
    if is_bureau_owner(actor):
        raise HTTPException(403, "住建局仅设置一级账号，不创建二级账号。")
    if actor["account_level"] != 1 or not actor["org_id"]:
        raise HTTPException(403, "仅单位主账号可以为二级账号分配项目岗位。")
    cur.execute(
        "SELECT p.project_id,p.project_name,m.role_code FROM workflow_user u "
        "JOIN project_member m ON m.user_id=u.id JOIN project p ON p.project_id=m.project_id "
        "WHERE u.org_id=%s AND u.enabled=1 AND m.enabled=1 "
        "ORDER BY p.project_id,m.role_code" + (" FOR SHARE" if lock else ""),
        (actor["org_id"],),
    )
    grouped = {}
    cur_rows = cur.fetchall()
    cur.execute(
        "SELECT p.project_id,p.project_name FROM project_party pp JOIN project p ON p.project_id=pp.project_id "
        "WHERE pp.org_id=%s ORDER BY p.project_id",
        (actor["org_id"],),
    )
    for row in cur.fetchall():
        pid = row["project_id"]
        grouped[pid] = {**row, "roles": sorted(ORG_PROJECT_ROLES.get(actor.get("role_type"), ()))}
    for row in cur_rows:
        pid = row["project_id"]
        project = grouped.setdefault(pid, {"project_id": pid, "project_name": row["project_name"], "roles": []})
        if (row["role_code"] not in project["roles"] and row["role_code"] != "regulator"
                and ROLE_ORG.get(row["role_code"], actor.get("role_type")) == actor.get("role_type")):
            project["roles"].append(row["role_code"])
    return [project for project in grouped.values() if project["roles"]]


def validate_assignments(cur, actor, assignments):
    allowed = {(p["project_id"], role)
               for p in assignment_options(cur, actor, lock=True) for role in p["roles"]}
    requested = {(a.project_id, a.role) for a in assignments}
    if len(requested) != len(assignments):
        raise HTTPException(422, "同一项目的同一岗位只能选择一次。")
    if not requested <= allowed:
        raise HTTPException(403, "所选项目或岗位不在本单位当前授权范围内，请重新打开创建窗口。")


def access_router(queue):
    router = APIRouter(tags=["项目、抽检配置与人员"])
    current = identity(queue)
    accounts = identity(queue, allow_operations=True)

    @router.get("/projects", summary="1. 查询项目与有效设备数")
    def projects(actor=Depends(current)):
        with transaction(queue) as cur:
            scope = project_access(cur, actor, "projects")
            if scope == ():
                return []
            cur.execute(
                "SELECT p.*,(SELECT COUNT(DISTINCT e.equipment_id) FROM equipment e "
                f"WHERE e.project_id=p.project_id AND TRIM(e.equipment_id)<>'' AND {ACTIVE}) device_count "
                "FROM project p" + (" WHERE p.project_id IN %s" if scope is not None else "") + " ORDER BY p.project_id",
                (scope,) if scope is not None else (),
            )
            rows = list(cur.fetchall())
            if rows:
                cur.execute(
                    "SELECT pp.project_id,pp.org_type,o.name FROM project_party pp "
                    "JOIN organization o ON o.id=pp.org_id WHERE pp.project_id IN %s ORDER BY pp.org_type",
                    (tuple(p["project_id"] for p in rows),),
                )
                parties = {}
                for party in cur.fetchall():
                    parties.setdefault(party["project_id"], {})[party["org_type"]] = party["name"]
                for row in rows:
                    row["parties"] = parties.get(row["project_id"], {})
                inspect = project_access(cur, actor, "inspect")
                if inspect is None:
                    add_inspection_warnings(cur, actor, rows)
                else:
                    allowed = set(inspect)
                    add_inspection_warnings(cur, actor, [p for p in rows if p["project_id"] in allowed])
            return rows

    @router.put("/projects/{project_id}", summary="更新已有项目档案")
    def put_project(project_id: Name, body: ProjectUpdate, actor=Depends(current)):
        admin(actor)
        attrs = body.model_dump(exclude_unset=True)
        with transaction(queue) as cur:
            current_project = locked_project(cur, project_id)
            if {"start_date", "end_date"} & attrs.keys():
                start = attrs.get("start_date", current_project["start_date"])
                end = attrs.get("end_date", current_project["end_date"])
                if start and end and start > end:
                    raise HTTPException(422, "竣工日期不能早于开工日期。")
            if current_project["project_status"] == PENDING_PEOPLE and "project_status" in attrs:
                raise HTTPException(409, "请先完成三方人员配置。")
            if "construction_permit" in attrs:
                cur.execute("SELECT 1 FROM project_permit_file WHERE project_id=%s", (project_id,))
                if cur.fetchone():
                    raise HTTPException(409, "已归档的许可证编号不能直接修改。")
            updates = ",".join(f"{key}=%s" for key in attrs)
            cur.execute(
                f"UPDATE project SET {updates} WHERE project_id=%s",
                (*attrs.values(), project_id),
            )
            return {"project_id": project_id}

    @router.get("/inspection/configs", summary="抽检规则列表")
    def configs(actor=Depends(current)):
        with transaction(queue) as cur:
            authorize_page(cur, actor, "random")
            cur.execute("SELECT * FROM inspection_config ORDER BY id")
            return cur.fetchall()

    @router.post("/inspection/configs", status_code=201, summary="新增抽检规则")
    def create_config(body: Config, actor=Depends(current)):
        admin(actor)
        with transaction(queue) as cur:
            cur.execute(
                "INSERT INTO inspection_config(config_name,project_count,device_count,exclude_recent_days,"
                "enabled) VALUES(%s,%s,%s,%s,%s)",
                tuple(body.model_dump().values()),
            )
            return {"config_id": cur.lastrowid}

    @router.put("/inspection/configs/{config_id}", summary="更新抽检规则，不改变已创建的任务")
    def update_config(config_id: int, body: Config, actor=Depends(current)):
        admin(actor)
        with transaction(queue) as cur:
            cur.execute("SELECT id FROM inspection_config WHERE id=%s FOR UPDATE", (config_id,))
            if not cur.fetchone():
                raise HTTPException(404, "配置不存在。")
            cur.execute(
                "UPDATE inspection_config SET config_name=%s,project_count=%s,device_count=%s,"
                "exclude_recent_days=%s,enabled=%s WHERE id=%s",
                (*body.model_dump().values(), config_id),
            )
            return {"config_id": config_id}

    @router.post("/organizations", status_code=201, summary="登记单位")
    def organization(body: Organization, actor=Depends(accounts)):
        admin(actor)
        with transaction(queue) as cur:
            if body.credit_code:
                cur.execute("SELECT id FROM registration_request WHERE pending_credit_code=%s OR "
                            "pending_org_name=%s", (body.credit_code, body.name))
                if cur.fetchone():
                    raise HTTPException(409, "请先处理该单位名称或统一社会信用代码对应的注册申请。")
            cur.execute("INSERT INTO organization(name,org_type,credit_code) VALUES(%s,%s,%s)",
                        (body.name, body.org_type, body.credit_code))
            return {"org_id": cur.lastrowid}

    @router.get("/organizations", summary="单位列表")
    def organizations(actor=Depends(accounts)):
        admin(actor)
        with transaction(queue) as cur:
            cur.execute("SELECT * FROM organization ORDER BY id")
            return cur.fetchall()

    @router.get("/users/me", summary="查看本人身份和项目角色")
    def me(actor=Depends(accounts)):
        with transaction(queue) as cur:
            grants = memberships(cur, actor)
            access = permissions(actor, grants, organization_projects(cur, actor))
            add_onboarding_access(cur, actor, access)
            return {**actor, "roles": grants, "permissions": access}

    @router.get("/users", summary="管理账号查看所属人员")
    def users(actor=Depends(accounts)):
        if actor["account_level"] == 2:
            raise HTTPException(403, "需要管理权限。")
        with transaction(queue) as cur:
            if manages_accounts(actor):
                cur.execute(
                    "SELECT u.id,u.org_id,u.username,u.real_name,u.phone,u.parent_user_id,u.account_level,"
                    "u.enabled,u.password_hash IS NOT NULL AS has_password,DATE(u.created_at) AS crate_date,u.login_date,o.org_type AS role_type,"
                    "o.name AS org_name FROM workflow_user u LEFT JOIN organization o ON o.id=u.org_id "
                    "ORDER BY u.org_id,COALESCE(u.parent_user_id,u.id),u.id"
                )
            else:
                cur.execute(
                    "SELECT u.id,u.org_id,u.username,u.real_name,u.phone,u.parent_user_id,u.account_level,"
                    "u.enabled,u.password_hash IS NOT NULL AS has_password,DATE(u.created_at) AS crate_date,u.login_date,o.org_type AS role_type,"
                    "o.name AS org_name FROM workflow_user u LEFT JOIN organization o ON o.id=u.org_id "
                    "WHERE u.org_id=%s ORDER BY COALESCE(u.parent_user_id,u.id),u.id",
                    (actor["org_id"],),
                )
            rows = list(cur.fetchall())
            lookup = {u["id"]: u for u in rows}
            for u in rows:
                u["child_user_ids"] = []
                u["assignments"] = []
            for u in rows:
                parent = lookup.get(u["parent_user_id"])
                if parent:
                    parent["child_user_ids"].append(u["id"])
            if lookup:
                cur.execute(
                    "SELECT m.user_id,p.project_id,p.project_name,m.role_code AS role,m.receive_notice "
                    "FROM project_member m JOIN project p ON p.project_id=m.project_id "
                    "WHERE m.enabled=1 AND m.user_id IN %s ORDER BY p.project_id,m.role_code",
                    (tuple(lookup),),
                )
                for item in cur.fetchall():
                    lookup[item.pop("user_id")]["assignments"].append(item)
            return rows

    @router.get("/users/assignment-options", summary="单位主账号查询创建二级账号时可分配的项目及岗位")
    def options(actor=Depends(current)):
        with transaction(queue) as cur:
            return assignment_options(cur, actor)

    @router.post("/users", status_code=201, summary="管理账号开通一级主账号，其他单位主账号创建二级账号并分配项目岗位")
    def create_user(body: Account, actor=Depends(current)):
        level = actor["account_level"]
        if level != 1:
            raise HTTPException(403, "二级账号不能创建账号。")
        primary_creator = is_bureau_owner(actor)
        if primary_creator:
            if body.parent_user_id is not None or body.assignments:
                raise HTTPException(403, "开通一级账号不能设置上级账号或分配项目岗位。")
        elif (not actor["org_id"] or body.org_id not in (None, actor["org_id"])
              or body.parent_user_id not in (None, actor["id"])):
            raise HTTPException(403, "只能在本单位主账号下创建二级账号。")
        username = body.username
        password = body.password.get_secret_value() if body.password is not None else None
        phone_login = username is None
        if phone_login:
            if primary_creator:
                raise HTTPException(422, "请填写一级账号的用户名。")
            if not body.phone:
                raise HTTPException(422, "请填写手机号作为登录账号。")
            username = body.phone
        password_hash = None
        if password is not None:
            if not 8 <= len(password) <= 128 or not password.strip():
                raise HTTPException(422, "密码需为 8 至 128 个字符，不能全为空格。")
            password_hash = encode_password(password)
        with transaction(queue) as cur:
            if primary_creator:
                if body.org_id is None:
                    raise HTTPException(422, "请选择已登记的单位。")
                cur.execute("SELECT name FROM organization WHERE id=%s FOR UPDATE", (body.org_id,))
                unit = cur.fetchone()
                if not unit:
                    raise HTTPException(422, "请选择已登记的单位。")
                ensure_no_owner(cur, body.org_id)
                cur.execute("SELECT id FROM registration_request WHERE pending_org_name=%s", (unit["name"],))
                if cur.fetchone():
                    raise HTTPException(409, "请先处理该单位待审核的主账号申请。")
            if phone_login:
                cur.execute("SELECT id FROM workflow_user WHERE org_id=%s AND account_level=2 AND phone=%s LIMIT 1",
                            (actor["org_id"], body.phone))
                if cur.fetchone():
                    raise HTTPException(409, "本单位已有人员使用该手机号，请选择已有账号。")
            cur.execute("SELECT id FROM registration_request WHERE pending_username=%s", (username,))
            if cur.fetchone():
                raise HTTPException(409, "该用户名已有待审核申请。")
            if body.assignments:
                project_states = {pid: lock_project(cur, pid) for pid in sorted({a.project_id for a in body.assignments})}
                validate_assignments(cur, actor, body.assignments)
            created = issue(cur, username, body.real_name, 1 if primary_creator else 2,
                            body.org_id if primary_creator else actor["org_id"],
                            None if primary_creator else actor["id"],
                            phone=body.phone, password_hash=password_hash)
            if body.assignments:
                cur.executemany(
                    "INSERT INTO project_member(project_id,user_id,role_code,receive_notice,enabled) "
                    "VALUES(%s,%s,%s,%s,1)",
                    [(a.project_id, created["user_id"], a.role, a.receive_notice) for a in body.assignments],
                )
                for pid, status in project_states.items():
                    advance_project_after_staffing(cur, pid, status)
                created["assignments"] = [a.model_dump() for a in body.assignments]
            if phone_login:
                created.pop("access_token", None)
            return created

    @router.post("/users/{user_id}/rotate-token", summary="重置下级账号令牌，旧令牌立即失效")
    def rotate_user(user_id: int, actor=Depends(current)):
        with transaction(queue) as cur:
            if is_bureau_owner(actor):
                cur.execute(
                    "SELECT id FROM workflow_user WHERE id=%s AND account_level>0 AND id<>%s FOR UPDATE",
                    (user_id, actor["id"]),
                )
            else:
                cur.execute(
                    "SELECT id FROM workflow_user WHERE id=%s AND account_level>0 AND parent_user_id=%s FOR UPDATE",
                    (user_id, actor["id"]),
                )
            if not cur.fetchone():
                raise HTTPException(403, "只能重置有管理权限的下级账号。")
            token = secrets.token_urlsafe(32)
            cur.execute("UPDATE workflow_user SET token_hash=%s,session_hash=NULL,session_expires=NULL, "
                        "activation_hash=NULL,activation_expires=NULL WHERE id=%s", (digest(token), user_id))
            return {"user_id": user_id, "access_token": token}

    @router.put("/projects/{project_id}/members", summary="授权项目角色或停用授权")
    def grant_role(project_id: str, body: Member, actor=Depends(current)):
        if body.enabled and body.role == "regulator":
            raise HTTPException(422, "住建局一级账号已有监管权限，无需设置监管员岗位。")
        with transaction(queue) as cur:
            manager = is_bureau_owner(actor)
            if not manager:
                cur.execute(
                    "SELECT 1 FROM project_party WHERE project_id=%s AND org_id=%s",
                    (project_id, actor.get("org_id")),
                )
                if actor["account_level"] != 1 or not cur.fetchone():
                    raise HTTPException(403, "仅本项目的参建单位主账号可以配置本单位人员。")
            status = lock_project(cur, project_id)
            cur.execute(
                "SELECT u.org_id,u.account_level,u.enabled,o.org_type FROM workflow_user u "
                "LEFT JOIN organization o ON o.id=u.org_id WHERE u.id=%s FOR SHARE", (body.user_id,),
            )
            user = cur.fetchone()
            if not manager and (
                not user or user["org_id"] != actor["org_id"] or user["account_level"] != 2
                or body.role not in ORG_PROJECT_ROLES.get(actor.get("role_type"), ())
            ):
                raise HTTPException(403, "只能为本单位二级账号配置本单位岗位。")
            required_org = ROLE_ORG.get(body.role)
            if body.enabled and (not user or is_operations(user) or not user["enabled"] or (required_org and user["org_type"] != required_org)):
                raise HTTPException(422, "请选择与岗位类型匹配的有效账号。")
            if body.enabled:
                cur.execute("SELECT org_id FROM project_party WHERE project_id=%s", (project_id,))
                linked = {row["org_id"] for row in cur.fetchall()}
                if linked and (user["org_id"] not in linked or user["account_level"] != 2):
                    raise HTTPException(422, "请为该项目的参建单位二级账号配置岗位。")
            cur.execute(
                "INSERT INTO project_member(project_id,user_id,role_code,receive_notice,enabled) "
                "VALUES(%s,%s,%s,%s,%s) AS new ON DUPLICATE KEY UPDATE "
                "receive_notice=new.receive_notice,enabled=new.enabled",
                (project_id, body.user_id, body.role, body.receive_notice, body.enabled),
            )
            advance_project_after_staffing(cur, project_id, status)
            return body

    @router.get("/projects/{project_id}/members", summary="项目成员与岗位")
    def members(project_id: str, actor=Depends(current)):
        with transaction(queue) as cur:
            access = permissions(actor, memberships(cur, actor), organization_projects(cur, actor))
            add_onboarding_access(cur, actor, access)
            if "dispatch" not in access["global"] and not any(
                key in access["projects"].get(project_id, []) for key in ("projects", "dispatch", "lists", "reviews", "progress")
            ):
                authorize(cur, actor, project_id, ("worker",))
            cur.execute(
                "SELECT m.*,u.real_name,u.org_id,o.name AS org_name,o.org_type AS role_type "
                "FROM project_member m JOIN workflow_user u ON u.id=m.user_id "
                "LEFT JOIN organization o ON o.id=u.org_id "
                "WHERE m.project_id=%s AND m.enabled=1 AND u.enabled=1",
                (project_id,),
            )
            return [
                {**row, "can_rectify": row["role_code"] in WORKERS}
                for row in cur.fetchall()
                if ROLE_ORG.get(row["role_code"], row["role_type"]) == row["role_type"]
            ]

    @router.get("/project-notes", summary="查看授权项目的巡查日志或核查意见")
    def project_notes(
        kind: Literal["logs", "opinions"],
        project_id: str = Query("", max_length=255),
        q: str = Query("", max_length=100),
        page: int = Query(1, ge=1),
        size: int = Query(20, ge=1, le=50),
        actor=Depends(current),
    ):
        with transaction(queue) as cur:
            scope = authorize_page(cur, actor, kind)
            where = " WHERE n.kind=%s"
            params = [kind]
            if scope is not None:
                where += " AND n.project_id IN %s"
                params.append(scope)
            if project_id.strip():
                if scope is not None and project_id.strip() not in scope:
                    raise HTTPException(403, "未获该项目岗位授权。")
                where += " AND n.project_id=%s"
                params.append(project_id.strip())
            if q.strip():
                where += " AND (LOCATE(%s,n.content)>0 OR LOCATE(%s,u.real_name)>0)"
                params.extend((q.strip(), q.strip()))
            cur.execute(
                "SELECT COUNT(*) total FROM project_note n JOIN workflow_user u ON u.id=n.user_id" + where,
                params,
            )
            total = cur.fetchone()["total"]
            page = min(page, max(1, (total + size - 1) // size))
            cur.execute(
                "SELECT n.id,n.project_id,p.project_name,n.content,n.created_at,u.real_name,"
                "COALESCE(o.name,'平台') AS org_name FROM project_note n "
                "JOIN project p ON p.project_id=n.project_id JOIN workflow_user u ON u.id=n.user_id "
                "LEFT JOIN organization o ON o.id=u.org_id" + where
                + " ORDER BY n.id DESC LIMIT %s OFFSET %s",
                (*params, size, (page - 1) * size),
            )
            return dict(items=cur.fetchall(), page=page, total=total, size=size)

    @router.post("/projects/{project_id}/notes", status_code=201, summary="记录巡查日志或提交核查意见")
    def add_note(project_id: str, body: ProjectNote, actor=Depends(current)):
        if not body.content or not body.content.strip():
            label = "巡查情况" if body.kind == "logs" else "核查意见"
            raise HTTPException(422, f"请填写{label}后再提交，内容不能只包含空格。")
        with transaction(queue) as cur:
            authorize_page(cur, actor, body.kind, project_id)
            cur.execute("SELECT project_id FROM project WHERE project_id=%s", (project_id,))
            if not cur.fetchone():
                raise HTTPException(404, "项目不存在。")
            cur.execute(
                "INSERT INTO project_note(project_id,user_id,kind,content) VALUES(%s,%s,%s,%s)",
                (project_id, actor["id"], body.kind, body.content),
            )
            cur.execute(
                "SELECT n.id,n.project_id,p.project_name,n.content,n.created_at,u.real_name,"
                "COALESCE(o.name,'平台') AS org_name FROM project_note n "
                "JOIN project p ON p.project_id=n.project_id JOIN workflow_user u ON u.id=n.user_id "
                "LEFT JOIN organization o ON o.id=u.org_id WHERE n.id=%s",
                (cur.lastrowid,),
            )
            return cur.fetchone()

    def notification_scope(cur, actor):
        scope = project_access(cur, actor, "inbox")
        where, params = "user_id=%s", (actor["id"],)
        visibility, visibility_params = notification_visibility(actor)
        where += " AND " + visibility
        params = (*params, *visibility_params)
        if scope == ():
            return where + " AND FALSE", params
        if scope is not None:
            return where + " AND project_id IN %s", (*params, scope)
        return where, params

    @router.get("/notifications", summary="我的站内消息")
    def inbox(unread_only: bool = False, actor=Depends(current)):
        with transaction(queue) as cur:
            where, params = notification_scope(cur, actor)
            if unread_only:
                where += " AND read_at IS NULL"
            where += (
                " AND NOT (notification.event_type='list' AND EXISTS (SELECT 1 FROM rectification_list l "
                "WHERE l.id=notification.object_id AND l.deleted_at IS NOT NULL))"
                " AND NOT (notification.event_type='order' AND EXISTS (SELECT 1 FROM rectification r "
                "JOIN rectification_list l ON l.id=r.list_id WHERE r.id=notification.object_id AND l.deleted_at IS NOT NULL))"
                " AND NOT (notification.event_type IN ('review','rejected','done') AND EXISTS ("
                "SELECT 1 FROM rectification_detail d JOIN rectification r ON r.id=d.rectification_id "
                "JOIN rectification_list l ON l.id=r.list_id WHERE d.id=notification.object_id AND l.deleted_at IS NOT NULL))"
            )
            cur.execute(
                "SELECT notification.*,COALESCE((SELECT NULLIF(NULLIF(TRIM(p.project_name),''),p.project_id) "
                "FROM project p WHERE p.project_id=notification.project_id),'项目名称未登记') project_name "
                "FROM notification WHERE " + where + " ORDER BY id DESC", params,
            )
            return cur.fetchall()

    def mark_notifications_read(cur, actor, ids=None):
        where, params = notification_scope(cur, actor)
        if ids is not None:
            where += " AND id IN %s"
            params = (*params, tuple(ids))
        return cur.execute("UPDATE notification SET read_at=NOW(3) WHERE " + where + " AND read_at IS NULL", params)

    @router.post("/notifications/read", summary="标记选中的或全部本人消息为已读")
    def mark_read_batch(body: NotificationRead, actor=Depends(current)):
        with transaction(queue) as cur:
            return {"updated": mark_notifications_read(cur, actor, body.ids)}

    @router.delete("/notifications/read", summary="清除本人的已读消息")
    def clear_read(actor=Depends(current)):
        with transaction(queue) as cur:
            where, params = notification_scope(cur, actor)
            return {"deleted": cur.execute("DELETE FROM notification WHERE " + where + " AND read_at IS NOT NULL",
                                           params)}

    @router.post("/notifications/{notice_id}/read", summary="标记本人消息为已读")
    def mark_read(notice_id: int, actor=Depends(current)):
        with transaction(queue) as cur:
            return {"updated": bool(mark_notifications_read(cur, actor, (notice_id,)))}

    return router
