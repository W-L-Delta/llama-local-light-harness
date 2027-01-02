# -*- coding: utf-8 -*-
"""PDF 文档层：xref（表/流）、对象流、页树与文档入口；对象语法/过滤器见 office_pdf_parse。"""
from __future__ import annotations

import base64
import re
from pathlib import Path

from core.office_pdf_parse import (
    OfficeError,
    PdfName,
    PdfRef,
    PdfStream,
    _Parser,
    _apply_predictor,
    _decode_flate,
    _decode_run_length,
)
from core.office_util import MAX_DOC_BYTES, fail

class PdfDoc:
    """解析后的 PDF 对象图；惰性加载对象，支持 xref 表与 xref/对象流。"""

    def __init__(self, raw: bytes, *, name: str = "PDF"):
        if not isinstance(raw, (bytes, bytearray)):
            fail("PDF 内容不是字节")
        self.raw = bytes(raw)
        self.name = name
        if len(self.raw) > MAX_DOC_BYTES:
            fail(f"PDF 太大（{len(self.raw)} 字节，上限 {MAX_DOC_BYTES}）")
        if b"%PDF-" not in self.raw[:1024]:
            fail("不是有效的 PDF：文件头缺少 %PDF-", "确认文件没有损坏/改名；导出 PDF 时须保留 .pdf 扩展名")
        self.entries: dict[int, tuple] = {}
        self.trailer: dict = {}
        self.objects: dict[int, object] = {}
        self._objstm_loaded: set[int] = set()
        self._loading: set[int] = set()
        self._load_xrefs()
        if "Encrypt" in self.trailer:
            fail("PDF 已加密，当前纯标准库后端不支持解密", "先移除 PDF 密码保护，或用其他工具另存为未加密 PDF")
        self.catalog = self._find_catalog()

    # ---- xref ----
    def _read_int_at(self, pos: int):
        parser = _Parser(self.raw, pos)
        parser.skip_ws()
        token = parser._read_regular()
        try:
            return int(token), parser.pos
        except ValueError:
            return None, pos

    def _load_xrefs(self) -> None:
        index = self.raw.rfind(b"startxref")
        if index < 0:
            fail("PDF 缺少 startxref，可能是损坏或极旧格式", "用 PDF 阅读器另存为标准 PDF 后再试")
        number, _end = self._read_int_at(index + len(b"startxref"))
        if number is None:
            fail("PDF 的 startxref 无法解析")
        visited: set[int] = set()
        offset = number
        trailers = []
        while offset is not None and offset not in visited and len(visited) < 64:
            visited.add(offset)
            if offset < 0 or offset >= len(self.raw):
                break
            try:
                trailer = self._load_one_xref(offset)
            except OfficeError:
                raise
            except Exception as exc:  # noqa: BLE001
                fail(f"PDF xref 解析失败：{type(exc).__name__}: {exc}",
                     "PDF 可能损坏或使用了未支持的交叉引用格式")
            if trailer is None:
                break
            trailers.append(trailer)
            xref_stm = trailer.get("XRefStm")
            if isinstance(xref_stm, (int, float)) and int(xref_stm) not in visited:
                try:
                    self._load_xref_stream(int(xref_stm), trailers)
                except Exception:  # noqa: BLE001 - 混合引用里的附加流失败不致命
                    pass
            prev = trailer.get("Prev")
            offset = int(prev) if isinstance(prev, (int, float)) else None
        for trailer in trailers:
            for key in ("Root", "Encrypt", "Info", "ID"):
                if key not in self.trailer and key in trailer:
                    self.trailer[key] = trailer[key]
        if not self.entries:
            fail("PDF 没有可用的交叉引用表")

    def _load_one_xref(self, offset: int):
        parser = _Parser(self.raw, offset)
        parser.skip_ws()
        if self.raw[parser.pos:parser.pos + 4] == b"xref":
            parser.pos += 4
            while True:
                parser.skip_ws()
                if parser.pos >= parser.n:
                    fail("PDF xref 表意外结束")
                if self.raw[parser.pos:parser.pos + 7] == b"trailer":
                    parser.pos += 7
                    trailer = parser.parse()
                    return trailer if isinstance(trailer, dict) else {}
                start_token = parser._read_regular()
                parser.skip_ws()
                count_token = parser._read_regular()
                try:
                    start, count = int(start_token), int(count_token)
                except ValueError:
                    fail("PDF xref 子段头无法解析")
                if count < 0 or count > 200000:
                    fail("PDF xref 条目数量异常")
                for i in range(count):
                    parser.skip_ws()
                    offset_token = parser._read_regular()
                    parser.skip_ws()
                    gen_token = parser._read_regular()
                    parser.skip_ws()
                    flag = parser._read_regular()
                    try:
                        entry_offset, gen = int(offset_token), int(gen_token)
                    except ValueError:
                        fail("PDF xref 条目无法解析")
                    number = start + i
                    if number not in self.entries:
                        if flag == b"n":
                            self.entries[number] = ("n", entry_offset, gen)
                        elif flag == b"f":
                            self.entries[number] = ("f", gen, 0)
        # xref 流
        _num, _gen, value = self._parse_indirect_at(offset)
        if not isinstance(value, PdfStream):
            fail("PDF 交叉引用流不是流对象")
        self._apply_xref_stream(value)
        return value.dict

    def _load_xref_stream(self, offset: int, _trailers) -> None:
        _num, _gen, value = self._parse_indirect_at(offset)
        if isinstance(value, PdfStream):
            self._apply_xref_stream(value)

    def _apply_xref_stream(self, stream: PdfStream) -> None:
        data = self._decode_stream_raw(stream)
        dictionary = stream.dict
        widths = self.resolve(dictionary.get("W"))
        if not isinstance(widths, list) or len(widths) < 3:
            fail("PDF xref 流缺少 W 数组")
        try:
            widths = [int(item) for item in widths[:3]]
        except (TypeError, ValueError):
            fail("PDF xref 流 W 数组无效")
        index = self.resolve(dictionary.get("Index"))
        if not isinstance(index, list):
            index = [0, int(self.resolve(dictionary.get("Size")) or 0)]
        row_len = max(1, sum(widths))
        pos = 0
        for pair in range(0, len(index) - 1, 2):
            start = int(index[pair])
            count = int(index[pair + 1])
            for i in range(count):
                if pos + row_len > len(data):
                    break
                row = data[pos:pos + row_len]
                pos += row_len
                fields = []
                cursor = 0
                for width in widths:
                    fields.append(int.from_bytes(row[cursor:cursor + width], "big") if width else None)
                    cursor += width
                kind = fields[0] if widths[0] else 1
                number = start + i
                if number in self.entries:
                    continue
                if kind == 1:
                    self.entries[number] = ("n", fields[1] or 0, fields[2] or 0)
                elif kind == 2:
                    self.entries[number] = ("objstm", fields[1] or 0, fields[2] or 0)
                elif kind == 0:
                    self.entries[number] = ("f", fields[2] or 0, 0)

    # ---- 对象解析 ----
    def _parse_indirect_at(self, offset: int):
        data = self.raw
        parser = _Parser(data, offset)
        parser.skip_ws()
        num_token = parser._read_regular()
        parser.skip_ws()
        gen_token = parser._read_regular()
        parser.skip_ws()
        keyword = parser._read_regular()
        if keyword != b"obj":
            fail(f"偏移 {offset} 不是间接对象")
        try:
            num, gen = int(num_token), int(gen_token)
        except ValueError:
            fail(f"偏移 {offset} 的对象头无法解析")
        value = parser.parse()
        parser.skip_ws()
        if isinstance(value, dict) and data[parser.pos:parser.pos + 6] == b"stream":
            parser.pos += 6
            if data[parser.pos:parser.pos + 2] == b"\r\n":
                parser.pos += 2
            elif parser.pos < len(data) and data[parser.pos] in b"\n\r":
                parser.pos += 1
            length = value.get("Length")
            if isinstance(length, PdfRef):
                length = self.resolve(length)
            if not isinstance(length, int) or length < 0:
                length = None
            if length is not None and parser.pos + length <= len(data):
                raw = data[parser.pos:parser.pos + length]
                after = parser.pos + length
            else:
                end = data.find(b"endstream", parser.pos)
                if end < 0:
                    end = len(data)
                raw = data[parser.pos:end]
                if raw.endswith(b"\r\n"):
                    raw = raw[:-2]
                elif raw.endswith(b"\n") or raw.endswith(b"\r"):
                    raw = raw[:-1]
                after = end
            value = PdfStream(value, raw)
        return num, gen, value

    def get(self, num: int):
        if num in self.objects:
            return self.objects[num]
        entry = self.entries.get(num)
        if not entry:
            return None
        if entry[0] == "f":
            return None
        if entry[0] == "n":
            if num in self._loading:
                return None
            self._loading.add(num)
            try:
                _n, _g, value = self._parse_indirect_at(entry[1])
                self.objects[num] = value
                return value
            except OfficeError:
                raise
            except Exception:  # noqa: BLE001
                return None
            finally:
                self._loading.discard(num)
        if entry[0] == "objstm":
            self._load_objstm(entry[1])
            return self.objects.get(num)
        return None

    def _load_objstm(self, number: int) -> None:
        if number in self._objstm_loaded:
            return
        self._objstm_loaded.add(number)
        stream = self.get(number)
        if not isinstance(stream, PdfStream):
            return
        data = self._decode_stream_raw(stream)
        count = int(self.resolve(stream.dict.get("N")) or 0)
        first = int(self.resolve(stream.dict.get("First")) or 0)
        header = _Parser(data[:first])
        pairs = []
        for _ in range(count):
            try:
                header.skip_ws()
                obj_num = int(header._read_regular())
                header.skip_ws()
                off = int(header._read_regular())
                pairs.append((obj_num, off))
            except (ValueError, TypeError):
                break
        for obj_num, off in pairs:
            if obj_num in self.objects:
                continue
            try:
                self.objects[obj_num] = _Parser(data, first + off).parse()
            except Exception:  # noqa: BLE001
                continue

    def resolve(self, value, depth: int = 0):
        while isinstance(value, PdfRef):
            if depth > 64:
                return None
            value = self.get(value.num)
            depth += 1
        return value

    def _find_catalog(self):
        root = self.resolve(self.trailer.get("Root"))
        if isinstance(root, dict):
            return root
        for number in list(self.entries):
            value = self.get(number)
            if isinstance(value, dict) and value.get("Type") == "Catalog":
                return value
        fail("PDF 缺少可用的 Catalog（Root）", "文件可能损坏；用 PDF 阅读器另存后再试")

    # ---- 流解码 ----
    def _decode_stream_raw(self, stream: PdfStream) -> bytes:
        filters = self.resolve(stream.dict.get("Filter"))
        if filters is None:
            return stream.data
        if not isinstance(filters, list):
            filters = [filters]
        parms = self.resolve(stream.dict.get("DecodeParms"))
        if not isinstance(parms, list):
            parms = [parms] * len(filters)
        data = stream.data
        for index, item in enumerate(filters):
            name = str(item)
            if name in ("FlateDecode", "Fl"):
                data = _decode_flate(data)
            elif name in ("ASCIIHexDecode", "AHx"):
                raw = re.sub(rb"\s+", b"", data).split(b">")[0]
                if len(raw) % 2:
                    raw += b"0"
                data = bytes.fromhex(raw.decode("ascii"))
            elif name in ("ASCII85Decode", "A85"):
                try:
                    data = base64.a85decode(data.strip(), adobe=True)
                except ValueError as exc:
                    fail(f"PDF ASCII85 解码失败：{exc}")
            elif name in ("RunLengthDecode", "RL"):
                data = _decode_run_length(data)
            else:
                fail(f"PDF 使用了不支持的流过滤器：{name}", "用 PDF 工具另存为未压缩/Flate 压缩的标准 PDF 后再试")
            parm = parms[index] if index < len(parms) else None
            if isinstance(self.resolve(parm), dict):
                data = _apply_predictor(data, self.resolve(parm))
        return data

    def decode_stream(self, stream: PdfStream) -> bytes:
        return self._decode_stream_raw(stream)

    # ---- 页树 ----
    def pages(self) -> list[dict]:
        if not isinstance(self.catalog, dict) or "Pages" not in self.catalog:
            fail("PDF Catalog 缺少 Pages")
        result: list[dict] = []
        seen: set[int] = set()

        def walk(node_ref, inherited: dict, depth: int):
            if depth > 64:
                fail("PDF 页树过深，文件可能损坏")
            if isinstance(node_ref, PdfRef) and node_ref.num in seen:
                fail("PDF 页树出现循环引用")
            if isinstance(node_ref, PdfRef):
                seen.add(node_ref.num)
            node = self.resolve(node_ref)
            if not isinstance(node, dict):
                fail("PDF 页树节点无效")
            merged = dict(inherited)
            for key in ("Resources", "MediaBox", "CropBox", "Rotate"):
                if key in node:
                    merged[key] = node[key]
            kids = self.resolve(node.get("Kids"))
            if node.get("Type") == "Pages" or isinstance(kids, list):
                if not isinstance(kids, list):
                    fail("PDF Pages 节点缺少 Kids")
                for kid in kids:
                    walk(kid, merged, depth + 1)
            else:
                result.append({"ref": node_ref, "dict": node, "inherited": merged})

        walk(self.catalog.get("Pages"), {}, 0)
        return result

    def page_count(self) -> int:
        return len(self.pages())


def open_pdf(path) -> PdfDoc:
    target = Path(path)
    try:
        st = target.stat()
    except OSError as exc:
        fail(f"文件无法访问：{target}（{type(exc).__name__}: {exc}）")
    if not target.is_file():
        fail(f"不是文件：{target}")
    if st.st_size == 0:
        fail(f"文件为空：{target}")
    if st.st_size > MAX_DOC_BYTES:
        fail(f"PDF 太大（{st.st_size} 字节，上限 {MAX_DOC_BYTES}）")
    return PdfDoc(target.read_bytes(), name=target.name)


__all__ = ["PdfDoc", "PdfName", "PdfRef", "PdfStream", "open_pdf"]