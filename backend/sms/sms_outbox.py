"""仅在业务事务内登记短信，绝不在请求、巡检或审核线程调用运营商。"""

import logging

import pymysql
from backend.sms.sms_settings import EVENTS, current

DETAIL_EVENTS = ("review", "rejected", "done")


def enabled():
    return current().automatic


def enqueue(cur, project, event, object_id, users):
    """保存收件人、审批节点和轮次。重复登记不改变既有发送结果。"""
    if not users or not enabled() or event not in EVENTS:
        return
    detail = event in DETAIL_EVENTS
    columns = "d.rectification_id,d.current_node,d.round_no" if detail else "e.object_id,'',0"
    source = " JOIN rectification_detail d ON d.id=e.object_id" if detail else ""
    # 给同一工单逐条完成的 AI 复核留出合并窗口，普通派单及建档立即就绪。
    delay = 15 if detail else 0
    try:
        cur.execute(
            "INSERT INTO sms_outbox(project_id,project_name,user_id,event_type,object_id,scope_id,node,round_no,"
            "phone_hash,phone_mask,ready_at) SELECT p.project_id,COALESCE(p.project_name,''),u.id,%s,e.object_id," + columns + ","
            "UNHEX(SHA2(TRIM(u.phone),256)),IF(TRIM(u.phone) REGEXP '^1[3-9][0-9]{9}$',"
            "CONCAT(LEFT(TRIM(u.phone),3),'****',RIGHT(TRIM(u.phone),4)),NULL),"
            "DATE_ADD(NOW(3),INTERVAL %s SECOND) FROM workflow_user u JOIN project p ON p.project_id=%s "
            "CROSS JOIN (SELECT %s object_id) e"
            + source + " WHERE u.id IN %s ON DUPLICATE KEY UPDATE id=sms_outbox.id",
            (event, delay, project, object_id, tuple(users)),
        )
    except pymysql.MySQLError as exc:
        # 部署期间短信表缺失或授权不完整，仍保留站内消息。死锁等事务级错误必须上抛。
        if exc.args[0] not in (1142, 1146, 1054):
            raise
        logging.getLogger(__name__).error("短信未登记，请检查 sms.sql 与表权限，MySQL %s", exc.args[0])
