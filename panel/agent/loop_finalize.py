# -*- coding: utf-8 -*-
"""回合收尾的纯辅助：消息 meta/用量、错误码、计时、落库/回滚与整型兜底。"""
from __future__ import annotations

import secrets
import time
from typing import Any, Mapping, Sequence

from agent.events import Builder
from agent.prompt import cap_reasoning
from agent.transport import StreamInterrupted, TransportError
from agent.view import SessionView


def _meta(usage: Mapping[str, Any] | None,
          timing: "_Timing | None" = None) -> dict[str, Any]:
    prompt = _int_or((usage or {}).get("prompt_tokens"), 0)
    completion = _int_or((usage or {}).get("completion_tokens"), 0)
    extra = timing.meta(completion) if timing is not None else {
        "ms": 0, "spd": 0, "ttft": 0, "at": 0}
    return {"p": prompt, "c": completion, "t": prompt + completion, **extra}


def _usage_event(builder: Builder, usage: Mapping[str, Any]):
    return builder.usage(
        _int_or(usage.get("prompt_tokens"), 0),
        _int_or(usage.get("completion_tokens"), 0),
        _int_or(usage.get("reasoning_tokens"), 0),
    )


def _usage_payload(usage: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return dict(usage) if usage else None


def _finish_reason(raw: Any) -> str:
    reason = str(raw or "stop")
    return reason if reason in {"stop", "length", "tool_calls"} else "stop"


def _error_code(exc: TransportError) -> str:
    if isinstance(exc, StreamInterrupted):
        return "upstream_interrupted"
    return "upstream_http" if getattr(exc, "status", 0) else "upstream_unreachable"


def _default_error_id() -> str:
    return f"e_{secrets.token_hex(2)}"


def _aborted(signal: Any) -> bool:
    return bool(signal is not None and getattr(signal, "aborted", False))


def _persist(session: Any, message: Mapping[str, Any]) -> None:
    """落库回调：没有 session（纯单测）就跳过。"""
    if session is None:
        return
    session.append(dict(message))


def _rollback_user(session: Any) -> bool:
    """撤回「这一轮刚写的提问」（旧 `rollbackBeforeStart()`）。

    只有落库层确认这一轮除了提问什么都没写时才成功；失败就保留提问，不影响收尾。
    """
    rollback = getattr(session, "rollback_user", None)
    if not callable(rollback):
        return False
    try:
        return bool(rollback())
    except Exception:  # noqa: BLE001 - 回滚失败不能挡住中断收尾
        return False


def _int_or(raw: Any, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _final_message(view: SessionView, answer: str, reasoning: str,
                   usage: Mapping[str, Any] | None,
                   timing: "_Timing | None" = None,
                   created: Sequence[Mapping[str, str]] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant", "content": answer, "model": view.alias, "meta": _meta(usage, timing),
    }
    if reasoning:
        message["reasoning"] = cap_reasoning(reasoning)
    if created:
        message["created"] = [dict(item) for item in created]
    return message


def _error_text(code: str) -> str:
    return {
        "upstream_http": "上游请求失败",
        "upstream_unreachable": "连不上推理服务",
        "upstream_interrupted": "上游连接中断",
        "upstream_empty": "上游没有返回结束标记",
        "resource_unavailable": "模型实例资源暂不可用，本轮未生成回答",
    }.get(str(code), "服务端控制面失败")


def _abort_message(answer: str, reasoning: str, failure: str = "",
                   timing: "_Timing | None" = None,
                   created: Sequence[Mapping[str, str]] | None = None,
                   usage: Mapping[str, Any] | None = None,
                   rolled_back: bool = False) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant", "content": answer, "interrupted": True,
        # 中断轮也要带已收到的 usage（旧路径 `finalizeInterrupted` 用的是 res.usage）
        "meta": _meta(usage, timing),
    }
    if reasoning:
        message["reasoning"] = cap_reasoning(reasoning)
    if failure:
        message["failure"] = str(failure)[:200]
    if created:
        message["created"] = [dict(item) for item in created]
    if rolled_back:
        # 提问已经被回滚：前端据此把输入框/待发附件还回去（旧 rollbackBeforeStart）
        message["rolled_back"] = True
    return message


class _Timing:
    """一轮的计时：总耗时 / 首字延迟 / 解码速度（写进落库的 meta，刷新后仍在）。

    旧路径用浏览器的 performance.now() 量；控制面搬到服务端之后只能在这里量。
    速度按"首字之后"算，与旧路径的 decodeTps(completion, decode_ms) 同口径。
    """

    __slots__ = ("t0", "first", "end", "upstream")

    def __init__(self) -> None:
        self.t0 = time.monotonic()      # 本轮起点（工具往返不摊进来）
        self.first = 0.0
        self.end = 0.0
        # 上游（llama.cpp）给的权威计时：predicted_per_second / prompt_ms
        self.upstream: dict[str, Any] | None = None

    def mark_first(self) -> None:
        """第一个 delta 到达（思考通道也算：已经看到东西了）。"""
        if not self.first:
            self.first = time.monotonic()

    def absorb(self, timings: Mapping[str, Any] | None) -> None:
        """收下上游这一轮的 timings（同一轮以后到的为准）。"""
        if timings:
            self.upstream = dict(timings)

    def meta(self, completion: int) -> dict[str, Any]:
        self.end = self.end or time.monotonic()
        ms = max(1, int(round((self.end - self.t0) * 1000)))          # 本轮耗时
        ttft = int(round((self.first - self.t0) * 1000)) if self.first else 0
        decode_ms = (int(round((self.end - self.first) * 1000))
                     if self.first else 0)
        # decodeTps 同款：首 token 不计（n-1），decode_ms 至少 1
        spd = (round((completion - 1) / (max(1, decode_ms) / 1000), 1)
               if completion > 1 and decode_ms > 0 else 0)
        # 上游自己算了速度就用它：墙钟会被"我们写帧慢 → 上游被反压"污染，
        # 长回答尤其明显（实测同一次生成墙钟 3.4 tok/s、上游 53.8 tok/s）。
        up = self.upstream or {}
        if up.get("predicted_per_second"):
            spd = round(float(up["predicted_per_second"]), 1)
        if up.get("prompt_ms"):
            ttft = int(round(float(up["prompt_ms"])))
        return {"ms": ms, "spd": spd, "ttft": max(0, ttft), "at": int(time.time() * 1000)}
