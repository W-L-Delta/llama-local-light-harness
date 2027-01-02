# -*- coding: utf-8 -*-
"""XLSX 生成：StyleBook、工作表 XML 构造与最小工作簿打包（仅标准库）。"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET

from core.office_content import csv_value, parse_csv_text
from core.office_ooxml import (
    CT_APP,
    CT_CORE,
    CT_NS,
    OFFICE_REL,
    REL_APP,
    REL_CORE,
    REL_OFFICE_DOCUMENT,
    ensure_default_ct,
    ensure_override_ct,
    rels_bytes,
    save_content_types,
    xml_bytes,
    xml_safe_text,
)
from core.office_util import fail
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
    _BUILTIN_FMTS,
    _HEX_RE,
    cell_ref,
    parse_range_ref,
    parse_ref,
)

def _fmt_number(value) -> str:
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return repr(number)


def _argb(color: str) -> str:
    text = str(color).strip()
    if text.startswith("#"):
        text = text[1:]
    if not _HEX_RE.match(text):
        fail(f"颜色值无效：{color!r}", "用 6 位或 8 位十六进制，例如 FF0000 或 FFFF0000")
    return ("FF" + text).upper() if len(text) == 6 else text.upper()


def normalize_style(spec) -> dict:
    if not isinstance(spec, dict):
        fail("样式必须是对象")
    props: dict = {}
    for key in ("bold", "italic", "wrap", "border"):
        if key in spec:
            props[key] = bool(spec[key])
    for key in ("size", "font_size"):
        if key in spec and spec[key] is not None:
            try:
                size = float(spec[key])
            except (TypeError, ValueError):
                fail(f"字号无效：{spec[key]!r}")
            if size < 1 or size > 409:
                fail("字号必须在 1..409 之间")
            props["size"] = size
    for key, out in (("color", "color"), ("font_color", "color"),
                     ("fill", "fill"), ("background", "fill")):
        if key in spec and spec[key] not in (None, ""):
            props[out] = _argb(spec[key])
    for key, out in (("align", "align"), ("h_align", "align")):
        if key in spec and spec[key]:
            align = str(spec[key]).lower()
            if align not in ("left", "center", "right", "justify"):
                fail(f"水平对齐无效：{spec[key]!r}", "可用：left / center / right / justify")
            props[out] = align
    for key, out in (("valign", "valign"), ("v_align", "valign")):
        if key in spec and spec[key]:
            valign = str(spec[key]).lower()
            if valign not in ("top", "center", "bottom"):
                fail(f"垂直对齐无效：{spec[key]!r}", "可用：top / center / bottom")
            props[out] = valign
    fmt = spec.get("number_format", spec.get("format"))
    if fmt not in (None, ""):
        text = str(fmt)
        if len(text) > 64:
            fail("number_format 过长（上限 64 字符）")
        props["number_format"] = text
    return props


class StyleBook:
    """按需累积 font/fill/border/numFmt，并生成合法的 styles.xml。"""

    def __init__(self):
        self.fonts = [{"name": "Calibri", "size": 11}]
        self._font_ids = {("Calibri", 11.0, False, False, ""): 0}
        self.fills: list[str | None] = [None, "gray125"]
        self._fill_ids: dict[str, int] = {}
        self.borders = [False, True]
        self.numfmts: list[tuple[int, str]] = []
        self._numfmt_ids: dict[str, int] = {}
        self._next_fmt = 164
        self.xfs: list[tuple] = [("default",)]
        self._xf_ids: dict[tuple, int] = {("default",): 0}

    def font_id(self, props: dict) -> int:
        name = str(props.get("name") or "Calibri")
        key = (name, float(props.get("size", 11)), bool(props.get("bold")), bool(props.get("italic")),
               str(props.get("color") or ""))
        if key in self._font_ids:
            return self._font_ids[key]
        index = len(self.fonts)
        self.fonts.append({"name": name, "size": key[1], "bold": key[2], "italic": key[3],
                           "color": key[4]})
        self._font_ids[key] = index
        return index

    def fill_id(self, color: str | None) -> int:
        if not color:
            return 0
        if color in self._fill_ids:
            return self._fill_ids[color]
        index = len(self.fills)
        self.fills.append(color)
        self._fill_ids[color] = index
        return index

    def numfmt_id(self, fmt: str | None) -> int:
        if not fmt or fmt == "General":
            return 0
        if fmt in _BUILTIN_FMTS:
            return _BUILTIN_FMTS[fmt]
        if fmt in self._numfmt_ids:
            return self._numfmt_ids[fmt]
        index = self._next_fmt
        self._next_fmt += 1
        self.numfmts.append((index, fmt))
        self._numfmt_ids[fmt] = index
        return index

    def xf(self, props: dict) -> int:
        font = self.font_id(props)
        fill = self.fill_id(props.get("fill"))
        border = 1 if props.get("border") else 0
        numfmt = self.numfmt_id(props.get("number_format"))
        align = props.get("align") or ""
        valign = props.get("valign") or ""
        wrap = bool(props.get("wrap"))
        key = (font, fill, border, numfmt, align, valign, wrap)
        if key in self._xf_ids:
            return self._xf_ids[key]
        index = len(self.xfs)
        self.xfs.append(key)
        self._xf_ids[key] = index
        return index

    def xml(self) -> bytes:
        root = ET.Element(S + "styleSheet")
        if self.numfmts:
            node = ET.SubElement(root, S + "numFmts", {"count": str(len(self.numfmts))})
            for fmt_id, code in self.numfmts:
                ET.SubElement(node, S + "numFmt", {"numFmtId": str(fmt_id),
                                                   "formatCode": xml_safe_text(code)})
        fonts = ET.SubElement(root, S + "fonts", {"count": str(len(self.fonts))})
        for font in self.fonts:
            node = ET.SubElement(fonts, S + "font")
            if font.get("bold"):
                ET.SubElement(node, S + "b")
            if font.get("italic"):
                ET.SubElement(node, S + "i")
            ET.SubElement(node, S + "sz", {"val": _fmt_number(font.get("size", 11))})
            if font.get("color"):
                ET.SubElement(node, S + "color", {"rgb": font["color"]})
            ET.SubElement(node, S + "name", {"val": xml_safe_text(font.get("name") or "Calibri")})
            ET.SubElement(node, S + "family", {"val": "2"})
        fills = ET.SubElement(root, S + "fills", {"count": str(len(self.fills))})
        fill0 = ET.SubElement(fills, S + "fill")
        ET.SubElement(fill0, S + "patternFill", {"patternType": "none"})
        fill1 = ET.SubElement(fills, S + "fill")
        ET.SubElement(fill1, S + "patternFill", {"patternType": "gray125"})
        for color in self.fills[2:]:
            node = ET.SubElement(fills, S + "fill")
            pattern = ET.SubElement(node, S + "patternFill", {"patternType": "solid"})
            ET.SubElement(pattern, S + "fgColor", {"rgb": color})
            ET.SubElement(pattern, S + "bgColor", {"indexed": "64"})
        borders = ET.SubElement(root, S + "borders", {"count": str(len(self.borders))})
        for thin in self.borders:
            node = ET.SubElement(borders, S + "border")
            for side in ("left", "right", "top", "bottom", "diagonal"):
                if thin and side != "diagonal":
                    el = ET.SubElement(node, S + side, {"style": "thin"})
                    ET.SubElement(el, S + "color", {"indexed": "64"})
                else:
                    ET.SubElement(node, S + side)
        style_xfs = ET.SubElement(root, S + "cellStyleXfs", {"count": "1"})
        ET.SubElement(style_xfs, S + "xf", {"numFmtId": "0", "fontId": "0",
                                            "fillId": "0", "borderId": "0"})
        xfs = ET.SubElement(root, S + "cellXfs", {"count": str(len(self.xfs))})
        for key in self.xfs:
            attrs = {}
            if key == ("default",):
                attrs = {"numFmtId": "0", "fontId": "0", "fillId": "0",
                         "borderId": "0", "xfId": "0"}
                ET.SubElement(xfs, S + "xf", attrs)
                continue
            font, fill, border, numfmt, align, valign, wrap = key
            attrs = {"numFmtId": str(numfmt), "fontId": str(font), "fillId": str(fill),
                     "borderId": str(border), "xfId": "0"}
            if font:
                attrs["applyFont"] = "1"
            if fill:
                attrs["applyFill"] = "1"
            if border:
                attrs["applyBorder"] = "1"
            if numfmt:
                attrs["applyNumberFormat"] = "1"
            xf = ET.SubElement(xfs, S + "xf", attrs)
            if align or valign or wrap:
                xf.set("applyAlignment", "1")
                al = {"horizontal": align} if align else {}
                if valign:
                    al["vertical"] = valign
                if wrap:
                    al["wrapText"] = "1"
                ET.SubElement(xf, S + "alignment", al)
        styles = ET.SubElement(root, S + "cellStyles", {"count": "1"})
        ET.SubElement(styles, S + "cellStyle", {"name": "Normal", "xfId": "0",
                                                "builtinId": "0"})
        ET.SubElement(root, S + "dxfs", {"count": "0"})
        ET.SubElement(root, S + "tableStyles", {"count": "0",
                                                "defaultTableStyle": "TableStyleMedium2",
                                                "defaultPivotStyle": "PivotStyleLight16"})
        return xml_bytes(root, default_ns=S_NS)


def _set_cell_value(cell, value) -> None:
    """清空单元格内容并按值类型写入；保留 cell 的 r/s 属性。"""
    for child in list(cell):
        cell.remove(child)
    if "t" in cell.attrib:
        del cell.attrib["t"]
    cached = None
    has_cached = False
    if isinstance(value, dict):
        if "formula" in value:
            formula = str(value.get("formula") or "").lstrip("=")
            if not formula:
                fail("公式为空")
            node = ET.SubElement(cell, S + "f")
            node.text = xml_safe_text(formula)
            cached = value.get("value")
            has_cached = "value" in value
            if has_cached:
                _write_cached(cell, cached)
            return
        if "value" in value:
            value = value["value"]
            if isinstance(value, dict):
                fail("单元格值不能嵌套对象")
        else:
            fail("单元格对象需要 formula 或 value")
    if isinstance(value, bool):
        cell.set("t", "b")
        ET.SubElement(cell, S + "v").text = "1" if value else "0"
        return
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            fail("单元格数值必须是有限数（不能是 NaN/Infinity）")
        ET.SubElement(cell, S + "v").text = repr(value)
        return
    if isinstance(value, str):
        if value.startswith("=") and len(value) > 1:
            node = ET.SubElement(cell, S + "f")
            node.text = xml_safe_text(value[1:])
            return
        cell.set("t", "inlineStr")
        is_el = ET.SubElement(cell, S + "is")
        text_el = ET.SubElement(is_el, S + "t")
        clean = xml_safe_text(value)
        text_el.text = clean
        if clean != clean.strip():
            text_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        return
    if value is None:
        return
    fail(f"不支持的单元格值类型：{type(value).__name__}")


def _write_cached(cell, value) -> None:
    if value is None:
        return
    if isinstance(value, bool):
        cell.set("t", "b")
        ET.SubElement(cell, S + "v").text = "1" if value else "0"
    elif isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            fail("公式缓存值必须是有限数")
        ET.SubElement(cell, S + "v").text = repr(value)
    elif isinstance(value, str):
        cell.set("t", "str")
        ET.SubElement(cell, S + "v").text = xml_safe_text(value)
    else:
        fail("公式缓存值只支持数字/文本/布尔")


def _normalize_sheet_name(name, used: set[str]) -> str:
    value = str(name or "").strip()
    if not value or len(value) > 31:
        fail(f"工作表名无效：{name!r}", "工作表名 1..31 个字符")
    if re.search(r"[\\/*?:\[\]]", value) or value.startswith("'") or value.endswith("'"):
        fail(f"工作表名含有不允许的字符：{name!r}", "不能包含 \\ / * ? : [ ]，首尾不能是单引号")
    if value.lower() in used:
        fail(f"工作表名重复：{value!r}", "每个工作表名必须唯一（不区分大小写）")
    used.add(value.lower())
    return value


def _sheet_rows(sheet_def: dict) -> dict[int, dict[int, object]]:
    cells: dict[int, dict[int, object]] = {}
    rows = sheet_def.get("rows")
    if rows is not None:
        if not isinstance(rows, list):
            fail("sheet.rows 必须是二维数组")
        if len(rows) > MAX_ROWS:
            fail(f"行数过多（{len(rows)}，上限 {MAX_ROWS}）")
        for row_index, row in enumerate(rows, 1):
            if not isinstance(row, list):
                fail(f"第 {row_index} 行必须是数组")
            if len(row) > MAX_COLS:
                fail(f"第 {row_index} 行列数过多（上限 {MAX_COLS}）")
            for col_index, value in enumerate(row, 1):
                if value is None or value == "":
                    continue
                cells.setdefault(row_index, {})[col_index] = value
    csv_text = sheet_def.get("csv")
    if csv_text is not None:
        if sheet_def.get("rows") is not None:
            fail("同一工作表不能同时提供 rows 与 csv")
        parsed = parse_csv_text(str(csv_text))
        if len(parsed) > MAX_ROWS:
            fail(f"CSV 行数过多（上限 {MAX_ROWS}）")
        for row_index, row in enumerate(parsed, 1):
            for col_index, raw in enumerate(row, 1):
                value = csv_value(raw)
                if value is None:
                    continue
                cells.setdefault(row_index, {})[col_index] = value
    named = sheet_def.get("cells")
    if named is not None:
        items = []
        if isinstance(named, dict):
            items = list(named.items())
        elif isinstance(named, list):
            for item in named:
                if not isinstance(item, dict) or not item.get("ref"):
                    fail("sheet.cells 数组项需要 ref 与 value")
                items.append((item["ref"], item.get("value")))
        else:
            fail("sheet.cells 必须是 {ref: value} 或 [{ref, value}]")
        for ref, value in items:
            row, col = parse_ref(str(ref))
            if value is None or value == "":
                continue
            cells.setdefault(row, {})[col] = value
    if sum(len(cols) for cols in cells.values()) > MAX_CELLS:
        fail(f"单元格总数过多（上限 {MAX_CELLS}）")
    return cells


def _style_ranges(styles) -> list[tuple]:
    """styles: [{range, bold,...}] 或 {range: {bold:...}} → [(r1,c1,r2,c2,props)]。"""
    out = []
    if styles is None:
        return out
    if isinstance(styles, dict):
        items = [dict(props or {}, range=rng) if isinstance(props, dict) else None
                 for rng, props in styles.items()]
    elif isinstance(styles, list):
        items = styles
    else:
        fail("sheet.styles 必须是数组或 {范围: 样式} 对象")
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            fail(f"第 {index} 条样式无效")
        rng = item.get("range") or item.get("ref")
        if not rng:
            fail(f"第 {index} 条样式缺少 range")
        r1, c1, r2, c2 = parse_range_ref(str(rng))
        out.append((r1, c1, r2, c2, normalize_style(item)))
    return out


def _build_sheet_xml(cells, *, header: bool, styles, widths, book: StyleBook | None,
                     header_xf: int | None = None) -> bytes:
    root = ET.Element(S + "worksheet")
    max_row = max(cells, default=0)
    max_col = max((max(cols) for cols in cells.values()), default=0)
    dimension = "A1" if not max_row else f"A1:{cell_ref(max_row, max_col)}"
    ET.SubElement(root, S + "dimension", {"ref": dimension})
    views = ET.SubElement(root, S + "sheetViews")
    ET.SubElement(views, S + "sheetView", {"workbookViewId": "0"})
    ET.SubElement(root, S + "sheetFormatPr", {"defaultRowHeight": "15"})
    if widths:
        if not isinstance(widths, list):
            fail("sheet.widths 必须是数组")
        if len(widths) > MAX_COLS:
            fail("列宽条目过多")
        cols_el = ET.SubElement(root, S + "cols")
        for index, raw in enumerate(widths, 1):
            width = raw.get("width") if isinstance(raw, dict) else raw
            try:
                width = float(width)
            except (TypeError, ValueError):
                fail(f"第 {index} 列宽度无效")
            if width <= 0 or width > 255:
                fail(f"第 {index} 列宽度超出范围（0..255）")
            ET.SubElement(cols_el, S + "col", {
                "min": str(index), "max": str(index), "width": _fmt_number(width),
                "customWidth": "1"})
    data = ET.SubElement(root, S + "sheetData")
    style_ranges = _style_ranges(styles)
    for row_index in sorted(cells):
        row_el = ET.SubElement(data, S + "row", {"r": str(row_index)})
        for col_index in sorted(cells[row_index]):
            value = cells[row_index][col_index]
            if value is None:
                continue
            ref = cell_ref(row_index, col_index)
            cell = ET.SubElement(row_el, S + "c", {"r": ref})
            _set_cell_value(cell, value)
            props: dict = {}
            if header and row_index == 1:
                props.update({"bold": True, "fill": "D9E1F2"})
            for r1, c1, r2, c2, style in style_ranges:
                if r1 <= row_index <= r2 and c1 <= col_index <= c2:
                    props.update(style)
            xf = 0
            if props:
                xf = book.xf(props) if book is not None else (header_xf or 0)
            if xf:
                cell.set("s", str(xf))
    margins = ET.SubElement(root, S + "pageMargins", {
        "left": "0.7", "right": "0.7", "top": "0.75", "bottom": "0.75",
        "header": "0.3", "footer": "0.3"})
    _ = margins
    return xml_bytes(root, default_ns=S_NS)


def _content_types(sheets_count: int) -> bytes:
    root = ET.Element("{" + CT_NS + "}Types")
    ensure_default_ct(root, "rels", "application/vnd.openxmlformats-package.relationships+xml")
    ensure_default_ct(root, "xml", "application/xml")
    ensure_override_ct(root, "/xl/workbook.xml", CT_WORKBOOK)
    for index in range(1, sheets_count + 1):
        ensure_override_ct(root, f"/xl/worksheets/sheet{index}.xml", CT_WORKSHEET)
    ensure_override_ct(root, "/xl/styles.xml", CT_STYLES)
    ensure_override_ct(root, "/docProps/core.xml", CT_CORE)
    ensure_override_ct(root, "/docProps/app.xml", CT_APP)
    return save_content_types(root)


def _core_xml(title: str) -> bytes:
    cp = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
    dc = "http://purl.org/dc/elements/1.1/"
    dcterms = "http://purl.org/dc/terms/"
    xsi = "http://www.w3.org/2001/XMLSchema-instance"
    root = ET.Element("{" + cp + "}coreProperties")
    ET.SubElement(root, "{" + dc + "}title").text = xml_safe_text(title or "")
    ET.SubElement(root, "{" + dc + "}creator").text = "TLH"
    created = ET.SubElement(root, "{" + dcterms + "}created", {"{" + xsi + "}type": "dcterms:W3CDTF"})
    created.text = "2020-01-01T00:00:00Z"
    return xml_bytes(root, default_ns=cp)


def _app_xml() -> bytes:
    ns = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
    root = ET.Element("{" + ns + "}Properties")
    ET.SubElement(root, "{" + ns + "}Application").text = "TLH"
    return xml_bytes(root, default_ns=ns)


def build_xlsx(sheets, *, title: str = "", csv_text: str | None = None,
               csv_name: str | None = None) -> dict[str, bytes]:
    """从工作表定义列表构建 XLSX；csv_text 作为唯一工作表，或每个表用 csv 字段。"""
    if sheets is None and csv_text is not None:
        sheets = [{"name": csv_name or "Sheet1", "csv": csv_text}]
    if isinstance(sheets, dict):
        converted = []
        for sheet_name, value in sheets.items():
            if isinstance(value, dict):
                converted.append(dict(value, name=value.get("name") or sheet_name))
            elif isinstance(value, list):
                converted.append({"name": sheet_name, "rows": value})
            else:
                fail(f"工作表 {sheet_name!r} 的值必须是 rows 数组或工作表对象")
        sheets = converted
    if not isinstance(sheets, list) or not sheets:
        fail("sheets 必须是非空数组", "例如 [{\"name\":\"Sheet1\",\"rows\":[[\"名称\",\"数值\"],[\"苹果\",10]]}]")
    if len(sheets) > MAX_SHEETS:
        fail(f"工作表过多（{len(sheets)}，上限 {MAX_SHEETS}）")
    used: set[str] = set()
    book = StyleBook()
    parts: dict[str, bytes] = {}
    rel_items = []
    sheet_names = []
    for index, sheet in enumerate(sheets, 1):
        if not isinstance(sheet, dict):
            fail(f"第 {index} 个工作表定义必须是对象")
        name = _normalize_sheet_name(sheet.get("name") or f"Sheet{index}", used)
        cells = _sheet_rows(sheet)
        header = bool(sheet.get("header"))
        styles = sheet.get("styles")
        widths = sheet.get("widths", sheet.get("columns"))
        if sheet.get("charts") or sheet.get("chart"):
            fail("当前实现不支持图表（chart）写入", "先用数据表生成，图表可在 Excel 中手动插入")
        parts[f"xl/worksheets/sheet{index}.xml"] = _build_sheet_xml(
            cells, header=header, styles=styles, widths=widths, book=book)
        rel_items.append((f"rId{index}", REL_WORKSHEET, f"worksheets/sheet{index}.xml"))
        sheet_names.append(name)
    style_rid = f"rId{len(rel_items) + 1}"
    rel_items.append((style_rid, REL_STYLES, "styles.xml"))
    workbook = ET.Element(S + "workbook")
    ET.SubElement(workbook, S + "bookViews")
    ET.SubElement(workbook[-1], S + "workbookView", {"xWindow": "0", "yWindow": "0",
                                                     "windowWidth": "24000", "windowHeight": "12000"})
    sheets_el = ET.SubElement(workbook, S + "sheets")
    for index, name in enumerate(sheet_names, 1):
        ET.SubElement(sheets_el, S + "sheet", {"name": xml_safe_text(name),
                                               "sheetId": str(index), R + "id": f"rId{index}"})
    ET.SubElement(workbook, S + "calcPr", {"calcId": "191029", "fullCalcOnLoad": "1"})
    parts["xl/workbook.xml"] = xml_bytes(workbook, default_ns=S_NS)
    parts["xl/_rels/workbook.xml.rels"] = rels_bytes(rel_items)
    parts["xl/styles.xml"] = book.xml()
    parts["[Content_Types].xml"] = _content_types(len(sheet_names))
    parts["_rels/.rels"] = rels_bytes([
        ("rId1", REL_OFFICE_DOCUMENT, "xl/workbook.xml"),
        ("rId2", REL_CORE, "docProps/core.xml"),
        ("rId3", REL_APP, "docProps/app.xml"),
    ])
    parts["docProps/core.xml"] = _core_xml(title)
    parts["docProps/app.xml"] = _app_xml()
    return parts



__all__ = ["StyleBook", "build_xlsx", "normalize_style", "_build_sheet_xml", "_set_cell_value",
           "_sheet_rows", "_normalize_sheet_name"]
