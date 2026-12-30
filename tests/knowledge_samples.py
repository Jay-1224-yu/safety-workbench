"""Self-authored fixtures. They exercise routing, not actual regulatory text."""
from io import BytesIO

from backend.knowledge.knowledge import Document


def docx_bytes():
    from docx import Document as Word
    buffer = BytesIO()
    document = Word()
    document.add_paragraph("第一条 示例工地临边检查。仅用于测试文档解析。")
    document.add_paragraph("第二条 记录检查位置、现场照片和复核情况。")
    document.save(buffer)
    return buffer.getvalue()


def pdf_bytes():
    from pypdf import PdfWriter
    pdf, buf = PdfWriter(), BytesIO()
    for _ in range(6):
        pdf.add_blank_page(width=600, height=800)
    pdf.write(buf)
    return buf.getvalue()


def routing_documents():
    # Standard codes are routing keys in matches_context. Text is fictitious.
    records = (
        ("公路法", "第三十九条第一款", "PPE004", "公路养护人员未穿安全标志服"),
        ("道路交通安全法", "第三十六条", "TRF001", "开放交通道路人车混行"),
        ("道路交通安全法", "第五十六条第二款", "TRF002", "公共道路临时停车阻碍交通"),
        ("JGJ/T 46-2024", "第7.5.1条", "FIR003", "电焊现场有易燃物"),
        ("JGJ 80-2016", "第5.1.11条", "PIT005", "深基坑上下通道未见扶梯"),
        ("国务院令第393号", "第三十条第三款", "CIV005", "城市市区内施工围挡有缺口"),
        ("TEST-ELE", "第一条", "ELE003", "配电箱通道堆物"),
        ("TEST-SCA", "第二条", "SCA004", "脚手架变形"),
        ("TEST-FIR", "第三条", "FIR002", "消火栓受阻"),
    )
    for reference, article, code, text in records:
        yield Document(kind="industry_standard", title="场景测试-" + code, standard_code=reference,
                       version="test", source_url=f"https://example.test/{code}", verified=True,
                       source_text=text, effective_from="2020-01-01", site_types=["房建施工", "市政施工"],
                       clauses=[dict(article=article, original_text=text, locator="测试样例 " + code,
                                     hazard_codes=[code], verify="演示文本 " + text)])
