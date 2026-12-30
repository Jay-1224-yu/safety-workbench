"""保留来源字符的结构、条号、段落和定长切分。位置可跨页。"""
from bisect import bisect_right
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_TEXT = 3_000_000
MAX_PARTS = 8000
CN = r"零〇一二三四五六七八九十百千万两0-9"
SEP = r"[ \t　]*[.．，,·、][ \t　]*"
ARTICLE_NUMBER = (
    rf"第[ \t　]*[{CN}.．]+[ \t　]*条(?:之[{CN}]+)?|"
    rf"\d{{1,3}}(?:{SEP}\d{{1,3}}){{2,5}}(?!\d|{SEP}\d)"
)
ARTICLE = re.compile(rf"(?m)^[ \t　]*({ARTICLE_NUMBER})")
TITLE = r"(?=[ \t　]+[\u4e00-\u9fff][\u4e00-\u9fffA-Za-z（）()、 \t　]{1,32}[ \t　]*\r?$)"
STRUCTURE = re.compile(
    rf"(?m)^[ \t　]*(?:(?P<article>{ARTICLE_NUMBER})"
    rf"|(?P<item>[（(][ \t　]*[{CN}]{{1,6}}[ \t　]*[）)])"
    rf"|(?P<section>第[{CN}]+节|[1-9]\d?{SEP}\d{{1,2}}{TITLE})"
    rf"|(?P<chapter>第[{CN}]+[编章]|附录[ \t　]*[A-Z一二三四五六七八九十]|[1-9]\d?{TITLE}))"
)


class SplitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_text: str = Field(min_length=1, max_length=MAX_TEXT)
    method: Literal["structure", "article", "paragraph", "fixed"] = "structure"
    size: int = Field(default=900, ge=80, le=6000)
    overlap: int = Field(default=0, ge=0, le=500)
    locator: str = Field(default="正文", max_length=160)
    page_offsets: list[int] = Field(default_factory=list, max_length=5000)
    first_page: int = Field(default=1, ge=1, le=5000)

    @model_validator(mode="after")
    def valid_boundaries(self):
        if self.overlap and (self.method != "fixed" or self.overlap * 2 > self.size):
            raise ValueError("仅定长切分可重叠，重叠不得超过段长的一半。")
        offsets = self.page_offsets
        if offsets and (offsets[0] != 0 or sorted(offsets) != offsets or offsets[-1] > len(self.source_text)):
            raise ValueError("页码记录与原文不一致。")
        return self


def boundaries(text, method):
    if method == "fixed":
        yield 0, "正文", ""
    elif method == "paragraph":
        for i, match in enumerate(re.finditer(r"(?m)^[^\S\n]*\S", text), 1):
            yield match.start(), f"第{i}段", ""
    elif method == "article":
        for match in ARTICLE.finditer(text):
            yield match.start(), match[1], ""
    else:
        chapter = section = article = lead = ""
        for match in STRUCTURE.finditer(text):
            title = text[match.start():match.start()+65].split("\n", 1)[0].strip()
            if match["chapter"]:
                # 规范下属各款也以数字开头。仅将短标题当成章名，避免重置条号的上级章节。
                if match["chapter"].isdigit():
                    after_gap = match.start() == 0 or text[max(0,match.start()-2):match.start()] == "\n\n"
                    next_lines = text[match.end():match.end()+160]
                    has_children = re.search(rf"\n[ \t　]*{match['chapter']}{SEP}\d", next_lines)
                    if (not after_gap and not has_children or
                            re.search(r"应|不得|严禁|必须|不宜|不准|禁止|^[0-9]+[ \t　]+口", title)):
                        continue
                chapter, section, article, lead = title, "", "", ""
            if match["section"]:
                section, article, lead = title, "", ""
            label = match[0].strip()
            if match["article"]:
                article, lead = label, title[:42]
            if match["item"]:
                if not article:
                    continue
                label = article + label
            yield match.start(), label, " / ".join(
                x for x in (chapter, section, lead if match["item"] else "") if x)


def split_source(request):
    text = request.source_text
    parts = []

    def add(start, end, article, parent):
        while start < end:
            stop = min(start + request.size, end)
            if stop < end and request.method != "fixed":
                # 在上限附近优先保留完整的款、项或句子。
                mid = start + request.size // 2
                cut = max(text.rfind(mark, mid, stop) for mark in "\n。；！？")
                if cut >= mid:
                    stop = cut + 1
            raw = text[start:stop]
            body = raw.strip()
            if body:
                left = start + len(raw) - len(raw.lstrip())
                right = left + len(body)
                pos = request.locator.strip() or "正文"
                if request.page_offsets:
                    first = bisect_right(request.page_offsets, left) + request.first_page - 1
                    last = bisect_right(request.page_offsets, right - 1) + request.first_page - 1
                    pos = f"PDF 第 {first} 页" if first == last else f"PDF 第 {first} 至 {last} 页"
                number = len(parts) + 1
                label = f"片段 {number}" if request.method == "fixed" else article
                path = " · ".join(s for s in (pos, parent) if s)
                clean = re.sub(SEP, ".", label) if label[0].isdigit() else label
                parts.append({"article": clean[:120], "number_review": clean != label, "original_text": body,
                              "locator": f"{path[:142]} · 第{number}段", "parent": parent,
                              "start": left, "end": right})
                if len(parts) > MAX_PARTS:
                    raise ValueError(f"切分超过 {MAX_PARTS} 段，请加大段长或按章节导入。")
            if stop == end:
                break
            start = stop - request.overlap

    start, article, parent = 0, "未编号正文", ""
    for pos, label, path in boundaries(text, request.method):
        if pos > start:
            add(start, pos, article, parent)
        start, article, parent = pos, label, path
    add(start, len(text), article, parent)
    if not parts:
        raise ValueError("没有可切分的正文。")
    return parts
