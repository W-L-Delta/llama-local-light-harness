# -*- coding: utf-8 -*-
"""DOCX 读取与编辑：抽取结构化文本、跨 run 替换、表格单元格改写、模板占位符填充。

生成入口 build_docx 在 office_docx_build.py；本模块只重写 word/document.xml
（可选页眉页脚），其余 zip 部件原样保留。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from core.office_docx_build import (
    A,
    MC_IGNORABLE,
    R,
    W,
    _paragraph,
    _w,
    build_docx,
)
from core.office_ooxml import (
    XML_SPACE,
    read_package,
    text_of_paragraph,
    write_package,
    xml_bytes,
    xml_parse,
    xml_safe_text,
)
from core.office_util import OfficeError, fail

def _style_map(parts: dict[str, bytes]) -> dict[str, str]:
    data = parts.get("word/styles.xml")
    if not data:
        return {}
    try:
        root = xml_parse(data, "word/styles.xml")
    except OfficeError:
        return {}
    out: dict[str, str] = {}
    for style in root.iter(W + "style"):
        style_id = style.get(W + "styleId") or ""
        name = style.find(W + "name")
        out[style_id] = (name.get(W + "val") if name is not None else style_id) or style_id
    return out


def _num_map(parts: dict[str, bytes]) -> dict[str, bool]:
    data = parts.get("word/numbering.xml")
    if not data:
        return {}
    try:
        root = xml_parse(data, "word/numbering.xml")
    except OfficeError:
        return {}
    abstract: dict[str, bool] = {}
    for node in root.iter(W + "abstractNum"):
        fmt = node.find(f"{W}lvl/{W}numFmt")
        is_ordered = fmt is not None and (fmt.get(W + "val") or "") not in ("bullet", "none")
        abstract[node.get(W + "abstractNumId") or ""] = is_ordered
    out: dict[str, bool] = {}
    for node in root.iter(W + "num"):
        ref = node.find(W + "abstractNumId")
        num_id = node.get(W + "numId") or ""
        if ref is not None and num_id:
            out[num_id] = abstract.get(ref.get(W + "val") or "", False)
    return out


def _iter_body(container):
    for child in container:
        name = child.tag.rsplit("}", 1)[-1]
        if name == "p":
            yield "p", child
        elif name == "tbl":
            yield "tbl", child
        elif name == "sdt":
            content = child.find(W + "sdtContent")
            if content is not None:
                yield from _iter_body(content)
        elif name == "customXml":
            yield from _iter_body(child)


def _cell_text(cell) -> str:
    pieces = []
    for paragraph in cell.findall(W + "p"):
        text = text_of_paragraph(paragraph).replace("\n", " / ").strip()
        if text:
            pieces.append(text)
    if not pieces:
        for nested in cell.findall(W + "tbl"):
            for cells in _table_rows(nested):
                pieces.append(" ".join(cells))
    return " / ".join(pieces)


def _table_rows(table) -> list[list[str]]:
    rows = []
    for tr in table.findall(W + "tr"):
        rows.append([_cell_text(tc) for tc in tr.findall(W + "tc")])
    return rows


def _paragraph_block(paragraph, styles: dict[str, str], nums: dict[str, bool]) -> dict:
    ppr = paragraph.find(W + "pPr")
    style_id = ""
    if ppr is not None:
        pstyle = ppr.find(W + "pStyle")
        if pstyle is not None:
            style_id = pstyle.get(W + "val") or ""
    style_name = styles.get(style_id, style_id)
    lower = style_name.lower()
    block: dict = {"kind": "p", "text": text_of_paragraph(paragraph), "style": style_id,
                   "list": None, "images": [blip.get(R + "embed") for blip in paragraph.iter(A + "blip")
                                            if blip.get(R + "embed")]}
    heading = re.match(r"(?:heading|标题)\s*(\d)", lower)
    if heading:
        block["kind"] = "heading"
        block["level"] = max(1, min(6, int(heading.group(1))))
    elif lower == "title":
        block["kind"] = "title"
    num_pr = ppr.find(W + "numPr") if ppr is not None else None
    if num_pr is not None:
        ilvl_el = num_pr.find(W + "ilvl")
        num_el = num_pr.find(W + "numId")
        num_id = num_el.get(W + "val") if num_el is not None else ""
        if num_id:
            block["list"] = {"ordered": bool(nums.get(num_id, False)),
                             "level": int(ilvl_el.get(W + "val") or 0) if ilvl_el is not None else 0,
                             "num_id": num_id}
    elif lower.startswith("list number"):
        block["list"] = {"ordered": True, "level": 0}
    elif lower.startswith("list bullet"):
        block["list"] = {"ordered": False, "level": 0}
    return block


def _docx_blocks(parts: dict[str, bytes]) -> list[dict]:
    data = parts.get("word/document.xml")
    if data is None:
        fail("不是有效的 DOCX：缺少 word/document.xml", "确认文件实际是 .docx，而不是旧 .doc 或改了扩展名")
    document = xml_parse(data, "word/document.xml")
    styles = _style_map(parts)
    nums = _num_map(parts)
    body = document.find(W + "body")
    if body is None:
        fail("DOCX 缺少 w:body，文件可能损坏")
    blocks: list[dict] = []
    for kind, node in _iter_body(body):
        if kind == "p":
            blocks.append(_paragraph_block(node, styles, nums))
        else:
            blocks.append({"kind": "tbl", "rows": _table_rows(node)})
    return blocks


def _range_set(spec, total: int, label: str):
    from core.office_util import parse_range
    return set(parse_range(spec, total, label=label)) if spec is not None else None


def read_docx(path, *, paragraphs=None, tables=None):
    """读 DOCX → (头部摘要, 结构化文本行)。paragraphs/tables 为 1 起始范围。"""
    parts = read_package(path)
    blocks = _docx_blocks(parts)
    para_blocks = [b for b in blocks if b["kind"] != "tbl"]
    table_blocks = [b for b in blocks if b["kind"] == "tbl"]
    para_sel = _range_set(paragraphs, len(para_blocks), "段落")
    table_sel = _range_set(tables, len(table_blocks), "表格")
    header = f"DOCX: {Path(str(path)).name}（{len(para_blocks)} 段落，{len(table_blocks)} 表格）"
    lines = []
    para_index = table_index = 0
    list_counters: dict[tuple, int] = {}
    for block in blocks:
        if block["kind"] == "tbl":
            table_index += 1
            if table_sel is not None and table_index not in table_sel:
                continue
            lines.append(f"[表格 {table_index}]")
            for row in block["rows"]:
                lines.append("  | " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |")
            continue
        para_index += 1
        if para_sel is not None and para_index not in para_sel:
            continue
        kind = block["kind"]
        text = block["text"]
        images = " [图片]" if block["images"] else ""
        if kind == "heading":
            lines.append(f"[标题 {block['level']} {para_index}] {text}{images}")
        elif kind == "title":
            lines.append(f"[标题 {para_index}] {text}{images}")
        elif block["list"]:
            if block["list"]["ordered"]:
                key = (block["list"].get("num_id") or "", block["list"]["level"])
                list_counters[key] = list_counters.get(key, 0) + 1
                marker = f"{list_counters[key]}."
            else:
                marker = "-"
            indent = "  " * block["list"]["level"]
            lines.append(f"[列表 {para_index}] {indent}{marker} {text}{images}")
        else:
            lines.append(f"[段落 {para_index}] {text}{images}")
    return header, lines


def _normalize_replacements(replace, placeholders) -> list[tuple[str, str, bool]]:
    items: list[tuple[str, str, bool]] = []
    if isinstance(placeholders, dict):
        for key, value in placeholders.items():
            if str(key):
                items.append((str(key), str(value), True))
    elif placeholders not in (None, [], ""):
        fail("placeholders 必须是 {占位符: 文本} 对象")
    if isinstance(replace, dict):
        for key, value in replace.items():
            if str(key):
                items.append((str(key), str(value), True))
    elif isinstance(replace, list):
        for index, item in enumerate(replace, 1):
            if isinstance(item, dict):
                old, new = item.get("old"), item.get("new", "")
                replace_all = item.get("all", item.get("replace_all", True))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                old, new, replace_all = item[0], item[1], True
            else:
                fail(f"第 {index} 条替换应为 {{old, new, all}} 或 [old, new]")
            if old is None or str(old) == "":
                fail(f"第 {index} 条替换的 old 不能为空")
            if not isinstance(new, (str, int, float, bool)):
                fail(f"第 {index} 条替换的 new 必须是文本")
            items.append((str(old), str(new), bool(replace_all)))
    elif replace not in (None, "", []):
        fail("replace 必须是数组或 {旧文本: 新文本} 对象")
    return items


def _apply_text_ops(root, items) -> int:
    total = 0
    paragraphs = [node for node in root.iter() if node.tag == W + "p"]
    for old, new, replace_all in items:
        count = 0
        for paragraph in paragraphs:
            elems = [node for node in paragraph.iter() if node.tag == W + "t"]
            hit = _replace_text_elements(elems, old, new, replace_all)
            if hit:
                count += hit
                if not replace_all:
                    break
        total += count
    return total


def _replace_text_elements(elems, old, new, replace_all):
    from core.office_ooxml import replace_in_text_elements
    return replace_in_text_elements(elems, old, new, replace_all)


def _cell_by_ref(ref: str):
    match = re.fullmatch(r"\s*([A-Za-z]+)\s*(\d+)\s*", ref or "")
    if not match:
        fail(f"单元格引用无效：{ref!r}", "示例：B2")
    column = 0
    for char in match.group(1).upper():
        column = column * 26 + (ord(char) - 64)
    return int(match.group(2)), column


def _set_cell_text(cell, text: str) -> None:
    paragraphs = cell.findall(W + "p")
    if not paragraphs:
        paragraph = _w("p", cell)
        paragraphs = [paragraph]
    first = paragraphs[0]
    for extra in paragraphs[1:]:
        cell.remove(extra)
    clean = str(text).replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
    elems = [node for node in first.iter() if node.tag == W + "t"]
    if not elems:
        run = first.find(W + "r")
        if run is None:
            run = _w("r", first)
        node = _w("t", run)
        elems = [node]
    elems[0].text = xml_safe_text(clean)
    if clean != clean.strip():
        elems[0].set(XML_SPACE, "preserve")
    for extra in elems[1:]:
        extra.text = ""
    for node in first.iter():
        if node.tag == W + "t" and node is not elems[0]:
            node.text = ""


def edit_docx(source, dest, *, replace=None, placeholders=None, tables=None,
              include_headers: bool = False) -> dict:
    """编辑已有 DOCX：跨 run 文本/占位符替换、表格单元格改写；其余部件原样保留。"""
    parts = read_package(source)
    document_data = parts.get("word/document.xml")
    if document_data is None:
        fail("不是有效的 DOCX：缺少 word/document.xml")
    document = xml_parse(document_data, "word/document.xml")
    if MC_IGNORABLE in document.attrib:
        del document.attrib[MC_IGNORABLE]
    items = _normalize_replacements(replace, placeholders)
    replaced = 0
    if items:
        replaced += _apply_text_ops(document, items)
    cells_changed = 0
    if tables is not None:
        if not isinstance(tables, list):
            fail("tables 必须是数组", "每项形如 {\"table\":1,\"row\":2,\"col\":1,\"text\":\"...\"}")
        body = document.find(W + "body")
        if body is None:
            fail("DOCX 缺少 w:body")
        table_nodes = [node for kind, node in _iter_body(body) if kind == "tbl"]
        for index, item in enumerate(tables, 1):
            if not isinstance(item, dict):
                fail(f"第 {index} 条表格编辑必须是对象")
            try:
                table_no = int(item.get("table") or 1)
            except (TypeError, ValueError):
                fail(f"第 {index} 条表格编辑的 table 必须是整数")
            if table_no < 1 or table_no > len(table_nodes):
                fail(f"第 {index} 条表格编辑：表格序号 {table_no} 不存在（共 {len(table_nodes)} 个表格）")
            if item.get("cell") is not None:
                row_no, col_no = _cell_by_ref(str(item.get("cell")))
            else:
                try:
                    row_no = int(item.get("row"))
                    col_no = int(item.get("col"))
                except (TypeError, ValueError):
                    fail(f"第 {index} 条表格编辑需要 row/col 或 cell 引用")
            rows = table_nodes[table_no - 1].findall(W + "tr")
            if row_no < 1 or row_no > len(rows):
                fail(f"第 {index} 条表格编辑：行号 {row_no} 不存在（该表共 {len(rows)} 行）")
            cells = rows[row_no - 1].findall(W + "tc")
            if col_no < 1 or col_no > len(cells):
                fail(f"第 {index} 条表格编辑：列号 {col_no} 不存在（该行共 {len(cells)} 列）")
            text = item.get("text", "")
            if text is not None and not isinstance(text, (str, int, float, bool)):
                fail(f"第 {index} 条表格编辑的 text 必须是文本")
            _set_cell_text(cells[col_no - 1], "" if text is None else str(text))
            cells_changed += 1
    if items and include_headers:
        for name in [n for n in parts if re.fullmatch(r"word/(header|footer)\d*\.xml", n)]:
            root = xml_parse(parts[name], name)
            if MC_IGNORABLE in root.attrib:
                del root.attrib[MC_IGNORABLE]
            changed = _apply_text_ops(root, items)
            if changed:
                parts[name] = xml_bytes(root)
    if not items and tables is None:
        fail("没有提供编辑操作", "提供 replace/placeholders 或 tables")
    parts["word/document.xml"] = xml_bytes(document)
    written = write_package(dest, parts)
    return {"replaced": replaced, "cells": cells_changed, "written": written, "dest": str(dest)}


__all__ = ["build_docx", "edit_docx", "read_docx"]
