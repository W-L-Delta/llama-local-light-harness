# -*- coding: utf-8 -*-
"""PPTX 读取：幻灯片顺序、标题/正文/表格/图片；生成入口由 office_pptx_build 提供。"""
from __future__ import annotations

import posixpath
from pathlib import Path

from core.office_ooxml import NS, parse_rels, read_package, xml_parse
from core.office_pptx_build import build_pptx, build_slide_xml, normalize_slide_spec
from core.office_pptx_common import (
    A,
    A_NS,
    BODY_BOX,
    CONTENT_BOTTOM,
    CT_SLIDE,
    P,
    P_NS,
    R,
    REL_IMAGE,
    REL_SLIDE,
    REL_SLIDE_LAYOUT,
    SLIDE_H,
    SLIDE_W,
    TITLE_BOX,
    _a,
    _group_props,
    _p,
    _placeholder_shape,
    add_paragraph,
)
from core.office_util import fail, parse_range

# ---- 读取 ----
def resolve_part(base_dir: str, target: str) -> str:
    raw = str(target or "").replace("\\", "/")
    if raw.startswith("/"):
        return posixpath.normpath(raw.lstrip("/"))
    return posixpath.normpath(posixpath.join(base_dir, raw))


def presentation_slides(parts: dict[str, bytes]) -> list[dict]:
    data = parts.get("ppt/presentation.xml")
    if data is None:
        fail("不是有效的 PPTX：缺少 ppt/presentation.xml", "确认文件实际是 .pptx，而不是旧 .ppt 或改了扩展名")
    root = xml_parse(data, "ppt/presentation.xml")
    rels = parse_rels(parts.get("ppt/_rels/presentation.xml.rels", b""), "presentation.xml.rels") \
        if "ppt/_rels/presentation.xml.rels" in parts else {}
    out = []
    sld_lst = root.find(P + "sldIdLst")
    if sld_lst is None:
        return out
    for node in sld_lst.findall(P + "sldId"):
        rid = node.get(R + "id") or ""
        target = (rels.get(rid) or {}).get("target")
        if not target:
            fail("PPTX 关系文件缺少幻灯片目标")
        out.append({"rid": rid, "path": resolve_part("ppt", target)})
    return out


def _shape_text(shape) -> list[dict]:
    tx = shape.find(P + "txBody")
    if tx is None:
        return []
    paragraphs = []
    for paragraph in tx.findall(A + "p"):
        text = "".join((node.text or "") for node in paragraph.iter() if node.tag == A + "t")
        ppr = paragraph.find(A + "pPr")
        bullet = ppr is not None and (ppr.find(A + "buChar") is not None
                                      or ppr.find(A + "buAutoNum") is not None)
        paragraphs.append({"text": text, "bullet": bullet,
                           "level": int(ppr.get("lvl") or 0) if ppr is not None else 0})
    return paragraphs


def _ph_type(shape) -> str:
    nv = shape.find(P + "nvSpPr")
    if nv is None:
        return ""
    nvpr = nv.find(P + "nvPr")
    if nvpr is None:
        return ""
    ph = nvpr.find(P + "ph")
    return (ph.get("type") or "") if ph is not None else ""


def slide_blocks(slide_root) -> dict:
    """抽取一张幻灯片的标题/正文/表格/图片标记。"""
    title_parts = []
    body = []
    tables = []
    pictures = 0
    sp_tree = slide_root.find(P + "cSld/" + P + "spTree")
    if sp_tree is None:
        return {"title": "", "paragraphs": [], "tables": [], "pictures": 0}
    shapes = list(sp_tree.iter(P + "sp"))
    for shape in shapes:
        paragraphs = _shape_text(shape)
        ph = _ph_type(shape)
        if ph in ("title", "ctrTitle"):
            title_parts.extend(p["text"] for p in paragraphs if p["text"])
            continue
        for paragraph in paragraphs:
            if paragraph["text"]:
                body.append(paragraph)
    for frame in sp_tree.iter(P + "graphicFrame"):
        tbl = frame.find(".//" + A + "tbl")
        if tbl is None:
            continue
        rows = []
        for tr in tbl.findall(A + "tr"):
            cells = []
            for tc in tr.findall(A + "tc"):
                tx = tc.find(A + "txBody")
                text = ""
                if tx is not None:
                    text = "".join((node.text or "") for node in tx.iter() if node.tag == A + "t")
                cells.append(text)
            rows.append(cells)
        tables.append(rows)
    pictures = sum(1 for _ in sp_tree.iter(P + "pic"))
    blips = sum(1 for _ in sp_tree.iter(A + "blip"))
    return {"title": " ".join(title_parts), "paragraphs": body, "tables": tables,
            "pictures": max(pictures, 0), "blips": blips}


def read_pptx(path, *, slides=None):
    from core.office_util import parse_range
    parts = read_package(path)
    targets = presentation_slides(parts)
    if not targets:
        fail("PPTX 没有幻灯片")
    selected = set(parse_range(slides, len(targets), label="幻灯片")) if slides is not None else None
    header = f"PPTX: {Path(str(path)).name}（{len(targets)} 张幻灯片）"
    lines = []
    for index, target in enumerate(targets, 1):
        if selected is not None and index not in selected:
            continue
        data = parts.get(target["path"])
        if data is None:
            fail(f"幻灯片部件缺失：{target['path']}")
        root = xml_parse(data, target["path"])
        info = slide_blocks(root)
        lines.append(f"[幻灯片 {index}]")
        if info["title"]:
            lines.append(f"  标题: {info['title']}")
        for paragraph in info["paragraphs"]:
            indent = "  " * paragraph["level"]
            marker = "- " if paragraph["bullet"] else ""
            lines.append(f"  {indent}{marker}{paragraph['text']}")
        for table_index, rows in enumerate(info["tables"], 1):
            lines.append(f"  [表格 {table_index}]")
            for row in rows:
                lines.append("    | " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |")
        if info["pictures"] or info["blips"]:
            lines.append("  [图片]")
    return header, lines



__all__ = ["build_pptx", "build_slide_xml", "normalize_slide_spec", "presentation_slides",
           "read_pptx", "resolve_part", "slide_blocks", "add_paragraph", "_placeholder_shape",
           "_p", "_a", "_group_props", "P", "A", "R", "P_NS", "A_NS", "TITLE_BOX", "BODY_BOX",
           "CONTENT_BOTTOM", "SLIDE_W", "SLIDE_H", "REL_SLIDE", "REL_IMAGE", "CT_SLIDE"]
