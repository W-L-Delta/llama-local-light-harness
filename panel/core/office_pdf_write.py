# -*- coding: utf-8 -*-
"""纯标准库的最小 PDF 写入器：把纯文本按 A4 分页写成单字体 PDF。

只作为 export_pdf 在没有 Edge/Chromium 时的降级后端（Markdown/HTML 提取文本），
不追求排版还原；中文使用非嵌入 CID 字体 STSong-Light（由阅读器替换显示）。
"""
from __future__ import annotations

from core.office_util import fail

PAGE_W, PAGE_H = 595, 842
MARGIN = 50
FONT_SIZE = 11
LEADING = 15
MAX_PAGES = 500


def _char_width(char: str) -> float:
    if ord(char) > 0x2E7F:
        return FONT_SIZE
    return FONT_SIZE * 0.52


def _wrap(text: str, max_width: float) -> list[str]:
    lines: list[str] = []
    usable = max(60.0, PAGE_W - 2 * MARGIN)
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not raw_line.strip():
            lines.append("")
            continue
        current = ""
        width = 0.0
        for char in raw_line:
            char_width = _char_width(char)
            if current and width + char_width > usable:
                lines.append(current)
                current = ""
                width = 0.0
            current += char
            width += char_width
        if current:
            lines.append(current)
    return lines


def _hex_text(text: str) -> str:
    safe = "".join(char if ord(char) <= 0xFFFF else "?" for char in text)
    return "<" + safe.encode("utf-16-be").hex().upper() + ">"


def _pdf_string(text: str) -> bytes:
    return b"(" + text.encode("latin-1", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def text_to_pdf(text: str, *, title: str = "") -> bytes:
    lines = _wrap(str(text or ""), PAGE_W - 2 * MARGIN)
    lines_per_page = max(1, int((PAGE_H - 2 * MARGIN) // LEADING))
    pages = [lines[i:i + lines_per_page] for i in range(0, len(lines), lines_per_page)] or [[]]
    if len(pages) > MAX_PAGES:
        fail(f"降级 PDF 页数过多（{len(pages)}，上限 {MAX_PAGES}）",
             "缩小输入内容，或安装 Edge/Chromium 以使用浏览器打印后端")
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_num = add(b"")  # 占位
    pages_num = add(b"")
    page_nums = []
    content_nums = []
    for page_lines in pages:
        commands = ["BT", f"/F1 {FONT_SIZE} Tf", f"{LEADING} TL",
                    f"1 0 0 1 {MARGIN} {PAGE_H - MARGIN} Tm"]
        if not page_lines:
            commands.append("ET")
        else:
            for index, line in enumerate(page_lines):
                if index:
                    commands.append("T*")
                if line:
                    commands.append(f"{_hex_text(line)} Tj")
            commands.append("ET")
        stream = "\n".join(commands).encode("ascii")
        content_num = add(b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n"
                          + stream + b"\nendstream")
        content_nums.append(content_num)
    # 字体对象
    used_chars = sorted({char for line in lines for char in line if ord(char) <= 0xFFFF})
    cmap_lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0000> <FFFF>",
        "endcodespacerange",
    ]
    for offset in range(0, len(used_chars), 100):
        chunk = used_chars[offset:offset + 100]
        cmap_lines.append(f"{len(chunk)} beginbfchar")
        for char in chunk:
            code = f"{ord(char):04X}"
            cmap_lines.append(f"<{code}> <{code}>")
        cmap_lines.append("endbfchar")
    cmap_lines.extend(["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"])
    cmap = "\n".join(cmap_lines).encode("ascii")
    cmap_num = add(b"<< /Length " + str(len(cmap)).encode("ascii") + b" >>\nstream\n"
                   + cmap + b"\nendstream")
    descriptor_num = add(
        b"<< /Type /FontDescriptor /FontName /STSong-Light /Flags 6 "
        b"/FontBBox [-25 -254 1000 880] /ItalicAngle 0 /Ascent 880 /Descent -120 "
        b"/CapHeight 880 /StemV 93 >>")
    cid_font_num = add(
        b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> "
        + f"/FontDescriptor {descriptor_num} 0 R /DW 1000 >>".encode("ascii"))
    font_num = add(
        b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H "
        + f"/DescendantFonts [{cid_font_num} 0 R] /ToUnicode {cmap_num} 0 R >>".encode("ascii"))
    for _page_lines, content_num in zip(pages, content_nums, strict=True):
        page_num = add(
            b"<< /Type /Page /Parent " + f"{pages_num} 0 R".encode("ascii")
            + f" /MediaBox [0 0 {PAGE_W} {PAGE_H}] /Resources << /Font << /F1 {font_num} 0 R >> >> "
              f"/Contents {content_num} 0 R >>".encode("ascii"))
        page_nums.append(page_num)
    objects[catalog_num - 1] = f"<< /Type /Catalog /Pages {pages_num} 0 R >>".encode("ascii")
    kids = " ".join(f"{num} 0 R" for num in page_nums)
    objects[pages_num - 1] = (
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_nums)} >>".encode("ascii"))
    info_num = add(b"<< /Producer (TLH Office Tools) /Title " + _pdf_string(title or "") + b" >>")
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode("ascii"))
        output.extend(body)
        output.extend(b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_num} 0 R /Info {info_num} 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii"))
    return bytes(output)


__all__ = ["text_to_pdf"]
