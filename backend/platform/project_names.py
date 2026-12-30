"""项目显示名。当前档案优先，快照仅用于其所属且可见的业务记录。"""

MISSING_NAME = "项目名称未登记"


def project_label(project_id, *candidates):
    for value in candidates:
        name = (value or "").strip()
        if name and name != MISSING_NAME and name.casefold() != str(project_id).strip().casefold():
            return name
    return MISSING_NAME


def valid_name_sql(column, project_id):
    """仅传入代码中固定的列名，过滤空白、迁移时的编号占位和缺名提示。"""
    return f"NULLIF(NULLIF(NULLIF(TRIM({column}),''),{project_id}),'{MISSING_NAME}')"


def name_sql(project_id, *columns):
    choices = ", ".join(valid_name_sql(c, project_id) for c in columns)
    return f"COALESCE({choices},'{MISSING_NAME}')"
