# -*- coding: utf-8 -*-
"""XLSX 公共常量与只读辅助：单元格引用、工作簿/工作表定位、共享字符串。"""
from __future__ import annotations

import posixpath
import re

from core.office_ooxml import NS, OFFICE_REL, parse_rels, xml_parse
from core.office_util import fail

S_NS = NS["s"]
S = "{" + S_NS + "}"
R = "{" + NS["r"] + "}"
REL_WORKSHEET = OFFICE_REL + "/worksheet"
REL_STYLES = OFFICE_REL + "/styles"
CT_WORKBOOK = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
CT_WORKSHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
CT_STYLES = "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"
MAX_ROWS = 10000
MAX_COLS = 250
MAX_CELLS = 200000
MAX_SHEETS = 50
_BUILTIN_FMTS = {"General": 0, "0": 1, "0.00": 2, "#,##0": 3, "#,##0.00": 4, "0%": 9,
                 "0.00%": 10, "@": 49, "m/d/yy": 14, "h:mm": 20, "h:mm:ss": 21}
_HEX_RE = re.compile(r"^[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")


def col_to_num(letters: str) -> int:
    value = 0
    for char in letters.upper():
        value = value * 26 + (ord(char) - 64)
    return value


def num_to_col(number: int) -> str:
    out = ""
    while number > 0:
        number, rem = divmod(number - 1, 26)
        out = chr(65 + rem) + out
    return out


def parse_ref(ref: str):
    match = re.fullmatch(r"\s*\$?([A-Za-z]{1,3})\$?\s*(\d+)\s*", ref or "")
    if not match:
        fail(f"单元格引用无效：{ref!r}", "示例：A1 / B2；范围示例：A1:C10")
    col = col_to_num(match.group(1))
    row = int(match.group(2))
    if row < 1 or row > 1048576 or col < 1 or col > 16384:
        fail(f"单元格引用超出 Excel 范围：{ref!r}")
    return row, col


def cell_ref(row: int, col: int) -> str:
    return f"{num_to_col(col)}{int(row)}"


def parse_range_ref(spec: str):
    value = str(spec or "").strip()
    if ":" in value:
        left, right = value.split(":", 1)
    else:
        left = right = value
    r1, c1 = parse_ref(left)
    r2, c2 = parse_ref(right)
    if r1 > r2 or c1 > c2:
        fail(f"单元格范围无效：{spec!r}", "起始单元格应在结束单元格的左上，例如 A1:C10")
    return r1, c1, r2, c2



def resolve_part(base_dir: str, target: str) -> str:
    raw = str(target or "").replace("\\", "/")
    if raw.startswith("/"):
        return posixpath.normpath(raw.lstrip("/"))
    return posixpath.normpath(posixpath.join(base_dir, raw))


def workbook_sheets(parts: dict[str, bytes]) -> list[dict]:
    data = parts.get("xl/workbook.xml")
    if data is None:
        fail("不是有效的 XLSX：缺少 xl/workbook.xml", "确认文件实际是 .xlsx，而不是旧 .xls 或改了扩展名")
    root = xml_parse(data, "xl/workbook.xml")
    rels = parse_rels(parts.get("xl/_rels/workbook.xml.rels", b""), "workbook.xml.rels") \
        if "xl/_rels/workbook.xml.rels" in parts else {}
    out = []
    for node in root.iter(S + "sheet"):
        name = node.get("name") or ""
        rid = node.get(R + "id") or ""
        target = (rels.get(rid) or {}).get("target") or f"worksheets/sheet{len(out) + 1}.xml"
        out.append({"name": name, "rid": rid, "path": resolve_part("xl", target),
                    "sheet_id": node.get("sheetId") or ""})
    return out


def _shared_strings(parts: dict[str, bytes]) -> list[str]:
    data = parts.get("xl/sharedStrings.xml")
    if not data:
        return []
    root = xml_parse(data, "xl/sharedStrings.xml")
    out = []
    for item in root.iter(S + "si"):
        out.append("".join((node.text or "") for node in item.iter() if node.tag == S + "t"))
    return out


def _display_cell(cell, shared: list[str]) -> str | None:
    kind = cell.get("t") or ""
    if kind == "inlineStr":
        is_el = cell.find(S + "is")
        if is_el is None:
            return ""
        return "".join((node.text or "") for node in is_el.iter() if node.tag == S + "t")
    formula = cell.find(S + "f")
    if formula is not None and formula.text:
        return "=" + formula.text
    value_el = cell.find(S + "v")
    text = value_el.text if value_el is not None else None
    if kind == "s":
        try:
            return shared[int(text or "0")]
        except (ValueError, IndexError):
            return ""
    if kind == "b":
        return "TRUE" if text == "1" else "FALSE"
    if text is None:
        return None if formula is None else ""
    return text




__all__ = ["S_NS", "S", "R", "REL_WORKSHEET", "REL_STYLES", "CT_WORKBOOK", "CT_WORKSHEET",
           "CT_STYLES", "MAX_ROWS", "MAX_COLS", "MAX_CELLS", "MAX_SHEETS", "col_to_num",
           "num_to_col", "parse_ref", "cell_ref", "parse_range_ref", "resolve_part",
           "workbook_sheets", "_shared_strings", "_display_cell", "_HEX_RE",
           "_BUILTIN_FMTS"]
