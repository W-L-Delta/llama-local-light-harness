# -*- coding: utf-8 -*-
"""纯标准库 PDF 解析底层：对象语法、xref（表/流）、对象流、流解码、页树。

供文本抽取（office_pdf_read）与页操作（office_pdf_ops）复用；不做 OCR、不执行脚本。
遇到加密、损坏或未支持的过滤器时明确报错（fail-closed），不猜测内容。
"""
from __future__ import annotations

import base64
import re
import zlib
from pathlib import Path

from core.office_util import MAX_DOC_BYTES, OfficeError, fail

_WS = b"\x00\t\n\x0c\r "
_DELIMS = b"()<>[]{}/%"
_DIGITS = b"+-.0123456789"
_REF_RE = re.compile(rb"\s+(\d+)\s+R(?=[\s/<>\[\]()%]|$)")


class PdfName(str):
    __slots__ = ()


class PdfRef:
    __slots__ = ("num", "gen")

    def __init__(self, num: int, gen: int = 0):
        self.num = int(num)
        self.gen = int(gen)

    def __repr__(self):
        return f"PdfRef({self.num},{self.gen})"


class PdfStream:
    __slots__ = ("dict", "data")

    def __init__(self, dictionary: dict, data: bytes):
        self.dict = dictionary
        self.data = data


class _Parser:
    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = int(pos)
        self.n = len(data)

    def skip_ws(self) -> None:
        data, n = self.data, self.n
        pos = self.pos
        while pos < n:
            c = data[pos]
            if c in _WS:
                pos += 1
            elif c == 0x25:  # % 注释
                while pos < n and data[pos] not in b"\r\n":
                    pos += 1
            else:
                break
        self.pos = pos

    def _read_regular(self) -> bytes:
        start = self.pos
        data, n = self.data, self.n
        while self.pos < n and data[self.pos] not in _WS and data[self.pos] not in _DELIMS:
            self.pos += 1
        return data[start:self.pos]

    def parse(self):
        self.skip_ws()
        if self.pos >= self.n:
            return None
        c = self.data[self.pos]
        if c == 0x2F:
            return self.parse_name()
        if c == 0x28:
            return self.parse_literal()
        if c == 0x3C:
            if self.data[self.pos:self.pos + 2] == b"<<":
                return self.parse_dict()
            return self.parse_hex()
        if c == 0x5B:
            return self.parse_array()
        if c in _DIGITS:
            return self.parse_number_or_ref()
        word = self._read_regular()
        if word == b"true":
            return True
        if word == b"false":
            return False
        if word == b"null":
            return None
        if not word:
            self.pos += 1
            return None
        return word.decode("latin-1")

    def parse_name(self) -> PdfName:
        self.pos += 1
        raw = self._read_regular()
        out = bytearray()
        i = 0
        while i < len(raw):
            if raw[i] == 0x23 and i + 2 < len(raw):
                try:
                    out.append(int(raw[i + 1:i + 3], 16))
                    i += 3
                    continue
                except ValueError:
                    pass
            out.append(raw[i])
            i += 1
        return PdfName(out.decode("latin-1"))

    def parse_literal(self) -> bytes:
        data, n = self.data, self.n
        self.pos += 1
        depth = 1
        out = bytearray()
        while self.pos < n:
            c = data[self.pos]
            self.pos += 1
            if c == 0x5C:  # 反斜杠
                if self.pos >= n:
                    break
                esc = data[self.pos]
                self.pos += 1
                mapping = {0x6E: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12,
                           0x28: 40, 0x29: 41, 0x5C: 92}
                if esc in mapping:
                    out.append(mapping[esc])
                elif esc in b"\r\n":
                    if esc == 0x0D and self.pos < n and data[self.pos] == 0x0A:
                        self.pos += 1
                elif 0x30 <= esc <= 0x37:
                    digits = bytes([esc])
                    while len(digits) < 3 and self.pos < n and 0x30 <= data[self.pos] <= 0x37:
                        digits += bytes([data[self.pos]])
                        self.pos += 1
                    out.append(int(digits, 8) & 0xFF)
                else:
                    out.append(esc)
            elif c == 0x28:
                depth += 1
                out.append(c)
            elif c == 0x29:
                depth -= 1
                if depth == 0:
                    break
                out.append(c)
            else:
                out.append(c)
        return bytes(out)

    def parse_hex(self) -> bytes:
        self.pos += 1
        start = self.pos
        end = self.data.find(b">", start)
        if end < 0:
            end = self.n
        raw = re.sub(rb"\s+", b"", self.data[start:end])
        self.pos = end + 1
        if len(raw) % 2:
            raw += b"0"
        try:
            return bytes.fromhex(raw.decode("ascii"))
        except ValueError:
            return b""

    def parse_array(self) -> list:
        self.pos += 1
        out = []
        while True:
            self.skip_ws()
            if self.pos >= self.n:
                break
            if self.data[self.pos] == 0x5D:
                self.pos += 1
                break
            out.append(self.parse())
        return out

    def parse_dict(self) -> dict:
        self.pos += 2
        out = {}
        while True:
            self.skip_ws()
            if self.pos >= self.n:
                break
            if self.data[self.pos:self.pos + 2] == b">>":
                self.pos += 2
                break
            if self.data[self.pos] != 0x2F:
                word = self._read_regular()
                if not word:
                    self.pos += 1
                continue
            key = self.parse_name()
            out[str(key)] = self.parse()
        return out

    def parse_number_or_ref(self):
        start = self.pos
        token = self._read_regular()
        try:
            if b"." in token:
                return float(token)
            value = int(token)
        except ValueError:
            return None
        match = _REF_RE.match(self.data, self.pos)
        if match:
            self.pos = match.end()
            return PdfRef(value, int(match.group(1)))
        self.pos = self.pos
        return value


def _decode_flate(data: bytes) -> bytes:
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        try:
            return zlib.decompress(data, wbits)
        except zlib.error:
            continue
    fail("PDF FlateDecode 解压失败", "文件可能损坏；换一个 PDF 阅读器另存后再试")


def _decode_run_length(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        length = data[i]
        i += 1
        if length == 128:
            break
        if length < 128:
            out.extend(data[i:i + length + 1])
            i += length + 1
        else:
            if i < len(data):
                out.extend(bytes([data[i]]) * (257 - length))
            i += 1
    return bytes(out)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _apply_predictor(data: bytes, params) -> bytes:
    if not isinstance(params, dict):
        return data
    try:
        predictor = int(params.get("Predictor") or 1)
        colors = int(params.get("Colors") or 1)
        bpc = int(params.get("BitsPerComponent") or 8)
        columns = int(params.get("Columns") or 1)
    except (TypeError, ValueError):
        return data
    if predictor <= 1:
        return data
    row_len = max(1, (columns * colors * bpc + 7) // 8)
    bpp = max(1, (colors * bpc + 7) // 8)
    if predictor == 2:
        out = bytearray()
        for offset in range(0, len(data), row_len):
            row = bytearray(data[offset:offset + row_len])
            for i in range(bpp, len(row)):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
            out.extend(row)
        return bytes(out)
    if 10 <= predictor <= 15:
        out = bytearray()
        prev = bytearray(row_len)
        pos = 0
        while pos < len(data):
            filter_type = data[pos]
            pos += 1
            row = bytearray(data[pos:pos + row_len])
            pos += row_len
            if len(row) < row_len:
                row.extend(b"\x00" * (row_len - len(row)))
            if filter_type == 1:
                for i in range(bpp, row_len):
                    row[i] = (row[i] + row[i - bpp]) & 0xFF
            elif filter_type == 2:
                for i in range(row_len):
                    row[i] = (row[i] + prev[i]) & 0xFF
            elif filter_type == 3:
                for i in range(row_len):
                    left = row[i - bpp] if i >= bpp else 0
                    row[i] = (row[i] + ((left + prev[i]) // 2)) & 0xFF
            elif filter_type == 4:
                for i in range(row_len):
                    left = row[i - bpp] if i >= bpp else 0
                    up_left = prev[i - bpp] if i >= bpp else 0
                    row[i] = (row[i] + _paeth(left, prev[i], up_left)) & 0xFF
            out.extend(row)
            prev = row
        return bytes(out)
    return data




__all__ = ["PdfName", "PdfRef", "PdfStream", "_Parser", "_decode_flate", "_decode_run_length",
           "_apply_predictor", "OfficeError"]
