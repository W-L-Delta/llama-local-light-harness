# -*- coding: utf-8 -*-
"""面板与路由共用的小工具：布尔参数解析、回环地址判断。"""
from __future__ import annotations

import ipaddress

_TRUE_WORDS = {"true", "1", "yes", "on"}
_FALSE_WORDS = {"false", "0", "no", "off"}
MAX_TOKENS_HARD_MAX = 131072
MAX_TOKENS_MIN = 16


def max_tokens_cap(ctx, parallel=1) -> int:
    """单轮输出上限：不超过当前每会话上下文，硬上限 128K。

    ctx 是模型卡的总上下文（-c），并发槽平分后才是单会话上下文；上下文
    未知/非法时退回硬上限 128K。与聊天页动态档位、请求级保存共用同一口径。
    """
    try:
        total = int(ctx or 0)
        slots = max(1, int(parallel or 1))
    except (TypeError, ValueError):
        total, slots = 0, 1
    if total <= 0:
        return MAX_TOKENS_HARD_MAX
    per = total // slots
    return max(MAX_TOKENS_MIN, min(MAX_TOKENS_HARD_MAX, per))


def as_bool(value, default: bool = False) -> bool:
    """显式解析布尔参数：兼容真 bool、数字和 "true"/"false" 之类的字符串。

    以前直接 bool(payload.get(...)) 会把字符串 "false" 当成真值，
    导致 /api/pool、/api/keepalive 这类接口行为相反。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    return default


def is_loopback_host(host: str) -> bool:
    """--host 是否只监听本机回环：localhost / 127.x / ::1。

    空串在 HTTPServer 里等于监听全部网卡，必须算「不是回环」。
    """
    text = str(host or "").strip().lower()
    if text in ("localhost",):
        return True
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False
