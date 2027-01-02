# -*- coding: utf-8 -*-
"""组件下载备用镜像的顺序配置。

官方 ``url`` 永远排在第一位；这里只重排 ``mirrors`` 的尝试顺序，不删除镜像、
不替换官方源，也不改变每个候选的 size / SHA-256 / SRI 校验。
优先级：环境变量 ``TLH_COMPONENTS_MIRROR_ORDER`` > 配置 ``[components] mirror_order`` >
索引原顺序。令牌可以是镜像主机名（如 ``gh-proxy.org``）或 URL 前缀
（如 ``https://gh-proxy.org/``）；未列出的镜像保持索引原顺序排在后面。
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

MIRROR_ORDER_ENV = "TLH_COMPONENTS_MIRROR_ORDER"
MIRROR_ORDER_SECTION = "components"
MIRROR_ORDER_KEY = "mirror_order"
MAX_ORDER_TOKENS = 32
MAX_TOKEN_LENGTH = 300

_SPLIT = re.compile(r"[\s,;]+")


def _url_key(text: str, *, strip_slash: bool = False) -> str:
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    if not parts.scheme or not parts.netloc:
        return text
    path = parts.path.rstrip("/") if strip_slash else parts.path
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, parts.fragment))


def _normalize_token(raw: object) -> str:
    text = str(raw or "").strip().strip("\"'")
    if not text or len(text) > MAX_TOKEN_LENGTH:
        return ""
    if any(ord(ch) < 32 for ch in text):
        return ""
    if "://" in text:
        parts = urlsplit(text)
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            return ""
        return _url_key(text, strip_slash=True)
    host = text.lower()
    if host.endswith("/"):
        host = host.rstrip("/")
    if not host or "/" in host or any(ch.isspace() for ch in host):
        return ""
    return host


def _split_order(raw: object) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return _SPLIT.split(raw)
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw if item is not None]
    return []


def parse_mirror_order(raw: object) -> list[str]:
    """把环境变量/配置值归一为去重后的令牌列表；非法条目忽略而不报错。"""
    out: list[str] = []
    for item in _split_order(raw):
        token = _normalize_token(item)
        if token and token not in out:
            out.append(token)
        if len(out) >= MAX_ORDER_TOKENS:
            break
    return out


def mirror_host(url: object) -> str:
    try:
        return (urlsplit(str(url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def token_matches(token: str, mirror_url: object) -> bool:
    """令牌是否命中镜像：主机名按主机匹配；URL 前缀按规范化后的前缀匹配。"""
    text = str(mirror_url or "").strip()
    if not text:
        return False
    if "://" in token:
        key = _url_key(text)
        return key == token or key.startswith(token + "/")
    return mirror_host(text) == token


def _read_config_values() -> Mapping:
    try:
        from config import parse_conf
        values = parse_conf()
    except Exception:  # noqa: BLE001 - 配置不可用时按未配置处理
        return {}
    return values if isinstance(values, Mapping) else {}


def config_order(raw_values: Mapping | None = None) -> list[str]:
    values = _read_config_values() if raw_values is None else raw_values
    section = values.get(MIRROR_ORDER_SECTION) if isinstance(values, Mapping) else None
    raw = section.get(MIRROR_ORDER_KEY) if isinstance(section, Mapping) else ""
    return parse_mirror_order(raw)


def read_mirror_order(*, environ: Mapping | None = None,
                      config_values: Mapping | None = None) -> list[str]:
    env = os.environ if environ is None else environ
    tokens = parse_mirror_order(env.get(MIRROR_ORDER_ENV, ""))
    if tokens:
        return tokens
    return config_order(config_values)


def order_mirrors(official: object, mirrors, order=None) -> list[str]:
    """按配置顺序稳定重排备用镜像；官方 URL 与重复镜像不进入结果。"""
    official_text = str(official or "").strip()
    tokens = parse_mirror_order(order) if order is not None else read_mirror_order()
    seen: set[str] = set()
    candidates: list[str] = []
    for raw in mirrors or ():
        url = str(raw or "").strip()
        if not url or url == official_text or url in seen:
            continue
        seen.add(url)
        candidates.append(url)

    def rank(url: str) -> int:
        for position, token in enumerate(tokens):
            if token_matches(token, url):
                return position
        return len(tokens)

    return [url for _, url in sorted(
        enumerate(candidates), key=lambda pair: (rank(pair[1]), pair[0]))]


def source_urls(official: object, mirrors, order=None) -> list[str]:
    """完整候选来源：官方 URL 固定第一，其后是重排后的备用镜像（已去重）。"""
    official_text = str(official or "").strip()
    return ([official_text] if official_text else []) + order_mirrors(
        official_text, mirrors, order)


def iter_mirror_urls(index) -> list[str]:
    out: list[str] = []
    if index is None:
        return out
    for cid in index.ids():
        spec = index.component(cid)
        for version in spec.versions.values():
            for variant in version.variants.values():
                groups = [getattr(variant, "mirrors", ()) or (),
                          *(getattr(dep, "mirrors", ()) or ()
                            for dep in getattr(variant, "dependencies", ()) or ())]
                for group in groups:
                    for raw in group:
                        url = str(raw or "").strip()
                        if url and url not in out:
                            out.append(url)
    return out


def available_hosts(index) -> list[str]:
    hosts: list[str] = []
    for url in iter_mirror_urls(index):
        host = mirror_host(url)
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def normalize_order_input(raw: object) -> list[str]:
    """严格校验 API 输入：抛出 ValueError 而不是静默丢弃非法条目。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        items = _SPLIT.split(raw)
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        raise ValueError("mirror_order 必须是字符串或字符串列表")
    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError("mirror_order 条目必须是字符串")
        if not item.strip():
            continue
        token = _normalize_token(item)
        if not token:
            raise ValueError(f"镜像顺序条目不合法：{item!r}")
        if token not in out:
            out.append(token)
    if len(out) > MAX_ORDER_TOKENS:
        raise ValueError(f"镜像顺序最多 {MAX_ORDER_TOKENS} 项")
    return out


def validate_mirror_order(raw: object, index) -> list[str]:
    tokens = normalize_order_input(raw)
    urls = iter_mirror_urls(index)
    unknown = [token for token in tokens
               if not any(token_matches(token, url) for url in urls)]
    if unknown:
        allowed = ", ".join(available_hosts(index)) or "（当前索引没有备用镜像）"
        raise ValueError(f"未知镜像：{', '.join(unknown)}；可用：{allowed}")
    return tokens


def mirror_order_status(index, *, environ: Mapping | None = None,
                        config_values: Mapping | None = None) -> dict:
    """返回生效顺序、保存的配置、环境变量来源与索引中的可用镜像。"""
    env = os.environ if environ is None else environ
    env_raw = str(env.get(MIRROR_ORDER_ENV, "") or "").strip()
    env_tokens = parse_mirror_order(env_raw)
    configured = config_order(config_values)
    if env_tokens:
        tokens, source = env_tokens, "env"
    elif configured:
        tokens, source = configured, "config"
    else:
        tokens, source = [], "index"
    hosts = available_hosts(index)
    host_urls: dict[str, str] = {}
    for url in iter_mirror_urls(index):
        host = mirror_host(url)
        host_urls.setdefault(host, url)
    effective: list[str] = []
    for token in tokens:
        for host in hosts:
            if host not in effective and token_matches(token, host_urls.get(host, "")):
                effective.append(host)
    for host in hosts:
        if host not in effective:
            effective.append(host)
    return {
        "effective": effective,
        "configured": configured,
        "env": env_raw if env_tokens else "",
        "envVar": MIRROR_ORDER_ENV,
        "source": source,
        "available": hosts,
    }


__all__ = [
    "MIRROR_ORDER_ENV", "MIRROR_ORDER_KEY", "MIRROR_ORDER_SECTION",
    "available_hosts", "config_order", "iter_mirror_urls", "mirror_host",
    "mirror_order_status", "normalize_order_input", "order_mirrors",
    "parse_mirror_order", "read_mirror_order", "source_urls", "token_matches",
    "validate_mirror_order",
]
