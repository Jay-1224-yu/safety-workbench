"""Construction self-inspections belong to the initiating organization, across all entry points."""


def self_inspection_visibility(actor):
    """SQL predicate for task alias t. Actual starter takes precedence over creator.

    The creator fallback covers old batches without a recorded starter or route.
    A construction route with a missing organization fails closed. Platform
    operations has no business scope, including historical batches.
    """
    if actor.get("account_level") == 0:
        return "FALSE", ()
    origin = (
        "SELECT 1 FROM workflow_user inspection_origin JOIN organization inspection_unit "
        "ON inspection_unit.id=inspection_origin.org_id "
        "WHERE inspection_origin.id=COALESCE(t.inspection_started_by,t.creator_id) "
        "AND inspection_unit.org_type='施工企业'"
    )
    public = "(NOT (t.rectification_route <=> 'construction') AND NOT EXISTS(" + origin + "))"
    if actor.get("role_type") != "施工企业" or not actor.get("org_id"):
        return public, ()
    return "(" + public + " OR EXISTS(" + origin + " AND inspection_origin.org_id=%s))", (actor["org_id"],)


def notification_visibility(actor):
    """Filter historical messages using the same task boundary as live workflows."""
    visible, params = self_inspection_visibility(actor)
    if visible == "FALSE":
        return "FALSE", ()
    return (
        "NOT EXISTS(SELECT 1 FROM rectification_list private_list "
        "JOIN inspection_task private_inspection ON private_inspection.inspection_id=private_list.inspection_id "
        "JOIN task t ON t.task_id=private_inspection.task_id WHERE NOT (" + visible + ") AND ("
        "(notification.event_type='list' AND notification.object_id=private_list.id) OR "
        "(notification.event_type='order' AND EXISTS(SELECT 1 FROM rectification private_order "
        "WHERE private_order.list_id=private_list.id AND private_order.id=notification.object_id)) OR "
        "(notification.event_type IN ('review','rejected','done') AND EXISTS("
        "SELECT 1 FROM rectification private_order JOIN rectification_detail private_detail "
        "ON private_detail.rectification_id=private_order.id WHERE private_order.list_id=private_list.id "
        "AND private_detail.id=notification.object_id))))",
        params,
    )


def notification_recipient_visibility(event, object_id, recipient_sql):
    """Apply the same boundary before creating a message, including legacy flows."""
    sources = {
        "list": ("", "private_list.id"),
        "order": (" JOIN rectification private_order ON private_order.list_id=private_list.id", "private_order.id"),
        **dict.fromkeys(("review", "rejected", "done"), (
            " JOIN rectification private_order ON private_order.list_id=private_list.id"
            " JOIN rectification_detail private_detail ON private_detail.rectification_id=private_order.id",
            "private_detail.id",
        )),
    }
    if event not in sources:
        return "TRUE", ()
    joins, key = sources[event]
    visible, _ = self_inspection_visibility({"account_level": 1, "role_type": "施工企业", "org_id": 1})
    visible = visible.replace("inspection_origin.org_id=%s", "inspection_origin.org_id=("
                              "SELECT recipient.org_id FROM workflow_user recipient WHERE recipient.id="
                              + recipient_sql + ")")
    return (
        "EXISTS(SELECT 1 FROM workflow_user target_user WHERE target_user.id=" + recipient_sql +
        " AND target_user.account_level<>0) AND NOT EXISTS(SELECT 1 FROM rectification_list private_list "
        "JOIN inspection_task private_inspection ON private_inspection.inspection_id=private_list.inspection_id "
        "JOIN task t ON t.task_id=private_inspection.task_id" + joins
        + " WHERE " + key + "=%s AND NOT (" + visible + "))", (object_id,),
    )
