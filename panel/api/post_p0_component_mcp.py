# -*- coding: utf-8 -*-
"""组件 MCP 启动配置建议接口：只读，不写配置、不注入工具、不改信任/权限。"""
from __future__ import annotations

from collections.abc import Mapping

from core.component_errors import ComponentError


def post_p0_components_mcp_suggestion(h, path, payload, A):
    """返回 active MCP 组件的启动命令与待确认步骤；不写任何文件。"""
    del path, A
    from . import post_p0_assets as assets
    data = dict(payload) if isinstance(payload, Mapping) else {}
    roots = data.get("roots", [])
    try:
        manager = assets._component_manager()
        suggestion = manager.mcp_suggestion(assets._component_id(data), roots)
    except ComponentError as exc:
        return assets._component_error(h, exc)
    return h._json({"ok": True, "suggestion": suggestion, "applied": False})


ROUTES = {"/api/components/mcp-suggestion": post_p0_components_mcp_suggestion}
