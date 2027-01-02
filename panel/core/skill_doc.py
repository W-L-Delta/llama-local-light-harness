# -*- coding: utf-8 -*-
"""技能 `.md` 的 frontmatter 解析（纯函数、仅标准库）。

只支持 `name` / `description` 两个顶层字符串字段；正文才是指令。解析失败时
返回 ``parse_error`` 并把整份文本作为正文回退，文件不会因此从清单消失。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_OPEN = "---"
_CLOSES = ("---", "...")
_KEY_RE = re.compile(r"^([A-Za-z0-9_\-]+)\s*:(.*)$")
_COMMENT_RE = re.compile(r"(?<=\s)#")


def filename_stem(filename: str) -> str:
    """取显示名兜底：去路径、去扩展名；空名退回 ``skill``。"""
    name = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    return Path(name).stem or "skill"


def _plain_value(text: str) -> str:
    match = _COMMENT_RE.search(text)
    if match:
        text = text[:match.start()]
    return text.strip()


def _block_scalar(rest: str, lines: list[str], index: int) -> tuple[str, int]:
    """`|` / `>` 块标量：收集后续缩进行，去掉公共缩进后按行/折叠拼接。"""
    style = rest[:1]
    block: list[str] = []
    i = index + 1
    while i < len(lines):
        line = lines[i]
        if line.strip() and not line[0].isspace():
            break
        block.append(line)
        i += 1
    while block and not block[-1].strip():
        block.pop()
    nonblank = [line for line in block if line.strip()]
    if not nonblank:
        return "", i
    indent = min(len(line) - len(line.lstrip(" \t")) for line in nonblank)
    dedented = [line[indent:] if len(line) >= indent else "" for line in block]
    if style == "|":
        return "\n".join(dedented).strip("\n"), i
    out = ""
    for line in dedented:
        if not line.strip():
            out += "\n"
        else:
            if out and not out.endswith("\n"):
                out += " "
            out += line.strip()
    return out.strip(), i


def _parse_scalar(rest: str, lines: list[str], index: int) -> tuple[str, int]:
    """解析一个顶层字段的值；返回 (值, 下一行下标)。只接受字符串。"""
    text = rest.strip()
    if text[:1] in ("|", ">"):
        return _block_scalar(text, lines, index)
    if text[:1] == "'":
        chars: list[str] = []
        i = 1
        while i < len(text):
            ch = text[i]
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    chars.append("'")
                    i += 2
                    continue
                tail = text[i + 1:].strip()
                if tail and not tail.startswith("#"):
                    raise ValueError("引号后有多余内容")
                return "".join(chars), index + 1
            chars.append(ch)
            i += 1
        raise ValueError("单引号未闭合")
    if text[:1] == '"':
        escaped = False
        closing = -1
        for i in range(1, len(text)):
            ch = text[i]
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                closing = i
                break
        if closing < 0:
            raise ValueError("双引号未闭合")
        try:
            value = json.loads(text[:closing + 1])
        except ValueError as exc:
            raise ValueError("双引号字符串转义无效") from exc
        if not isinstance(value, str):
            raise ValueError("name/description 必须是字符串")
        tail = text[closing + 1:].strip()
        if tail and not tail.startswith("#"):
            raise ValueError("引号后有多余内容")
        return value, index + 1
    if text[:1] in ("[", "{"):
        raise ValueError("name/description 仅支持字符串，不支持列表或映射")
    if text[:1] in ("&", "*", "!"):
        raise ValueError("不支持 YAML 别名/标签")
    return _plain_value(text), index + 1


def _parse_mapping(lines: list[str]) -> dict[str, str]:
    meta: dict[str, str] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        if line[0].isspace():
            raise ValueError(f"第 {i + 2} 行缩进没有对应的键")
        match = _KEY_RE.match(line)
        if not match:
            raise ValueError(f"第 {i + 2} 行不是 key: value")
        key = match.group(1).strip().lower()
        if key in ("name", "description"):
            value, nxt = _parse_scalar(match.group(2), lines, i)
            meta[key] = value
            i = nxt
            continue
        # 其余键（如 tags / metadata）不影响注入：连同其缩进块一起跳过。
        i += 1
        while i < len(lines) and (not lines[i].strip() or lines[i][0].isspace()):
            i += 1
    return meta


def parse_skill_text(text: str, filename: str = "") -> dict:
    """解析技能文本 → {name, description, body, parse_error}。

    * 没有 frontmatter：整份文本是正文，显示名取文件名去扩展名；
    * frontmatter 损坏/缺结束标记：``parse_error`` 非空，正文回退为整份文本；
    * 合法 frontmatter：只把关闭标记之后的部分作为正文，description 不进正文。
    """
    raw = str(text or "")
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    stem = filename_stem(filename)
    fallback = {"name": stem, "description": "", "body": raw.strip(), "parse_error": ""}
    lines = raw.splitlines()
    if not lines or lines[0].strip() != _OPEN:
        return fallback
    close = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() in _CLOSES:
            close = idx
            break
    if close < 0:
        fallback["parse_error"] = "frontmatter 缺少结束标记（---），已按全文作为正文"
        return fallback
    try:
        meta = _parse_mapping(lines[1:close])
    except ValueError as exc:
        fallback["parse_error"] = "frontmatter 解析失败：" + str(exc) + "；已按全文作为正文"
        return fallback
    body = "\n".join(lines[close + 1:]).strip()
    name = str(meta.get("name") or "").strip() or stem
    return {
        "name": name,
        "description": str(meta.get("description") or "").strip(),
        "body": body,
        "parse_error": "",
    }
