# -*- coding: utf-8 -*-
"""PDF 页操作：提取/合并/旋转/拆分。纯标准库重写对象图，输出经典 xref 表。

只复制页对象可达的对象图；丢弃页注释（链接/表单字段）与缩略图，避免悬空引用。
加密/损坏/未支持编码的 PDF fail-closed，绝不改原文件。
"""
from __future__ import annotations

from pathlib import Path

from core.office_pdf import PdfDoc, PdfName, PdfRef, PdfStream, open_pdf
from core.office_util import fail

_PDF_WS = b"\x00\t\n\x0c\r "
_PDF_DELIMS = b"()<>[]{}/%"


def _name_bytes(name: str) -> bytes:
    raw = str(name).encode("latin-1", "replace")
    out = bytearray()
    for byte in raw:
        if byte <= 0x20 or byte >= 0x7F or byte in _PDF_DELIMS or byte == 0x23:
            out.extend(f"#{byte:02X}".encode("ascii"))
        else:
            out.append(byte)
    return bytes(out)


def _serialize(value) -> bytes:
    if value is None:
        return b"null"
    if value is True:
        return b"true"
    if value is False:
        return b"false"
    if isinstance(value, PdfRef):
        return f"{value.num} 0 R".encode("ascii")
    if isinstance(value, PdfName):
        return b"/" + _name_bytes(value)
    if isinstance(value, bool):
        return b"true" if value else b"false"
    if isinstance(value, int):
        return str(value).encode("ascii")
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return b"0"
        text = repr(value)
        return text.encode("ascii")
    if isinstance(value, (bytes, bytearray)):
        return b"<" + bytes(value).hex().upper().encode("ascii") + b">"
    if isinstance(value, str):
        return _name_bytes(value)  # 仅未知关键字；正常名字已是 PdfName
    if isinstance(value, list):
        return b"[" + b" ".join(_serialize(item) for item in value) + b"]"
    if isinstance(value, PdfStream):
        dictionary = dict(value.dict)
        dictionary["Length"] = len(value.data)
        return _serialize(dictionary) + b"\nstream\n" + value.data + b"\nendstream"
    if isinstance(value, dict):
        parts = [b"<<"]
        for key, item in value.items():
            parts.append(b"/" + _name_bytes(str(key)) + b" " + _serialize(item))
        parts.append(b">>")
        return b" ".join(parts)
    fail(f"PDF 对象包含无法序列化的类型：{type(value).__name__}")


class _Builder:
    def __init__(self):
        self.objects: list = []
        self.maps: dict[int, dict[int, int]] = {}

    def add(self, value) -> int:
        self.objects.append(value)
        return len(self.objects)

    def _reserve(self) -> int:
        self.objects.append(None)
        return len(self.objects)

    def copy_value(self, doc: PdfDoc, value, depth: int = 0):
        if depth > 100:
            fail("PDF 对象嵌套过深，文件可能损坏")
        if isinstance(value, PdfRef):
            return self.copy_ref(doc, value, depth)
        if isinstance(value, PdfStream):
            copied = {}
            for key, item in value.dict.items():
                if key == "Length":
                    continue
                copied[key] = self.copy_value(doc, item, depth + 1)
            return PdfStream(copied, value.data)
        if isinstance(value, dict):
            return {key: self.copy_value(doc, item, depth + 1) for key, item in value.items()}
        if isinstance(value, list):
            return [self.copy_value(doc, item, depth + 1) for item in value]
        return value

    def copy_ref(self, doc: PdfDoc, ref: PdfRef, depth: int = 0) -> PdfRef | None:
        mapping = self.maps.setdefault(id(doc), {})
        if ref.num in mapping:
            return PdfRef(mapping[ref.num], 0)
        source = doc.get(ref.num)
        if source is None:
            return None
        new_num = self._reserve()
        mapping[ref.num] = new_num
        self.objects[new_num - 1] = self.copy_value(doc, source, depth + 1)
        return PdfRef(new_num, 0)

    def copy_page(self, doc: PdfDoc, page: dict, *, rotate: int | None = None) -> PdfRef:
        mapping = self.maps.setdefault(id(doc), {})
        page_ref = page.get("ref")
        old_num = page_ref.num if isinstance(page_ref, PdfRef) else None
        if old_num is not None and old_num in mapping:
            return PdfRef(mapping[old_num], 0)
        new_num = self._reserve()
        if old_num is not None:
            mapping[old_num] = new_num
        source = page["dict"]
        inherited = page.get("inherited") or {}
        value: dict = {}
        skip = {"Parent", "Annots", "B", "StructParents", "Thumb", "Tabs"}
        for key, item in source.items():
            if key in skip:
                continue
            value[key] = self.copy_value(doc, item)
        for key in ("Resources", "MediaBox", "CropBox", "Rotate"):
            if key not in value and key in inherited:
                value[key] = self.copy_value(doc, inherited[key])
        value["Type"] = PdfName("Page")
        if rotate is not None:
            value["Rotate"] = int(rotate)
        self.objects[new_num - 1] = value
        return PdfRef(new_num, 0)

    def finish(self, page_refs: list[PdfRef]) -> bytes:
        pages_num = self.add({"Type": PdfName("Pages"), "Kids": list(page_refs),
                              "Count": len(page_refs)})
        root_num = self.add({"Type": PdfName("Catalog"), "Pages": PdfRef(pages_num, 0)})
        output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for number, value in enumerate(self.objects, 1):
            offsets.append(len(output))
            output.extend(f"{number} 0 obj\n".encode("ascii"))
            output.extend(_serialize(value))
            output.extend(b"\nendobj\n")
        xref_offset = len(output)
        output.extend(f"xref\n0 {len(self.objects) + 1}\n".encode("ascii"))
        output.extend(b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
        output.extend(
            f"trailer\n<< /Size {len(self.objects) + 1} /Root {root_num} 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii"))
        return bytes(output)


def _build_page_subset(doc: PdfDoc, page_numbers: list[int], rotations: dict[int, int] | None,
                       builder: _Builder) -> list[PdfRef]:
    pages = doc.pages()
    refs = []
    for number in page_numbers:
        if number < 1 or number > len(pages):
            fail(f"页码超出范围：{number}（共 {len(pages)} 页）")
        page = pages[number - 1]
        rotate = None
        if rotations and number in rotations:
            rotate = rotations[number]
        refs.append(builder.copy_page(doc, page, rotate=rotate))
    return refs


def extract_pages(path, page_numbers: list[int]) -> bytes:
    doc = open_pdf(path)
    builder = _Builder()
    refs = _build_page_subset(doc, list(page_numbers), None, builder)
    return builder.finish(refs)


def rotate_pages(path, page_numbers: list[int], angle: int) -> bytes:
    doc = open_pdf(path)
    pages = doc.pages()
    if not isinstance(angle, int) or angle % 90 != 0:
        fail("旋转角度必须是 90/180/270 的整数倍")
    angle = angle % 360
    if angle == 0:
        return extract_pages(path, list(range(1, len(pages) + 1)))
    rotations = {}
    for number in page_numbers:
        if number < 1 or number > len(pages):
            fail(f"页码超出范围：{number}（共 {len(pages)} 页）")
        current = pages[number - 1]["inherited"].get("Rotate")
        try:
            current_value = int(current or 0)
        except (TypeError, ValueError):
            current_value = 0
        rotations[number] = (current_value + angle) % 360
    builder = _Builder()
    selected = set(page_numbers)
    refs = []
    for index, page in enumerate(pages, 1):
        if index in selected:
            refs.append(builder.copy_page(doc, page, rotate=rotations[index]))
        else:
            refs.append(builder.copy_page(doc, page))
    return builder.finish(refs)


def merge_pdfs(paths) -> bytes:
    builders = _Builder()
    refs: list[PdfRef] = []
    total = 0
    for path in paths:
        doc = open_pdf(path)
        pages = doc.pages()
        total += len(pages)
        if total > 2000:
            fail("合并后页数超过上限（2000）")
        for number in range(1, len(pages) + 1):
            refs.append(builders.copy_page(doc, pages[number - 1]))
    return builders.finish(refs)


def pdf_page_count(path) -> int:
    return open_pdf(path).page_count()


__all__ = ["extract_pages", "merge_pdfs", "pdf_page_count", "rotate_pages"]
