# -*- coding: utf-8 -*-
"""组件镜像顺序 API：读取生效顺序，或把顺序持久化到 llama.conf.ini。

官方 URL 始终优先；这里只保存备用镜像的尝试顺序（``[components] mirror_order``）。
环境变量 ``TLH_COMPONENTS_MIRROR_ORDER`` 优先于配置；保存配置不会改写环境变量。
"""
from __future__ import annotations

from typing import Any

from core import component_mirrors
from core.component_errors import ComponentError
from .post_p0_assets import _component_error, _component_manager


def _conf_values(A) -> Any:
    try:
        parse_conf = getattr(A, "parse_conf", None)
        if callable(parse_conf):
            values = parse_conf()
            return values if isinstance(values, dict) else {}
    except Exception:  # noqa: BLE001 - 配置读取失败按未配置处理
        return {}
    return {}


def post_component_mirror_order(h, path, payload, A):
    del path
    data = dict(payload) if isinstance(payload, dict) else {}
    try:
        manager = _component_manager()
    except ComponentError as exc:
        return _component_error(h, exc)
    index = getattr(manager, "index", None)
    if not data:
        return h._json({"ok": True, "mirrorOrder": component_mirrors.mirror_order_status(
            index, config_values=_conf_values(A))})
    reset = bool(data.get("reset"))
    try:
        if reset:
            tokens: list[str] = []
        else:
            raw = data.get("mirror_order", data.get("order", ""))
            tokens = component_mirrors.validate_mirror_order(raw, index)
    except ValueError as exc:
        return h._error(str(exc), 400)
    try:
        backup = getattr(A, "backup_conf", None)
        if callable(backup):
            backup()
        A.update_conf({component_mirrors.MIRROR_ORDER_SECTION:
                       {component_mirrors.MIRROR_ORDER_KEY: ",".join(tokens)}})
    except ValueError as exc:
        return h._error(str(exc), 400)
    except OSError as exc:
        return h._error(f"保存镜像顺序失败：{exc}", 500)
    return h._json({"ok": True, "saved": True,
                    "mirrorOrder": component_mirrors.mirror_order_status(
                        index, config_values=_conf_values(A))})


ROUTES = {"/api/components/mirror-order": post_component_mirror_order}
