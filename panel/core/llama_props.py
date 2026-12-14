"""读运行中 llama-server 的 `/props`（chat_template + chat_template_caps），带短缓存。

新版 llama.cpp 在 `/props` 里返回它实际使用的 chat template 和能力标志；GGUF 小解析器
读不到（新格式、卡路径/模板来源不同）或模板变量不在已知列表里时，这是更权威的来源。
只在卡片能力为空时由 `modelcards_build` 补一次，缓存避免每个 `/api/state` 都打 HTTP。
"""
from __future__ import annotations

import time

from core.proc_panel import http_json

_CACHE: dict[int, tuple[float, dict]] = {}
TTL_OK = 5.0
TTL_FAIL = 2.0


def props(port: int, timeout: float = 0.6) -> dict:
    """返回 `/props` 的 JSON；服务不在/超时/不是对象时返回 `{}`，不抛异常。"""
    key = int(port)
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and now < hit[0]:
        return hit[1]
    try:
        data = http_json(f"http://127.0.0.1:{key}/props", timeout)
    except Exception:  # noqa: BLE001  服务没起/正忙都只是「读不到」，不影响出卡
        data = {}
    if not isinstance(data, dict):
        data = {}
    _CACHE[key] = (now + (TTL_OK if data else TTL_FAIL), data)
    return data


def clear_cache() -> None:
    """测试/切换实例时用。"""
    _CACHE.clear()
