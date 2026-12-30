"""巡检草稿的两个下载格式共用同一内容序列和趋势图，不访问数据库或外部资源。"""
from io import BytesIO
import os
from pathlib import Path
import re
from xml.sax.saxutils import escape

from fastapi import HTTPException, Response
from PIL import Image, ImageDraw, ImageFont


def _font_path():
    paths = (os.getenv("INSPECTION_REPORT_FONT"), "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc",
             "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/System/Library/Fonts/PingFang.ttc")
    for path in paths:
        if path and Path(path).is_file():
            return path
    raise HTTPException(503, "请配置 INSPECTION_REPORT_FONT 指向中文 TrueType 字体。")


def chart(trend, font_path):
    image = Image.new("RGB", (1280, 380), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(font_path, 26)
    peak = max(1, max(max(t["found"], t["closed"]) for t in trend))
    for value in sorted({0, peak // 2, peak}):
        y = 300 - round(218 * value / peak)
        draw.line((106, y, 1220, y), "#dbe4ed", 2)
        draw.text((94, y), str(value), "#405063", font=font, anchor="rm")
    xs = [round(115 + 1090 * i / (len(trend)-1)) for i in range(len(trend))] if len(trend)>1 else [650]
    indexes = {round(i * (len(trend) - 1) / 6) for i in range(7)}
    for i in indexes:
        draw.text((xs[i], 340), trend[i]["day"][5:], "#405063", font=font, anchor="mm")
    for n, (field, label, color) in enumerate([("found", "发现（项）", "#075fbf"), ("closed", "销项（项）", "#087954")]):
        draw.text((100 + n*255, 4), label, color, font=font)
        pts = [(x, 300 - round(218 * t[field] / peak)) for x, t in zip(xs, trend)]
        if len(pts) > 1:
            draw.line(pts, color, width=5)
        for x, y in pts:
            if n:
                draw.rectangle((x-5, y-5, x+5, y+5), fill=color)
            else:
                draw.ellipse((x-9, y-9, x+9, y+9), fill=color)
    data = BytesIO()
    image.save(data, "PNG")
    data.seek(0)
    return data


def blocks(data, note):
    counts = data["counts"]
    yield "title", data["title"] + "（草稿）"
    yield "meta", f"{data['period']}　{data['scope']}　生成于 {data['as_of']}（北京时间）"
    if data["subject"]:
        yield "body", "隐患关键词　" + data["subject"]
    yield "body", "涉及项目　" + ("、".join(data["projects"]) or "本期无已结束的设备记录")
    if data.get("employee_result"):
        for block in data["employee_result"]:
            yield "body", block["text"]
        if any(b["sources"] for b in data["employee_result"]):
            yield "meta", "本报告由 DeepSeek 辅助分析，请结合巡检证据核实。"
        volume = ""
    else:
        yield "body", data["summary"]
        volume = f"巡检 {counts['batches']} 批，处理 {counts['devices']} 台次，"
    yield "body", (volume + f"失败 {counts['failed']} 台次。无法判定 {counts['unclear']} 帧，"
                   f"局部可判定 {counts['partial']} 帧。去重事件 {counts['events']} 项，观测命中 {counts['hits']} 次。")
    if note:
        yield "heading", "补充意见（待核实）"
        yield "body", note
    yield "heading", "发现与销项趋势"
    yield "chart", data["trend"]
    yield "meta", data["basis"]
    if not data.get("employee_result") or any(b["sources"] for b in data["employee_result"]):
        yield "heading", "高频隐患前五类"
        yield "body", "　".join(f"{p['name']} {p['count']} 项" for p in data["top"]) or "本期没有匹配的隐患。"
    yield "heading", "证据链"
    if not data["evidence"]:
        yield "body", "暂无符合条件的巡检证据。"
    for i, row in enumerate(data["evidence"], 1):
        yield "entry", f"{i}. {row['project_name']}　{row['title']}（{row['severity']}风险）"
        yield "meta", (f"{row['discovered']}　批次 {row['task_id']}　设备 {row['equipment_id']}　"
                       f"设备明细 #{row['device_id']}　隐患 #{row['hazard_id']}" +
                       (f"　取证画面 {row['image_index']+1}" if row["image_index"] is not None else "") +
                       ("　录像 " + row["video"] if row.get("video") else ""))
        yield "body", f"{row['location'] or '位置待核实'}　{row['evidence'] or '原始证据待核实'}"
        if row.get("detail_id"):
            yield "body", (f"清单 #{row['list_id']}　条目 #{row['item_id']}　工单 #{row['order_id']}　"
                           f"明细 #{row['detail_id']}　{row['stage']}")
            for step in row["history"]:
                yield "meta", step
    yield "meta", "初筛结果须现场核实。仅列有权查看的明细，可按批次和设备返回工作台核对原图。"


def clean(text):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", text)


def word(data, note, stream, font):
    from docx import Document
    from docx.shared import Cm, Pt, RGBColor
    from docx.oxml.ns import qn

    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(2.3)
    section.footer.paragraphs[0].text = "巡检报告草稿　仅供核对"
    for kind, content in blocks(data, note):
        if kind == "chart":
            doc.add_picture(chart(content, font), width=Cm(16.3))
            continue
        p = doc.add_paragraph(style={"title": "Title", "heading": "Heading 1", "entry": "Heading 2"}.get(kind, "Normal"))
        r = p.add_run(clean(content))
        r.font.name = "Microsoft YaHei"
        r._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        r.font.size = Pt({"title": 20, "heading": 15, "entry": 12, "meta": 9}.get(kind, 11))
        r.font.color.rgb = RGBColor.from_string("445974" if kind == "meta" else "19283C")
    doc.save(stream)


def pdf(data, note, stream, font):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image as Figure, Paragraph, SimpleDocTemplate

    face = "InspectionCN"
    if face not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(face, font))
    def footer(canvas, doc):
        canvas.setFont(face, 9)
        canvas.drawCentredString(A4[0] / 2, 30, f"巡检报告草稿　仅供核对　　第 {doc.page} 页")

    doc = SimpleDocTemplate(stream, pagesize=A4, leftMargin=50, rightMargin=50, topMargin=48,
                            bottomMargin=55, title=data["title"]+"（草稿）")
    story = []
    for kind, content in blocks(data, note):
        if kind == "chart":
            story.append(Figure(chart(content, font), width=474, height=141))
            continue
        size = {"title": 20, "heading": 15, "entry": 12, "meta": 9}.get(kind, 11)
        style = ParagraphStyle(kind, fontName=face, fontSize=size, leading=size * 1.55, wordWrap="CJK",
                               textColor="#445974" if kind == "meta" else "#19283C", keepWithNext=size>11,
                               spaceBefore=9 if size>11 else 0, spaceAfter=6)
        story.append(Paragraph(escape(clean(content)).replace("\n", "<br/>"), style))
    doc.build(story, onFirstPage=footer, onLaterPages=footer)


def download(data, note, fmt):
    stream = BytesIO()
    try:
        (word if fmt == "docx" else pdf)(data, note, stream, _font_path())
    except ImportError as exc:
        raise HTTPException(503, "请安装 requirements-agents.txt 中的报告导出依赖。") from exc
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document" if fmt == "docx" else "application/pdf"
    return Response(stream.getvalue(), media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="inspection-draft.{fmt}"', "Cache-Control": "private, no-store",
    })
