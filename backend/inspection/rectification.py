"""从已完成的巡检报告生成可重复查询的整改清单。"""

import csv
import json
from datetime import datetime
from backend.platform.project_names import project_label
from io import StringIO

from fastapi import HTTPException, Response


# 路径为本次写入的唯一证据副本。序号为该证据内的隐患序号，从 1 开始。
REPORT_KEY = "h.original_path _report_image,h.`index` _report_index,"
VIDEO_SOURCE = "h.task_detail_id _report_detail," + REPORT_KEY
BOX_COLUMNS = "h.x1,h.y1,h.x2,h.y2,"
HAZARD_SOURCE = (
    BOX_COLUMNS + "h.hazard_code,h.regulation_status,h.regulation_summary,h.regulations regulation_basis,"
    "h.regulation_check,h.major_hazard_basis,h.major_hazard_check,"
    "h.task_detail_id _report_detail,"
    + REPORT_KEY
)


def add_checklist_rules(row, site, references=(), knowledge=None, case_ref=None):
    """优先使用巡检记录。参考条款单独标记，不写回原始报告。"""
    if knowledge:
        row["knowledge"] = knowledge
        row["regulation_verification"] = knowledge["reason"]
        if knowledge["status"] == "待核实":
            row["regulation_status"] = "待核实"
    if case_ref and case_ref != "无":
        row["case_ref"] = case_ref
    if not knowledge and not references and not (row.get("regulation_basis") or row.get("regulation_summary")):
        # ai 装配巡检路由时也会加载此模块。
        from backend.api.ai import checklist_candidates
        references = [ref.model_dump() for ref in checklist_candidates(site, row["hazard_code"], row["evidence"])]
        if references:
            row["reference_only"] = True
    if references:
        row["regulations"] = references
        row["regulation_basis"] = "\n".join(
            f"【{r['kind']}】《{r['name']}》{r['article']}" for r in references
        )
        row["regulation_summary"] = "\n".join(r["requirement"] for r in references)
        row["regulation_check"] = "\n".join(r["verify"] for r in references)
        row["regulation_quotes"] = "\n\n".join(
            f"{r['article']}　{r['original_text']}" for r in references if r.get("verified") and r.get("original_text"))
        row["regulation_sources"] = "\n\n".join(
            f"《{r['name']}》{r.get('version', '')} {r.get('source_locator', '')}\n{r['source_url']}"
            f"\n来源文本SHA256：{r.get('source_sha256', '')}" for r in references if r.get("verified"))
    if not knowledge:
        row["regulation_verification"] = "历史参考摘要，原文和适用版本待核实"


def attach_report_context(cur, rows):
    """只回填已授权条目的定位、核查依据和录像时段。每台设备的报告只读一次。"""
    refs = {}
    for row in rows:
        if "x1" in row:
            box = [row.pop(key) for key in ("x1", "y1", "x2", "y2")]
            row["bbox_pixels"] = box if None not in box else None
        detail_id = row.pop("_report_detail")
        image, number = row.pop("_report_image"), row.pop("_report_index")
        if detail_id is not None:
            refs.setdefault((detail_id, image, number), []).append(row)
    if not refs:
        return
    ids = tuple({key[0] for key in refs})
    cur.execute("SELECT id,task_id,result FROM task_detail WHERE id IN %s AND status=2 AND result IS NOT NULL", (ids,))
    for device in cur.fetchall():
        images = json.loads(device["result"])["results"]
        for image_index, image in enumerate(images):
            report = image["report"]
            for number, hazard in enumerate(report["hazards"], 1):
                for row in refs.get((device["id"], report["original_path"], number), ()):
                    if event := hazard.get("video_event"):
                        row["video_event"] = event
                    row["report_source"] = {"task_id": device["task_id"], "detail_id": device["id"],
                                            "image_index": image_index, "hazard_index": number - 1}
                    row["observation_count"] = hazard.get("observation_count", (hazard.get("video_event") or {}).get("observations", 1))
                    row["evidence_frames"] = hazard.get("evidence_frames", [])
                    row["first_seen_at"] = hazard.get("first_seen_at")
                    row["last_seen_at"] = hazard.get("last_seen_at")
                    if "hazard_code" in row or "detail_id" in row:
                        # 列表用报告身份补全事实与依据。纯图片读取只处理取证位置。
                        row.setdefault("hazard_code", hazard.get("hazard_code"))
                        row.setdefault("evidence", hazard.get("evidence", ""))
                        row.setdefault("regulation_status", hazard.get("regulation_status"))
                        row.setdefault("regulation_summary", hazard.get("regulation_summary"))
                        add_checklist_rules(row, report.get("site_type"), hazard.get("regulations"),
                                            hazard.get("knowledge"), hazard.get("case_ref"))


def evidence_path(cur, row, frame):
    """Resolve only an evidence frame actually attached to this authorized work item."""
    if not row.get("report_source") or not any(e["image_index"] == frame for e in row.get("evidence_frames", [])):
        raise HTTPException(404, "该画面不属于这条隐患。")
    cur.execute("SELECT result FROM task_detail WHERE id=%s AND status=2", (row["report_source"]["detail_id"],))
    device = cur.fetchone()
    images = json.loads(device["result"])["results"] if device and device["result"] else []
    if not 0 <= frame < len(images):
        raise HTTPException(404, "未找到该取证画面。")
    return images[frame]["report"]["original_path"]


def build_checklist(task: dict) -> dict:
    if not task["finished"]:
        raise HTTPException(409, "巡检尚未结束，请在 finished 为 true 后生成整改清单。")
    if not task["success_count"]:
        raise HTTPException(409, "所有设备巡检失败，无法生成整改清单。请先查看各设备的失败原因。")

    items, reviews, failures = [], [], []
    for device in task["details"]:
        equipment_id = device["equipment_id"]
        if device["status"] == 3:
            failures.append(
                {
                    "equipment_id": equipment_id,
                    "project_id": device.get("project_id"),
                    "project_name": device.get("project_name"),
                    "error_message": device["error_message"],
                }
            )
            continue
        for media_no, image in enumerate(device["result"]["results"], 1):
            report = image["report"]
            source = {
                "equipment_id": equipment_id,
                "task_detail_id": device["id"],
                "project_id": device.get("project_id"),
                "project_name": device.get("project_name"),
                "inspection_id": device.get("inspection_id"),
                "media_path": image["media_path"],
                "frame_index": image["frame_index"],
                "frame_time_ms": image.get("frame_time_ms"),
                "original_path": report["original_path"],
                "annotated_path": report["annotated_path"],
            }
            if report["review_notes"]:
                reviews.append({**source, "review_notes": report["review_notes"],
                                "status": report.get("status"), "quality": report.get("quality")})
            for index, hazard in enumerate(report["hazards"], 1):
                items.append(
                    {
                        **source,
                        "item_id": f"{device['id']}-{media_no}-{index}",
                        "image_index": media_no - 1,
                        "bbox_pixels": hazard.get("bbox_pixels"),
                        "regulation_status": hazard.get("regulation_status"),
                        "regulation_summary": hazard.get("regulation_summary"),
                        "major_hazard_basis": hazard.get("major_hazard_basis"),
                        "major_hazard_check": hazard.get("major_hazard_check"),
                        "hazard_code": hazard["hazard_code"],
                        "video_event": hazard.get("video_event"),
                        "observation_count": hazard.get("observation_count", (hazard.get("video_event") or {}).get("observations", 1)),
                        "first_seen_at": hazard.get("first_seen_at"),
                        "last_seen_at": hazard.get("last_seen_at"),
                        "evidence_frames": hazard.get("evidence_frames", []),
                        "title": hazard["title"],
                        "severity": hazard["severity"],
                        "location": hazard["location"],
                        "evidence": hazard["evidence"],
                        "recommendation": hazard["recommendation"],
                        "rectification": hazard.get("rectification"),
                        "review_required": hazard["review_required"],
                        "major_hazard_status": hazard["major_hazard_status"],
                    }
                )
                add_checklist_rules(items[-1], report.get("site_type"), hazard.get("regulations"),
                                    hazard.get("knowledge"), hazard.get("case_ref"))
    items.sort(key=lambda item: ("高", "中", "低").index(item["severity"]))
    return {
        "task_id": task["task_id"],
        "ai_model": task.get("ai_model"),
        "project_id": task["project_id"],
        "project_name": task.get("project_name"),
        "status": task["status"],
        "status_name": task["status_name"],
        "end_time": task["end_time"],
        "success_count": task["success_count"],
        "fail_count": task["fail_count"],
        "item_count": len(items),
        "observation_count": sum(item["observation_count"] for item in items),
        "items": items,
        "review_frames": reviews,
        "failed_devices": failures,
    }


def csv_download(checklist: dict) -> Response:
    """UTF-8 BOM 便于本地表格软件识别中文，外部文本只作普通单元格显示。"""

    def safe(value):
        if isinstance(value, str) and value.lstrip().startswith(
            ("=", "+", "-", "@", "＝", "＋", "－", "＠")
        ):
            return "'" + value
        return value

    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(
        [
            "巡检任务",
            "项目",
            "项目编号",
            "类型",
            "编号",
            "设备",
            "风险等级",
            "隐患",
            "位置",
            "证据",
            "即时处置",
            "整改措施",
            "需复核",
            "重大隐患初筛",
            "媒体路径",
            "帧号",
            "取证时间（毫秒）",
            "隐患开始（毫秒）",
            "隐患结束（毫秒）",
            "首次帧号",
            "末次帧号",
            "命中关键帧数",
            "原图",
            "标注图",
            "复核说明或失败原因",
            "责任人",
            "整改期限",
            "复查结果",
            "巡检模型",
            "规范要求",
            "条款依据",
            "依据状态",
            "现场核实",
            "观测命中数",
            "首次抓拍时间",
            "末次抓拍时间",
            "首末观测跨度（毫秒）",
            "证据画面序号（从 0 起）",
            "条款原文",
            "依据出处与版本",
            "依据核验说明",
            "参考案例",
            "条款检索时间",
            "检索候选编号",
            "拒绝引用",
        ]
    )
    for key, label in (("items", "整改"), ("review_frames", "画面复核"), ("failed_devices", "巡检失败")):
        for row in checklist[key]:
            event = row.get("video_event") or {}
            first, last = row.get("first_seen_at"), row.get("last_seen_at")
            span = None
            if event:
                span = (event.get("last_seen_ms") if event.get("last_seen_ms") is not None else event["end_ms"]) - event["start_ms"]
            elif first and last:
                span = round((datetime.fromisoformat(last) - datetime.fromisoformat(first)).total_seconds() * 1000)
            review = ("是" if row["review_required"] else "否") if key == "items" else ""
            note = row.get("error_message") or "\n".join(row.get("review_notes", []))
            writer.writerow(
                map(
                    safe,
                    [
                        checklist["task_id"],
                        project_label(row.get("project_id"), row.get("project_name")),
                        row.get("project_id"),
                        label,
                        row.get("item_id"),
                        row["equipment_id"],
                        row.get("severity"),
                        row.get("title"),
                        row.get("location"),
                        row.get("evidence"),
                        row.get("recommendation"),
                        row.get("rectification"),
                        review,
                        row.get("major_hazard_status"),
                        row.get("media_path"),
                        row.get("frame_index"),
                        row.get("frame_time_ms"),
                        event.get("start_ms"),
                        event.get("end_ms"),
                        event.get("start_frame"),
                        event.get("end_frame"),
                        event.get("observations"),
                        row.get("original_path"),
                        row.get("annotated_path"),
                        note,
                        "",
                        "",
                        "",
                        checklist.get("ai_model") or "未记录",
                        row.get("regulation_summary"),
                        row.get("regulation_basis"),
                        "补充参考，待核实" if row.get("reference_only") else row.get("regulation_status"),
                        row.get("regulation_check"),
                        row.get("observation_count"),
                        first,
                        last,
                        span,
                        " / ".join(str(f["image_index"]) for f in row.get("evidence_frames", [])),
                        row.get("regulation_quotes"),
                        row.get("regulation_sources"),
                        row.get("regulation_verification"),
                        row.get("case_ref"),
                        (row.get("knowledge") or {}).get("retrieved_at"),
                        " / ".join(c["chunk_id"] for c in (row.get("knowledge") or {}).get("candidates", [])),
                        " / ".join((row.get("knowledge") or {}).get("rejected_ids", [])),
                    ],
                )
            )
    return Response(
        stream.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="rectification-{checklist["task_id"]}.csv"'},
    )
