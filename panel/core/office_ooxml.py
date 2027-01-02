# -*- coding: utf-8 -*-
"""OOXML 底层：ZIP 包读写、XML 命名空间、关系/内容类型与跨 run 文字替换。

第三方依赖为零。编辑时保留原包除目标部件外的全部条目，写回用原子替换。
"""
from __future__ import annotations

import bisect
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from core.office_util import (
    MAX_DOC_BYTES,
    MAX_PACKAGE_BYTES,
    MAX_PART_BYTES,
    MAX_ZIP_ENTRIES,
    OfficeError,
    atomic_write_bytes,
    fail,
)

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
    "wne": "http://schemas.microsoft.com/office/word/2006/wordml",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "v": "urn:schemas-microsoft-com:vml",
    "o": "urn:schemas-microsoft-com:office:office",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "p14": "http://schemas.microsoft.com/office/powerpoint/2010/main",
    "a14": "http://schemas.microsoft.com/office/drawing/2010/main",
    "wpc": "http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas",
    "w16cex": "http://schemas.microsoft.com/office/word/2018/wordml/cex",
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
    "dcmitype": "http://purl.org/dc/dcmitype/",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
}
for _prefix, _uri in NS.items():
    ET.register_namespace(_prefix, _uri)

REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
REL_OFFICE_DOCUMENT = OFFICE_REL + "/officeDocument"
REL_CORE = PKG_REL + "/metadata/core-properties"
REL_APP = OFFICE_REL + "/extended-properties"
CT_CORE = "application/vnd.openxmlformats-package.core-properties+xml"
CT_APP = "application/vnd.openxmlformats-officedocument.extended-properties+xml"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

_BAD_PART_CHARS = re.compile(r"[\x00-\x1f]")


def _valid_part_name(name: str) -> bool:
    if not isinstance(name, str) or not name or len(name) > 512:
        return False
    if name.startswith("/") or "\\" in name or _BAD_PART_CHARS.search(name):
        return False
    if re.match(r"^[A-Za-z]:", name):
        return False
    return all(part not in ("..", "") for part in name.split("/"))


def read_package(path) -> dict[str, bytes]:
    """读取 OOXML zip 全部条目为 {部件名: 字节}；带体积/条目上限与损坏保护。"""
    target = Path(path)
    try:
        st = target.stat()
    except OSError as exc:
        fail(f"文件无法访问：{target}（{type(exc).__name__}: {exc}）")
    if not target.is_file():
        fail(f"不是文件：{target}")
    if st.st_size == 0:
        fail(f"文件为空：{target}", "确认保存成功；必要时重新导出该文档")
    if st.st_size > MAX_DOC_BYTES:
        fail(f"文件太大（{st.st_size} 字节，上限 {MAX_DOC_BYTES}）",
             "先拆分成多个较小文档，或只把需要处理的页/表另存为新文件")
    try:
        archive = zipfile.ZipFile(target, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        fail(f"不是有效的 OOXML 压缩包（{type(exc).__name__}: {exc}）",
             "确认扩展名与实际格式一致；旧 .doc/.xls 需先另存为 .docx/.xlsx")
    parts: dict[str, bytes] = {}
    total = 0
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            fail(f"压缩包条目过多（{len(infos)}，上限 {MAX_ZIP_ENTRIES}）")
        for info in infos:
            if info.is_dir():
                continue
            name = info.filename
            if not _valid_part_name(name):
                fail(f"压缩包内有非法部件名：{name!r}", "文件可能被篡改，拒绝处理")
            if info.flag_bits & 0x1:
                fail("文档已加密，当前不支持解密", "请先移除密码保护后再处理")
            if info.file_size > MAX_PART_BYTES:
                fail(f"部件过大：{name}（{info.file_size} 字节）")
            total += info.file_size
            if total > MAX_PACKAGE_BYTES:
                fail(f"解压后总大小超过上限（{MAX_PACKAGE_BYTES} 字节）")
            try:
                data = archive.read(info)
            except (zipfile.BadZipFile, RuntimeError, OSError, ValueError) as exc:
                fail(f"读取部件 {name} 失败：{type(exc).__name__}: {exc}",
                     "压缩包可能损坏；重新导出该文档后再试")
            if len(data) > MAX_PART_BYTES:
                fail(f"部件过大：{name}")
            parts[name] = data
    if "[Content_Types].xml" not in parts:
        fail("缺少 [Content_Types].xml，不是有效的 OOXML 文档",
             "确认文件实际是 .docx/.xlsx/.pptx，而不是改了扩展名的其他文件")
    return parts


def write_package(path, parts: dict[str, bytes], *, changed_hint: str = "") -> bool:
    """把部件写成 zip 并原子替换目标；内容与原文件一致时返回 False（不写盘）。"""
    target = Path(path)
    if not isinstance(parts, dict) or "[Content_Types].xml" not in parts:
        fail("内部错误：OOXML 部件缺少 [Content_Types].xml")
    names = sorted(parts, key=lambda n: (n != "[Content_Types].xml", n))
    total = 0
    for name in names:
        data = parts[name]
        if not _valid_part_name(name):
            fail(f"内部错误：非法部件名 {name!r}")
        if not isinstance(data, (bytes, bytearray)):
            fail(f"内部错误：部件 {name} 不是字节")
        total += len(data)
        if total > MAX_PACKAGE_BYTES:
            fail(f"生成内容超过上限（{MAX_PACKAGE_BYTES} 字节）")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in names:
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, bytes(parts[name]))
    blob = buffer.getvalue()
    try:
        if target.is_file() and target.read_bytes() == blob:
            return False
    except OSError:
        pass
    try:
        atomic_write_bytes(target, blob)
    except OSError as exc:
        fail(f"写入失败：{target}（{type(exc).__name__}: {exc}）",
             "确认文件没有被其他程序独占打开，且磁盘空间足够")
    return True


def xml_parse(data: bytes, what: str = "XML"):
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        fail(f"{what} 解析失败：{exc}", "文件可能已损坏；请用对应软件重新导出后再试")


def xml_bytes(elem, *, default_ns: str | None = None) -> bytes:
    if default_ns:
        ET.register_namespace("", default_ns)
    body = ET.tostring(elem, encoding="utf-8")
    return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n' + body


def xml_safe_text(text) -> str:
    """去掉 XML 1.0 不允许的控制字符与孤立代理项。"""
    value = "" if text is None else str(text)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", value)


def qname(ns_key: str, local: str) -> str:
    return "{" + NS[ns_key] + "}" + local


def local_name(tag) -> str:
    return str(tag).rsplit("}", 1)[-1]


def text_of(elem) -> str:
    """拼接某元素内所有文本节点（Word 的 w:t / PPT 的 a:t）。"""
    if elem is None:
        return ""
    return "".join((node.text or "") for node in elem.iter() if local_name(node.tag) == "t")


# ---- 关系与内容类型 ----
def rels_bytes(items) -> bytes:
    root = ET.Element("{" + REL_NS + "}Relationships")
    for rel_id, rel_type, target in items:
        ET.SubElement(root, "{" + REL_NS + "}Relationship",
                      {"Id": rel_id, "Type": rel_type, "Target": target})
    return xml_bytes(root, default_ns=REL_NS)


def parse_rels(data: bytes, what: str = "关系文件") -> dict[str, dict]:
    root = xml_parse(data, what)
    out: dict[str, dict] = {}
    for node in root:
        if local_name(node.tag) != "Relationship":
            continue
        rid = node.get("Id")
        if rid:
            out[rid] = {"type": node.get("Type") or "", "target": node.get("Target") or "",
                        "mode": node.get("TargetMode") or ""}
    return out


def load_content_types(parts: dict[str, bytes]):
    data = parts.get("[Content_Types].xml")
    if data is None:
        fail("缺少 [Content_Types].xml")
    return xml_parse(data, "[Content_Types].xml")


def save_content_types(root) -> bytes:
    return xml_bytes(root, default_ns=CT_NS)


def _ct_tag(local: str) -> str:
    return "{" + CT_NS + "}" + local


def ensure_default_ct(root, ext: str, content_type: str) -> None:
    ext = ext.lstrip(".").lower()
    for node in root:
        if local_name(node.tag) == "Default" and (node.get("Extension") or "").lower() == ext:
            return
    ET.SubElement(root, _ct_tag("Default"), {"Extension": ext, "ContentType": content_type})


def ensure_override_ct(root, part_name: str, content_type: str) -> None:
    if not part_name.startswith("/"):
        part_name = "/" + part_name
    for node in root:
        if local_name(node.tag) == "Override" and node.get("PartName") == part_name:
            node.set("ContentType", content_type)
            return
    ET.SubElement(root, _ct_tag("Override"), {"PartName": part_name, "ContentType": content_type})


def remove_override_ct(root, part_name: str) -> None:
    if not part_name.startswith("/"):
        part_name = "/" + part_name
    for node in list(root):
        if local_name(node.tag) == "Override" and node.get("PartName") == part_name:
            root.remove(node)


# ---- 跨 run 文字替换（保留第一个命中 run 的格式） ----
def replace_in_text_elements(elements, old: str, new, replace_all: bool = True) -> int:
    """在一段文字的若干文本元素（w:t / a:t）里替换；可跨 run。返回替换次数。"""
    elems = [elem for elem in elements if elem is not None]
    if not elems or not old:
        return 0
    replacement = xml_safe_text(new)
    texts = [elem.text or "" for elem in elems]
    full = "".join(texts)
    if old not in full:
        return 0
    starts: list[int] = []
    pos = 0
    while True:
        found = full.find(old, pos)
        if found < 0:
            break
        starts.append(found)
        pos = found + len(old)
        if not replace_all:
            break
    if not starts:
        return 0
    ends: list[int] = []
    running = 0
    for text in texts:
        running += len(text)
        ends.append(running)
    out = list(texts)
    for start in reversed(starts):
        end = start + len(old)
        j0 = bisect.bisect_right(ends, start)
        off_s = start - (ends[j0 - 1] if j0 > 0 else 0)
        j1 = bisect.bisect_right(ends, end - 1)
        off_e = end - (ends[j1 - 1] if j1 > 0 else 0)
        if j0 >= len(out) or j1 >= len(out):
            continue
        if j0 == j1:
            out[j0] = out[j0][:off_s] + replacement + out[j0][off_e:]
        else:
            out[j0] = out[j0][:off_s] + replacement
            for k in range(j0 + 1, j1):
                out[k] = ""
            out[j1] = out[j1][off_e:]
    for elem, text in zip(elems, out, strict=True):
        elem.text = text
        if text != text.strip():
            elem.set(XML_SPACE, "preserve")
    return len(starts)


def replace_in_paragraph(paragraph, tag_local: str, old: str, new, replace_all: bool = True) -> int:
    elems = [node for node in paragraph.iter() if local_name(node.tag) == tag_local]
    return replace_in_text_elements(elems, old, new, replace_all)


def text_of_paragraph(paragraph, tag_local: str = "t") -> str:
    chunks: list[str] = []
    for node in paragraph.iter():
        name = local_name(node.tag)
        if name == tag_local:
            chunks.append(node.text or "")
        elif name == "tab":
            chunks.append("\t")
        elif name in ("br", "cr"):
            chunks.append("\n")
    return "".join(chunks)


__all__ = [
    "CT_APP", "CT_CORE", "CT_NS", "NS", "OFFICE_REL", "REL_APP", "REL_CORE",
    "REL_NS", "REL_OFFICE_DOCUMENT", "XML_SPACE", "OfficeError",
    "ensure_default_ct", "ensure_override_ct", "load_content_types", "local_name",
    "parse_rels", "qname", "read_package", "rels_bytes", "remove_override_ct",
    "replace_in_paragraph", "replace_in_text_elements", "save_content_types",
    "text_of", "text_of_paragraph", "write_package", "xml_bytes", "xml_parse",
    "xml_safe_text",
]
