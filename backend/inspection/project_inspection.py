"""项目抽样、设备归属快照和项目结算。仅使用调用者的事务。"""

import json
from backend.platform.project_names import name_sql
from collections import defaultdict
from secrets import SystemRandom
from uuid import uuid4

from fastapi import HTTPException
import pymysql
from backend.equipment.equipment_media import AnalysisError, parse_paths
from backend.platform.role_permissions import WORKERS
from backend.sms.sms_outbox import enqueue

RANDOM = SystemRandom()
ACTIVE = "COALESCE(e.equipment_status,'1') IN ('1','在线','启用','正常')"


def plan(db, request):
    """选项目、设备和媒体只执行一次。兼容旧接口的无效设备后台报错。"""
    groups = defaultdict(dict)
    config = None
    names = {}
    with db.cursor(pymysql.cursors.DictCursor) as cur:
        if request.config_id:
            cur.execute("SELECT * FROM inspection_config WHERE id=%s AND enabled=1", (request.config_id,))
            config = cur.fetchone()
            if not config:
                raise HTTPException(404, "抽检配置不存在或未启用。")
            config.pop("created_at")
            cur.execute(
                "SELECT p.project_id FROM project p WHERE p.project_status='在建' AND p.inspection_enabled=1 "
                "AND EXISTS(SELECT 1 FROM equipment e WHERE e.project_id=p.project_id "
                f"AND TRIM(e.equipment_id)<>'' AND {ACTIVE}) "
                "AND NOT EXISTS(SELECT 1 FROM inspection_task i JOIN task t ON i.task_id=t.task_id "
                "WHERE i.project_id=p.project_id AND t.inspection_mode='random' "
                "AND i.start_time >= DATE_SUB(NOW(3),INTERVAL %s DAY)) ORDER BY p.project_id",
                (config["exclude_recent_days"],),
            )
            candidates = [r["project_id"] for r in cur.fetchall()]
            if len(candidates) < config["project_count"]:
                raise HTTPException(
                    409, f"满足配置的项目只有 {len(candidates)} 个，请调整抽检数量或排除天数。"
                )
            projects = RANDOM.sample(candidates, config["project_count"])
        else:
            projects = request.project_ids
        if projects:
            for project in dict.fromkeys(p.casefold() for p in projects):
                cur.execute(
                    "SELECT p.project_id,p.project_name,e.equipment_id,e.equipment_url "
                    "FROM project p JOIN equipment e ON p.project_id=e.project_id "
                    f"WHERE p.project_id=%s AND TRIM(e.equipment_id)<>'' AND {ACTIVE} "
                    "ORDER BY e.equipment_id,e.id",
                    (project,),
                )
                rows = list(cur.fetchall())
                if not rows:
                    raise HTTPException(422, "所选项目不存在或没有有效设备，请刷新项目列表。")
                pid = rows[0]["project_id"]
                names[pid] = rows[0]["project_name"]
                for row in rows:
                    groups[pid].setdefault(row["equipment_id"], []).append(row["equipment_url"])
                limit = config and config["device_count"]
                if limit and len(groups[pid]) > limit:
                    groups[pid] = {key: groups[pid][key] for key in RANDOM.sample(list(groups[pid]), limit)}
        else:
            for device in request.devices():
                sql = (
                    f"SELECT e.project_id,p.project_name,e.equipment_url,({ACTIVE}) active FROM equipment e "
                    "LEFT JOIN project p ON p.project_id=e.project_id WHERE e.equipment_id=%s"
                )
                args = [device]
                if request.project_id:
                    sql += " AND e.project_id=%s"
                    args.append(request.project_id)
                cur.execute(sql + " ORDER BY e.id", args)
                rows = list(cur.fetchall())
                if len({r["project_id"] for r in rows}) > 1:
                    raise HTTPException(422, f"设备 {device} 关联多个项目，请指定 project_id。")
                if rows and not any(row["active"] for row in rows):
                    raise HTTPException(409, "所选设备含离线或停用设备，请重新选择。")
                pid = rows[0]["project_id"] if rows else request.project_id
                if rows and rows[0]["project_name"]:
                    names[pid] = rows[0]["project_name"]
                groups[pid][device] = [r["equipment_url"] for r in rows if r["active"]]
    return groups, names, config


def validate_pending_sources(cursor, task_id):
    """发起前只核对已选来源，不把后续新加的设备或画面带入旧批次。"""
    cursor.execute(
        "SELECT d.id,d.media_snapshot,e.equipment_url FROM task_detail d LEFT JOIN equipment e "
        f"ON e.project_id=d.project_id AND e.equipment_id=d.equipment_id AND {ACTIVE} "
        "WHERE d.task_id=%s AND d.media_snapshot IS NOT NULL AND d.project_id IS NOT NULL",
        (task_id,),
    )
    snapshots, current = {}, defaultdict(set)
    for detail, snapshot, raw in cursor.fetchall():
        snapshots[detail] = snapshot
        if raw:
            current[detail].update(source_paths(raw))
    for detail, value in snapshots.items():
        snapshot = json.loads(value)
        sources = [snapshot["camera_url"]] if isinstance(snapshot, dict) else snapshot
        if any(not source_paths(raw) <= current[detail] for raw in sources if raw):
            raise HTTPException(409, "批次中的设备已停用、离线、删除或更换媒体，请重新创建巡检。")


def source_paths(raw):
    try:
        return set(parse_paths(raw))
    except AnalysisError:
        return {raw}


def create_batch(db, request, task_id, creator_id, allowed_projects=None):
    groups, names, config = plan(db, request)
    if allowed_projects is not None and (not groups or any(pid not in allowed_projects for pid in groups)):
        raise HTTPException(403, "只能巡检本单位授权项目中的设备。")
    mode = "random" if config else ("project" if request.project_ids else "equipment")
    result = write_batch(db, task_id, creator_id, groups, names, mode, config)
    db.commit()
    return result


def write_batch(db, task_id, creator_id, groups, names, mode, config=None):
    """Write batch and device snapshots in the caller's transaction."""
    devices = [device for project_devices in groups.values() for device in project_devices]
    total = len(devices)
    project_ids = list(names)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO task(task_id,task_type,project_id,equipment_id,total_count,inspection_mode,"
            "project_count,config_snapshot,creator_id) VALUES (%s,'AI巡检',%s,%s,%s,%s,%s,%s,%s)",
            (
                task_id,
                next(iter(groups)) if len(groups) == 1 else None,
                devices[0] if total == 1 else None,
                total,
                mode,
                len(names),
                json.dumps(config, ensure_ascii=False) if config else None,
                creator_id,
            ),
        )
        for pid, devices in groups.items():
            inspection_id = None
            if pid in names:
                inspection_id = uuid4().hex
                cur.execute(
                    "INSERT INTO inspection_task(inspection_id,task_id,project_id,project_name,total_count) "
                    "VALUES(%s,%s,%s,%s,%s)",
                    (inspection_id, task_id, pid, names[pid], len(devices)),
                )
            cur.executemany(
                "INSERT INTO task_detail(task_id,inspection_id,project_id,equipment_id,media_snapshot) "
                "VALUES(%s,%s,%s,%s,%s)",
                [
                    (task_id, inspection_id, pid, device, json.dumps(paths, ensure_ascii=False))
                    for device, paths in devices.items()
                ],
            )
    return dict(
        task_id=task_id,
        inspection_mode=mode,
        project_ids=project_ids,
        project_count=len(names),
        total_count=total,
        status=0,
        status_name="待发起",
        finished=False,
    )


SUPERVISION_LEADS = ("chief_supervisor", "supervisor")
SUPERVISION_HANDOFF = ("bureau", "platform")
RECTIFICATION_REVIEW = {
    "bureau": "supervisor", "platform": "supervisor", "supervision": "supervisor", "construction": "contractor",
}


def inspection_route(actor):
    if actor["account_level"] == 0:
        raise HTTPException(403, "平台管理员不能发起巡检。")
    return {"住建局": "bureau", "监理单位": "supervision", "施工企业": "construction"}.get(actor.get("role_type"))


def add_inspection_warnings(cur, actor, projects):
    """对已授权项目按发起方预检。只返回缺少的岗位，不返回其他单位人员。"""
    if not projects:
        return
    route = inspection_route(actor)
    cur.execute(
        "SELECT m.project_id,m.user_id,m.role_code,o.org_type,p.is_eav,"
        "(pp.org_id IS NULL OR pp.org_id=u.org_id) linked "
        "FROM project_member m JOIN workflow_user u ON u.id=m.user_id AND u.enabled=1 "
        "JOIN project p ON p.project_id=m.project_id LEFT JOIN organization o ON o.id=u.org_id "
        "LEFT JOIN project_party pp ON pp.project_id=m.project_id AND pp.org_type=o.org_type "
        "WHERE m.enabled=1 AND m.project_id IN %s",
        (tuple(p["project_id"] for p in projects),),
    )
    members = defaultdict(lambda: defaultdict(set))
    managers = {}
    for row in cur.fetchall():
        pid, role = row["project_id"], row["role_code"]
        managers[pid] = row["is_eav"]
        if route:
            org = "监理单位" if role in SUPERVISION_LEADS else "施工企业"
            if not row["linked"] or row["org_type"] != org:
                continue
        members[pid][role].add(row["user_id"])
    for project in projects:
        pid = project["project_id"]
        people = members[pid]
        supervisors = people["chief_supervisor"] | people["supervisor"]
        workers = people["safety"] if route else set().union(*(people[role] for role in WORKERS))
        warnings = []
        if not workers:
            warnings.append("缺少建工单位安全员" if route else "缺少整改人员")
        reviewers = [(supervisors, "监理单位负责人")]
        if route == "construction":
            reviewers = [(people["contractor"], "建工单位负责人")]
        elif not route and managers.get(pid, project.get("is_eav")):
            reviewers.append((people["manager"], "项目经理"))
        eligible = workers
        for candidates, label in reviewers:
            if not candidates:
                warnings.append("缺少" + label)
            elif len(candidates) == 1:
                eligible = eligible - candidates
        if workers and not eligible:
            warnings.append("需配置与整改人不同的" + "、".join(label for _, label in reviewers))
        project["inspection_warnings"] = warnings


def participant_query(project_sql="%s"):
    return (
        "SELECT DISTINCT m.user_id FROM project_member m "
        "JOIN workflow_user u ON u.id=m.user_id JOIN organization o ON o.id=u.org_id "
        "LEFT JOIN project_party p ON p.project_id=m.project_id AND p.org_type=o.org_type "
        f"WHERE m.project_id={project_sql} AND m.enabled=1 AND u.enabled=1 AND u.account_level<>0 AND o.org_type=%s "
        "AND m.role_code IN %s AND (p.org_id IS NULL OR u.org_id=p.org_id)"
    )


def participant_args(project, role):
    if role == "supervisor":
        return project, "监理单位", SUPERVISION_LEADS
    return project, "施工企业", (role,)


def _publish(cur, project, event, object_id, message, query, params):
    # 巡检结算用普通游标，整改接口用字典游标。两个渠道只解析一次接收人。
    cur.execute(query, params)
    users = [row["user_id"] if isinstance(row, dict) else row[0] for row in cur.fetchall()]
    if users:
        cur.executemany(
            "INSERT INTO notification(project_id,event_type,object_id,message,user_id) VALUES(%s,%s,%s,%s,%s)",
            [(project, event, object_id, message, uid) for uid in users],
        )
        enqueue(cur, project, event, object_id, users)
    return len(users)


def notify_participants(cur, project, event, object_id, message, role, *, exclude=None):
    from backend.platform.workflow_visibility import notification_recipient_visibility
    visibility, params = notification_recipient_visibility(event, object_id, "participants.user_id")
    return _publish(
        cur, project, event, object_id, message,
        "SELECT participants.user_id FROM (" + participant_query() + ") participants "
        "WHERE (%s IS NULL OR participants.user_id<>%s) AND " + visibility,
        (*participant_args(project, role), exclude, exclude, *params),
    )


def notify(cur, project, event, object_id, message, *, role=None, user=None):
    from backend.platform.workflow_visibility import notification_recipient_visibility
    if user is not None:
        visibility, params = notification_recipient_visibility(event, object_id, "recipient_user.id")
        return _publish(
            cur, project, event, object_id, message,
            "SELECT recipient_user.id AS user_id FROM workflow_user recipient_user "
            "WHERE recipient_user.id=%s AND " + visibility,
            (user, *params),
        )
    if role == "regulator":
        return 0
    recipients = SUPERVISION_LEADS if role == "supervisor" else (role,) if role else (
        "manager", "dispatcher", *SUPERVISION_LEADS,
    )
    opt_in = "" if role else " AND m.receive_notice=1"
    visibility, params = notification_recipient_visibility(event, object_id, "m.user_id")
    return _publish(
        cur, project, event, object_id, message,
        "SELECT DISTINCT m.user_id FROM project_member m JOIN workflow_user u ON u.id=m.user_id "
        "WHERE m.project_id=%s AND m.enabled=1 AND u.enabled=1 AND m.role_code IN %s" + opt_in + " AND " + visibility,
        (project, recipients, *params),
    )


def ensure_list(cur, inspection_id, project_id):
    """在已持有项目巡检行锁的事务中调用。清单生成和待办通知共用事务。"""
    cur.execute("SELECT id,deleted_at FROM rectification_list WHERE inspection_id=%s", (inspection_id,))
    existing = cur.fetchone()
    if existing:
        return existing[0] if existing[1] is None else None
    cur.execute(
        "SELECT h.id FROM ai_hazard h JOIN task_detail d ON d.id=h.task_detail_id "
        "WHERE d.inspection_id=%s AND d.status=2 ORDER BY h.id",
        (inspection_id,),
    )
    ids = cur.fetchall()
    if not ids:
        return None
    cur.execute(
        "INSERT INTO rectification_list(inspection_id,project_id) VALUES(%s,%s)",
        (inspection_id, project_id),
    )
    list_id = cur.lastrowid
    cur.executemany(
        "INSERT INTO rectification_list_item(list_id,hazard_id) VALUES(%s,%s)",
        [(list_id, row[0]) for row in ids],
    )
    cur.execute(
        "SELECT t.rectification_route FROM inspection_task i JOIN task t ON t.task_id=i.task_id "
        "WHERE i.inspection_id=%s",
        (inspection_id,),
    )
    route = cur.fetchone()[0]
    if route in SUPERVISION_HANDOFF:
        notify_participants(cur, project_id, "list", list_id,
                            f"巡检发现 {len(ids)} 条隐患，请交接给建工单位安全员。", "supervisor")
    elif route:
        notify_participants(cur, project_id, "list", list_id,
                            f"巡检发现 {len(ids)} 条隐患，请领取并提交整改。", "safety")
    else:
        notify(cur, project_id, "list", list_id, f"项目巡检产生 {len(ids)} 条隐患记录，请查看整改清单。")
    return list_id


def settle_project(cur, job, success, hazards, images, final_status):
    if not job.inspection_id:
        return
    cur.execute(
        "SELECT total_count,success_count,fail_count FROM inspection_task "
        "WHERE inspection_id=%s FOR UPDATE",
        (job.inspection_id,),
    )
    total, passed, failed = cur.fetchone()
    passed += int(success)
    failed += int(not success)
    status = final_status(total, passed, failed)
    cur.execute(
        "UPDATE inspection_task SET status=%s,success_count=%s,fail_count=%s,"
        "hazard_count=hazard_count+%s,processed_images=processed_images+%s,"
        "end_time=IF(%s=1,NULL,NOW(3)) WHERE inspection_id=%s",
        (status, passed, failed, hazards, images, status, job.inspection_id),
    )
    if status in (2, 3):
        ensure_list(cur, job.inspection_id, job.project_id)


def project_summary(cur, task):
    cur.execute(
        f"SELECT i.inspection_id,i.project_id,{name_sql('i.project_id', 'p.project_name', 'i.project_name')} project_name,"
        "i.status,i.total_count,i.success_count,"
        "i.fail_count,i.hazard_count,i.processed_images,p.city,p.district,l.id AS list_id FROM inspection_task i "
        "LEFT JOIN project p ON p.project_id=i.project_id "
        "LEFT JOIN rectification_list l ON i.inspection_id=l.inspection_id AND l.deleted_at IS NULL "
        "WHERE i.task_id=%s ORDER BY i.project_id",
        (task["task_id"],),
    )
    projects = list(cur.fetchall())
    for p in projects:
        done = p["success_count"] + p["fail_count"]
        p["completed_count"] = done
        p["progress"] = round(done * 100 / p["total_count"], 2)
        p["progress_text"] = f"{p['progress']:g}%"
        p["finished"] = p["status"] in (2, 3, 4)
    task["projects"] = projects
    task["completed_project_count"] = sum(p["status"] in (2, 3, 4) for p in projects)


def task_locations(cur, tasks):
    """Use each device's project, including every project in a mixed batch."""
    if not tasks:
        return
    cur.execute(
        f"SELECT DISTINCT d.task_id,d.project_id,{name_sql('d.project_id', 'p.project_name', 'i.project_name')} project_name,"
        "p.city,p.district FROM task_detail d LEFT JOIN project p ON p.project_id=d.project_id "
        "LEFT JOIN inspection_task i ON i.inspection_id=d.inspection_id WHERE d.task_id IN %s AND d.project_id IS NOT NULL "
        "ORDER BY d.task_id,d.project_id",
        (tuple(t["task_id"] for t in tasks),),
    )
    locations = defaultdict(list)
    for row in cur.fetchall():
        task_id = row.pop("task_id")
        locations[task_id].append(row)
    for task in tasks:
        task["locations"] = locations[task["task_id"]]
