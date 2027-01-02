# -*- coding: utf-8 -*-
"""PPTX 公共常量与低层 XML 辅助（命名空间、段落、占位符）。"""
from __future__ import annotations

import xml.etree.ElementTree as ET

from core.office_ooxml import NS, OFFICE_REL, xml_safe_text

P_NS = NS["p"]
A_NS = NS["a"]
P = "{" + P_NS + "}"
A = "{" + A_NS + "}"
R = "{" + NS["r"] + "}"
REL_SLIDE = OFFICE_REL + "/slide"
REL_SLIDE_MASTER = OFFICE_REL + "/slideMaster"
REL_SLIDE_LAYOUT = OFFICE_REL + "/slideLayout"
REL_THEME = OFFICE_REL + "/theme"
REL_PRES_PROPS = OFFICE_REL + "/presProps"
REL_VIEW_PROPS = OFFICE_REL + "/viewProps"
REL_TABLE_STYLES = OFFICE_REL + "/tableStyles"
REL_IMAGE = OFFICE_REL + "/image"
CT_PRESENTATION = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
CT_SLIDE = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
CT_SLIDE_MASTER = "application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"
CT_SLIDE_LAYOUT = "application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"
CT_THEME = "application/vnd.openxmlformats-officedocument.theme+xml"
CT_PRES_PROPS = "application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"
CT_VIEW_PROPS = "application/vnd.openxmlformats-officedocument.presentationml.viewProps+xml"
CT_TABLE_STYLES = "application/vnd.openxmlformats-officedocument.presentationml.tableStyles+xml"
MAX_SLIDES = 200
MAX_BULLETS = 100
MAX_TABLE_ROWS = 50
MAX_TABLE_COLS = 20
MAX_TEXT = 2000
TABLE_STYLE_ID = "{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"
SLIDE_W, SLIDE_H = 12192000, 6858000
TITLE_BOX = (838200, 365125, 10515600, 1100000)
BODY_BOX = (838200, 1600000, 10515600, 300000)
CONTENT_BOTTOM = 6500000
EMU_PER_PX = 9525


def _p(tag: str, parent=None, **attrs):
    data = {key: str(value) for key, value in attrs.items()}
    if parent is None:
        return ET.Element(P + tag, data)
    return ET.SubElement(parent, P + tag, data)


def _a(tag: str, parent=None, **attrs):
    data = {key: str(value) for key, value in attrs.items()}
    if parent is None:
        return ET.Element(A + tag, data)
    return ET.SubElement(parent, A + tag, data)


def _group_props(sp_tree) -> None:
    nv = _p("nvGrpSpPr", sp_tree)
    _p("cNvPr", nv, id="1", name="")
    _p("cNvGrpSpPr", nv)
    _p("nvPr", nv)
    grp = _p("grpSpPr", sp_tree)
    xfrm = _a("xfrm", grp)
    _a("off", xfrm, x="0", y="0")
    _a("ext", xfrm, cx="0", cy="0")
    _a("chOff", xfrm, x="0", y="0")
    _a("chExt", xfrm, cx="0", cy="0")


def add_paragraph(tx_body, text, *, size: int = 2000, bold: bool = False,
                  bullet: bool = False, level: int = 0) -> None:
    """向 p:txBody 追加一个 a:p；bullet 时带圆点与缩进。"""
    paragraph = _a("p", tx_body)
    if bullet:
        ppr = _a("pPr", paragraph, lvl=str(level),
                 marL=str(285750 * (level + 1)), indent="-285750")
        _a("buFont", ppr, typeface="Arial")
        _a("buChar", ppr, char="•")
    clean = xml_safe_text(str(text).replace("\r\n", "\n").replace("\n", " "))
    if not clean:
        run_pr = _a("endParaRPr", paragraph, lang="zh-CN", sz=str(size))
        _ = run_pr
        return
    run = _a("r", paragraph)
    attrs = {"lang": "zh-CN", "sz": str(size), "dirty": "0"}
    if bold:
        attrs["b"] = "1"
    _a("rPr", run, **attrs)
    _a("t", run).text = clean


def _placeholder_shape(sp_tree, sp_id: int, name: str, ph_type: str | None, box, *,
                       idx: str | None = None, paragraphs=None) -> None:
    x, y, cx, cy = box
    sp = _p("sp", sp_tree)
    nv = _p("nvSpPr", sp)
    _p("cNvPr", nv, id=str(sp_id), name=name)
    cnv = _p("cNvSpPr", nv)
    _a("spLocks", cnv, noGrp="1")
    nvpr = _p("nvPr", nv)
    attrs = {"type": ph_type} if ph_type is not None else {}
    if idx is not None:
        attrs["idx"] = idx
    _p("ph", nvpr, **attrs)
    sppr = _p("spPr", sp)
    xfrm = _a("xfrm", sppr)
    _a("off", xfrm, x=x, y=y)
    _a("ext", xfrm, cx=cx, cy=cy)
    tx = _p("txBody", sp)
    _a("bodyPr", tx)
    _a("lstStyle", tx)
    if paragraphs:
        for item in paragraphs:
            add_paragraph(tx, item, size=2000)
    else:
        paragraph = _a("p", tx)
        _a("endParaRPr", paragraph, lang="zh-CN")




__all__ = ["P_NS", "A_NS", "P", "A", "R", "REL_SLIDE", "REL_SLIDE_MASTER", "REL_SLIDE_LAYOUT",
           "REL_THEME", "REL_PRES_PROPS", "REL_VIEW_PROPS", "REL_TABLE_STYLES", "REL_IMAGE",
           "CT_PRESENTATION", "CT_SLIDE", "CT_SLIDE_MASTER", "CT_SLIDE_LAYOUT", "CT_THEME",
           "CT_PRES_PROPS", "CT_VIEW_PROPS", "CT_TABLE_STYLES", "MAX_SLIDES", "MAX_BULLETS",
           "MAX_TABLE_ROWS", "MAX_TABLE_COLS", "MAX_TEXT", "TABLE_STYLE_ID", "SLIDE_W",
           "SLIDE_H", "TITLE_BOX", "BODY_BOX", "CONTENT_BOTTOM", "EMU_PER_PX", "_p", "_a",
           "_group_props", "add_paragraph", "_placeholder_shape"]
