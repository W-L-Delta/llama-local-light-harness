# -*- coding: utf-8 -*-
"""XLSX 读取（标准库 zipfile + XML）：多工作表/公式/基础样式/CSV 生成入口。"""
from __future__ import annotations

from pathlib import Path

from core.office_ooxml import read_package, xml_parse
from core.office_util import fail
from core.office_xlsx_build import (
    StyleBook,
    _build_sheet_xml,
    _normalize_sheet_name,
    _set_cell_value,
    _sheet_rows,
    build_xlsx,
    normalize_style,
)
from core.office_xlsx_ref import (
    CT_STYLES,
    CT_WORKBOOK,
    CT_WORKSHEET,
    MAX_CELLS,
    MAX_COLS,
    MAX_ROWS,
    MAX_SHEETS,
    R,
    REL_STYLES,
    REL_WORKSHEET,
    S,
    S_NS,
    _display_cell,
    _shared_strings,
    cell_ref,
    col_to_num,
    num_to_col,
    parse_range_ref,
    parse_ref,
    resolve_part,
    workbook_sheets,
)

def read_xlsx(path, *, sheets=None, cell_range=None):
    """读 XLSX → (头部摘要, 结构化文本行)。sheets 可写名称或序号，range 形如 A1:C10。"""
    parts = read_package(path)
    targets = workbook_sheets(parts)
    if not targets:
        fail("XLSX 没有工作表")
    selected = []
    if sheets in (None, ""):
        selected = list(range(len(targets)))
    else:
        names = sheets if isinstance(sheets, list) else [sheets]
        for raw in names:
            value = str(raw).strip()
            hit = next((i for i, item in enumerate(targets) if item["name"] == value), None)
            if hit is None:
                hit = next((i for i, item in enumerate(targets)
                            if item["name"].lower() == value.lower()), None)
            if hit is None and value.isdigit() and 1 <= int(value) <= len(targets):
                hit = int(value) - 1
            if hit is None:
                available = "、".join(item["name"] for item in targets)
                fail(f"工作表不存在：{value!r}（可用：{available}）", "用工作簿里的工作表名称或 1 起始序号")
            if hit not in selected:
                selected.append(hit)
    bounds = parse_range_ref(cell_range) if cell_range else None
    shared = _shared_strings(parts)
    header = f"XLSX: {Path(str(path)).name}（{len(targets)} 个工作表）"
    lines = []
    for index in selected:
        item = targets[index]
        data = parts.get(item["path"])
        if data is None:
            fail(f"工作表部件缺失：{item['path']}（{item['name']}）")
        root = xml_parse(data, item["path"])
        cell_values: dict[int, dict[int, str]] = {}
        for row in root.iter(S + "row"):
            for cell in row.findall(S + "c"):
                ref = cell.get("r") or ""
                try:
                    row_no, col_no = parse_ref(ref)
                except Exception:  # noqa: BLE001 - 坏引用跳过
                    continue
                if bounds and not (bounds[0] <= row_no <= bounds[2] and bounds[1] <= col_no <= bounds[3]):
                    continue
                text = _display_cell(cell, shared)
                if text is None or text == "":
                    continue
                cell_values.setdefault(row_no, {})[col_no] = text
        lines.append(f"[工作表 {item['name']}]")
        if not cell_values:
            lines.append("  （空工作表）")
            continue
        max_row = max(cell_values)
        max_col = max(max(cols) for cols in cell_values.values())
        lines.append(f"  （{max_row} 行 × {max_col} 列）")
        for row_no in sorted(cell_values):
            chunks = []
            for col_no in sorted(cell_values[row_no]):
                text = cell_values[row_no][col_no].replace("\n", " / ").replace("|", "\\|")
                chunks.append(f"{cell_ref(row_no, col_no)}: {text}")
            lines.append(f"  R{row_no}: " + " | ".join(chunks))
    return header, lines



__all__ = ["StyleBook", "build_xlsx", "normalize_style", "read_xlsx", "cell_ref", "col_to_num",
           "num_to_col", "parse_range_ref", "parse_ref", "workbook_sheets", "resolve_part",
           "_build_sheet_xml", "_set_cell_value", "_sheet_rows", "_normalize_sheet_name",
           "_display_cell", "_shared_strings", "MAX_ROWS", "MAX_COLS", "MAX_CELLS", "MAX_SHEETS",
           "S", "S_NS", "R", "CT_WORKSHEET", "CT_WORKBOOK", "CT_STYLES", "REL_WORKSHEET"]
