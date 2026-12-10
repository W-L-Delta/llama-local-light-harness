# -*- coding: utf-8 -*-
"""极简 unified diff 应用器（apply_patch 工具的核心，纯函数，便于单测）。

只支持工具真正需要的子集：
    @@ -旧起始,旧行数 +新起始,新行数 @@
    上下文行（前缀空格）、删除行（-）、新增行（+）
`---`/`+++` 文件头会被忽略；``\\ No newline at end of file`` 会被忽略。
不猜测偏移：上下文必须逐字匹配，错一行就报错，避免"贴错位置还以为成功"。
"""
from __future__ import annotations

import re

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class PatchError(ValueError):
    """补丁无法应用（格式错/上下文不匹配）。"""


def _split(text: str) -> list[str]:
    return text.split("\n")



def is_create_patch(diff: str) -> bool:
    """是否是"纯新增"补丁：只有 + 行，且 hunk 从 -0,0 开始（可用来新建文件）。"""
    seen_hunk = False
    seen_add = False
    for line in diff.replace("\r\n", "\n").split("\n"):
        if not line.strip() or line.startswith(("--- ", "+++ ", "\\")):
            continue
        m = HUNK_RE.match(line)
        if m:
            if int(m.group(1)) != 0:
                return False
            seen_hunk = True
            continue
        if not seen_hunk or not line.startswith("+"):
            return False
        seen_add = True
    return seen_hunk and seen_add

def apply_unified(text: str, diff: str) -> str:
    """把 unified diff 应用到 text，返回新文本；失败抛 PatchError。"""
    if not isinstance(diff, str) or not diff.strip():
        raise PatchError("补丁是空的")
    # 统一按 LF 处理行，最后再还原：否则 Windows 的 CRLF 文件里每行都带 \r，
    # 补丁里的上下文永远匹配不上（真实踩过）。
    crlf = "\r\n" in text
    # 混用换行时不做归一化：还原会把你没动过的 LF 行也改成 CRLF（审计发现的问题）
    if crlf and re.search(r"(?<!\r)\n", text):
        raise PatchError("文件混用了 CRLF 与 LF，请先统一换行再打补丁")
    text = text.replace("\r\n", "\n")
    diff = diff.replace("\r\n", "\n")
    src = _split(text)
    trailing = text.endswith("\n")
    out: list[str] = []
    cursor = 0                     # src 中尚未复制到的位置
    i = 0
    lines = diff.split("\n")
    hunks = 0

    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("--- ") or line.startswith("+++ "):
            i += 1
            continue
        m = HUNK_RE.match(line)
        if not m:
            raise PatchError(f"第 {i + 1} 行不是合法的 hunk 头：{line[:80]}")
        hunks += 1
        old_start = int(m.group(1))
        old_count = int(m.group(2) or 1)
        i += 1

        # 跳过 hunk 头之前的内容：hunk 的旧起始行是 1-based。
        # 行数为 0 的 hunk 是「插入」，unified diff 约定 -N,0 表示在第 N 行之后插入
        # （-0,0 表示文件开头），这里不能简单减一，否则开头插入会越界、末尾会插错位置。
        start = old_start if old_count == 0 else old_start - 1
        if start < cursor:
            raise PatchError(f"hunk 起点重叠：第 {old_start} 行已在之前的补丁里")
        out.extend(src[cursor:start])
        cursor = start
        seen_old = 0
        while i < len(lines) and not HUNK_RE.match(lines[i]):
            body = lines[i]
            if body.startswith("\\"):          # \ No newline at end of file
                i += 1
                continue
            if not body:
                break                          # 空行结束当前 hunk
            tag, content = body[:1], body[1:]
            if tag == " ":
                if cursor >= len(src) or src[cursor] != content:
                    raise PatchError(
                        f"上下文不匹配（第 {cursor + 1} 行）：期望 {content!r}，实际 "
                        f"{src[cursor] if cursor < len(src) else '<文件结束>'!r}")
                out.append(content)
                cursor += 1
                seen_old += 1
            elif tag == "-":
                if cursor >= len(src) or src[cursor] != content:
                    raise PatchError(
                        f"要删除的行不匹配（第 {cursor + 1} 行）：期望 {content!r}，实际 "
                        f"{src[cursor] if cursor < len(src) else '<文件结束>'!r}")
                cursor += 1
                seen_old += 1
            elif tag == "+":
                out.append(content)
            else:
                raise PatchError(f"无法识别的行前缀 {tag!r}：{body[:80]}")
            i += 1
        if old_count and seen_old != old_count:
            raise PatchError(f"hunk 行数不符：头写 {old_count}，实际匹配 {seen_old}")

    if hunks == 0:
        raise PatchError("补丁里没有 hunk")
    out.extend(src[cursor:])
    result = "\n".join(out)
    if trailing and not result.endswith("\n"):
        result += "\n"
    if crlf:
        result = result.replace("\n", "\r\n")
    return result
