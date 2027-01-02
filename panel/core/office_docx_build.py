# -*- coding: utf-8 -*-
"""DOCX 读写：用标准库 zipfile + XML 生成/读取/编辑 WordprocessingML。

生成最小合法包（document/styles/numbering/图片/关系/内容类型）；编辑只重写
word/document.xml（可选页眉页脚），其余部件原样保留。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from core.office_content import normalize_blocks
from core.office_ooxml import (
    CT_APP,
    CT_CORE,
    CT_NS,
    NS,
    OFFICE_REL,
    REL_APP,
    REL_CORE,
    REL_OFFICE_DOCUMENT,
    XML_SPACE,
    ensure_default_ct,
    ensure_override_ct,
    parse_rels,
    qname,
    read_package,
    rels_bytes,
    save_content_types,
    text_of_paragraph,
    write_package,
    xml_bytes,
    xml_parse,
    xml_safe_text,
)
from core.office_util import OfficeError, fail, image_info

W_NS = NS["w"]
W = "{" + W_NS + "}"
R = "{" + NS["r"] + "}"
A = "{" + NS["a"] + "}"
WP = "{" + NS["wp"] + "}"
PIC = "{" + NS["pic"] + "}"
MC_IGNORABLE = "{" + NS["mc"] + "}Ignorable"
REL_IMAGE = OFFICE_REL + "/image"
REL_STYLES = OFFICE_REL + "/styles"
REL_NUMBERING = OFFICE_REL + "/numbering"
CT_DOCUMENT = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
CT_STYLES = "application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"
CT_NUMBERING = "application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"
PAGE_WIDTH_TWIPS = 11906
CONTENT_WIDTH_TWIPS = 9026
MAX_EMU_W = 5303520
MAX_EMU_H = 6480000


def _wa(**attrs) -> dict:
    return {W + key: str(value) for key, value in attrs.items()}


def _w(tag: str, parent=None, **attrs):
    if parent is None:
        return ET.Element(W + tag, _wa(**attrs))
    return ET.SubElement(parent, W + tag, _wa(**attrs))


def _add_runs(paragraph, text, *, bold: bool = False, code: bool = False) -> None:
    lines = str(text).split("\n")
    for index, line in enumerate(lines):
        run = _w("r", paragraph)
        if bold or code:
            rpr = _w("rPr", run)
            if code:
                _w("rFonts", rpr, ascii="Consolas", hAnsi="Consolas")
            if bold:
                _w("b", rpr)
        if index > 0:
            _w("br", run)
        if line:
            node = _w("t", run)
            node.text = xml_safe_text(line)
            if line != line.strip():
                node.set(XML_SPACE, "preserve")


def _paragraph(parent, *, style: str | None = None, text: str | None = None,
               num_id: int | None = None, level: int = 0, bold: bool = False,
               code: bool = False):
    paragraph = _w("p", parent)
    if style or num_id:
        ppr = _w("pPr", paragraph)
        if style:
            _w("pStyle", ppr, val=style)
        if num_id:
            numpr = _w("numPr", ppr)
            _w("ilvl", numpr, val=max(0, min(8, int(level))))
            _w("numId", numpr, val=num_id)
    if text is not None:
        _add_runs(paragraph, text, bold=bold, code=code)
    return paragraph


def _add_table(parent, rows, *, header: bool) -> None:
    columns = max((len(row) for row in rows), default=1) or 1
    col_w = max(600, CONTENT_WIDTH_TWIPS // columns)
    table = _w("tbl", parent)
    tbl_pr = _w("tblPr", table)
    _w("tblStyle", tbl_pr, val="TableGrid")
    _w("tblW", tbl_pr, w=0, type="auto")
    _w("tblLook", tbl_pr, val="04A0", firstRow="1", lastRow="0", firstColumn="1",
       lastColumn="0", noHBand="0", noVBand="1")
    grid = _w("tblGrid", table)
    for _ in range(columns):
        _w("gridCol", grid, w=col_w)
    for row_index, row in enumerate(rows):
        tr = _w("tr", table)
        for cell in list(row) + [""] * (columns - len(row)):
            tc = _w("tc", tr)
            tc_pr = _w("tcPr", tc)
            _w("tcW", tc_pr, w=col_w, type="dxa")
            _paragraph(tc, text=str(cell), bold=bool(header and row_index == 0))


def _add_image(parent, *, data: bytes, name: str, rel_id: str, docpr_id: int,
               width=None, height=None) -> None:
    _mime, px_w, px_h, _ext = image_info(data)
    if width and height:
        cx, cy = int(width) * 9525, int(height) * 9525
    elif width:
        cx = int(width) * 9525
        cy = int(round(px_h * int(width) / max(1, px_w) * 9525))
    elif height:
        cy = int(height) * 9525
        cx = int(round(px_w * int(height) / max(1, px_h) * 9525))
    else:
        cx, cy = px_w * 9525, px_h * 9525
    scale = min(1.0, MAX_EMU_W / max(1, cx), MAX_EMU_H / max(1, cy))
    cx, cy = max(1, int(cx * scale)), max(1, int(cy * scale))
    paragraph = _w("p", parent)
    run = _w("r", paragraph)
    drawing = _w("drawing", run)
    inline = ET.SubElement(drawing, WP + "inline",
                           {"distT": "0", "distB": "0", "distL": "0", "distR": "0"})
    ET.SubElement(inline, WP + "extent", {"cx": str(cx), "cy": str(cy)})
    ET.SubElement(inline, WP + "effectExtent", {"l": "0", "t": "0", "r": "0", "b": "0"})
    ET.SubElement(inline, WP + "docPr", {"id": str(docpr_id), "name": f"Picture {docpr_id}"})
    frame_pr = ET.SubElement(inline, WP + "cNvGraphicFramePr")
    ET.SubElement(frame_pr, A + "graphicFrameLocks", {"noChangeAspect": "1"})
    graphic = ET.SubElement(inline, A + "graphic")
    data_el = ET.SubElement(graphic, A + "graphicData",
                            {"uri": "http://schemas.openxmlformats.org/drawingml/2006/picture"})
    picture = ET.SubElement(data_el, PIC + "pic")
    nv_pic = ET.SubElement(picture, PIC + "nvPicPr")
    ET.SubElement(nv_pic, PIC + "cNvPr", {"id": "0", "name": xml_safe_text(name)})
    ET.SubElement(nv_pic, PIC + "cNvPicPr")
    blip_fill = ET.SubElement(picture, PIC + "blipFill")
    ET.SubElement(blip_fill, A + "blip", {R + "embed": rel_id})
    stretch = ET.SubElement(blip_fill, A + "stretch")
    ET.SubElement(stretch, A + "fillRect")
    sp_pr = ET.SubElement(picture, PIC + "spPr")
    xfrm = ET.SubElement(sp_pr, A + "xfrm")
    ET.SubElement(xfrm, A + "off", {"x": "0", "y": "0"})
    ET.SubElement(xfrm, A + "ext", {"cx": str(cx), "cy": str(cy)})
    geom = ET.SubElement(sp_pr, A + "prstGeom", {"prst": "rect"})
    ET.SubElement(geom, A + "avLst")


_HEADING_SIZES = {1: 32, 2: 28, 3: 26, 4: 24, 5: 22, 6: 22}
_HEADING_STYLES = "".join(
    f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/>'
    '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/>'
    f'<w:outlineLvl w:val="{n - 1}"/></w:pPr><w:rPr><w:b/><w:sz w:val="{size}"/>'
    f'<w:szCs w:val="{size}"/></w:rPr></w:style>'
    for n, size in _HEADING_SIZES.items())
_STYLES_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
    f'<w:styles xmlns:w="{W_NS}"><w:docDefaults><w:rPrDefault><w:rPr>'
    '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei" '
    'w:cs="Times New Roman"/><w:sz w:val="22"/><w:szCs w:val="22"/>'
    '<w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
    '<w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
    '</w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
    '<w:qFormat/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/>'
    '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr>'
    '<w:spacing w:before="240" w:after="120"/></w:pPr><w:rPr><w:b/><w:sz w:val="44"/>'
    '<w:szCs w:val="44"/></w:rPr></w:style>'
    + _HEADING_STYLES +
    '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
    '<w:basedOn w:val="Normal"/><w:qFormat/></w:style>'
    '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr>'
    '<w:tblBorders><w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/></w:tblBorders>'
    '</w:tblPr></w:style></w:styles>'
).encode("utf-8")


def _numbering_xml(ordered_lists) -> bytes:
    root = ET.Element(W + "numbering")
    for abstract_id, fmt, text_pattern in ((0, "bullet", "•"), (1, "decimal", "%1.")):
        abstract = ET.SubElement(root, W + "abstractNum", {W + "abstractNumId": str(abstract_id)})
        ET.SubElement(abstract, W + "multiLevelType", {W + "val": "hybridMultilevel"})
        for level in range(9):
            lvl = ET.SubElement(abstract, W + "lvl", {W + "ilvl": str(level)})
            ET.SubElement(lvl, W + "start", {W + "val": "1"})
            ET.SubElement(lvl, W + "numFmt", {W + "val": fmt})
            ET.SubElement(lvl, W + "lvlText",
                          {W + "val": text_pattern if fmt == "bullet" else f"%{level + 1}."})
            ET.SubElement(lvl, W + "lvlJc", {W + "val": "left"})
            ppr = ET.SubElement(lvl, W + "pPr")
            ET.SubElement(ppr, W + "ind", {W + "left": str(720 * (level + 1)), W + "hanging": "360"})
            if fmt == "bullet":
                rpr = ET.SubElement(lvl, W + "rPr")
                ET.SubElement(rpr, W + "rFonts", {W + "ascii": "Arial", W + "hAnsi": "Arial"})
    num = ET.SubElement(root, W + "num", {W + "numId": "1"})
    ET.SubElement(num, W + "abstractNumId", {W + "val": "0"})
    for num_id, start in ordered_lists:
        num = ET.SubElement(root, W + "num", {W + "numId": str(num_id)})
        ET.SubElement(num, W + "abstractNumId", {W + "val": "1"})
        if int(start) != 1:
            override = ET.SubElement(num, W + "lvlOverride", {W + "ilvl": "0"})
            ET.SubElement(override, W + "startOverride", {W + "val": str(int(start))})
    return xml_bytes(root)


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


def _content_types(media_exts) -> bytes:
    root = ET.Element("{" + CT_NS + "}Types")
    ensure_default_ct(root, "rels", "application/vnd.openxmlformats-package.relationships+xml")
    ensure_default_ct(root, "xml", "application/xml")
    for ext, mime in {"png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg",
                      "gif": "image/gif"}.items():
        if ext in media_exts:
            ensure_default_ct(root, ext, mime)
    ensure_override_ct(root, "/word/document.xml", CT_DOCUMENT)
    ensure_override_ct(root, "/word/styles.xml", CT_STYLES)
    ensure_override_ct(root, "/word/numbering.xml", CT_NUMBERING)
    ensure_override_ct(root, "/docProps/core.xml", CT_CORE)
    ensure_override_ct(root, "/docProps/app.xml", CT_APP)
    return save_content_types(root)


def build_docx(blocks, *, title: str = "", image_loader=None) -> dict[str, bytes]:
    """把结构化块（或已解析的 Markdown 块）构建成 DOCX 部件字典。"""
    blocks = normalize_blocks(blocks)
    ordered = []
    ordered_ids: dict[int, int] = {}
    for block in blocks:
        if block["type"] == "list" and block["ordered"]:
            num_id = 2 + len(ordered)
            ordered.append((num_id, block.get("start") or 1))
            ordered_ids[id(block)] = num_id
    document = ET.Element(W + "document")
    body = _w("body", document)
    rel_items = [("rId1", REL_STYLES, "styles.xml"), ("rId2", REL_NUMBERING, "numbering.xml")]
    media_exts: set[str] = set()
    blocks_media: dict[str, bytes] = {}
    picture_count = 0
    last_was_table = False
    for block in blocks:
        kind = block["type"]
        last_was_table = False
        if kind == "title":
            _paragraph(body, style="Title", text=block["text"])
        elif kind == "heading":
            _paragraph(body, style=f"Heading{block['level']}", text=block["text"])
        elif kind == "paragraph":
            _paragraph(body, text=block["text"])
        elif kind == "code":
            _paragraph(body, text=block["text"], code=True)
        elif kind == "list":
            num_id = ordered_ids.get(id(block), 1)
            for item in block["items"]:
                _paragraph(body, style="ListParagraph", text=item["text"], num_id=num_id,
                           level=item.get("level", 0))
        elif kind == "table":
            _add_table(body, block["rows"], header=block.get("header", True))
            last_was_table = True
        elif kind == "image":
            if not callable(image_loader):
                fail("缺少图片加载器，无法嵌入图片块")
            loaded = image_loader(block)
            if not isinstance(loaded, (tuple, list)) or len(loaded) != 2:
                fail("图片加载器返回值无效（应为 (字节, 文件名)）")
            data, name = loaded
            if not isinstance(data, (bytes, bytearray)):
                fail("图片内容不是字节")
            _mime, _wpx, _hpx, ext = image_info(bytes(data))
            picture_count += 1
            media_exts.add(ext)
            rel_id = f"rId{2 + picture_count}"
            part_name = f"word/media/image{picture_count}.{ext}"
            rel_items.append((rel_id, REL_IMAGE, part_name))
            media_parts = {part_name: bytes(data)}
            _add_image(body, data=bytes(data), name=str(name), rel_id=rel_id,
                       docpr_id=picture_count, width=block.get("width"), height=block.get("height"))
            # 媒体部件在下方统一写入
            blocks_media[part_name] = media_parts[part_name]
        else:
            fail(f"不支持的内容块：{kind}")
    if last_was_table:
        _paragraph(body)
    sect_pr = _w("sectPr", body)
    _w("pgSz", sect_pr, w=PAGE_WIDTH_TWIPS, h=16838)
    _w("pgMar", sect_pr, top=1440, right=1440, bottom=1440, left=1440, header=708, footer=708, gutter=0)
    document_rels = rel_items
    parts: dict[str, bytes] = {
        "[Content_Types].xml": _content_types(media_exts),
        "_rels/.rels": rels_bytes([
            ("rId1", REL_OFFICE_DOCUMENT, "word/document.xml"),
            ("rId2", REL_CORE, "docProps/core.xml"),
            ("rId3", REL_APP, "docProps/app.xml"),
        ]),
        "word/document.xml": xml_bytes(document),
        "word/styles.xml": _STYLES_XML,
        "word/numbering.xml": _numbering_xml(ordered),
        "word/_rels/document.xml.rels": rels_bytes(document_rels),
        "docProps/core.xml": _core_xml(title),
        "docProps/app.xml": _app_xml(),
    }
    parts.update(blocks_media)
    return parts




__all__ = ["build_docx", "_w", "_paragraph", "W", "W_NS", "R", "A", "WP", "PIC",
           "MC_IGNORABLE"]
