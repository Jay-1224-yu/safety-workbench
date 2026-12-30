"""设备导入只接受一个项目的一张数据表。项目归属始终来自当前页面。"""
from io import BytesIO
from zipfile import ZipFile

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

HEADERS = ("设备编号", "安装位置", "设备类型", "设备地址", "设备状态")
TYPES = {"摄像头": "camera", "本地图片": "image", "本地视频": "video"}
STATUSES = ("启用", "停用", "离线")
MAX_ROWS = 200
MAX_BYTES = 1024 * 1024
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def template():
    book = Workbook()
    sheet = book.active
    sheet.title = "设备导入"
    sheet.freeze_panes = "A2"
    sheet.append(HEADERS)
    sheet.row_dimensions[1].height = 24
    hints = ("项目内唯一。编号中的前导零请保留，不能包含空格或逗号。", "如 工地东门",
             "从下拉框选择。", "摄像头填 RTSP 地址，本地媒体填 image 或 video 目录内的文件名或相对路径。",
             "留空默认启用。")
    for cell, width, hint in zip(sheet[1], (24, 30, 18, 65, 18), hints):
        sheet.column_dimensions[cell.column_letter].width = width
        sheet.column_dimensions[cell.column_letter].number_format = "@"
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0066D6")
        cell.comment = Comment(hint, "安全监管")
    for column, choices in (("C", TYPES), ("E", STATUSES)):
        rule = DataValidation(type="list", formula1='"' + ",".join(choices) + '"', showErrorMessage=True)
        rule.error = "请使用下拉列表中的选项。"
        sheet.add_data_validation(rule)
        rule.add(f"{column}2:{column}{MAX_ROWS + 1}")
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def read_sheet(file):
    raw = file.file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, "Excel 文件不能超过 1 MB。")
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(422, "请上传 .xlsx 格式的设备导入表。")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            files = archive.infolist()
            if (len(files) > 100 or sum(f.file_size for f in files) > 8 * MAX_BYTES
                    or any(f.filename.lower().endswith(".bin") for f in files)):
                raise HTTPException(422, "表格过大或包含嵌入对象，请使用导入模板。")
        book = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            if len(book.sheetnames) != 1 or len(book.worksheets) != 1:
                raise HTTPException(422, "只允许一张工作表，请使用下载的模板。")
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            rows = []
            for number, row in enumerate(sheet.iter_rows(), 1):
                if number > MAX_ROWS + 1:
                    raise HTTPException(422, f"一次最多导入 {MAX_ROWS} 行，请分批导入。")
                if any(cell.data_type in ("f", "e") for cell in row):
                    raise HTTPException(422, f"第 {number} 行含公式或错误值，请改为文本。")
                values = [str(c.value).strip() if c.value is not None else "" for c in row]
                if any(values[len(HEADERS):]):
                    raise HTTPException(422, f"第 {number} 行有多余的列，请按模板填写。")
                values = (values + [""] * len(HEADERS))[:len(HEADERS)]
                if number == 1:
                    if tuple(values) != HEADERS:
                        raise HTTPException(422, "表头与设备导入模板不符，请下载模板后填写。")
                elif any(values):
                    code, position, kind, url, status = values
                    rows.append((number, dict(equipment_id=code, equipment_position=position,
                                             kind=TYPES.get(kind), equipment_url=url,
                                             equipment_status=status or "启用")))
            if not rows:
                raise HTTPException(422, "没有可导入的设备，请从第 2 行开始填写。")
            return rows
        finally:
            book.close()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "无法读取 Excel 文件，请使用未加密的 .xlsx 导入模板。") from None
