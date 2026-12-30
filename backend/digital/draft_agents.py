"""工作台草稿。只读事务内计算事实，模型只可提供可选的补充意见。"""
from collections import Counter
from contextlib import contextmanager
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field

from backend.platform.ai_models import ModelId
from backend.digital.draft_exports import download
from backend.digital.draft_inspection import InspectionPlan, inspect_plan
from backend.digital.draft_rectification import Dispatch, Reminder, dispatch, reminders
from backend.digital.draft_reports import ReportExport, ReportScope, report
from backend.equipment.equipment_media import AnalysisError
from backend.platform.workflow_access import Input, bearer, identity, transaction


class Suggestion(Input):
    note: str = Field(min_length=1, max_length=300)


def summary(kind, data):
    # 只允许枚举、规则生成的标签和汇总量进入提示。不得传递用户输入或证据文本。
    if kind == "report":
        return data["counts"]
    if kind == "inspection":
        return {"建议设备数": data["total"], "原因": Counter(
            reason for p in data["projects"] if p["count"] for reason in p["reasons"])}
    if kind == "dispatch":
        return {"协作工种": Counter(i["trade"] for i in data["items"]),
                "待确认项数": sum(not i["suggested_id"] for i in data["items"])}
    return {"办理阶段": Counter(g["label"].split("（")[0] for g in data["groups"])}


def agents_router(queue, ai):
    def no_store(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/agents", tags=["智能体草稿"], dependencies=[Depends(no_store)])
    current = identity(queue)

    @contextmanager
    def snapshot():
        with transaction(queue) as cur:
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute("SELECT NOW(3) AS moment")
            yield cur, cur.fetchone()["moment"]

    def session(auth=Depends(bearer)):
        return current(auth), auth

    def preview(kind, body, user, model):
        actor, auth = user
        build = {"inspection": inspect_plan, "dispatch": dispatch, "reminder": reminders, "report": report}[kind]
        with snapshot() as (cur, now):
            data = build(cur, actor, body, now)
        if not model or data.get("total") == 0 or data.get("groups") == []:
            return data
        purpose = {"inspection": "抽检前核对重点", "dispatch": "派单前应核对的事项",
                   "reminder": "向办理人说明下一步的礼貌催办话术", "report": "巡检报告的后续核查建议"}[kind]
        facts = summary(kind, data)
        prompt = (f"根据施工安全汇总数据写一句{purpose}。仅提供待核实的建议，不编造事实、数字、姓名、"
                  '时限或已执行的操作。只输出 JSON 对象 {"note":"中文短句"}。数据为'
                  + json.dumps(facts, ensure_ascii=False))
        try:
            note = ai.request_vision([], prompt, Suggestion, model=model).note
        except AnalysisError:
            note = None
        # 模型请求期间岗位、条目或统计量可能已改变，重新检查可见范围。
        actor = current(auth)
        with snapshot() as (cur, now):
            data = build(cur, actor, body, now)
        if note and facts == summary(kind, data):
            data.update(note=note, model=model)
        else:
            data["warning"] = "模型未返回有效建议或数据已变化，已保留最新的规则草稿。"
        return data

    @router.post("/inspection")
    def inspection(body: InspectionPlan, user=Depends(session), model: ModelId | None = None):
        return preview("inspection", body, user, model)

    @router.post("/dispatch")
    def assignment(body: Dispatch, user=Depends(session), model: ModelId | None = None):
        return preview("dispatch", body, user, model)

    @router.post("/reminder")
    def reminder(body: Reminder, user=Depends(session), model: ModelId | None = None):
        return preview("reminder", body, user, model)

    @router.post("/report")
    def reports(body: ReportScope, user=Depends(session), model: ModelId | None = None):
        return preview("report", body, user, model)

    @router.post("/report/{fmt}")
    def export(fmt: Literal["docx", "pdf"], body: ReportExport, actor=Depends(current)):
        with snapshot() as (cur, now):
            data = report(cur, actor, body.scope, now)
        if data["revision"] != body.revision:
            raise HTTPException(409, "巡检数据或查看范围已变化，请重新生成并核对报告。")
        return download(data, body.note, fmt)

    return router
