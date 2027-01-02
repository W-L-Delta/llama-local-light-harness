# -*- coding: utf-8 -*-
"""PDF 文本抽取：内容流 BT/ET、Tj/TJ、ToUnicode CMap、Form XObject 递归。

纯标准库；只处理文本型 PDF。扫描版/纯图片页没有可提取文本时明确报错。
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from core.office_pdf import PdfStream, _Parser, open_pdf
from core.office_util import fail, parse_range

_DIGITS = b"+-.0123456789"
_CJK_COMPAT_RANGES = (
    (0x2E80, 0x2EFF),    # CJK Radicals Supplement
    (0x2F00, 0x2FDF),    # Kangxi Radicals
    (0xF900, 0xFAFF),    # CJK Compatibility Ideographs
    (0x2F800, 0x2FA1F),  # CJK Compatibility Ideographs Supplement
)


def _normalize_cjk_compat(text: str) -> str:
    """把字体 ToUnicode 中的部首/兼容汉字规范化成统一汉字（如 ⽂ → 文）。"""
    chars = []
    for ch in text:
        code = ord(ch)
        if any(start <= code <= end for start, end in _CJK_COMPAT_RANGES):
            chars.append(unicodedata.normalize("NFKC", ch))
        else:
            chars.append(ch)
    return "".join(chars)


class FontDecoder:
    def __init__(self, mapping: dict | None, lengths: list[int] | None, fallback: str):
        self.mapping = mapping or {}
        self.lengths = lengths or ([1] if fallback else [2])
        self.fallback = fallback

    def decode(self, data: bytes) -> str:
        if not data:
            return ""
        if not self.mapping:
            if not self.fallback:
                return ""
            return data.decode(self.fallback, "replace")
        out = []
        i = 0
        n = len(data)
        while i < n:
            matched = False
            for length in self.lengths:
                if i + length <= n:
                    code = int.from_bytes(data[i:i + length], "big")
                    value = self.mapping.get(code)
                    if value is not None:
                        out.append(value)
                        i += length
                        matched = True
                        break
            if not matched:
                length = min(self.lengths[0], n - i)
                chunk = data[i:i + length]
                if self.fallback:
                    out.append(chunk.decode(self.fallback, "replace"))
                i += length
        return "".join(out)


def _units(hex_text: str) -> list[int]:
    raw = bytes.fromhex(hex_text)
    if len(raw) % 2:
        raw += b"\x00"
    return [int.from_bytes(raw[i:i + 2], "big") for i in range(0, len(raw), 2)]


def _utf16_str(hex_text: str) -> str:
    raw = bytes.fromhex(hex_text)
    if len(raw) % 2:
        raw += b"\x00"
    try:
        return raw.decode("utf-16-be")
    except UnicodeDecodeError:
        return raw.decode("utf-16-be", "replace")


def _parse_tounicode(data: bytes) -> tuple[dict[int, str], list[int]]:
    text = data.decode("latin-1", "replace")
    mapping: dict[int, str] = {}
    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for source, dest in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            try:
                mapping[int(source, 16)] = _utf16_str(dest)
            except ValueError:
                continue
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        pattern = re.compile(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(\[(.*?)\]|<([0-9A-Fa-f]+)>)", re.S)
        for match in pattern.finditer(block):
            try:
                start, end = int(match.group(1), 16), int(match.group(2), 16)
            except ValueError:
                continue
            if end < start or end - start > 65535:
                continue
            if match.group(4) is not None:
                dests = re.findall(r"<([0-9A-Fa-f]+)>", match.group(4))
                for offset, dest in enumerate(dests):
                    if start + offset <= end:
                        mapping[start + offset] = _utf16_str(dest)
            else:
                base = _units(match.group(5))
                if not base:
                    continue
                for code in range(start, end + 1):
                    units = list(base)
                    units[-1] += code - start
                    try:
                        mapping[code] = b"".join(unit.to_bytes(2, "big") for unit in units).decode(
                            "utf-16-be", "replace")
                    except (ValueError, OverflowError):
                        continue
    lengths = set()
    for block in re.findall(r"begincodespacerange(.*?)endcodespacerange", text, re.S):
        for source, _dest in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            size = max(1, len(source) // 2)
            if 1 <= size <= 4:
                lengths.add(size)
    return mapping, sorted(lengths)


def _font_decoder(doc, font_ref, cache: dict) -> FontDecoder:
    key = font_ref.num if hasattr(font_ref, "num") else id(font_ref)
    if key in cache:
        return cache[key]
    font = doc.resolve(font_ref)
    if not isinstance(font, dict):
        decoder = FontDecoder({}, [1], "latin-1")
        cache[key] = decoder
        return decoder
    mapping: dict[int, str] = {}
    lengths: list[int] = []
    try:
        to_unicode = doc.resolve(font.get("ToUnicode"))
        if isinstance(to_unicode, PdfStream):
            mapping, lengths = _parse_tounicode(doc.decode_stream(to_unicode))
    except Exception:  # noqa: BLE001 - 单个字体映射失败不影响其他文字
        mapping, lengths = {}, []
    subtype = str(font.get("Subtype") or "")
    encoding = doc.resolve(font.get("Encoding"))
    fallback = "latin-1"
    if isinstance(encoding, str):
        if "WinAnsi" in encoding:
            fallback = "cp1252"
        elif "MacRoman" in encoding:
            fallback = "mac_roman"
    if subtype == "Type0":
        if not mapping:
            fallback = ""
        lengths = lengths or [2]
    else:
        lengths = lengths or [1]
    decoder = FontDecoder(mapping, lengths, fallback)
    cache[key] = decoder
    return decoder


def _content_tokens(data: bytes, doc):
    """产出 (操作数列表, 操作符)；跳过内联图片二进制。"""
    parser = _Parser(data)
    operands: list = []
    while True:
        parser.skip_ws()
        if parser.pos >= parser.n:
            break
        c = data[parser.pos]
        if c in b"/[(<" or c in _DIGITS:
            try:
                operands.append(parser.parse())
            except Exception:  # noqa: BLE001
                parser.pos += 1
            continue
        word = parser._read_regular()
        if not word:
            parser.pos += 1
            continue
        operator = word.decode("latin-1")
        if operator == "BI":
            id_pos = data.find(b"ID", parser.pos)
            if id_pos >= 0:
                end = data.find(b"EI", id_pos + 2)
                parser.pos = end + 2 if end >= 0 else parser.n
            operands = []
            continue
        yield operands, operator
        operands = []


def _number(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _extract_stream(doc, data: bytes, resources, font_cache: dict, out: list,
                    depth: int = 0, seen: set | None = None) -> None:
    if depth > 4:
        return
    seen = seen if seen is not None else set()
    fonts_value = doc.resolve(resources.get("Font")) if isinstance(resources, dict) else None
    fonts = fonts_value if isinstance(fonts_value, dict) else {}
    xobjects_value = doc.resolve(resources.get("XObject")) if isinstance(resources, dict) else None
    xobjects = xobjects_value if isinstance(xobjects_value, dict) else {}
    decoders: dict[str, FontDecoder] = {}
    current = FontDecoder({}, [1], "latin-1")
    font_size = 12.0
    last_y = None
    last_x = None

    def emit(text: str) -> None:
        if text:
            out.append(text)

    for operands, operator in _content_tokens(data, doc):
        if operator == "Tf" and len(operands) >= 2:
            name = str(operands[-2])
            font_size = max(1.0, _number(operands[-1], 12.0))
            ref = fonts.get(name)
            current = _font_decoder(doc, ref, font_cache) if ref is not None else FontDecoder(
                {}, [1], "latin-1")
        elif operator in ("Td", "TD") and len(operands) >= 2:
            tx, ty = _number(operands[-2]), _number(operands[-1])
            if abs(ty) > 0.5:
                out.append("\n")
            elif tx > font_size * 1.5:
                out.append(" ")
        elif operator == "Tm" and len(operands) >= 6:
            x, y = _number(operands[-2]), _number(operands[-1])
            if last_y is not None and abs(y - last_y) > 0.5:
                out.append("\n")
            elif last_x is not None and x - last_x > font_size * 1.5:
                out.append(" ")
            last_x, last_y = x, y
        elif operator == "T*":
            out.append("\n")
        elif operator == "Tj" and operands:
            value = operands[-1]
            if isinstance(value, (bytes, bytearray)):
                emit(current.decode(bytes(value)))
        elif operator == "TJ" and operands:
            items = operands[-1]
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, (bytes, bytearray)):
                        emit(current.decode(bytes(item)))
                    elif isinstance(item, (int, float)) and item < -150:
                        out.append(" ")
        elif operator in ("'", '"') and operands:
            out.append("\n")
            value = operands[-1]
            if isinstance(value, (bytes, bytearray)):
                emit(current.decode(bytes(value)))
        elif operator == "Do" and operands:
            name = str(operands[-1])
            ref = xobjects.get(name)
            key = ref.num if hasattr(ref, "num") else None
            if key is not None and key in seen:
                continue
            stream = doc.resolve(ref)
            if not isinstance(stream, PdfStream) or str(stream.dict.get("Subtype") or "") != "Form":
                continue
            try:
                form_data = doc.decode_stream(stream)
            except Exception:  # noqa: BLE001
                continue
            form_resources = doc.resolve(stream.dict.get("Resources"))
            if not isinstance(form_resources, dict):
                form_resources = resources
            if key is not None:
                seen.add(key)
            _extract_stream(doc, form_data, form_resources, font_cache, out, depth + 1, seen)


def _page_text(doc, page: dict, font_cache: dict) -> str:
    contents = doc.resolve(page["dict"].get("Contents"))
    items = contents if isinstance(contents, list) else [page["dict"].get("Contents")]
    chunks: list[bytes] = []
    for item in items:
        stream = doc.resolve(item)
        if isinstance(stream, PdfStream):
            try:
                chunks.append(doc.decode_stream(stream))
            except Exception as exc:  # noqa: BLE001
                fail(f"PDF 页面内容流解码失败：{type(exc).__name__}: {exc}",
                     "PDF 可能损坏或使用了未支持的压缩方式；用 PDF 工具另存后再试")
    if not chunks:
        return ""
    resources = doc.resolve(page["inherited"].get("Resources"))
    if not isinstance(resources, dict):
        resources = {}
    out: list[str] = []
    _extract_stream(doc, b"\n".join(chunks), resources, font_cache, out)
    text = _normalize_cjk_compat("".join(out)).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _page_texts(path, pages=None):
    doc = open_pdf(path)
    all_pages = doc.pages()
    total = len(all_pages)
    if total == 0:
        fail("PDF 没有页面", "文件可能损坏；用 PDF 阅读器另存后再试")
    selected = parse_range(pages, total, label="页码") if pages is not None else list(range(1, total + 1))
    font_cache: dict = {}
    texts = []
    for number in selected:
        page = all_pages[number - 1]
        texts.append((number, _page_text(doc, page, font_cache)))
    return total, selected, texts


def read_pdf(path, *, pages=None):
    """读 PDF → (头部摘要, 结构化文本行)。纯文本型；扫描版明确失败。"""
    total, selected, texts = _page_texts(path, pages)
    lines = []
    any_text = False
    for number, text in texts:
        lines.append(f"[第 {number} 页]")
        if text.strip():
            any_text = True
            lines.extend(text.splitlines())
        else:
            lines.append("（本页没有可提取的文本）")
    if not any_text:
        fail("PDF 没有可提取的文本（可能是扫描版/图片型 PDF）",
             "本工具不做 OCR；请提供带文本层的 PDF，或先用 OCR 生成文本层")
    header = f"PDF: {Path(str(path)).name}（共 {total} 页；已读取 {len(selected)} 页）"
    return header, lines


__all__ = ["FontDecoder", "read_pdf", "_page_texts"]
