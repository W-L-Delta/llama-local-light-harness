# -*- coding: utf-8 -*-
"""配置视图：web_cfg / chat_cfg / tools_state（ini 值 → 前端/运行期形状）。

仍由 ``core.panelsess`` re-export，调用方照旧从那里导入。
"""
from __future__ import annotations

import tools as local_tools
from config import ROOT, parse_conf, cfg_get
from core.panelpaths import IS_WIN
from core.workspace import normalize_workspace
from models import as_int

WEB_ENGINE_TIMEOUTS = ("searxng", "custom", "wiki", "github", "arxiv", "hn")
"""per-engine 超时（``[web] timeout_<引擎>``）对应的引擎名。

providers.engine_timeout() 早就按 ``timeout_<引擎> > timeout`` 取超时，但配置视图
从来不返回这些键、set_web_config 也会丢弃未知键 —— 文档承诺的按引擎超时从来没
生效过（审计 P2-24）。这里用同一份引擎清单把配置透传到 WEB。
"""


def _engine_timeout_value(values: dict, engine: str):
    """单个引擎的超时：没配返回空串（回落到全局 [web] timeout），配了夹在 2..120 秒。"""
    raw = str(cfg_get(values, "web", f"timeout_{engine}", "") or "").strip()
    if not raw:
        return ""
    val = as_int(raw, 0)
    if val <= 0:
        return ""
    return max(2, min(120, val))


def web_cfg(values: dict) -> dict:
    cfg = {
        "enabled": cfg_get(values, "web", "enabled", "false").strip().lower() in ("true", "1", "yes", "on"),
        "engine": cfg_get(values, "web", "engine", "bing").strip().lower() or "bing",
        "fallback": cfg_get(values, "web", "fallback", "360").strip().lower(),
        "max_results": as_int(cfg_get(values, "web", "max_results", "5"), 5),
        "scan_pages": as_int(cfg_get(values, "web", "scan_pages", "3"), 3),
        "fetch_pages": as_int(cfg_get(values, "web", "fetch_pages", "2"), 2),
        "fetch_chars": as_int(cfg_get(values, "web", "fetch_chars", "1600"), 1600),
        "max_chars": as_int(cfg_get(values, "web", "max_chars", "8000"), 8000),
        # 搜索总预算：WEB 已登记该键，这里也要下发，否则 ini/控制台改了仍走硬编码 90
        "search_budget": as_int(cfg_get(values, "web", "search_budget", "90"), 90),
        "timeout": as_int(cfg_get(values, "web", "timeout", "15"), 15),
        "block_private": cfg_get(values, "web", "block_private", "true").strip().lower() in ("true", "1", "yes", "on"),
        "render": (cfg_get(values, "web", "render", "auto").strip().lower() or "auto"),
        "render_timeout": as_int(cfg_get(values, "web", "render_timeout", "45"), 45),
        "render_max_kb": as_int(cfg_get(values, "web", "render_max_kb", "4096"), 4096),
        "site_api": cfg_get(values, "web", "site_api", "true").strip().lower() in ("true", "1", "yes", "on"),
        "search_fallback": cfg_get(values, "web", "search_fallback", "true").strip().lower() in ("true", "1", "yes", "on"),
        "use_system_proxy": cfg_get(values, "web", "use_system_proxy", "false").strip().lower() in ("true", "1", "yes", "on"),
        "engine_fail_limit": as_int(cfg_get(values, "web", "engine_fail_limit", "2"), 2),
        "engine_cooldown": as_int(cfg_get(values, "web", "engine_cooldown", "300"), 300),
        "jina": cfg_get(values, "web", "jina", "true").strip().lower() in ("true", "1", "yes", "on"),
        "jina_base": cfg_get(values, "web", "jina_base", "https://r.jina.ai/"),
        "searxng": cfg_get(values, "web", "searxng", "").strip(),
        "custom_api": cfg_get(values, "web", "custom_api", "").strip(),
        "custom_api_headers": cfg_get(values, "web", "custom_api_headers", "").strip(),
    }
    for engine in WEB_ENGINE_TIMEOUTS:
        cfg[f"timeout_{engine}"] = _engine_timeout_value(values, engine)
    return cfg


def chat_cfg(values: dict) -> dict:
    threshold = cfg_get(values, "chat", "sum_threshold", "0.75")
    try:
        th = float(threshold)
    except ValueError:
        th = 0.75
    th = min(0.95, max(0.1, th))
    archive_raw = str(cfg_get(values, "chat", "context_archive", "true") or "").strip().lower()
    return {
        "summarize": cfg_get(values, "chat", "summarize", "true").strip().lower() in ("true", "1", "yes", "on"),
        "sum_threshold": th,
        "sum_keep": max(1, min(50, as_int(cfg_get(values, "chat", "sum_keep", "4"), 4))),
        # 大工具输出归档开关：默认开；0/false/off/no/disabled 关闭，其它值按开处理。
        "context_archive": archive_raw not in ("0", "false", "off", "no", "disabled"),
    }


def tools_state() -> dict:
    values = parse_conf()
    local_tools.set_web_config(web_cfg(values))
    try:
        from tools_extra2_net import parse_ports, set_allowed_ports
        http_ports = parse_ports(cfg_get(values, "tools", "http_local_allowed_ports", ""))
        set_allowed_ports(http_ports)
    except Exception:  # noqa: BLE001 - 非法配置按关闭处理（fail-closed），不把 /api/tools 打挂
        http_ports = ()
    level = cfg_get(values, "tools", "level", "off").strip().lower()
    if level not in local_tools.LEVELS:
        level = "off"
    workspace = cfg_get(values, "tools", "workspace", "") or str(ROOT / "workspace")
    workspace, workspace_note = normalize_workspace(workspace, ROOT, IS_WIN)
    dynamic = []
    try:
        from core import source_runtime
        dynamic = source_runtime.external_records()
    except Exception:  # noqa: BLE001 - 动态工具坏了不影响内置工具面
        dynamic = []
    return {
        "level": level,
        "web": web_cfg(parse_conf()),
        "levels": [
            {"id": "off", "label": "关闭"},
            {"id": "read", "label": "只读"},
            {"id": "write", "label": "工作区可写"},
            {"id": "full", "label": "完全访问"},
        ],
        "workspace": workspace,
        "workspace_note": workspace_note,
        "tools": local_tools.catalog(level) + dynamic,
        "tiers": local_tools.tier_catalog(),
        "http_local_allowed_ports": list(http_ports),
    }
