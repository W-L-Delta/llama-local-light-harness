# -*- coding: utf-8 -*-
"""TLH 自更新健康确认上下文与判定（不接 UI / API，不执行外部进程）。"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


@dataclass(frozen=True)
class UpdateHealthContext:
    component_id: str
    version: str
    variant: str
    root: Path
    entry: Path
    install_type: str
    verified: bool
    previous: dict | None
    install_root: Path
    command: tuple = ()

    def as_dict(self) -> dict:
        return {
            "component": self.component_id, "version": self.version,
            "variant": self.variant, "root": str(self.root), "entry": str(self.entry),
            "installType": self.install_type, "verified": self.verified,
            "previous": dict(self.previous) if self.previous else None,
            "installRoot": str(self.install_root), "command": list(self.command),
        }


def invoke_health(callback, context: UpdateHealthContext):
    """调用健康回调：无位置参数的回调直接调用，否则传入 UpdateHealthContext。"""
    try:
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        return callback(context)
    positional = [
        parameter for parameter in signature.parameters.values()
        if parameter.kind in (inspect.Parameter.POSITIONAL_ONLY,
                              inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if not positional:
        return callback()
    return callback(context)


def interpret_health(value: Any) -> tuple[bool, str]:
    """失败关闭：只有 True 或 {'ok': True}/{'healthy': True} 才算健康。"""
    if value is True:
        return True, ""
    if isinstance(value, Mapping):
        if value.get("healthy") is True or value.get("ok") is True:
            return True, ""
        detail = value.get("error") or value.get("message") or value.get("reason") or ""
        return False, (f"健康检查返回不健康：{detail}" if detail
                       else "健康检查返回不健康")
    if value is False:
        return False, "健康检查返回 False"
    return False, "健康检查没有返回 True/健康结果，不能宣称健康"


__all__ = ["UpdateHealthContext", "interpret_health", "invoke_health"]
