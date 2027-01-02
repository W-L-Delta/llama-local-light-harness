# -*- coding: utf-8 -*-
"""会话权限与工作区的受校验写入接口（`POST /api/session/perm`、`POST /api/workspaces`）。

聊天页的 🔒 权限切换、总工作区选择、新建/迁移工作区都改走这里；整包 `/api/sessions`
只保存界面状态，不再接受这些权威字段（旧缓存页面继续提交会被服务端忽略）。
"""
from __future__ import annotations

from agent import view as agent_view
from core import panelsess
from core import panelsess_authority

PERMS = ("off", "read", "write", "full")


def post_session_perm(h, path, payload, A):
    """只改一个会话的权限档位：必须存在、合法且不超过所在模型卡的 tools_level。"""
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    conv_id = str(payload.get("conv") or "").strip()
    if not conv_id:
        return h._error("缺少会话 id", 400)
    perm = str(payload.get("perm") or "").strip().lower()
    if perm not in PERMS:
        return h._error("权限档位非法：只能是 off / read / write / full", 400)
    try:
        ceiling = agent_view.perm_ceiling(conv_id)
    except agent_view.ViewError as exc:
        return h._error(str(exc), 400)
    ceiling = str(ceiling or "off").strip().lower()
    if ceiling not in agent_view.PERM_RANK:
        ceiling = "off"
    if agent_view.PERM_RANK[perm] > agent_view.PERM_RANK[ceiling]:
        return h._error(
            f"这张模型卡的工具上限是 {ceiling}，当前会话不能设为 {perm}；"
        "请先在控制台「harness 功能（模型卡）」里调高这张卡的档位", 400)
    if not panelsess.set_conv_perm(conv_id, perm):
        return h._error(f"会话不存在或会话索引不可用：{conv_id}", 400)
    return h._json({"ok": True, "conv": conv_id, "perm": perm})


def post_workspaces(h, path, payload, A):
    """校验并保存总工作区 / 工作区目录；校验全部通过才写盘。"""
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    try:
        out = panelsess_authority.apply_workspaces(payload)
    except ValueError as exc:
        return h._error(str(exc), 400)
    return h._json(out)


ROUTES = {
    "/api/session/perm": post_session_perm,
    "/api/workspaces": post_workspaces,
}
