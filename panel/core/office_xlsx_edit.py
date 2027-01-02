# -*- coding: utf-8 -*-
"""编辑已有 XLSX：单元格/公式、行列插入删除、工作表增删改名。

只重写受影响的工作表与 workbook/rels/styles/content-types；其余 zip 部件保留。
行列移动只改单元格存储位置，不自动重写公式里的引用（返回值里会提示）。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from core.office_ooxml import (
    REL_NS,
    ensure_override_ct,
    load_content_types,
    read_package,
    remove_override_ct,
    save_content_types,
    write_package,
    xml_bytes,
    xml_parse,
)
from core.office_util import fail
from core.office_xlsx import (
    CT_WORKSHEET,
    MAX_COLS,
    MAX_ROWS,
    R,
    REL_WORKSHEET,
    S,
    S_NS,
    _build_sheet_xml,
    _normalize_sheet_name,
    _set_cell_value,
    _sheet_rows,
    cell_ref,
    parse_range_ref,
    parse_ref,
    resolve_part,
    workbook_sheets,
)


def _sheet_data(root):
    data = root.find(S + "sheetData")
    if data is None:
        fail("工作表缺少 sheetData，文件可能损坏")
    return data


def _sort_rows(data) -> None:
    rows = list(data.findall(S + "row"))
    ordered = sorted(rows, key=lambda row: int(row.get("r") or 0))
    for row in rows:
        data.remove(row)
    for row in ordered:
        data.append(row)


def _sort_cells(row) -> None:
    cells = list(row.findall(S + "c"))
    def key(cell):
        try:
            return parse_ref(cell.get("r") or "A1")[1]
        except Exception:  # noqa: BLE001
            return 0
    ordered = sorted(cells, key=key)
    for cell in cells:
        row.remove(cell)
    for cell in ordered:
        row.append(cell)


def _get_row(data, row_no: int, create: bool = True):
    for index, row in enumerate(data.findall(S + "row"), 1):
        try:
            current = int(row.get("r") or index)
        except ValueError:
            continue
        if current == row_no:
            return row
    if not create:
        return None
    row = ET.SubElement(data, S + "row", {"r": str(row_no)})
    _sort_rows(data)
    return row


def _get_cell(row, ref: str, create: bool = True):
    upper = ref.upper()
    for cell in row.findall(S + "c"):
        if (cell.get("r") or "").upper() == upper:
            return cell
    if not create:
        return None
    cell = ET.SubElement(row, S + "c", {"r": ref})
    _sort_cells(row)
    return cell


def _cell_row_col(cell):
    try:
        return parse_ref(cell.get("r") or "")
    except Exception:  # noqa: BLE001
        return 0, 0


def _update_dimension(root) -> None:
    pairs = []
    for row in root.iter(S + "row"):
        for cell in row.findall(S + "c"):
            r, c = _cell_row_col(cell)
            if r and c:
                pairs.append((r, c))
    ref = "A1" if not pairs else f"A1:{cell_ref(max(r for r, _ in pairs), max(c for _, c in pairs))}"
    dim = root.find(S + "dimension")
    if dim is None:
        dim = ET.Element(S + "dimension", {"ref": ref})
        index = 0
        for position, child in enumerate(list(root)):
            if child.tag == S + "sheetPr":
                index = position + 1
                break
        root.insert(index, dim)
    else:
        dim.set("ref", ref)


def _map_insert(value: int, start: int, count: int) -> int:
    return value + count if value >= start else value


def _map_delete(value: int, start: int, count: int) -> int:
    if value < start:
        return value
    return max(start - 1, value - count)


def _adjust_merges(root, axis: str, start: int, count: int, delete: bool) -> None:
    merges = root.find(S + "mergeCells")
    if merges is None:
        return
    for merge in list(merges.findall(S + "mergeCell")):
        try:
            r1, c1, r2, c2 = parse_range_ref(merge.get("ref") or "")
        except Exception:  # noqa: BLE001
            continue
        a = r1 if axis == "row" else c1
        b = r2 if axis == "row" else c2
        if delete:
            if a >= start and b < start + count:
                merges.remove(merge)
                continue
            na, nb = _map_delete(a, start, count), _map_delete(b, start, count)
        else:
            na, nb = _map_insert(a, start, count), _map_insert(b, start, count)
        if na < 1 or na > nb:
            merges.remove(merge)
            continue
        if axis == "row":
            r1, r2 = na, nb
        else:
            c1, c2 = na, nb
        merge.set("ref", f"{cell_ref(r1, c1)}:{cell_ref(r2, c2)}")
    if not merges.findall(S + "mergeCell"):
        root.remove(merges)


def _adjust_cols(root, axis: str, start: int, count: int, delete: bool) -> None:
    cols = root.find(S + "cols")
    if cols is None or axis != "col":
        return
    for col in list(cols.findall(S + "col")):
        try:
            mn, mx = int(col.get("min") or 0), int(col.get("max") or 0)
        except ValueError:
            continue
        if delete:
            if mn >= start and mx < start + count:
                cols.remove(col)
                continue
            nmn, nmx = _map_delete(mn, start, count), _map_delete(mx, start, count)
        else:
            nmn, nmx = _map_insert(mn, start, count), _map_insert(mx, start, count)
        if nmn < 1 or nmn > nmx:
            cols.remove(col)
            continue
        col.set("min", str(nmn))
        col.set("max", str(nmx))
    if not cols.findall(S + "col"):
        root.remove(cols)


def _insert_rows(root, start: int, count: int) -> None:
    data = _sheet_data(root)
    for row in data.findall(S + "row"):
        try:
            r = int(row.get("r") or 0)
        except ValueError:
            continue
        if not r:
            continue
        if r >= start:
            r += count
            row.set("r", str(r))
            for cell in row.findall(S + "c"):
                cr, cc = _cell_row_col(cell)
                if cr:
                    cell.set("r", cell_ref(cr + count, cc))
    _sort_rows(data)
    _adjust_merges(root, "row", start, count, False)
    _update_dimension(root)


def _delete_rows(root, start: int, count: int) -> None:
    data = _sheet_data(root)
    for row in list(data.findall(S + "row")):
        try:
            r = int(row.get("r") or 0)
        except ValueError:
            continue
        if not r:
            continue
        if start <= r < start + count:
            data.remove(row)
            continue
        if r >= start + count:
            r -= count
            row.set("r", str(r))
            for cell in row.findall(S + "c"):
                cr, cc = _cell_row_col(cell)
                if cr:
                    cell.set("r", cell_ref(cr - count, cc))
    _sort_rows(data)
    _adjust_merges(root, "row", start, count, True)
    _update_dimension(root)


def _insert_cols(root, start: int, count: int) -> None:
    data = _sheet_data(root)
    for row in data.findall(S + "row"):
        for cell in row.findall(S + "c"):
            cr, cc = _cell_row_col(cell)
            if cc and cc >= start:
                cell.set("r", cell_ref(cr, cc + count))
        _sort_cells(row)
    _adjust_merges(root, "col", start, count, False)
    _adjust_cols(root, "col", start, count, False)
    _update_dimension(root)


def _delete_cols(root, start: int, count: int) -> None:
    data = _sheet_data(root)
    for row in data.findall(S + "row"):
        for cell in list(row.findall(S + "c")):
            cr, cc = _cell_row_col(cell)
            if not cc:
                continue
            if start <= cc < start + count:
                row.remove(cell)
            elif cc >= start + count:
                cell.set("r", cell_ref(cr, cc - count))
        _sort_cells(row)
    _adjust_merges(root, "col", start, count, True)
    _adjust_cols(root, "col", start, count, True)
    _update_dimension(root)


def _resolve_sheet(parts, targets, roots, name):
    if not targets:
        fail("XLSX 没有工作表")
    index = None
    if name not in (None, ""):
        value = str(name).strip()
        index = next((i for i, item in enumerate(targets) if item["name"] == value), None)
        if index is None:
            index = next((i for i, item in enumerate(targets) if item["name"].lower() == value.lower()), None)
        if index is None and value.isdigit() and 1 <= int(value) <= len(targets):
            index = int(value) - 1
        if index is None:
            available = "、".join(item["name"] for item in targets)
            fail(f"工作表不存在：{value!r}（可用：{available}）")
    else:
        index = 0
    target = targets[index]
    root = roots.get(target["path"])
    if root is None:
        data = parts.get(target["path"])
        if data is None:
            fail(f"工作表部件缺失：{target['path']}（{target['name']}）")
        root = xml_parse(data, target["path"])
        roots[target["path"]] = root
    return target, root


def _set_cells(root, item) -> int:
    data = _sheet_data(root)
    if item.get("range") is not None:
        values = item.get("values")
        if not isinstance(values, list):
            fail("range 模式需要 values 二维数组")
        r1, c1, r2, c2 = parse_range_ref(str(item["range"]))
        if len(values) > r2 - r1 + 1:
            fail(f"values 行数超过范围 {item['range']} 的行数")
        pairs = []
        for row_offset, row in enumerate(values):
            if not isinstance(row, list):
                fail("values 的每一行必须是数组")
            if len(row) > c2 - c1 + 1:
                fail(f"values 列数超过范围 {item['range']} 的列数")
            for col_offset, value in enumerate(row):
                pairs.append((r1 + row_offset, c1 + col_offset, value))
    else:
        if not item.get("cell"):
            fail("set_cells 需要 cell+value 或 range+values")
        r, c = parse_ref(str(item["cell"]))
        pairs = [(r, c, item.get("value"))]
    for r, c, value in pairs:
        if r < 1 or c < 1 or r > 1048576 or c > 16384:
            fail(f"单元格超出 Excel 范围：{cell_ref(r, c) if c > 0 else r}")
        row = _get_row(data, r)
        ref = cell_ref(r, c)
        cell = _get_cell(row, ref, False)
        if value is None:
            if cell is not None:
                row.remove(cell)
            continue
        if cell is None:
            cell = _get_cell(row, ref, True)
        _set_cell_value(cell, value)
    _update_dimension(root)
    return len(pairs)


def _header_style_index(parts) -> int:
    data = parts.get("xl/styles.xml")
    if data is None:
        fail("XLSX 缺少 xl/styles.xml，无法写入表头样式")
    root = xml_parse(data, "xl/styles.xml")
    fonts = root.find(S + "fonts")
    xfs = root.find(S + "cellXfs")
    if fonts is None or xfs is None:
        fail("xl/styles.xml 结构不完整，无法追加样式")
    font_nodes = fonts.findall(S + "font")
    bold_index = None
    for index, font in enumerate(font_nodes):
        if font.find(S + "b") is not None:
            bold_index = index
            break
    if bold_index is None:
        font = ET.SubElement(fonts, S + "font")
        ET.SubElement(font, S + "b")
        ET.SubElement(font, S + "sz", {"val": "11"})
        ET.SubElement(font, S + "name", {"val": "Calibri"})
        bold_index = len(font_nodes)
        fonts.set("count", str(len(font_nodes) + 1))
    xf_nodes = xfs.findall(S + "xf")
    for index, xf in enumerate(xf_nodes):
        if (xf.get("fontId") == str(bold_index) and xf.get("fillId") in (None, "0")
                and xf.get("borderId") in (None, "0") and xf.get("numFmtId") in (None, "0")):
            parts["xl/styles.xml"] = xml_bytes(root, default_ns=S_NS)
            return index
    ET.SubElement(xfs, S + "xf", {"numFmtId": "0", "fontId": str(bold_index), "fillId": "0",
                                  "borderId": "0", "xfId": "0", "applyFont": "1"})
    xfs.set("count", str(len(xf_nodes) + 1))
    parts["xl/styles.xml"] = xml_bytes(root, default_ns=S_NS)
    return len(xf_nodes)


def _rels_root(parts):
    data = parts.get("xl/_rels/workbook.xml.rels")
    if data is None:
        root = ET.Element("{" + REL_NS + "}Relationships")
        return root
    return xml_parse(data, "xl/_rels/workbook.xml.rels")


def _max_id(root, attr: str, pattern: str) -> int:
    top = 0
    for node in root:
        match = re.fullmatch(pattern, node.get(attr) or "")
        if match:
            top = max(top, int(match.group(1)))
    return top


def _drop_calc_chain(parts, wb_rels_root, ct_root) -> bool:
    chain = "xl/calcChain.xml"
    if chain not in parts:
        return False
    parts.pop(chain, None)
    for node in list(wb_rels_root):
        if resolve_part("xl", node.get("Target") or "") == chain:
            wb_rels_root.remove(node)
    remove_override_ct(ct_root, "/" + chain)
    return True


def _add_sheet(parts, workbook, wb_rels_root, ct_root, targets, item) -> str:
    used = {entry["name"].lower() for entry in targets}
    name = _normalize_sheet_name(item.get("name") or f"Sheet{len(targets) + 1}", used)
    if item.get("charts") or item.get("chart"):
        fail("当前实现不支持图表（chart）写入")
    spec = dict(item)
    spec["name"] = name
    cells = _sheet_rows(spec)
    header = bool(item.get("header"))
    header_xf = _header_style_index(parts) if header else None
    xml = _build_sheet_xml(cells, header=header, styles=None,
                           widths=item.get("widths", item.get("columns")), book=None,
                           header_xf=header_xf)
    indices = [int(match.group(1)) for path in parts
               for match in [re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", path)] if match]
    number = max(indices, default=0) + 1
    path = f"xl/worksheets/sheet{number}.xml"
    parts[path] = xml
    rid_pattern = r"rId(\d+)"
    rid = f"rId{_max_id(wb_rels_root, 'Id', rid_pattern) + 1}"
    ET.SubElement(wb_rels_root, "{" + REL_NS + "}Relationship", {
        "Id": rid, "Type": REL_WORKSHEET, "Target": f"worksheets/sheet{number}.xml"})
    sheets = workbook.find(S + "sheets")
    if sheets is None:
        fail("xl/workbook.xml 缺少 sheets")
    sheet_id = _max_id(sheets, "sheetId", r"(\d+)") + 1
    ET.SubElement(sheets, S + "sheet", {"name": name, "sheetId": str(sheet_id), R + "id": rid})
    ensure_override_ct(ct_root, "/" + path, CT_WORKSHEET)
    targets.append({"name": name, "rid": rid, "path": path, "sheet_id": str(sheet_id)})
    return name


def _delete_sheet(parts, workbook, wb_rels_root, ct_root, targets, roots, target) -> None:
    if len(targets) <= 1:
        fail("至少保留一个工作表，不能删除最后一个")
    sheets = workbook.find(S + "sheets")
    for node in list(sheets.findall(S + "sheet")):
        if (node.get("name") or "") == target["name"]:
            sheets.remove(node)
            break
    for node in list(wb_rels_root):
        if (node.get("Id") or "") == target["rid"]:
            wb_rels_root.remove(node)
    parts.pop(target["path"], None)
    directory, filename = target["path"].rsplit("/", 1)
    parts.pop(f"{directory}/_rels/{filename}.rels", None)
    remove_override_ct(ct_root, "/" + target["path"])
    roots.pop(target["path"], None)
    targets.remove(target)
    _drop_calc_chain(parts, wb_rels_root, ct_root)


def _rename_sheet(workbook, targets, target, new_name) -> None:
    used = {entry["name"].lower() for entry in targets if entry is not target}
    name = _normalize_sheet_name(new_name, used)
    old_name = target["name"]
    sheets = workbook.find(S + "sheets")
    for node in sheets.findall(S + "sheet"):
        if (node.get("name") or "") == old_name:
            node.set("name", name)
            break
    target["name"] = name


def edit_xlsx(source, dest, operations) -> dict:
    """按操作列表编辑已有 XLSX，写回 dest（可与 source 相同）；返回摘要。"""
    if not isinstance(operations, list) or not operations:
        fail("没有提供编辑操作", "operations 形如 [{\"op\":\"set_cells\",\"sheet\":\"Sheet1\",\"cell\":\"A1\",\"value\":1}]")
    parts = read_package(source)
    targets = workbook_sheets(parts)
    if not targets:
        fail("XLSX 没有工作表")
    workbook = xml_parse(parts["xl/workbook.xml"], "xl/workbook.xml")
    wb_rels_root = _rels_root(parts)
    ct_root = load_content_types(parts)
    roots: dict[str, object] = {}
    modified: set[str] = set()
    warnings: list[str] = []
    structural = False
    workbook_changed = False
    if _drop_calc_chain(parts, wb_rels_root, ct_root):
        workbook_changed = True
    for index, item in enumerate(operations, 1):
        if not isinstance(item, dict):
            fail(f"第 {index} 条操作必须是对象")
        op = str(item.get("op") or item.get("action") or "").strip().lower()
        if op in ("set", "set_cell", "set_cells"):
            target, root = _resolve_sheet(parts, targets, roots, item.get("sheet"))
            _set_cells(root, item)
            modified.add(target["path"])
        elif op in ("insert_rows", "insert_row", "delete_rows", "delete_row",
                    "insert_cols", "insert_col", "delete_cols", "delete_col"):
            target, root = _resolve_sheet(parts, targets, roots, item.get("sheet"))
            key = "row" if "row" in op else "col"
            raw_start = item.get(key if key == "row" else "col", item.get(key))
            raw_count = item.get("count", 1)
            try:
                start, count = int(raw_start), int(raw_count)
            except (TypeError, ValueError):
                fail(f"第 {index} 条操作：{key} 与 count 必须是整数")
            if start < 1 or count < 1 or count > 100000:
                fail(f"第 {index} 条操作：{key} 必须 ≥1，count 在 1..100000")
            if key == "row":
                if op.startswith("insert"):
                    _insert_rows(root, start, count)
                else:
                    _delete_rows(root, start, count)
            else:
                if op.startswith("insert"):
                    _insert_cols(root, start, count)
                else:
                    _delete_cols(root, start, count)
            modified.add(target["path"])
            structural = True
        elif op == "add_sheet":
            _add_sheet(parts, workbook, wb_rels_root, ct_root, targets, item)
            workbook_changed = True
        elif op == "delete_sheet":
            target, _root = _resolve_sheet(parts, targets, roots, item.get("sheet") or item.get("name"))
            _delete_sheet(parts, workbook, wb_rels_root, ct_root, targets, roots, target)
            workbook_changed = True
        elif op == "rename_sheet":
            old_name = item.get("old") or item.get("sheet")
            target, _root = _resolve_sheet(parts, targets, roots, old_name)
            new_name = item.get("new") or item.get("name")
            if not new_name:
                fail(f"第 {index} 条操作：rename_sheet 需要 new")
            _rename_sheet(workbook, targets, target, new_name)
            workbook_changed = True
        else:
            fail(f"第 {index} 条操作不支持：{op or '（空）'}",
                 "可用：set_cells / insert_rows / delete_rows / insert_cols / delete_cols / "
                 "add_sheet / delete_sheet / rename_sheet")
    for path in modified:
        parts[path] = xml_bytes(roots[path], default_ns=S_NS)
    calc = workbook.find(S + "calcPr")
    if calc is None:
        calc = ET.SubElement(workbook, S + "calcPr")
    calc.set("fullCalcOnLoad", "1")
    if calc.get("calcId") is None:
        calc.set("calcId", "191029")
    parts["xl/workbook.xml"] = xml_bytes(workbook, default_ns=S_NS)
    if workbook_changed:
        parts["xl/_rels/workbook.xml.rels"] = xml_bytes(wb_rels_root, default_ns=REL_NS)
        parts["[Content_Types].xml"] = save_content_types(ct_root)
    if structural:
        warnings.append("插入/删除行列只移动单元格存储位置，公式里的单元格引用不会自动改写；请检查并修正相关公式")
    written = write_package(dest, parts)
    return {"operations": len(operations), "written": written, "dest": str(dest),
            "warnings": warnings}


__all__ = ["edit_xlsx"]
