"""视觉模型白名单及工作台默认值。只在发起操作时解析默认值。"""

import os
from typing import Literal, get_args

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.equipment.equipment_media import AnalysisError

ModelId = Literal["qwen3.8-flash", "deepseek-flash"]
MODELS = get_args(ModelId)
DEFAULT_MODEL, DEEPSEEK_MODEL = MODELS


class ModelChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: ModelId | None = None


class Defaults(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inspection_model: ModelId
    recheck_model: ModelId | None
    revision: int = Field(ge=0, strict=True)

    def review_for(self, inspection_model):
        return self.recheck_model or inspection_model or self.inspection_model


def defaults(cur):
    cur.execute("SELECT inspection_model,recheck_model,revision FROM ai_model_settings WHERE id=1")
    row = cur.fetchone()
    if not row:
        model = os.getenv("DASHSCOPE_MODEL")
        return Defaults(inspection_model=model if model in MODELS else DEFAULT_MODEL,
                        recheck_model=None, revision=0)
    if isinstance(row, dict):
        return Defaults(**row)
    return Defaults(inspection_model=row[0], recheck_model=row[1], revision=row[2])


def models_router(queue, check_local, read_key):
    from backend.platform.workflow_access import identity, project_access, transaction

    router = APIRouter(prefix="/ai/models", tags=["AI 模型配置"])
    current = identity(queue)

    def local_admin(request: Request, actor=Depends(identity(queue, allow_operations=True))):
        if actor["account_level"] != 0:
            raise HTTPException(403, "仅平台管理员可管理 AI 模型配置。")
        check_local(request)
        return actor

    @router.get("", summary="巡检和整改可选模型")
    def choices(actor=Depends(current)):
        with transaction(queue) as cur:
            if project_access(cur, actor, "inspect") == () and project_access(cur, actor, "rectify") == ():
                raise HTTPException(403, "当前账号无巡检或整改权限。")
            return {"models": MODELS, **defaults(cur).model_dump(exclude={"revision"})}

    def settings(value):
        configured = {}
        for model in MODELS:
            try:
                configured[model] = bool(read_key(model))
            except AnalysisError:
                configured[model] = False
        return {"models": MODELS, **value.model_dump(), "key_configured": configured}

    @router.get("/settings", summary="读取 AI 模型配置")
    def read(actor=Depends(local_admin)):
        with transaction(queue) as cur:
            value = defaults(cur)
        return settings(value)

    @router.put("/settings", summary="保存巡检和整改复核的默认模型")
    def save(body: Defaults, actor=Depends(local_admin)):
        with transaction(queue) as cur:
            args = (body.inspection_model, body.recheck_model, actor["id"])
            if body.revision == 0:
                changed = cur.execute(
                    "INSERT IGNORE INTO ai_model_settings(id,inspection_model,recheck_model,updated_by,revision) "
                    "VALUES(1,%s,%s,%s,1)", args)
            else:
                changed = cur.execute(
                    "UPDATE ai_model_settings SET inspection_model=%s,recheck_model=%s,updated_by=%s,"
                    "revision=revision+1 WHERE id=1 AND revision=%s", (*args, body.revision))
            if not changed:
                raise HTTPException(409, "配置已被修改，请刷新后重新选择。")
            value = defaults(cur)
        return settings(value)

    return router
