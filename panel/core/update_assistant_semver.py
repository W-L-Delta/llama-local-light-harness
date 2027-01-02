# -*- coding: utf-8 -*-
"""SemVer 2.0 比较（TLH 更新检查用）：非版本 tag 返回 None，由调用方忽略。"""
from __future__ import annotations

import re
from typing import Any

from .update_assistant_plan import UpdateAssistantError

_SEMVER_RE = re.compile(
    r"^[vV]?(\d+)\.(\d+)\.(\d+)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def parse_semver(value: Any) -> tuple[int, int, int, tuple | None] | None:
    if not isinstance(value, str):
        return None
    match = _SEMVER_RE.match(value.strip())
    if match is None:
        return None
    core = [match.group(1), match.group(2), match.group(3)]
    if any(len(part) > 1 and part.startswith("0") for part in core):
        return None
    pre_raw = match.group(4)
    pre_key: tuple | None = None
    if pre_raw is not None:
        tokens: list[tuple[int, Any]] = []
        for ident in pre_raw.split("."):
            if ident.isdigit():
                if len(ident) > 1 and ident.startswith("0"):
                    return None
                tokens.append((0, int(ident)))
            else:
                tokens.append((1, ident))
        pre_key = tuple(tokens)
    return int(core[0]), int(core[1]), int(core[2]), pre_key


def semver_key(value: Any) -> tuple:
    parsed = parse_semver(value)
    if parsed is None:
        raise UpdateAssistantError(f"不是合法的 SemVer 版本：{value!r}")
    major, minor, patch, pre = parsed
    return major, minor, patch, 0 if pre is not None else 1, pre if pre is not None else ()


def compare_semver(left: Any, right: Any) -> int:
    a, b = semver_key(left), semver_key(right)
    return (a > b) - (a < b)


__all__ = ["compare_semver", "parse_semver", "semver_key"]
