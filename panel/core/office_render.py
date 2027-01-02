# -*- coding: utf-8 -*-
"""把 Markdown/HTML/DOCX/XLSX/PPTX 渲染为 HTML，供 export_pdf 交给浏览器打印。

只做内容级渲染（标题/段落/列表/表格/图片），不追求与 Office 像素级一致。
"""
from __future__ import annotations

import base64
import html as html_mod
import re

from core.office_content import html_to_text, parse_markdown, plain_inline
from core.office_docx import _docx_blocks
from core.office_ooxml import parse_rels, read_package
from core.office_pptx import resolve_part as pptx_resolve
from core.office_pptx import slide_blocks
from core.office_pptx import presentation_slides
from core.office_util import fail, image_info
from core.office_xlsx import (
    _display_cell,
    _shared_strings,
    cell_ref,
    parse_ref,
    resolve_part,
    workbook_sheets,
)

_CSS = (
    "@page{size:A4;margin:16mm}"
    "body{font-family:'Segoe UI','Microsoft YaHei',sans-serif;font-size:11pt;line-height:1.55;"
    "color:#111;margin:0}"
    "h1,h2,h3,h4,h5,h6{line-height:1.25;margin:1.1em 0 .5em}"
    "h1{font-size:22pt}h2{font-size:18pt}h3{font-size:15pt}h4{font-size:13pt}"
    "p{margin:.45em 0}ul,ol{margin:.4em 0 .6em 1.5em}li{margin:.15em 0}"
    "table{border-collapse:collapse;width:100%;margin:.6em 0;font-size:10pt}"
    "th,td{border:1px solid #999;padding:4px 7px;text-align:left;vertical-align:top}"
    "th{background:#eef1f5}pre{white-space:pre-wrap;background:#f5f5f5;padding:8px;border-radius:4px}"
    "img{max-width:100%;max-height:220mm;display:block;margin:.5em 0}"
    ".slide{page-break-after:always}.slide:last-child{page-break-after:auto}"
    ".title{text-align:center}"
    ".sheet-note{color:#555;font-size:9pt;margin:.2em 0 .5em}"
)


def _esc(value) -> str:
    return html_mod.escape(str(value if value is not None else ""), quote=True)


def _data_uri(data: bytes) -> str:
    mime, _w, _h, _ext = image_info(data)
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _wrapper(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        f"<title>{_esc(title)}</title><style>{_CSS}</style></head><body>{body}</body></html>"
    )


def _text_html(text: str) -> str:
    return _esc(text).replace("\n", "<br>")


def markdown_blocks_html(blocks, image_loader=None) -> str:
    out: list[str] = []
    list_open = ""
    for block in blocks:
        kind = block["type"]
        if kind != "list" and list_open:
            out.append(f"</{list_open}>")
            list_open = ""
        if kind == "title":
            out.append(f"<h1 class=\"title\">{_esc(block['text'])}</h1>")
        elif kind == "heading":
            level = max(1, min(6, int(block["level"])))
            out.append(f"<h{level}>{_esc(block['text'])}</h{level}>")
        elif kind == "paragraph":
            out.append(f"<p>{_text_html(block['text'])}</p>")
        elif kind == "code":
            out.append(f"<pre>{_esc(block['text'])}</pre>")
        elif kind == "list":
            tag = "ol" if block.get("ordered") else "ul"
            list_open = tag
            out.append(f"<{tag}>")
            for item in block["items"]:
                level = max(0, int(item.get("level") or 0))
                style = f" style=\"margin-left:{level * 1.2:.1f}em\"" if level else ""
                out.append(f"<li{style}>{_text_html(item['text'])}</li>")
            out.append(f"</{tag}>")
            list_open = ""
        elif kind == "table":
            out.append(_html_table(block["rows"], header=bool(block.get("header", True))))
        elif kind == "image":
            alt = _esc(block.get("alt") or "")
            loaded = image_loader(block) if callable(image_loader) else None
            if loaded and isinstance(loaded, (tuple, list)) and len(loaded) == 2:
                try:
                    out.append(f"<img src=\"{_data_uri(bytes(loaded[0]))}\" alt=\"{alt}\">")
                except Exception:  # noqa: BLE001
                    out.append(f"<p>[图片：{alt}]</p>")
            else:
                out.append(f"<p>[图片：{alt}]</p>")
    if list_open:
        out.append(f"</{list_open}>")
    return "\n".join(out)


def _html_table(rows, *, header: bool) -> str:
    parts = ["<table>"]
    for index, row in enumerate(rows):
        parts.append("<tr>")
        tag = "th" if header and index == 0 else "td"
        for cell in row:
            parts.append(f"<{tag}>{_text_html(cell)}</{tag}>")
        parts.append("</tr>")
    parts.append("</table>")
    return "".join(parts)


def markdown_to_html(text: str, *, title: str = "", image_loader=None) -> str:
    body = markdown_blocks_html(parse_markdown(text), image_loader=image_loader)
    return _wrapper(title or "文档", body)


def markdown_to_text(text: str) -> str:
    lines: list[str] = []
    for block in parse_markdown(text):
        kind = block["type"]
        if kind == "heading":
            lines.append("#" * int(block["level"]) + " " + block["text"])
        elif kind == "title":
            lines.append(block["text"])
        elif kind == "paragraph":
            lines.append(block["text"])
        elif kind == "code":
            lines.append(block["text"])
        elif kind == "list":
            for index, item in enumerate(block["items"], 1):
                marker = f"{index}." if block.get("ordered") else "-"
                lines.append("  " * int(item.get("level") or 0) + f"{marker} {item['text']}")
        elif kind == "table":
            for row in block["rows"]:
                lines.append(" | ".join(row))
        elif kind == "image":
            lines.append("[图片：" + str(block.get("alt") or "") + "]")
    return "\n".join(lines)


def docx_to_html(parts: dict[str, bytes]) -> str:
    blocks = _docx_blocks(parts)
    rels = parse_rels(parts.get("word/_rels/document.xml.rels", b""), "document.xml.rels") \
        if "word/_rels/document.xml.rels" in parts else {}
    media_cache: dict[str, str] = {}

    def image_tag(rel_id: str) -> str:
        if rel_id in media_cache:
            return media_cache[rel_id]
        rel = rels.get(rel_id)
        if not rel:
            return ""
        path = resolve_part("word", rel.get("target") or "")
        data = parts.get(path)
        if not data:
            return ""
        try:
            tag = f"<img src=\"{_data_uri(data)}\" alt=\"\">"
        except Exception:  # noqa: BLE001
            tag = ""
        media_cache[rel_id] = tag
        return tag

    out: list[str] = []
    list_tag = ""
    for block in blocks:
        kind = block["kind"]
        if kind != "p" or not block.get("list"):
            if list_tag:
                out.append(f"</{list_tag}>")
                list_tag = ""
        if kind == "tbl":
            out.append(_html_table(block["rows"], header=False))
            continue
        text = block.get("text") or ""
        images = "".join(image_tag(rel_id) for rel_id in block.get("images") or [])
        if kind == "heading":
            level = max(1, min(6, int(block["level"])))
            out.append(f"<h{level}>{_esc(text)}</h{level}>")
        elif kind == "title":
            out.append(f"<h1 class=\"title\">{_esc(text)}</h1>")
        elif block.get("list"):
            tag = "ol" if block["list"]["ordered"] else "ul"
            if tag != list_tag:
                if list_tag:
                    out.append(f"</{list_tag}>")
                out.append(f"<{tag}>")
                list_tag = tag
            level = max(0, int(block["list"].get("level") or 0))
            style = f" style=\"margin-left:{level * 1.2:.1f}em\"" if level else ""
            out.append(f"<li{style}>{_esc(text)}{images}</li>")
        else:
            out.append(f"<p>{_text_html(text)}{images}</p>")
    if list_tag:
        out.append(f"</{list_tag}>")
    return "\n".join(out)


def xlsx_to_html(parts: dict[str, bytes]) -> str:
    targets = workbook_sheets(parts)
    shared = _shared_strings(parts)
    out: list[str] = []
    for target in targets:
        data = parts.get(target["path"])
        if data is None:
            continue
        from core.office_ooxml import xml_parse
        from core.office_xlsx import S
        root = xml_parse(data, target["path"])
        cells: dict[int, dict[int, str]] = {}
        for row in root.iter(S + "row"):
            for cell in row.findall(S + "c"):
                ref = cell.get("r") or ""
                try:
                    row_no, col_no = parse_ref(ref)
                except Exception:  # noqa: BLE001
                    continue
                text = _display_cell(cell, shared)
                if text is None or text == "":
                    continue
                cells.setdefault(row_no, {})[col_no] = text
        out.append(f"<h2>{_esc(target['name'])}</h2>")
        if not cells:
            out.append("<p class=\"sheet-note\">（空工作表）</p>")
            continue
        max_row = max(cells)
        max_col = max(max(cols) for cols in cells.values())
        rows = []
        for row_no in range(1, max_row + 1):
            rows.append([cells.get(row_no, {}).get(col_no, "") for col_no in range(1, max_col + 1)])
        out.append(_html_table(rows, header=False))
    return "\n".join(out)


def pptx_to_html(parts: dict[str, bytes]) -> str:
    targets = presentation_slides(parts)
    out: list[str] = []
    from core.office_ooxml import xml_parse
    for target in targets:
        data = parts.get(target["path"])
        if data is None:
            continue
        root = xml_parse(data, target["path"])
        info = slide_blocks(root)
        out.append("<section class=\"slide\">")
        if info["title"]:
            out.append(f"<h1>{_esc(info['title'])}</h1>")
        bullets = [p for p in info["paragraphs"] if p.get("bullet")]
        plain = [p for p in info["paragraphs"] if not p.get("bullet")]
        for paragraph in plain:
            out.append(f"<p>{_text_html(paragraph['text'])}</p>")
        if bullets:
            out.append("<ul>")
            for paragraph in bullets:
                level = max(0, int(paragraph.get("level") or 0))
                style = f" style=\"margin-left:{level * 1.2:.1f}em\"" if level else ""
                out.append(f"<li{style}>{_text_html(paragraph['text'])}</li>")
            out.append("</ul>")
        for rows in info["tables"]:
            out.append(_html_table(rows, header=True))
        # 图片：按幻灯片 rels 取 image 关系
        directory, filename = target["path"].rsplit("/", 1)
        rel_path = f"{directory}/_rels/{filename}.rels"
        if rel_path in parts:
            rels = parse_rels(parts[rel_path], rel_path)
            for rel in rels.values():
                rel_type = rel.get("type") or ""
                if not rel_type.endswith("/image"):
                    continue
                media_path = pptx_resolve(directory, rel.get("target") or "")
                image_data = parts.get(media_path)
                if image_data:
                    try:
                        out.append(f"<img src=\"{_data_uri(image_data)}\" alt=\"\">")
                    except Exception:  # noqa: BLE001
                        pass
        if not info["title"] and not info["paragraphs"] and not info["tables"]:
            out.append(f"<p class=\"sheet-note\">（空幻灯片）</p>")
        out.append("</section>")
    return "\n".join(out)


def build_html(source, kind: str, *, image_loader=None) -> str:
    """根据类型读文件并生成完整 HTML 文档。"""
    if kind == "markdown":
        from pathlib import Path
        raw = Path(source).read_text(encoding="utf-8-sig", errors="replace")
        return markdown_to_html(raw, title=Path(source).stem, image_loader=image_loader)
    if kind == "html":
        from pathlib import Path
        raw = Path(source).read_text(encoding="utf-8-sig", errors="replace")
        if re.search(r"<html[\s>]", raw, re.I):
            return raw
        return _wrapper(Path(source).stem, raw)
    parts = read_package(source)
    if kind == "docx":
        return _wrapper("文档", docx_to_html(parts))
    if kind == "xlsx":
        return _wrapper("工作簿", xlsx_to_html(parts))
    if kind == "pptx":
        return _wrapper("演示文稿", pptx_to_html(parts))
    fail(f"不支持的导出格式：{kind or '未知'}")


def html_text(source_html: str) -> str:
    return html_to_text(source_html)


__all__ = ["build_html", "docx_to_html", "html_text", "markdown_to_html", "markdown_to_text",
           "pptx_to_html", "xlsx_to_html"]
