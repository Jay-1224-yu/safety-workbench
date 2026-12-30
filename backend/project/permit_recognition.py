"""本地读取施工许可证文字，只预填可以从原件提取的字段。"""

import json
import os
import re
import subprocess
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import normalize

from PIL import Image, ImageOps

from backend.platform.workflow_access import validate_credit_code

PARTIES = ("owner", "contractor", "supervisor")
MAX_PAGES = 5
LABELS = {
    "construction_permit": ("施工许可证编号", "施工许可证号", "施工许可编号", "许可证编号", "许可证号", "证书编号", "编号"),
    "project_id": ("项目编号", "工程编号", "工程代码", "项目代码"),
    "project_name": ("项目名称", "工程名称"),
    "project_address": ("项目地址", "工程地址", "建设地址", "工程地点", "建设地点", "施工地址", "项目地点"),
    "project_type": ("工程类型", "工程类别", "项目类型"),
    "process_status": ("施工阶段",),
    "start_date": ("合同开工日期", "计划开工日期", "计划开工时间", "开工日期", "开工时间"),
    "end_date": ("合同竣工日期", "计划竣工日期", "计划竣工时间", "竣工日期", "竣工时间"),
    "owner": ("建设单位名称", "建设单位"),
    "contractor": ("施工单位名称", "施工总承包单位", "施工单位", "施工企业"),
    "supervisor": ("监理单位名称", "监理单位"),
    "credit_code": ("统一社会信用代码", "社会信用代码", "信用代码"),
}
FIELDS = {label: key for key, labels in LABELS.items() for label in labels}
FIELD_START = re.compile(
    r"^(" + "|".join(r"\s*".join(map(re.escape, field)) for field in sorted(FIELDS, key=len, reverse=True)) + r")(?:\s*[:：·•]\s*|\s+|$)"
)
CODE_LABEL = re.compile(r"(?:统一)?社会信用代码\s*[:：]?\s*|信用代码\s*[:：]?\s*")
DATE = re.compile(r"(\d{4})\s*[-./年一—]\s*(\d{1,2})\s*[-./月一—]\s*(\d{1,2})日?")
TEXT_LIMIT = {"project_address": 500, "project_type": 100, "process_status": 100}
REQUIRED_FIELDS = ("construction_permit", "project_id", "project_name", "project_address")


def tidy(value):
    value = " ".join(value.split())
    return re.sub(r"(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])", "", value)


def read_credit_code(value):
    code = re.sub(r"\s+", "", normalize("NFKC", value)).strip(":()").upper()
    substitutions = {"O": ("0", "Q"), "I": ("1",), "Z": ("2",), "S": ("5",), "V": ("U",)}
    candidates = [code]
    # OCR may substitute a Latin letter excluded by the credit-code alphabet.
    uncertain = [(i, substitutions[c]) for i, c in enumerate(code) if c in substitutions]
    if len(uncertain) == 1:
        i, replacements = uncertain[0]
        candidates = [code[:i] + replacement + code[i + 1:] for replacement in replacements]
    valid = []
    for candidate in candidates:
        try:
            valid.append(validate_credit_code(candidate))
        except ValueError:
            pass
    return valid[0] if len(valid) == 1 else None


def read_field(key, value):
    value = value.strip().strip(":：").strip()
    if not value or value in ("无", "未填写", "不详", "-", "—"):
        return None
    if key in ("start_date", "end_date"):
        match = DATE.fullmatch(re.sub(r"\s+", "", normalize("NFKC", value)))
        try:
            return date(*map(int, match.groups())).isoformat() if match else None
        except ValueError:
            return None
    if key in ("construction_permit", "project_id"):
        value = re.sub(r"\s+", "", normalize("NFKC", value))
        value = re.sub(r"(?<=\d)[一—](?=\d)", "-", value)
        if not re.fullmatch(r"[\w.()\-〔〕【】\[\]]{1,255}", value) or value in (".", ".."):
            return None
    return value if len(value) <= TEXT_LIMIT.get(key, 255) else None


def split_label(cell):
    # OCR 会在每两个汉字之间插入空格。先找标签边界，再单独清理值中的空格。
    cell = " ".join(cell.split())
    cell = re.sub(r"^顶\s*目(?=\s*[名编地类代])", "项目", cell)
    match = FIELD_START.match(cell)
    if not match:
        return None, tidy(cell)
    label = re.sub(r"\s+", "", match[1])
    return FIELDS[label], tidy(cell[match.end():])


def extract_fields(rows):
    fields = {}
    previous_party = None
    for row in rows:
        labels = [split_label(cell) for cell in row if cell.strip()]
        row_party = None
        for index, (key, value) in enumerate(labels):
            if key is None:
                continue
            tail = []
            for next_key, text in labels[index + 1:]:
                if next_key is not None:
                    break
                tail.append(text)
            if key in PARTIES:
                row_party = key
                name = value or (tail.pop(0) if tail else "")
                name, *inline_code = CODE_LABEL.split(name, maxsplit=1)
                name = name.rstrip(" (（")
                # Some certificates put the credit code after the name in one cell.
                ended_with_code = re.fullmatch(r"(.+?)\s*\(?([A-Z0-9]{18})\)?", name, re.I)
                if ended_with_code and (embedded := read_credit_code(ended_with_code[2])):
                    name = ended_with_code[1].rstrip(" (（")
                    inline_code.append(embedded)
                party = fields.setdefault(key, {})
                if name := read_field("name", name):
                    party.setdefault("name", name)
                for token in (*inline_code, *tail):
                    if code := read_credit_code(token):
                        party.setdefault("credit_code", code)
                        break
            elif key == "credit_code":
                if (party_key := row_party or previous_party) and (code := read_credit_code(value or " ".join(tail))):
                    fields.setdefault(party_key, {}).setdefault(key, code)
            elif found := read_field(key, value or " ".join(tail)):
                fields.setdefault(key, found)
        previous_party = row_party
    return {key: value for key, value in fields.items() if value}


def pdf_rows(content):
    # A text PDF preserves spelling and numbers better than rendering and reading pixels.
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(BytesIO(content))
        for page in reader.pages[:MAX_PAGES]:
            for line in page.extract_text(extraction_mode="layout").splitlines():
                if line.strip():
                    yield re.split(r"\s{2,}", line.strip())
    except PyPdfError:
        return


def ocr_rows(content, is_pdf):
    if os.name != "nt":
        return
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).resolve().parents[2] / "permit_ocr.ps1"
    with TemporaryDirectory(prefix="permit-ocr-") as directory:
        source = Path(directory) / ("permit.pdf" if is_pdf else "permit.png")
        if is_pdf:
            source.write_bytes(content)
        else:
            with Image.open(BytesIO(content)) as image:
                if image.width * image.height > 40_000_000:
                    raise ValueError("Image too large for OCR")
                upright = ImageOps.exif_transpose(image)
                upright.thumbnail((2800, 2800))
                upright.convert("RGB").save(source)
        args = [str(shell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-Path", str(source)]
        if is_pdf:
            args.append("-Pdf")
        result = subprocess.run(args, capture_output=True, check=True, timeout=24, creationflags=subprocess.CREATE_NO_WINDOW)
    for page in json.loads(result.stdout):
        rows = []
        for line in sorted(page["lines"], key=lambda line: line["y"] + line["h"] / 2):
            if not rows or abs(line["y"] + line["h"] / 2 - rows[-1][0]["y"] - rows[-1][0]["h"] / 2) > line["h"] * 0.65:
                rows.append([])
            rows[-1].append(line)
        for row in rows:
            yield [line["text"] for line in sorted(row, key=lambda line: line["x"])]


def recognize_permit(content, media_type):
    is_pdf = media_type == "application/pdf"
    fields = {}
    if is_pdf:
        try:
            fields = extract_fields(pdf_rows(content))
        except ImportError:
            pass
        except (OSError, ValueError, TypeError, LookupError, RuntimeError, AttributeError):
            # Scans, protected PDFs and some embedded fonts have no usable text layer.
            pass
    complete = all(fields.get(key) for key in REQUIRED_FIELDS) and all(
        all(fields.get(key, {}).get(name) for name in ("name", "credit_code")) for key in PARTIES
    )
    if not complete:
        try:
            fallback = extract_fields(ocr_rows(content, is_pdf))
        except (OSError, ValueError, SyntaxError, subprocess.SubprocessError, Image.DecompressionBombError):
            return fields
        for key, value in fallback.items():
            if key in PARTIES and key in fields:
                current = fields[key]
                if "name" not in current or current["name"] == value.get("name"):
                    fields[key] = {**value, **current}
            else:
                fields.setdefault(key, value)
    return fields
