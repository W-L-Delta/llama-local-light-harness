# -*- coding: utf-8 -*-
"""配置迁移路由的只读辅助：推荐档位与配置/备份路径解析。"""
from __future__ import annotations


def _migration_suggested(A, values: dict, roles: list) -> dict:
    """模型卡推荐档位（只读）；取不到就返回空，由迁移预检给出无法确定提示。"""
    out: dict = {}
    builder = getattr(A, "build_models", None)
    if not callable(builder):
        return out
    try:
        models = builder(values)
    except Exception:  # noqa: BLE001 - 推荐档位只是迁移提示，失败不影响预检
        return out
    if not isinstance(models, dict):
        return out
    for role in roles:
        info = models.get(role)
        if not isinstance(info, dict):
            continue
        for key in ("tools_tier_suggested", "tools_tier"):
            value = str(info.get(key) or "").strip().lower()
            if value in ("tier1", "tier2", "tier3", "custom"):
                out[role] = value
                break
    return out


def _migration_path(A, name: str) -> str:
    """取 A 上的配置/备份路径，退回 config 模块默认值（只读）。"""
    value = getattr(A, name, None)
    if value:
        return str(value)
    try:
        import config as config_module
        default = getattr(config_module, name, "")
        return str(default or "")
    except Exception:  # noqa: BLE001
        return ""
