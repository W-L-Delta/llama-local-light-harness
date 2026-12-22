# -*- coding: utf-8 -*-
"""C 迁移 · 事件协议（协议版本 1）。

设计文档 §3 规定：CLI（文本 sink）、浏览器（SSE）、测试（列表 sink）消费同一套事件。
本模块只负责 schema、序列化、顺序/终止校验，**不做任何 IO**
（不读文件、不发请求、不写日志、不 import 面板其它模块）。

协议不变量（`validate()` 与 `Builder` 逐条检查）：

1. 流非空，第一条必须是 `turn.started`，且至多一次；
2. `message.delta` 的 `channel` 只能是 `content` / `reasoning`；
3. 每个 `tool.call` 有且仅有一个同 `call_id` 的 `tool.result`，且 result 必须在 call 之后；
4. `call_id` 不重复；
5. `usage` 至多一次；
6. `turn.finished` 的 `finish_reason ∈ FINISH_REASONS`；
7. `finish_reason == "abort"` 时 `message["interrupted"]` 必须为真
   （对齐前端落库语义：中断轮次一定带 `interrupted: true`）；
8. 终止形态只有两种：
   a) 最后一条是 `turn.finished`；
   b) 最后一条是 `error`；`error` 之后**最多**再跟一个 `finish_reason == "error"` 的 `turn.finished`。
   即 `error` 是终止事件，但允许一次"收尾通知"——SSE 端点可以先报错再关流，
   这样客户端既拿到错误码，又能走统一的收尾路径。**这是对设计文档 §3.2 的一处澄清**，
   原文"error 出现后不再有其它事件"与"turn.finished 必须是最后一个"在字面上冲突。
9. 事件里不放堆栈 / 路径 / 异常类型；错误只给 `code` + `error_id`，详情写面板日志。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, ClassVar, Sequence

PROTO = 1

FINISH_REASONS = frozenset({"stop", "length", "tool_calls", "abort", "error"})
CHANNELS = frozenset({"content", "reasoning"})


class ProtocolError(ValueError):
    """事件流违反协议不变量（顺序 / 配对 / 终止）。"""


# ---------------------------------------------------------------- 事件类型


@dataclass(frozen=True)
class Event:
    """所有事件的基类：子类声明 `TYPE` 并实现 `encode()`。"""

    TYPE: ClassVar[str] = "event"

    @property
    def type(self) -> str:
        """小写别名，方便消费端统一用 `event.type`（与 `encode()["type"]` 一致）。"""
        return self.TYPE

    def encode(self) -> dict[str, Any]:
        raise NotImplementedError


@dataclass(frozen=True)
class TurnStarted(Event):
    """回合开始：必须是流的第一条，且带协议号。"""

    TYPE: ClassVar[str] = "turn.started"

    turn_id: str
    conv: str
    model: str
    proto: int = PROTO

    def encode(self) -> dict[str, Any]:
        return {
            "type": self.TYPE,
            "turn_id": self.turn_id,
            "conv": self.conv,
            "model": self.model,
            "proto": self.proto,
        }


@dataclass(frozen=True)
class MessageDelta(Event):
    """正文或思考的增量。渲染节流留在前端，这里不合并、不节流。"""

    TYPE: ClassVar[str] = "message.delta"

    channel: str
    text: str

    def __post_init__(self) -> None:
        if self.channel not in CHANNELS:
            raise ProtocolError(f"message.delta 的 channel 非法：{self.channel!r}")
        if not isinstance(self.text, str):
            raise ProtocolError("message.delta 的 text 必须是字符串")

    def encode(self) -> dict[str, Any]:
        return {"type": self.TYPE, "channel": self.channel, "text": self.text}


@dataclass(frozen=True)
class PromptProgress(Event):
    """上游 prefill/prompt 处理进度（llama.cpp `return_progress` 的可选事件）。

    原始字段：total=本次 prompt token 总数，cache=命中缓存数，processed=已处理数（从 0 计，
    含 cache），time_ms=从开始 prompt 处理至今的毫秒数。事件非终止、可出现多次；
    前端按 `processed/total` 画百分比进度条。没有该事件时不显示 0% 假进度条。
    """

    TYPE: ClassVar[str] = "prompt.progress"

    total: int
    cache: int = 0
    processed: int = 0
    time_ms: float = 0.0

    def encode(self) -> dict[str, Any]:
        return {
            "type": self.TYPE,
            "total": int(self.total),
            "cache": int(self.cache),
            "processed": int(self.processed),
            "time_ms": float(self.time_ms),
        }


@dataclass(frozen=True)
class ToolCall(Event):
    """模型发起一次工具调用。`arguments` 是已解析的 dict（解析失败时为空 dict）。"""

    TYPE: ClassVar[str] = "tool.call"

    call_id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)

    def encode(self) -> dict[str, Any]:
        return {
            "type": self.TYPE,
            "call_id": self.call_id,
            "name": self.name,
            "arguments": dict(self.arguments),
        }


@dataclass(frozen=True)
class ToolResult(Event):
    """工具结果：与 `tool.call` 一一配对。

    `output` 就是会写进会话历史、被模型看到的那段文本（成功是工具输出，
    失败是"❌ 工具 失败：原因 + 提示"），因此这里**必须**是最终字符串，
    否则 golden transcript 与旧路径无法等价。
    """

    TYPE: ClassVar[str] = "tool.result"

    call_id: str
    ok: bool
    output: str
    truncated: bool = False

    def encode(self) -> dict[str, Any]:
        return {
            "type": self.TYPE,
            "call_id": self.call_id,
            "ok": bool(self.ok),
            "output": self.output,
            "truncated": bool(self.truncated),
        }


@dataclass(frozen=True)
class ToolApproval(Event):
    """需要人工审批：服务端已经把票据发出来了，等前端回 `tool.approval` 的决定。

    这是**非终止**事件：之后仍然会有同 `call_id` 的 `tool.result`（无论批没批）。
    `ticket` 交给前端去调 `/api/tools/confirm/decide`；`risks` 是给弹窗用的人话标签。
    """

    TYPE: ClassVar[str] = "tool.approval"

    call_id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    ticket: str = ""
    reason: str = ""
    risks: tuple[str, ...] = ()
    expires_in: int = 0

    def encode(self) -> dict[str, Any]:
        return {
            "type": self.TYPE,
            "call_id": self.call_id,
            "name": self.name,
            "arguments": dict(self.arguments),
            "ticket": self.ticket,
            "reason": self.reason,
            "risks": list(self.risks),
            "expires_in": int(self.expires_in),
        }


@dataclass(frozen=True)
class ToolAsk(Event):
    """ask_user 的澄清问题：非终止事件，等前端 POST /api/tools/ask/answer。

    和 `tool.approval` 完全不同：这里没有 allow/deny 授权语义，只有问题/选项；
    之后仍然会有同 call_id 的 `tool.result`（操作者回答、取消、超时或停止）。
    """

    TYPE: ClassVar[str] = "tool.ask"

    call_id: str
    question: str
    options: tuple[str, ...] = ()
    ticket: str = ""
    expires_in: int = 0

    def encode(self) -> dict[str, Any]:
        return {
            "type": self.TYPE,
            "call_id": self.call_id,
            "question": self.question,
            "options": list(self.options),
            "ticket": self.ticket,
            "expires_in": int(self.expires_in),
        }


@dataclass(frozen=True)
class Usage(Event):
    """token 用量：至多一次；上游没给就不发。"""

    TYPE: ClassVar[str] = "usage"

    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int = 0

    def encode(self) -> dict[str, Any]:
        return {
            "type": self.TYPE,
            "prompt_tokens": int(self.prompt_tokens),
            "completion_tokens": int(self.completion_tokens),
            "reasoning_tokens": int(self.reasoning_tokens),
        }


@dataclass(frozen=True)
class TurnFinished(Event):
    """回合结束：正常终点。`message` 是落库形状的助手消息（可为空 dict）。"""

    TYPE: ClassVar[str] = "turn.finished"

    turn_id: str
    finish_reason: str
    message: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.finish_reason not in FINISH_REASONS:
            raise ProtocolError(
                f"turn.finished 的 finish_reason 非法：{self.finish_reason!r}"
                f"（允许 {sorted(FINISH_REASONS)}）"
            )
        if self.finish_reason == "abort" and not self.message.get("interrupted"):
            raise ProtocolError("finish_reason=abort 时 message 必须带 interrupted=True")

    def encode(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.TYPE,
            "turn_id": self.turn_id,
            "finish_reason": self.finish_reason,
            "message": dict(self.message),
        }
        if self.usage is not None:
            out["usage"] = dict(self.usage)
        return out


@dataclass(frozen=True)
class ErrorEvent(Event):
    """终止性错误：只给编号，不给堆栈/路径/异常类型。"""

    TYPE: ClassVar[str] = "error"

    code: str
    message: str
    error_id: str

    def encode(self) -> dict[str, Any]:
        return {
            "type": self.TYPE,
            "code": self.code,
            "message": self.message,
            "error_id": self.error_id,
        }


# ---------------------------------------------------------------- 序列化


def encode(event: Event) -> dict[str, Any]:
    """事件 → 可 JSON 化的 dict（键序固定，便于 golden 对比）。"""
    if not isinstance(event, Event):
        raise ProtocolError(f"不是协议事件：{event!r}")
    return event.encode()


def dumps(event: Event) -> str:
    """一行 JSON（NDJSON 用）。紧凑分隔符 + 不转义中文，和前端 `JSON.stringify` 对齐。"""
    return json.dumps(encode(event), ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- 校验


def validate(events: Sequence[Event]) -> None:
    """校验一整条事件流的顺序与终止保证；违反即抛 `ProtocolError`。"""
    seq = list(events)
    if not seq:
        raise ProtocolError("事件流为空：至少要有一条 turn.started")

    started = False
    finished = False
    usage_seen = False
    errored = False
    calls: dict[str, bool] = {}  # call_id -> 是否已出 result
    asked: set[str] = set()      # 已经发过 tool.ask 的 call_id（每个调用至多一次）

    for idx, ev in enumerate(seq):
        if not isinstance(ev, Event):
            raise ProtocolError(f"第 {idx} 条不是协议事件：{ev!r}")
        kind = ev.TYPE

        if finished:
            raise ProtocolError(f"turn.finished 之后不能再有事件（第 {idx} 条是 {kind}）")
        if errored and kind != "turn.finished":
            raise ProtocolError(f"error 是终止事件：之后只能跟 turn.finished(error)，第 {idx} 条是 {kind}")

        if kind == "turn.started":
            if started:
                raise ProtocolError("turn.started 只能出现一次")
            if idx != 0:
                raise ProtocolError("turn.started 必须是事件流的第一条")
            started = True
            continue

        if not started:
            raise ProtocolError(f"事件流必须以 turn.started 开头（第 {idx} 条是 {kind}）")

        if kind == "message.delta":
            if ev.channel not in CHANNELS:  # 直接构造的 dataclass 已在 __post_init__ 拦过，这里兜底
                raise ProtocolError(f"message.delta 的 channel 非法：{ev.channel!r}")
        elif kind == "tool.call":
            if ev.call_id in calls:
                raise ProtocolError(f"tool.call 的 call_id 重复：{ev.call_id!r}")
            calls[ev.call_id] = False
        elif kind == "tool.approval":
            if ev.call_id not in calls:
                raise ProtocolError(f"tool.approval 没有对应的 tool.call：{ev.call_id!r}")
            if calls[ev.call_id]:
                raise ProtocolError(f"tool.call {ev.call_id!r} 已经出过 tool.result，不能再要审批")
        elif kind == "tool.ask":
            if ev.call_id not in calls:
                raise ProtocolError(f"tool.ask 没有对应的 tool.call：{ev.call_id!r}")
            if calls[ev.call_id]:
                raise ProtocolError(f"tool.call {ev.call_id!r} 已经出过 tool.result，不能再提问")
            if ev.call_id in asked:
                raise ProtocolError(f"tool.call {ev.call_id!r} 已经发过 tool.ask")
            asked.add(ev.call_id)
        elif kind == "tool.result":
            if ev.call_id not in calls:
                raise ProtocolError(f"tool.result 没有对应的 tool.call：{ev.call_id!r}")
            if calls[ev.call_id]:
                raise ProtocolError(f"tool.call {ev.call_id!r} 有多个 tool.result")
            calls[ev.call_id] = True
        elif kind == "prompt.progress":
            if ev.total <= 0 or ev.cache < 0 or ev.processed < 0 or ev.time_ms < 0:
                raise ProtocolError("prompt.progress 的进度数值非法")
        elif kind == "usage":
            if usage_seen:
                raise ProtocolError("usage 至多出现一次")
            usage_seen = True
        elif kind == "error":
            errored = True
        elif kind == "turn.finished":
            if ev.finish_reason not in FINISH_REASONS:
                raise ProtocolError(f"finish_reason 非法：{ev.finish_reason!r}")
            if errored and ev.finish_reason != "error":
                raise ProtocolError(
                    f"error 之后的 turn.finished 只能是 finish_reason=error，实际 {ev.finish_reason!r}"
                )
            if ev.finish_reason == "abort" and not ev.message.get("interrupted"):
                raise ProtocolError("finish_reason=abort 时 message 必须带 interrupted=True")
            finished = True
        else:
            raise ProtocolError(f"未知事件类型：{kind!r}")

    if not finished and not errored:
        raise ProtocolError("事件流没有终止事件：需要 turn.finished 或 error")
    pending = [cid for cid, done in calls.items() if not done]
    if pending:
        raise ProtocolError(f"这些 tool.call 没有 tool.result：{pending}")


# ---------------------------------------------------------------- 构造器


class Builder:
    """顺序安全的工厂：每产出一个事件就记录协议状态，用错立刻抛。

    `loop.py` 只允许通过它产出事件，这样"事件顺序"就不是靠自觉，而是靠运行时检查。
    不缓存事件（流式产出，内存不随历史增长）。
    """

    def __init__(self) -> None:
        self._started = False
        self._finished = False
        self._errored = False
        self._usage = False
        self._calls: dict[str, bool] = {}
        self._asked: set[str] = set()

    # -- 状态（只读；收尾兜底据此判断是否已经发过终止事件） ------------------

    @property
    def errored(self) -> bool:
        return self._errored

    @property
    def is_finished(self) -> bool:
        """是否已经发过 turn.finished（只读；`finished()` 是构造终止事件的方法）。"""
        return self._finished

    # -- 内部 ----------------------------------------------------------

    def _guard(self, kind: str, *, allow_after_error: bool = False) -> None:
        if self._finished:
            raise ProtocolError(f"turn.finished 之后不能再发 {kind}")
        if self._errored and not allow_after_error:
            raise ProtocolError(f"error 之后只能发 turn.finished(error)，不能再发 {kind}")
        if not self._started and kind != "turn.started":
            raise ProtocolError(f"turn.started 之前不能发 {kind}")

    # -- 事件 ----------------------------------------------------------

    def started(self, turn_id: str, conv: str, model: str) -> TurnStarted:
        if self._started:
            raise ProtocolError("turn.started 只能发一次")
        self._started = True
        return TurnStarted(turn_id=turn_id, conv=conv, model=model)

    def delta(self, channel: str, text: str) -> MessageDelta:
        self._guard("message.delta")
        return MessageDelta(channel=channel, text=text)

    def progress(self, total: int, cache: int = 0, processed: int = 0, time_ms: float = 0.0) -> PromptProgress:
        """上游 prompt 处理进度：可多次、非终止；只允许在 started 之后、终止事件之前。"""
        self._guard("prompt.progress")
        return PromptProgress(total=int(total), cache=int(cache), processed=int(processed),
                              time_ms=float(time_ms))

    def tool_call(self, call_id: str, name: str, arguments: dict[str, Any] | None = None) -> ToolCall:
        self._guard("tool.call")
        if call_id in self._calls:
            raise ProtocolError(f"tool.call 的 call_id 重复：{call_id!r}")
        self._calls[call_id] = False
        return ToolCall(call_id=call_id, name=name, arguments=dict(arguments or {}))

    def tool_result(
        self, call_id: str, ok: bool, output: str, truncated: bool = False
    ) -> ToolResult:
        self._guard("tool.result")
        if call_id not in self._calls:
            raise ProtocolError(f"tool.result 没有对应的 tool.call：{call_id!r}")
        if self._calls[call_id]:
            raise ProtocolError(f"tool.call {call_id!r} 只能有一个 tool.result")
        self._calls[call_id] = True
        return ToolResult(call_id=call_id, ok=ok, output=output, truncated=truncated)

    def tool_approval(self, call_id: str, name: str, arguments: dict[str, Any] | None = None,
                      *, ticket: str = "", reason: str = "", risks: Sequence[str] = (),
                      expires_in: int = 0) -> ToolApproval:
        self._guard("tool.approval")
        if call_id not in self._calls:
            raise ProtocolError(f"tool.approval 没有对应的 tool.call：{call_id!r}")
        if self._calls[call_id]:
            raise ProtocolError(f"tool.call {call_id!r} 已经出过 tool.result，不能再要审批")
        return ToolApproval(call_id=call_id, name=name, arguments=dict(arguments or {}),
                            ticket=ticket, reason=reason, risks=tuple(risks),
                            expires_in=expires_in)

    def tool_ask(self, call_id: str, question: str, options: Sequence[str] = (),
                 *, ticket: str = "", expires_in: int = 0) -> ToolAsk:
        self._guard("tool.ask")
        if call_id not in self._calls:
            raise ProtocolError(f"tool.ask 没有对应的 tool.call：{call_id!r}")
        if self._calls[call_id]:
            raise ProtocolError(f"tool.call {call_id!r} 已经出过 tool.result，不能再提问")
        if call_id in self._asked:
            raise ProtocolError(f"tool.call {call_id!r} 已经发过 tool.ask")
        self._asked.add(call_id)
        return ToolAsk(call_id=call_id, question=str(question or ""),
                       options=tuple(str(x) for x in (options or ())),
                       ticket=ticket, expires_in=expires_in)

    def usage(self, prompt_tokens: int, completion_tokens: int, reasoning_tokens: int = 0) -> Usage:
        self._guard("usage")
        if self._usage:
            raise ProtocolError("usage 至多发一次")
        self._usage = True
        return Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            reasoning_tokens=reasoning_tokens,
        )

    def finished(
        self,
        turn_id: str,
        finish_reason: str,
        message: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
    ) -> TurnFinished:
        self._guard("turn.finished", allow_after_error=True)
        if self._errored and finish_reason != "error":
            raise ProtocolError(
                f"error 之后的 turn.finished 只能是 finish_reason=error，实际 {finish_reason!r}"
            )
        pending = [cid for cid, done in self._calls.items() if not done]
        if pending:
            raise ProtocolError(f"这些 tool.call 还没有 tool.result：{pending}")
        ev = TurnFinished(
            turn_id=turn_id,
            finish_reason=finish_reason,
            message=dict(message or {}),
            usage=usage,
        )
        self._finished = True
        return ev

    def error(self, code: str, message: str, error_id: str) -> ErrorEvent:
        self._guard("error")
        self._errored = True
        return ErrorEvent(code=code, message=message, error_id=error_id)
