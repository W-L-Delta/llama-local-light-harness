# -*- coding: utf-8 -*-
"""文档输入解析：Markdown → 结构化块、结构化块校验、CSV 与 HTML 纯文本。

供 create_docx / create_xlsx 与 export_pdf 的降级后端共用；只依赖标准库。
"""
from __future__ import annotations

import csv
import html as html_mod
import io
import re
from html.parser import HTMLParser

from core.office_util import MAX_TEXT_CHARS, fail

MAX_BLOCKS = 5000
MAX_TABLE_ROWS = 2000
MAX_TABLE_COLS = 100
MAX_LIST_ITEMS = 5000
MAX_TEXT_FIELD = 200_000

_CJK_RE = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]")
_INLINE_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_INLINE_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_INLINE_BOLD_RE = re.compile(r"(\*\*|__)(.+?)\1", re.S)
_INLINE_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*", re.S)
_INLINE_STRIKE_RE = re.compile(r"~~(.+?)~~", re.S)
_INLINE_CODE_RE = re.compile(r"`([^`]*)`")
_SEPARATOR_CELL_RE = re.compile(r"^:?-{2,}:?$")


def _field(value, what: str, *, limit: int = MAX_TEXT_FIELD) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        else:
            fail(f"{what} 必须是字符串")
    if len(value) > limit:
        fail(f"{what} 太长（{len(value)} 字符，上限 {limit}）")
    return value


def plain_inline(text: str) -> str:
    """去掉常见行内 Markdown 标记，保留可读文本。"""
    value = str(text or "")
    value = _INLINE_IMAGE_RE.sub(r"\1", value)
    value = _INLINE_LINK_RE.sub(r"\1", value)
    value = _INLINE_CODE_RE.sub(r"\1", value)
    value = _INLINE_BOLD_RE.sub(r"\2", value)
    value = _INLINE_ITALIC_RE.sub(r"\1", value)
    value = _INLINE_STRIKE_RE.sub(r"\1", value)
    return value.strip()


def _join_soft(left: str, right: str) -> str:
    if not left:
        return right
    if not right:
        return left
    if _CJK_RE.search(left[-1:] or "") and _CJK_RE.search(right[:1] or ""):
        return left + right
    return left + " " + right


def _split_row(line: str) -> list[str]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|") and not value.endswith("\\|"):
        value = value[:-1]
    cells = re.split(r"(?<!\\)\|", value)
    return [cell.replace("\\|", "|").strip() for cell in cells]


def _is_separator(line: str) -> bool:
    if "|" not in line and "-" not in line:
        return False
    cells = _split_row(line)
    return bool(cells) and all(_SEPARATOR_CELL_RE.match(cell.replace(" ", "")) for cell in cells)


def parse_markdown(text: str) -> list[dict]:
    """解析 Markdown 子集：标题/段落/列表/表格/图片/代码块。"""
    source = _field(text, "Markdown 内容", limit=MAX_TEXT_CHARS)
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[dict] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        fence = re.match(r"^\s{0,3}(```|~~~)", line)
        if fence:
            marker = fence.group(1)
            i += 1
            code_lines: list[str] = []
            while i < len(lines) and not lines[i].strip().startswith(marker):
                code_lines.append(lines[i])
                i += 1
            i += 1
            blocks.append({"type": "code", "text": "\n".join(code_lines)})
            continue
        heading = re.match(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if heading:
            blocks.append({"type": "heading", "level": len(heading.group(1)),
                           "text": plain_inline(heading.group(2))})
            i += 1
            continue
        if re.match(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$", line):
            i += 1
            continue
        image = re.match(r"^\s*!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)\s*$", line)
        if image:
            blocks.append({"type": "image", "alt": image.group(1), "path": image.group(2)})
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _is_separator(lines[i + 1]):
            header = _split_row(line)
            i += 2
            rows = [header]
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_split_row(lines[i]))
                i += 1
            width = max(len(row) for row in rows)
            rows = [row + [""] * (width - len(row)) for row in rows]
            blocks.append({"type": "table", "rows": rows, "header": True})
            continue
        if re.match(r"^\s{0,3}>\s?", line):
            parts: list[str] = []
            while i < len(lines) and re.match(r"^\s{0,3}>\s?", lines[i]):
                parts.append(plain_inline(re.sub(r"^\s{0,3}>\s?", "", lines[i])))
                i += 1
            blocks.append({"type": "paragraph", "text": _join_soft("", " ").join(p for p in parts if p)})
            continue
        list_match = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", line)
        if list_match:
            ordered = bool(re.match(r"^\d", list_match.group(2)))
            start = 1
            if ordered:
                start = int(re.match(r"^(\d+)", list_match.group(2)).group(1))
            items: list[dict] = []
            while i < len(lines):
                current = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", lines[i])
                if not current:
                    break
                current_ordered = bool(re.match(r"^\d", current.group(2)))
                if current_ordered != ordered:
                    break
                level = min(8, len(current.group(1).expandtabs(4)) // 2)
                items.append({"text": plain_inline(current.group(3)), "level": level})
                i += 1
            blocks.append({"type": "list", "items": items, "ordered": ordered, "start": start})
            continue
        paragraph: list[str] = []
        while i < len(lines):
            current = lines[i]
            if not current.strip():
                break
            if paragraph and (re.match(r"^\s{0,3}(#{1,6})\s+", current)
                              or re.match(r"^\s{0,3}(```|~~~)", current)
                              or re.match(r"^(\s*)([-*+]|\d+[.)])\s+", current)
                              or (current.lstrip().startswith("|") and i + 1 < len(lines)
                                  and _is_separator(lines[i + 1]))):
                break
            paragraph.append(plain_inline(current))
            i += 1
        text_value = ""
        for part in paragraph:
            text_value = _join_soft(text_value, part)
        if text_value:
            blocks.append({"type": "paragraph", "text": text_value})
    if len(blocks) > MAX_BLOCKS:
        fail(f"内容块过多（{len(blocks)}，上限 {MAX_BLOCKS}）")
    return blocks


def normalize_blocks(blocks) -> list[dict]:
    """校验并规整结构化内容块；支持 type 别名。"""
    if blocks is None:
        return []
    if not isinstance(blocks, list):
        fail("blocks 必须是数组", "每个元素形如 {\"type\":\"paragraph\",\"text\":\"...\"}")
    if len(blocks) > MAX_BLOCKS:
        fail(f"内容块过多（{len(blocks)}，上限 {MAX_BLOCKS}）")
    out: list[dict] = []
    for index, item in enumerate(blocks, 1):
        if not isinstance(item, dict):
            fail(f"第 {index} 个内容块必须是对象")
        kind = str(item.get("type") or item.get("kind") or "").strip().lower()
        if kind in ("h1", "h2", "h3", "h4", "h5", "h6"):
            out.append({"type": "heading", "level": int(kind[1]), "text": _field(item.get("text"), f"第 {index} 块 text")})
            continue
        if kind == "heading":
            try:
                level = int(item.get("level") or 1)
            except (TypeError, ValueError):
                fail(f"第 {index} 块 level 必须是 1..6 的整数")
            if level < 1 or level > 6:
                fail(f"第 {index} 块 level 必须是 1..6 的整数")
            out.append({"type": "heading", "level": level, "text": _field(item.get("text"), f"第 {index} 块 text")})
            continue
        if kind in ("title", "paragraph", "text", "code", "quote"):
            mapped = "paragraph" if kind in ("text", "quote") else kind
            out.append({"type": mapped, "text": _field(item.get("text"), f"第 {index} 块 text")})
            continue
        if kind in ("list", "bullets", "bullet", "ordered_list", "numbered_list"):
            ordered = kind in ("ordered_list", "numbered_list") or bool(item.get("ordered"))
            raw_items = item.get("items")
            if raw_items is None:
                raw_items = item.get("bullets")
            if not isinstance(raw_items, list):
                fail(f"第 {index} 块 items 必须是数组")
            if len(raw_items) > MAX_LIST_ITEMS:
                fail(f"第 {index} 块列表条目过多（上限 {MAX_LIST_ITEMS}）")
            items: list[dict] = []
            for raw in raw_items:
                if isinstance(raw, dict):
                    items.append({"text": _field(raw.get("text"), f"第 {index} 块列表条目"),
                                  "level": max(0, min(8, int(raw.get("level") or 0)))})
                else:
                    items.append({"text": _field(raw, f"第 {index} 块列表条目"), "level": 0})
            if not items:
                continue
            start = item.get("start")
            try:
                start = int(start) if start is not None else 1
            except (TypeError, ValueError):
                start = 1
            out.append({"type": "list", "items": items, "ordered": ordered, "start": max(1, start)})
            continue
        if kind == "table":
            rows = item.get("rows")
            if not isinstance(rows, list) or not rows:
                fail(f"第 {index} 块 table 需要非空 rows 二维数组")
            if len(rows) > MAX_TABLE_ROWS:
                fail(f"第 {index} 块表格行数过多（上限 {MAX_TABLE_ROWS}）")
            clean_rows: list[list[str]] = []
            width = 0
            for row in rows:
                if not isinstance(row, list):
                    fail(f"第 {index} 块 table 的每一行必须是数组")
                if len(row) > MAX_TABLE_COLS:
                    fail(f"第 {index} 块表格列数过多（上限 {MAX_TABLE_COLS}）")
                cells = [_field(cell, f"第 {index} 块单元格") for cell in row]
                width = max(width, len(cells))
                clean_rows.append(cells)
            clean_rows = [row + [""] * (width - len(row)) for row in clean_rows]
            out.append({"type": "table", "rows": clean_rows, "header": bool(item.get("header", True))})
            continue
        if kind == "image":
            path = item.get("path") or item.get("src")
            path = _field(path, f"第 {index} 块 image path", limit=1024)
            if not path:
                fail(f"第 {index} 块 image 缺少 path")
            block = {"type": "image", "path": path, "alt": _field(item.get("alt"), f"第 {index} 块 alt", limit=1024)}
            for key in ("width", "height"):
                if item.get(key) is not None:
                    try:
                        value = int(item.get(key))
                    except (TypeError, ValueError):
                        fail(f"第 {index} 块 image 的 {key} 必须是整数")
                    if value <= 0 or value > 20000:
                        fail(f"第 {index} 块 image 的 {key} 超出范围（1..20000）")
                    block[key] = value
            out.append(block)
            continue
        fail(f"第 {index} 个内容块类型不支持：{kind or '（空）'}",
             "可用类型：heading / paragraph / list / table / image / code / title")
    return out


def parse_csv_text(text: str) -> list[list[str]]:
    """解析 CSV 文本为二维字符串表；限制行/列。"""
    source = _field(text, "CSV 内容", limit=MAX_TEXT_CHARS)
    if source.startswith("\ufeff"):
        source = source[1:]
    try:
        reader = csv.reader(io.StringIO(source), delimiter=",")
        rows: list[list[str]] = []
        for row in reader:
            if len(rows) >= MAX_TABLE_ROWS + 1:
                fail(f"CSV 行数过多（上限 {MAX_TABLE_ROWS}）")
            if len(row) > 250:
                fail("CSV 列数过多（上限 250）")
            rows.append(row)
    except csv.Error as exc:
        fail(f"CSV 解析失败：{exc}", "检查引号/逗号是否配对")
    while rows and not any(cell.strip() for cell in rows[-1]):
        rows.pop()
    return rows


def csv_value(cell: str):
    """CSV 字符串转单元格值：纯整数/小数转数字，其余保留文本（保留前导零）。"""
    value = str(cell or "").strip()
    if not value:
        return None
    if re.fullmatch(r"[+-]?0\d+", value):
        return value
    if re.fullmatch(r"[+-]?\d{1,15}", value):
        return int(value)
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?", value):
        try:
            return float(value)
        except ValueError:
            return value
    return value


class _TextExtractor(HTMLParser):
    _BLOCK_TAGS = {"p", "div", "br", "li", "tr", "table", "section", "article", "h1", "h2",
                   "h3", "h4", "h5", "h6", "blockquote", "pre", "hr", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        elif tag in self._BLOCK_TAGS and not self._skip:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template") and self._skip:
            self._skip -= 1
        elif tag in self._BLOCK_TAGS and not self._skip:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    """HTML 取可见文本（降级 PDF 后端用）；去掉 script/style 与标签。"""
    parser = _TextExtractor()
    try:
        parser.feed(_field(html, "HTML 内容", limit=MAX_TEXT_CHARS))
        parser.close()
    except Exception:  # noqa: BLE001 - 坏 HTML 尽量保留已解析文本
        pass
    text = html_mod.unescape("".join(parser.parts))
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


__all__ = ["csv_value", "html_to_text", "normalize_blocks", "parse_csv_text",
           "parse_markdown", "plain_inline"]
