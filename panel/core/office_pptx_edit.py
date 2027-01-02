# -*- coding: utf-8 -*-
"""编辑已有 PPTX：标题/正文、增删/排序幻灯片、跨 run 文本替换。

保留未改动的 zip 部件；修改后的幻灯片重新序列化，写回走原子替换。
"""
from __future__ import annotations

import copy
import posixpath
import re
import xml.etree.ElementTree as ET

from core.office_ooxml import (
    NS,
    REL_NS,
    ensure_default_ct,
    ensure_override_ct,
    load_content_types,
    parse_rels,
    read_package,
    rels_bytes,
    remove_override_ct,
    replace_in_text_elements,
    save_content_types,
    write_package,
    xml_bytes,
    xml_parse,
)
from core.office_util import fail
from core.office_pptx import (
    A,
    BODY_BOX,
    CT_SLIDE,
    P,
    R,
    REL_IMAGE,
    REL_SLIDE,
    REL_SLIDE_LAYOUT,
    TITLE_BOX,
    _a,
    _p,
    add_paragraph,
    build_slide_xml,
    normalize_slide_spec,
    presentation_slides,
    resolve_part,
)

MC_IGNORABLE = "{" + NS["mc"] + "}Ignorable"


def _rels_path(slide_path: str) -> str:
    directory, filename = slide_path.rsplit("/", 1)
    return f"{directory}/_rels/{filename}.rels"


def _shape_name(shape) -> str:
    nv = shape.find(P + "nvSpPr")
    if nv is None:
        return ""
    cnv = nv.find(P + "cNvPr")
    return (cnv.get("name") or "") if cnv is not None else ""


def _ph_type(shape) -> str:
    nv = shape.find(P + "nvSpPr")
    if nv is None:
        return ""
    nvpr = nv.find(P + "nvPr")
    if nvpr is None:
        return ""
    ph = nvpr.find(P + "ph")
    return (ph.get("type") or "") if ph is not None else ""


def _ph_idx(shape) -> str:
    nv = shape.find(P + "nvSpPr")
    if nv is None:
        return ""
    nvpr = nv.find(P + "nvPr")
    if nvpr is None:
        return ""
    ph = nvpr.find(P + "ph")
    return (ph.get("idx") or "") if ph is not None else ""


def _find_title_shape(slide_root):
    sp_tree = slide_root.find(P + "cSld/" + P + "spTree")
    if sp_tree is None:
        return None, None
    for shape in sp_tree.findall(P + "sp"):
        if _ph_type(shape) in ("title", "ctrTitle") or _shape_name(shape).lower().startswith("title"):
            return shape, sp_tree
    return None, sp_tree


def _find_body_shape(slide_root):
    sp_tree = slide_root.find(P + "cSld/" + P + "spTree")
    if sp_tree is None:
        return None, None
    candidates = []
    for shape in sp_tree.findall(P + "sp"):
        ph_type = _ph_type(shape)
        if ph_type in ("title", "ctrTitle"):
            continue
        if ph_type in ("body", "obj", "subTitle") or _ph_idx(shape) == "1":
            return shape, sp_tree
        name = _shape_name(shape).lower()
        if name.startswith("body") or name.startswith("content"):
            candidates.append(shape)
    return (candidates[0], sp_tree) if candidates else (None, sp_tree)


def _max_slide_id(slide_root) -> int:
    top = 0
    for node in slide_root.findall(".//" + P + "cNvPr"):
        try:
            top = max(top, int(node.get("id") or 0))
        except ValueError:
            continue
    return top


def _set_shape_paragraphs(shape, items, *, default_size: int, default_bold: bool) -> None:
    tx = shape.find(P + "txBody")
    if tx is None:
        tx = _p("txBody", shape)
        _a("bodyPr", tx)
        _a("lstStyle", tx)
    paragraphs = tx.findall(A + "p")
    base_ppr = None
    base_rpr = None
    for paragraph in paragraphs:
        if base_ppr is None:
            base_ppr = paragraph.find(A + "pPr")
        if base_rpr is None:
            run = paragraph.find(A + "r")
            if run is not None:
                base_rpr = run.find(A + "rPr")
        tx.remove(paragraph)
    for item in items:
        text = item["text"] if isinstance(item, dict) else str(item)
        bullet = bool(item.get("bullet", True)) if isinstance(item, dict) else True
        level = int(item.get("level", 0)) if isinstance(item, dict) else 0
        paragraph = _a("p", tx)
        if bullet:
            if base_ppr is not None:
                ppr = copy.deepcopy(base_ppr)
                paragraph.append(ppr)
                ppr.set("lvl", str(level))
                ppr.set("marL", str(285750 * (level + 1)))
                ppr.set("indent", "-285750")
                if ppr.find(A + "buChar") is None and ppr.find(A + "buAutoNum") is None:
                    _a("buFont", ppr, typeface="Arial")
                    _a("buChar", ppr, char="•")
            else:
                ppr = _a("pPr", paragraph, lvl=str(level),
                         marL=str(285750 * (level + 1)), indent="-285750")
                _a("buFont", ppr, typeface="Arial")
                _a("buChar", ppr, char="•")
        clean = str(text).replace("\r\n", "\n").replace("\n", " ")
        run = _a("r", paragraph)
        if base_rpr is not None:
            run.append(copy.deepcopy(base_rpr))
        else:
            attrs = {"lang": "zh-CN", "sz": str(default_size), "dirty": "0"}
            if default_bold:
                attrs["b"] = "1"
            _a("rPr", run, **attrs)
        _a("t", run).text = clean


def _add_textbox(sp_tree, sp_id: int, name: str, box, items, *, size: int, bold: bool) -> None:
    x, y, cx, cy = box
    sp = _p("sp", sp_tree)
    nv = _p("nvSpPr", sp)
    _p("cNvPr", nv, id=str(sp_id), name=name)
    _p("cNvSpPr", nv, txBox="1")
    _p("nvPr", nv)
    sppr = _p("spPr", sp)
    xfrm = _a("xfrm", sppr)
    _a("off", xfrm, x=str(x), y=str(y))
    _a("ext", xfrm, cx=str(cx), cy=str(cy))
    geom = _a("prstGeom", sppr, prst="rect")
    _a("avLst", geom)
    tx = _p("txBody", sp)
    _a("bodyPr", tx)
    _a("lstStyle", tx)
    for item in items:
        add_paragraph(tx, item["text"] if isinstance(item, dict) else str(item),
                      size=size, bold=bold, bullet=bool(item.get("bullet", True))
                      if isinstance(item, dict) else True,
                      level=int(item.get("level", 0)) if isinstance(item, dict) else 0)


def _bullet_items(raw, what: str):
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        fail(f"{what} 必须是数组或字符串")
    if len(raw) > 100:
        fail(f"{what} 要点过多（上限 100）")
    out = []
    for item in raw:
        if isinstance(item, dict):
            text = str(item.get("text") or "")
            level = max(0, min(8, int(item.get("level") or 0)))
        else:
            text = str(item)
            level = 0
        if len(text) > 2000:
            fail(f"{what} 单条要点过长（上限 2000 字符）")
        out.append({"text": text, "level": level, "bullet": True})
    return out


def _clean_root(root):
    if MC_IGNORABLE in root.attrib:
        del root.attrib[MC_IGNORABLE]
    return root


def _set_slide(parts, roots, targets, item, index: int) -> None:
    try:
        slide_no = int(item.get("slide"))
    except (TypeError, ValueError):
        fail(f"第 {index} 条操作：set_slide 需要 1 起始 slide")
    if slide_no < 1 or slide_no > len(targets):
        fail(f"第 {index} 条操作：幻灯片 {slide_no} 不存在（共 {len(targets)} 张）")
    target = targets[slide_no - 1]
    root = roots.get(target["path"])
    if root is None:
        data = parts.get(target["path"])
        if data is None:
            fail(f"幻灯片部件缺失：{target['path']}")
        root = _clean_root(xml_parse(data, target["path"]))
        roots[target["path"]] = root
    has_title = "title" in item
    has_bullets = "bullets" in item or "body" in item
    if not has_title and not has_bullets:
        fail(f"第 {index} 条操作：set_slide 需要 title 或 bullets")
    if has_title:
        title = item.get("title")
        if not isinstance(title, str):
            fail(f"第 {index} 条操作：title 必须是字符串")
        if len(title) > 500:
            fail(f"第 {index} 条操作：title 过长（上限 500 字符）")
        shape, sp_tree = _find_title_shape(root)
        if shape is not None:
            _set_shape_paragraphs(shape, [{"text": title, "bullet": False}],
                                  default_size=3200, default_bold=True)
        else:
            _add_textbox(sp_tree, _max_slide_id(root) + 1, "Title Text", TITLE_BOX,
                         [{"text": title, "bullet": False}], size=3200, bold=True)
    if has_bullets:
        raw = item.get("bullets") if "bullets" in item else item.get("body")
        bullets = _bullet_items(raw, f"第 {index} 条操作的 bullets")
        shape, sp_tree = _find_body_shape(root)
        if shape is not None:
            _set_shape_paragraphs(shape, bullets, default_size=2000, default_bold=False)
        else:
            _add_textbox(sp_tree, _max_slide_id(root) + 1, "Body Text", BODY_BOX,
                         bullets, size=2000, bold=False)


def _replace_text(parts, roots, targets, item, index: int) -> int:
    old = item.get("old")
    if old is None or str(old) == "":
        fail(f"第 {index} 条操作：replace_text 的 old 不能为空")
    old = str(old)
    new = item.get("new", "")
    if not isinstance(new, (str, int, float, bool)):
        fail(f"第 {index} 条操作：replace_text 的 new 必须是文本")
    new = str(new)
    replace_all = bool(item.get("all", item.get("replace_all", True)))
    selected = None
    if item.get("slide") is not None:
        try:
            selected = int(item.get("slide"))
        except (TypeError, ValueError):
            fail(f"第 {index} 条操作：slide 必须是整数")
        if selected < 1 or selected > len(targets):
            fail(f"第 {index} 条操作：幻灯片 {selected} 不存在")
    total = 0
    for slide_no, target in enumerate(targets, 1):
        if selected is not None and slide_no != selected:
            continue
        root = roots.get(target["path"])
        if root is None:
            data = parts.get(target["path"])
            if data is None:
                fail(f"幻灯片部件缺失：{target['path']}")
            root = _clean_root(xml_parse(data, target["path"]))
            roots[target["path"]] = root
        for paragraph in root.iter(A + "p"):
            elems = [node for node in paragraph.iter() if node.tag == A + "t"]
            hit = replace_in_text_elements(elems, old, new, replace_all)
            if hit:
                total += hit
                if not replace_all:
                    break
        if total and not replace_all:
            break
    return total


def _add_slide(parts, presentation, pres_rels_root, ct_root, targets, item, image_loader) -> None:
    spec = normalize_slide_spec(item, len(targets) + 1)
    layout_target = "../slideLayouts/slideLayout1.xml"
    if targets:
        first_rels = parse_rels(parts.get(_rels_path(targets[0]["path"]), b""), "slide rels")
        for rel in first_rels.values():
            if rel.get("type") == REL_SLIDE_LAYOUT and rel.get("target"):
                layout_target = rel["target"]
                break
    numbers = [int(match.group(1)) for path in parts
               for match in [re.fullmatch(r"ppt/slides/slide(\d+)\.xml", path)] if match]
    slide_number = max(numbers, default=0) + 1
    media_numbers = [int(match.group(1)) for path in parts
                     for match in [re.fullmatch(r"ppt/media/image(\d+)\.[A-Za-z0-9]+", path)] if match]
    built = build_slide_xml(spec, layout_target=layout_target, image_loader=image_loader,
                            media_start=max(media_numbers, default=0) + 1)
    slide_path = f"ppt/slides/slide{slide_number}.xml"
    parts[slide_path] = built["xml"]
    parts[_rels_path(slide_path)] = rels_bytes(built["rels"])
    for name, data in built["media"].items():
        parts[name] = data
        ensure_default_ct(ct_root, name.rsplit(".", 1)[-1],
                          {"png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg",
                           "gif": "image/gif"}.get(name.rsplit(".", 1)[-1], "application/octet-stream"))
    ids = [int(match.group(1)) for node in pres_rels_root
           for match in [re.fullmatch(r"rId(\d+)", node.get("Id") or "")] if match]
    rid = f"rId{max(ids, default=0) + 1}"
    ET.SubElement(pres_rels_root, "{" + REL_NS + "}Relationship", {
        "Id": rid, "Type": REL_SLIDE, "Target": f"slides/slide{slide_number}.xml"})
    sld_lst = presentation.find(P + "sldIdLst")
    if sld_lst is None:
        sld_lst = _p("sldIdLst", presentation)
    id_list = []
    for node in sld_lst.findall(P + "sldId"):
        try:
            id_list.append(int(node.get("id") or 0))
        except ValueError:
            pass
    new_id = max(id_list, default=255) + 1
    new_node = _p("sldId", None, id=str(new_id), **{R + "id": rid})
    after = item.get("after")
    if after is None:
        sld_lst.append(new_node)
        insert_at = len(targets)
    else:
        try:
            after_no = int(after)
        except (TypeError, ValueError):
            fail("add_slide 的 after 必须是 0..当前幻灯片数 的整数")
        if after_no < 0 or after_no > len(targets):
            fail(f"add_slide 的 after 超出范围（0..{len(targets)}）")
        children = list(sld_lst)
        sld_lst.insert(after_no, new_node)
        target_index = after_no
    ensure_override_ct(ct_root, "/" + slide_path, CT_SLIDE)
    target = {"rid": rid, "path": slide_path}
    if after is None:
        targets.append(target)
    else:
        targets.insert(target_index, target)


def _delete_slide(parts, presentation, pres_rels_root, ct_root, targets, item, index: int) -> None:
    if len(targets) <= 1:
        fail("至少保留一张幻灯片，不能删除最后一张")
    try:
        slide_no = int(item.get("slide"))
    except (TypeError, ValueError):
        fail(f"第 {index} 条操作：delete_slide 需要 1 起始 slide")
    if slide_no < 1 or slide_no > len(targets):
        fail(f"第 {index} 条操作：幻灯片 {slide_no} 不存在")
    target = targets[slide_no - 1]
    sld_lst = presentation.find(P + "sldIdLst")
    if sld_lst is None:
        fail("ppt/presentation.xml 缺少 sldIdLst")
    for node in list(sld_lst.findall(P + "sldId")):
        if (node.get(R + "id") or "") == target["rid"]:
            sld_lst.remove(node)
            break
    for node in list(pres_rels_root):
        if (node.get("Id") or "") == target["rid"]:
            pres_rels_root.remove(node)
    parts.pop(target["path"], None)
    parts.pop(_rels_path(target["path"]), None)
    remove_override_ct(ct_root, "/" + target["path"])
    targets.remove(target)


def _move_slide(presentation, targets, item, index: int) -> None:
    try:
        slide_no = int(item.get("slide"))
        to_no = int(item.get("to"))
    except (TypeError, ValueError):
        fail(f"第 {index} 条操作：move_slide 需要整数 slide 与 to")
    if slide_no < 1 or slide_no > len(targets) or to_no < 1 or to_no > len(targets):
        fail(f"第 {index} 条操作：move_slide 的 slide/to 必须在 1..{len(targets)}")
    sld_lst = presentation.find(P + "sldIdLst")
    if sld_lst is None:
        fail("ppt/presentation.xml 缺少 sldIdLst")
    nodes = list(sld_lst.findall(P + "sldId"))
    moving = nodes[slide_no - 1]
    sld_lst.remove(moving)
    sld_lst.insert(to_no - 1, moving)
    target = targets.pop(slide_no - 1)
    targets.insert(to_no - 1, target)


def edit_pptx(source, dest, operations, *, image_loader=None) -> dict:
    if not isinstance(operations, list) or not operations:
        fail("没有提供编辑操作", "operations 形如 [{\"op\":\"set_slide\",\"slide\":1,\"title\":\"新标题\"}]")
    parts = read_package(source)
    targets = presentation_slides(parts)
    if not targets:
        fail("PPTX 没有幻灯片")
    presentation = _clean_root(xml_parse(parts.get("ppt/presentation.xml", b""), "ppt/presentation.xml"))
    pres_rels_data = parts.get("ppt/_rels/presentation.xml.rels")
    if pres_rels_data is None:
        fail("PPTX 缺少 ppt/_rels/presentation.xml.rels")
    pres_rels_root = xml_parse(pres_rels_data, "presentation.xml.rels")
    ct_root = load_content_types(parts)
    roots: dict[str, object] = {}
    modified: set[str] = set()
    replaced = 0
    for index, item in enumerate(operations, 1):
        if not isinstance(item, dict):
            fail(f"第 {index} 条操作必须是对象")
        op = str(item.get("op") or item.get("action") or "").strip().lower()
        if op == "replace_text":
            hit = _replace_text(parts, roots, targets, item, index)
            replaced += hit
            modified.update(roots)
        elif op == "set_slide":
            _set_slide(parts, roots, targets, item, index)
            modified.add(targets[int(item.get("slide")) - 1]["path"])
        elif op == "add_slide":
            _add_slide(parts, presentation, pres_rels_root, ct_root, targets, item, image_loader)
        elif op == "delete_slide":
            _delete_slide(parts, presentation, pres_rels_root, ct_root, targets, item, index)
        elif op == "move_slide":
            _move_slide(presentation, targets, item, index)
        else:
            fail(f"第 {index} 条操作不支持：{op or '（空）'}",
                 "可用：set_slide / replace_text / add_slide / delete_slide / move_slide")
    for path in modified:
        parts[path] = xml_bytes(roots[path])
    parts["ppt/presentation.xml"] = xml_bytes(presentation)
    parts["ppt/_rels/presentation.xml.rels"] = xml_bytes(pres_rels_root, default_ns=REL_NS)
    parts["[Content_Types].xml"] = save_content_types(ct_root)
    written = write_package(dest, parts)
    return {"operations": len(operations), "replaced": replaced, "slides": len(targets),
            "written": written, "dest": str(dest)}


__all__ = ["edit_pptx"]
