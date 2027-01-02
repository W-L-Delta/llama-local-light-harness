# -*- coding: utf-8 -*-
"""只读幂等工具的瞬时失败内部重试（设计 §15.1）。

- 仅在工具结果明确是瞬时错误（超时 / 连接重置等）时重试一次，退避 300ms；
- 只对目录声明为 `parallel-read` / `parallel-safe` 的只读幂等工具生效；
  写/执行/未知/外部工具（serial）永不自动重试，避免重复副作用；
- 需要审批（pending）或处于强制确认的调用不重试；
- 重试发生在一次配额预留之内、不新增模型轮次，时间计入回合活跃预算。
"""
from __future__ import annotations

import time
from typing import Any

from core.tool_parallel import PARALLEL_ATTRS, tool_parallel_attr

RETRY_DELAY_S = 0.3
TRANSIENT_MARKERS = (
    "超时", "timed out", "timeout", "连接重置", "连接被重置", "connection reset",
    "econnreset", "connection aborted", "连接中断", "temporarily unavailable",
    "service unavailable", "bad gateway", "gateway timeout",
)


def is_transient_failure(outcome: Any) -> bool:
    """只读工具失败结果是否属于可重试的瞬时错误（永久错误返回 False）。"""
    if getattr(outcome, "ok", False) or getattr(outcome, "pending", None):
        return False
    text = str(getattr(outcome, "output", "") or "").lower()
    return any(marker in text for marker in TRANSIENT_MARKERS)


def should_retry(view: Any, name: str, outcome: Any, *, force: str = "") -> bool:
    """是否允许自动重试：必须只读幂等 + 瞬时失败 + 非强制确认。"""
    if str(force or "").strip():
        return False
    attrs = dict(getattr(view, "tool_parallel", {}) or {})
    if tool_parallel_attr(attrs.get(str(name or ""))) not in PARALLEL_ATTRS:
        return False
    return is_transient_failure(outcome)


def _aborted(t: Any) -> bool:
    signal = getattr(t, "signal", None)
    return bool(signal is not None and getattr(signal, "aborted", False))


def _execute(t: Any, name: str, args: Any, *, force: str) -> Any:
    return t.executor.run(name, args, signal=t.signal, force_confirm=force)


def execute_tool(t: Any, name: str, args: Any, *, force: str = "") -> Any:
    """执行一次工具调用；满足条件时内部重试一次，返回最终结果。"""
    outcome = _execute(t, name, args, force=force)
    if not should_retry(getattr(t, "view", None), name, outcome, force=force):
        return outcome
    if _aborted(t):
        return outcome
    time.sleep(RETRY_DELAY_S)
    if _aborted(t):
        return outcome
    t.retry_count = int(getattr(t, "retry_count", 0) or 0) + 1
    return _execute(t, name, args, force=force)
