# -*- coding: utf-8 -*-
"""PPTX 生成：主题/母版/版式模板与幻灯片 XML 构造（仅标准库）。"""
from __future__ import annotations

import xml.etree.ElementTree as ET

from core.office_ooxml import (
    CT_APP,
    CT_CORE,
    CT_NS,
    REL_APP,
    REL_CORE,
    REL_OFFICE_DOCUMENT,
    ensure_default_ct,
    ensure_override_ct,
    parse_rels,
    rels_bytes,
    save_content_types,
    xml_bytes,
    xml_safe_text,
)
from core.office_pptx_common import (
    A,
    A_NS,
    BODY_BOX,
    CONTENT_BOTTOM,
    CT_PRES_PROPS,
    CT_PRESENTATION,
    CT_SLIDE,
    CT_SLIDE_LAYOUT,
    CT_SLIDE_MASTER,
    CT_TABLE_STYLES,
    CT_THEME,
    CT_VIEW_PROPS,
    EMU_PER_PX,
    MAX_BULLETS,
    MAX_SLIDES,
    MAX_TABLE_COLS,
    MAX_TABLE_ROWS,
    MAX_TEXT,
    P,
    P_NS,
    R,
    REL_IMAGE,
    REL_PRES_PROPS,
    REL_SLIDE,
    REL_SLIDE_LAYOUT,
    REL_SLIDE_MASTER,
    REL_TABLE_STYLES,
    REL_THEME,
    REL_VIEW_PROPS,
    SLIDE_H,
    SLIDE_W,
    TABLE_STYLE_ID,
    TITLE_BOX,
    _a,
    _group_props,
    _p,
    _placeholder_shape,
    add_paragraph,
)
from core.office_util import fail, image_info

def _master_xml() -> bytes:
    root = _p("sldMaster")
    csld = _p("cSld", root)
    sp_tree = _p("spTree", csld)
    _group_props(sp_tree)
    _placeholder_shape(sp_tree, 2, "Title Placeholder 1", "title",
                       (838200, 365125, 10515600, 1325563))
    _placeholder_shape(sp_tree, 3, "Content Placeholder 2", "body",
                       (838200, 1825625, 10515600, 4351338), idx="1")
    _p("clrMap", root, bg1="lt1", tx1="dk1", bg2="lt2", tx2="dk2", accent1="accent1",
       accent2="accent2", accent3="accent3", accent4="accent4", accent5="accent5",
       accent6="accent6", hlink="hlink", folHlink="folHlink")
    layouts = _p("sldLayoutIdLst", root)
    _p("sldLayoutId", layouts, id="2147483649", **{R + "id": "rId1"})
    tx_styles = _p("txStyles", root)
    _p("titleStyle", tx_styles)
    _p("bodyStyle", tx_styles)
    _p("otherStyle", tx_styles)
    return xml_bytes(root)


def _layout_xml() -> bytes:
    root = _p("sldLayout", type="obj", preserve="1")
    csld = _p("cSld", root, name="Title and Content")
    sp_tree = _p("spTree", csld)
    _group_props(sp_tree)
    _placeholder_shape(sp_tree, 2, "Title 1", "title", TITLE_BOX, paragraphs=[""])
    _placeholder_shape(sp_tree, 3, "Content Placeholder 2", None, BODY_BOX, idx="1")
    ovr = _p("clrMapOvr", root)
    _a("masterClrMapping", ovr)
    return xml_bytes(root)


_THEME_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
    f'<a:theme xmlns:a="{A_NS}" name="Office Theme"><a:themeElements>'
    '<a:clrScheme name="Office">'
    '<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
    '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
    '<a:dk2><a:srgbClr val="44546A"/></a:dk2><a:lt2><a:srgbClr val="E7E6E6"/></a:lt2>'
    '<a:accent1><a:srgbClr val="4472C4"/></a:accent1><a:accent2><a:srgbClr val="ED7D31"/></a:accent2>'
    '<a:accent3><a:srgbClr val="A5A5A5"/></a:accent3><a:accent4><a:srgbClr val="FFC000"/></a:accent4>'
    '<a:accent5><a:srgbClr val="5B9BD5"/></a:accent5><a:accent6><a:srgbClr val="70AD47"/></a:accent6>'
    '<a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink>'
    '</a:clrScheme>'
    '<a:fontScheme name="Office">'
    '<a:majorFont><a:latin typeface="Calibri Light"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
    '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
    '</a:fontScheme>'
    '<a:fmtScheme name="Office"><a:fillStyleLst>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/><a:tint val="50000"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/><a:shade val="50000"/></a:solidFill>'
    '</a:fillStyleLst><a:lnStyleLst>'
    '<a:ln w="6350" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:prstDash val="solid"/><a:miter lim="800000"/></a:ln>'
    '<a:ln w="12700" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:prstDash val="solid"/><a:miter lim="800000"/></a:ln>'
    '<a:ln w="19050" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:prstDash val="solid"/><a:miter lim="800000"/></a:ln>'
    '</a:lnStyleLst><a:effectStyleLst>'
    '<a:effectStyle><a:effectLst/></a:effectStyle>'
    '<a:effectStyle><a:effectLst/></a:effectStyle>'
    '<a:effectStyle><a:effectLst/></a:effectStyle>'
    '</a:effectStyleLst><a:bgFillStyleLst>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/><a:tint val="95000"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/><a:shade val="90000"/></a:solidFill>'
    '</a:bgFillStyleLst></a:fmtScheme></a:themeElements>'
    '<a:objectDefaults/><a:extraClrSchemeLst/></a:theme>'
).encode("utf-8")


def _pres_props() -> bytes:
    return xml_bytes(_p("presentationPr"))


def _view_props() -> bytes:
    root = _p("viewPr")
    normal = _p("normalViewPr", root)
    _p("restoredLeft", normal, sz="15620")
    _p("restoredTop", normal, sz="94660")
    slide_view = _p("slideViewPr", root)
    c_sld_view = _p("cSldViewPr", slide_view, snapToGrid="0")
    c_view = _p("cViewPr", c_sld_view, varScale="1")
    scale = _p("scale", c_view)
    _a("sx", scale, n="100", d="100")
    _a("sy", scale, n="100", d="100")
    _p("origin", c_view, x="0", y="0")
    _p("guideLst", c_sld_view)
    _p("gridSpacing", root, cx="72008", cy="72008")
    return xml_bytes(root)


def _table_styles() -> bytes:
    root = _a("tblStyleLst", None, **{"def": TABLE_STYLE_ID})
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


def _app_xml(slide_count: int) -> bytes:
    ns = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
    root = ET.Element("{" + ns + "}Properties")
    ET.SubElement(root, "{" + ns + "}Application").text = "TLH"
    ET.SubElement(root, "{" + ns + "}PresentationFormat").text = "On-screen Show (16:9)"
    ET.SubElement(root, "{" + ns + "}Slides").text = str(int(slide_count))
    return xml_bytes(root, default_ns=ns)


def _content_types(slide_count: int, media_exts) -> bytes:
    root = ET.Element("{" + CT_NS + "}Types")
    ensure_default_ct(root, "rels", "application/vnd.openxmlformats-package.relationships+xml")
    ensure_default_ct(root, "xml", "application/xml")
    for ext, mime in {"png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg",
                      "gif": "image/gif"}.items():
        if ext in media_exts:
            ensure_default_ct(root, ext, mime)
    ensure_override_ct(root, "/ppt/presentation.xml", CT_PRESENTATION)
    ensure_override_ct(root, "/ppt/slideMasters/slideMaster1.xml", CT_SLIDE_MASTER)
    ensure_override_ct(root, "/ppt/slideLayouts/slideLayout1.xml", CT_SLIDE_LAYOUT)
    ensure_override_ct(root, "/ppt/theme/theme1.xml", CT_THEME)
    ensure_override_ct(root, "/ppt/presProps.xml", CT_PRES_PROPS)
    ensure_override_ct(root, "/ppt/viewProps.xml", CT_VIEW_PROPS)
    ensure_override_ct(root, "/ppt/tableStyles.xml", CT_TABLE_STYLES)
    for index in range(1, slide_count + 1):
        ensure_override_ct(root, f"/ppt/slides/slide{index}.xml", CT_SLIDE)
    ensure_override_ct(root, "/docProps/core.xml", CT_CORE)
    ensure_override_ct(root, "/docProps/app.xml", CT_APP)
    return save_content_types(root)


def _text_value(value, what: str, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        fail(f"{what} 必须是字符串")
    if len(value) > limit:
        fail(f"{what} 太长（{len(value)} 字符，上限 {limit}）")
    return value


def normalize_slide_spec(slide, index: int = 1) -> dict:
    if not isinstance(slide, dict):
        fail(f"第 {index} 张幻灯片必须是对象")
    if slide.get("chart") or slide.get("charts"):
        fail(f"第 {index} 张幻灯片：当前实现不支持图表（chart）", "先用要点/表格/图片表达，图表可在 PowerPoint 中手动插入")
    title = _text_value(slide.get("title"), f"第 {index} 张幻灯片 title", limit=500)
    raw_bullets = slide.get("bullets")
    if raw_bullets is None:
        raw_bullets = slide.get("body")
    if raw_bullets is None:
        raw_bullets = slide.get("content", [])
    if isinstance(raw_bullets, str):
        raw_bullets = [raw_bullets]
    if not isinstance(raw_bullets, list):
        fail(f"第 {index} 张幻灯片 bullets 必须是数组")
    if len(raw_bullets) > MAX_BULLETS:
        fail(f"第 {index} 张幻灯片要点过多（上限 {MAX_BULLETS}）")
    bullets = []
    for raw in raw_bullets:
        if isinstance(raw, dict):
            bullets.append({"text": _text_value(raw.get("text"), f"第 {index} 张幻灯片要点"),
                            "level": max(0, min(8, int(raw.get("level") or 0)))})
        else:
            bullets.append({"text": _text_value(raw, f"第 {index} 张幻灯片要点"), "level": 0})
    raw_tables = slide.get("tables")
    if raw_tables is None:
        raw_tables = [slide["table"]] if slide.get("table") else []
    if not isinstance(raw_tables, list):
        fail(f"第 {index} 张幻灯片 tables 必须是数组")
    tables = []
    for raw in raw_tables:
        if isinstance(raw, list):
            raw = {"rows": raw}
        if not isinstance(raw, dict):
            fail(f"第 {index} 张幻灯片的表格必须是包含 rows 的对象")
        rows = raw.get("rows")
        if not isinstance(rows, list) or not rows:
            fail(f"第 {index} 张幻灯片的表格需要非空 rows")
        if len(rows) > MAX_TABLE_ROWS:
            fail(f"第 {index} 张幻灯片表格行数过多（上限 {MAX_TABLE_ROWS}）")
        width = 0
        clean_rows = []
        for row in rows:
            if not isinstance(row, list):
                fail(f"第 {index} 张幻灯片表格的每一行必须是数组")
            if len(row) > MAX_TABLE_COLS:
                fail(f"第 {index} 张幻灯片表格列数过多（上限 {MAX_TABLE_COLS}）")
            cells = [_text_value(cell, f"第 {index} 张幻灯片表格单元格", limit=1000) for cell in row]
            width = max(width, len(cells))
            clean_rows.append(cells)
        clean_rows = [row + [""] * (width - len(row)) for row in clean_rows]
        tables.append({"rows": clean_rows, "header": bool(raw.get("header", True))})
    raw_images = slide.get("images")
    if raw_images is None:
        raw_images = [slide["image"]] if slide.get("image") else []
    if not isinstance(raw_images, list):
        fail(f"第 {index} 张幻灯片 images 必须是数组")
    images = []
    for raw in raw_images:
        if isinstance(raw, str):
            raw = {"path": raw}
        if not isinstance(raw, dict) or not (raw.get("path") or raw.get("src")):
            fail(f"第 {index} 张幻灯片的图片需要 path")
        item = {"path": str(raw.get("path") or raw.get("src"))}
        for key in ("width", "height"):
            if raw.get(key) is not None:
                try:
                    value = int(raw.get(key))
                except (TypeError, ValueError):
                    fail(f"第 {index} 张幻灯片图片的 {key} 必须是整数")
                if value <= 0 or value > 20000:
                    fail(f"第 {index} 张幻灯片图片的 {key} 超出范围（1..20000）")
                item[key] = value
        images.append(item)
    return {"title": title, "bullets": bullets, "tables": tables, "images": images}


def _image_box(data: bytes, item: dict):
    _mime, px_w, px_h, ext = image_info(data)
    if item.get("width") and item.get("height"):
        width, height = int(item["width"]), int(item["height"])
    elif item.get("width"):
        width = int(item["width"])
        height = max(1, round(px_h * width / max(1, px_w)))
    elif item.get("height"):
        height = int(item["height"])
        width = max(1, round(px_w * height / max(1, px_h)))
    else:
        width, height = px_w, px_h
    cx, cy = width * EMU_PER_PX, height * EMU_PER_PX
    max_w, max_h = 6000000, 2800000
    scale = min(1.0, max_w / max(1, cx), max_h / max(1, cy))
    return max(1, int(cx * scale)), max(1, int(cy * scale)), ext


def _table_shape(sp_tree, sp_id: int, table: dict, x: int, y: int, cx: int, cy: int) -> None:
    rows = table["rows"]
    columns = max((len(row) for row in rows), default=1) or 1
    col_w = max(1, cx // columns)
    row_h = max(1, cy // max(1, len(rows)))
    frame = _p("graphicFrame", sp_tree)
    nv = _p("nvGraphicFramePr", frame)
    _p("cNvPr", nv, id=str(sp_id), name=f"Table {sp_id}")
    cnv = _p("cNvGraphicFramePr", nv)
    _a("graphicFrameLocks", cnv, noGrp="1")
    _p("nvPr", nv)
    xfrm = _p("xfrm", frame)
    _a("off", xfrm, x=str(x), y=str(y))
    _a("ext", xfrm, cx=str(cx), cy=str(cy))
    graphic = _a("graphic", frame)
    data = _a("graphicData", graphic, uri="http://schemas.openxmlformats.org/drawingml/2006/table")
    tbl = _a("tbl", data)
    tbl_pr = _a("tblPr", tbl, firstRow="1" if table.get("header") else "0", bandRow="1")
    _a("tableStyleId", tbl_pr).text = TABLE_STYLE_ID
    grid = _a("tblGrid", tbl)
    for _ in range(columns):
        _a("gridCol", grid, w=str(col_w))
    for row_index, row in enumerate(rows):
        tr = _a("tr", tbl, h=str(row_h))
        for cell in list(row) + [""] * (columns - len(row)):
            tc = _a("tc", tr)
            tx = _a("txBody", tc)
            _a("bodyPr", tx)
            _a("lstStyle", tx)
            add_paragraph(tx, cell, size=1400, bold=bool(table.get("header") and row_index == 0))
            _a("tcPr", tc)


def _picture_shape(sp_tree, sp_id: int, rel_id: str, name: str, x: int, y: int, cx: int, cy: int) -> None:
    pic = _p("pic", sp_tree)
    nv = _p("nvPicPr", pic)
    _p("cNvPr", nv, id=str(sp_id), name=name)
    cnv = _p("cNvPicPr", nv)
    _a("picLocks", cnv, noChangeAspect="1")
    _p("nvPr", nv)
    blip_fill = _p("blipFill", pic)
    _a("blip", blip_fill, **{R + "embed": rel_id})
    stretch = _a("stretch", blip_fill)
    _a("fillRect", stretch)
    sppr = _p("spPr", pic)
    xfrm = _a("xfrm", sppr)
    _a("off", xfrm, x=str(x), y=str(y))
    _a("ext", xfrm, cx=str(cx), cy=str(cy))
    geom = _a("prstGeom", sppr, prst="rect")
    _a("avLst", geom)


def build_slide_xml(spec: dict, *, layout_target: str, image_loader=None, media_start: int = 1):
    """构建单张幻灯片的 xml/rels/media；spec 需已 normalize。返回 dict。"""
    if not callable(image_loader):
        image_loader = None
    rels = [("rId1", REL_SLIDE_LAYOUT, layout_target)]
    media: dict[str, bytes] = {}
    next_media = int(media_start)
    loaded_images = []
    for image in spec["images"]:
        if image_loader is None:
            fail("缺少图片加载器，无法嵌入图片")
        loaded = image_loader(image)
        if not isinstance(loaded, (tuple, list)) or len(loaded) != 2:
            fail("图片加载器返回值无效（应为 (字节, 文件名)）")
        data, name = loaded
        if not isinstance(data, (bytes, bytearray)):
            fail("图片内容不是字节")
        data = bytes(data)
        cx, cy, ext = _image_box(data, image)
        rid = f"rId{len(rels) + 1}"
        rels.append((rid, REL_IMAGE, f"../media/image{next_media}.{ext}"))
        media[f"ppt/media/image{next_media}.{ext}"] = data
        loaded_images.append({"rid": rid, "name": str(name), "cx": cx, "cy": cy})
        next_media += 1
    root = _p("sld")
    csld = _p("cSld", root)
    sp_tree = _p("spTree", csld)
    _group_props(sp_tree)
    next_id = 2
    _placeholder_shape(sp_tree, next_id, "Title 1", "title", TITLE_BOX,
                       paragraphs=[spec["title"]])
    next_id += 1
    # 布局计算
    tables = spec["tables"]
    images = loaded_images
    have_other = bool(tables or images)
    count_bullets = len(spec["bullets"])
    if count_bullets:
        body_h = min(1500000, max(600000, 360000 * count_bullets)) if have_other else 4800000
    else:
        body_h = 200000 if have_other else 300000
    body_box = (BODY_BOX[0], BODY_BOX[1], BODY_BOX[2], body_h)
    _placeholder_shape(sp_tree, next_id, "Content Placeholder 2", "body", body_box, idx="1",
                       paragraphs=None)
    # 给 body 占位符填要点
    body_sp = list(sp_tree)[-1]
    body_tx = body_sp.find(P + "txBody")
    for paragraph in list(body_tx.findall(A + "p")):
        body_tx.remove(paragraph)
    if spec["bullets"]:
        for item in spec["bullets"]:
            add_paragraph(body_tx, item["text"], size=2000, bullet=True, level=item["level"])
    else:
        _a("p", body_tx)
    next_id += 1
    heights = [min(max(400000, 330000 * len(table["rows"])), 2200000) for table in tables]
    heights += [image["cy"] for image in images]
    gap = 100000
    cursor = BODY_BOX[1] + body_h + gap
    avail = CONTENT_BOTTOM - cursor - gap * max(0, len(heights) - 1)
    minimum = [300000] * len(tables) + [400000] * len(images)
    while sum(heights) > avail:
        reduced = False
        for i in range(len(heights)):
            if heights[i] > minimum[i]:
                cut = min(heights[i] - minimum[i], sum(heights) - avail)
                heights[i] -= cut
                reduced = True
                if sum(heights) <= avail:
                    break
        if not reduced:
            fail("幻灯片内容过多，放不下（要点/表格/图片总高度超出页面）",
                 "把内容拆到多张幻灯片，或减少要点/表格行数/图片尺寸")
    table_index = image_index = 0
    for item_index, table in enumerate(tables):
        height = heights[item_index]
        _table_shape(sp_tree, next_id, table, BODY_BOX[0], cursor, BODY_BOX[2], height)
        next_id += 1
        cursor += height + gap
    for item_index, image in enumerate(images):
        height = heights[len(tables) + item_index]
        width = max(1, int(image["cx"] * height / max(1, image["cy"])))
        width = min(width, BODY_BOX[2])
        _picture_shape(sp_tree, next_id, image["rid"], image["name"], BODY_BOX[0], cursor, width, height)
        next_id += 1
        cursor += height + gap
    ovr = _p("clrMapOvr", root)
    _a("masterClrMapping", ovr)
    return {"xml": xml_bytes(root), "rels": rels, "media": media, "next_media": next_media}


def build_pptx(slides, *, title: str = "", image_loader=None) -> dict[str, bytes]:
    if slides is None:
        slides = []
    if not isinstance(slides, list):
        fail("slides 必须是数组")
    if len(slides) > MAX_SLIDES:
        fail(f"幻灯片过多（{len(slides)}，上限 {MAX_SLIDES}）")
    specs = [normalize_slide_spec(slide, index) for index, slide in enumerate(slides, 1)]
    parts: dict[str, bytes] = {}
    media_exts: set[str] = set()
    presentation = _p("presentation")
    master_lst = _p("sldMasterIdLst", presentation)
    _p("sldMasterId", master_lst, id="2147483648", **{R + "id": "rId1"})
    sld_lst = _p("sldIdLst", presentation)
    pres_rels = [("rId1", REL_SLIDE_MASTER, "slideMasters/slideMaster1.xml")]
    media_start = 1
    for index, spec in enumerate(specs, 1):
        built = build_slide_xml(spec, layout_target="../slideLayouts/slideLayout1.xml",
                                image_loader=image_loader, media_start=media_start)
        media_start = built["next_media"]
        parts[f"ppt/slides/slide{index}.xml"] = built["xml"]
        parts[f"ppt/slides/_rels/slide{index}.xml.rels"] = rels_bytes(built["rels"])
        for name, data in built["media"].items():
            parts[name] = data
            media_exts.add(name.rsplit(".", 1)[-1])
        rid = f"rId{len(pres_rels) + 1}"
        pres_rels.append((rid, REL_SLIDE, f"slides/slide{index}.xml"))
        _p("sldId", sld_lst, id=str(256 + index - 1), **{R + "id": rid})
    _p("sldSz", presentation, cx=str(SLIDE_W), cy=str(SLIDE_H), type="screen16x9")
    _p("notesSz", presentation, cx="6858000", cy="9144000")
    _p("defaultTextStyle", presentation)
    extra = [("rId", REL_PRES_PROPS, "presProps.xml"), ("rId", REL_VIEW_PROPS, "viewProps.xml"),
             ("rId", REL_TABLE_STYLES, "tableStyles.xml"), ("rId", REL_THEME, "theme/theme1.xml")]
    for _tag, rel_type, target in extra:
        rid = f"rId{len(pres_rels) + 1}"
        pres_rels.append((rid, rel_type, target))
    parts["ppt/presentation.xml"] = xml_bytes(presentation)
    parts["ppt/_rels/presentation.xml.rels"] = rels_bytes(pres_rels)
    parts["ppt/slideMasters/slideMaster1.xml"] = _master_xml()
    parts["ppt/slideMasters/_rels/slideMaster1.xml.rels"] = rels_bytes([
        ("rId1", REL_SLIDE_LAYOUT, "../slideLayouts/slideLayout1.xml"),
        ("rId2", REL_THEME, "../theme/theme1.xml"),
    ])
    parts["ppt/slideLayouts/slideLayout1.xml"] = _layout_xml()
    parts["ppt/slideLayouts/_rels/slideLayout1.xml.rels"] = rels_bytes([
        ("rId1", REL_SLIDE_MASTER, "../slideMasters/slideMaster1.xml"),
    ])
    parts["ppt/theme/theme1.xml"] = _THEME_XML
    parts["ppt/presProps.xml"] = _pres_props()
    parts["ppt/viewProps.xml"] = _view_props()
    parts["ppt/tableStyles.xml"] = _table_styles()
    parts["[Content_Types].xml"] = _content_types(len(specs), media_exts)
    parts["_rels/.rels"] = rels_bytes([
        ("rId1", REL_OFFICE_DOCUMENT, "ppt/presentation.xml"),
        ("rId2", REL_CORE, "docProps/core.xml"),
        ("rId3", REL_APP, "docProps/app.xml"),
    ])
    parts["docProps/core.xml"] = _core_xml(title)
    parts["docProps/app.xml"] = _app_xml(len(specs))
    return parts




__all__ = ["build_pptx", "build_slide_xml", "normalize_slide_spec", "_image_box", "_table_shape",
           "_picture_shape"]
