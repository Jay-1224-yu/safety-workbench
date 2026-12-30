"""本机资料预览和 OCR。保留旧的单次预览接口，整本任务由 knowledge_jobs 调度。"""

import io
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from zipfile import BadZipFile, ZipFile

from defusedxml import ElementTree
from fastapi import HTTPException
from pypdf import PdfReader

MAX_SIZE = 32 * 1024 * 1024
MAX_PAGES = 30
OCR_SLOTS = BoundedSemaphore(1)


def docx_text(data):
    with ZipFile(io.BytesIO(data)) as doc:
        part = doc.getinfo("word/document.xml")
        if part.file_size > 12 * 1024 * 1024 or part.flag_bits & 1:
            raise ValueError("文档过大或已加密，请拆分或解密。")
        xml = ElementTree.fromstring(doc.read(part), forbid_dtd=True)
    paragraphs = []
    for p in xml.iterfind(".//{*}p"):
        line = "".join(t.text or "" for t in p.iterfind(".//{*}t")).strip()
        if line:
            paragraphs.append(line)
    return "\n".join(paragraphs)


def scan_pdf(data, first, last):
    if os.name != "nt":
        raise ValueError("该 PDF 需要中文 OCR，请先转换为可复制文字的 PDF 或 DOCX。")
    if not OCR_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "正在识别其他扫描件，请稍后重试。")
    try:
        with TemporaryDirectory() as folder:
            if isinstance(data, Path):
                path = data
            else:
                path = Path(folder, "source.pdf")
                path.write_bytes(data)
            shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            result = subprocess.run(
                [str(shell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                 str(Path(__file__).resolve().parents[2] / "knowledge_ocr.ps1"), "-Path", str(path),
                 "-First", str(first), "-Last", str(last)],
                capture_output=True, check=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return ["\n".join(re.sub(r"(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])", "", line["text"])
                              for line in page["lines"]) for page in json.loads(result.stdout)]
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("扫描件识别失败，请确认已安装 Windows 简体中文 OCR，或缩小页码范围重试。") from exc
    finally:
        OCR_SLOTS.release()


def page_text(page):
    text = page.extract_text() or ""
    return text.replace("住房城乡建设部信息公开", "").replace("浏览专用", "").strip()


def pdf_text(data, first, last):
    if not data.startswith(b"%PDF-"):
        raise ValueError("PDF 文件格式错误。")
    doc = PdfReader(io.BytesIO(data))
    if doc.is_encrypted:
        raise ValueError("请先解除 PDF 密码保护。")
    total = len(doc.pages)
    last = last if last is not None else min(total, first + MAX_PAGES - 1)
    if not 1 <= first <= last <= total or last - first >= MAX_PAGES:
        raise ValueError(f"该文件共 {total} 页，每次可解析连续的 1 至 {MAX_PAGES} 页，请调整页码。")
    pages = []
    for number in range(first - 1, last):
        pages.append(page_text(doc.pages[number]))
    scanned = [i for i, t in enumerate(pages) if len(re.sub(r"\s+", "", t)) < 12]
    if scanned:
        ocr = scan_pdf(data, first, last)
        for i in scanned:
            pages[i] = ocr[i]
    text = "\n\n".join(p.strip() for p in pages if p.strip())
    return text, {"first": first, "last": last, "total": total, "ocr": bool(scanned)}


def parse_source(filename, stream, first=1, last=None):
    ext = Path(filename).suffix.lower()
    if ext not in {".pdf", ".docx"}:
        raise HTTPException(422, "支持 PDF 或 Word（.docx），旧版 .doc 请先另存为 .docx。")
    data = stream.read(MAX_SIZE + 1)
    if len(data) > MAX_SIZE:
        raise HTTPException(413, "文件超过 32 MB，请拆分后导入。")
    try:
        if ext == ".pdf":
            text, meta = pdf_text(data, first, last)
        else:
            text, meta = docx_text(data), {"ocr": False}
    except HTTPException:
        raise
    except (ValueError, KeyError, BadZipFile, ElementTree.ParseError) as exc:
        msg = str(exc) if type(exc) is ValueError and re.search("[\u4e00-\u9fff]", str(exc)) else None
        raise HTTPException(422, msg or "文件已损坏或内容无法解析，请检查格式。") from None
    except Exception:
        # PDF 解码器可能抛出多种异常，不能将文件内部内容或路径返回浏览器。
        raise HTTPException(422, "无法解析文件，请确认格式和页码后重试。") from None
    if not text.strip():
        raise HTTPException(422, "未提取到文字，请检查页面内容。仅含图片的 Word 可另存为 PDF 后识别。")
    if len(text) > 1_000_000:
        raise HTTPException(422, "提取的文字超过 100 万字，请按章节拆分。")
    return {"source_text": text, **meta}
