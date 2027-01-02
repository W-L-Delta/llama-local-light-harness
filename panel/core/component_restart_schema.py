# -*- coding: utf-8 -*-
"""组件索引：可选 restart 提示解析（entry 不是启动器时由更新助手改用安装根启动器）。"""
from __future__ import annotations

from typing import Any, Mapping

from .component_errors import ComponentSpecError
from .component_model import safe_relative_path


def parse_restart(raw: Any, where: str) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ComponentSpecError(f"{where} 必须是对象")
    out: dict[str, Any] = {}
    mode = raw.get("mode")
    if mode not in (None, ""):
        if not isinstance(mode, str) or not mode.strip():
            raise ComponentSpecError(f"{where}.mode 必须是非空字符串")
        out["mode"] = mode.strip()
    entry_is = raw.get("entryIsLauncher")
    if entry_is is not None:
        if not isinstance(entry_is, bool):
            raise ComponentSpecError(f"{where}.entryIsLauncher 必须是布尔值")
        out["entryIsLauncher"] = entry_is
    launchers = raw.get("launchers")
    if launchers is not None:
        if isinstance(launchers, str):
            launchers = [launchers]
        if not isinstance(launchers, (list, tuple)) or not launchers:
            raise ComponentSpecError(f"{where}.launchers 必须是非空路径列表")
        safe: list[str] = []
        for item in launchers:
            rel = safe_relative_path(item)
            if rel is None:
                raise ComponentSpecError(f"{where}.launchers 路径不安全：{item!r}")
            if rel not in safe:
                safe.append(rel)
        out["launchers"] = safe
    note = raw.get("note")
    if note not in (None, ""):
        if not isinstance(note, str):
            raise ComponentSpecError(f"{where}.note 必须是字符串")
        out["note"] = note
    return out


__all__ = ["parse_restart"]
