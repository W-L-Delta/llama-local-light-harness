# -*- coding: utf-8 -*-
"""C 迁移 · 事件协议（协议版本 2；proto=1 的旧字段兼容保留）。

CLI、浏览器 SSE、测试共用同一套事件；本模块只做 schema、序列化与校验，不做 IO。
协议不变量（`validate()` / `validate_stream()` 与 `Builder` 检查）：
- 非空流首条必须是 turn.started 且至多一次；终止只能是 turn.finished，或 error
  （error 之后最多再跟一个 turn.finished(error)）；
- call/result 按 call_id 一一配对且不重复；approval/ask 挂在未回执的 call 上；旧 usage 至多一次；
- finish_reason ∈ FINISH_REASONS（含 guard_stop / budget_exhausted），abort 必带 interrupted；
- 同一流内 proto 一致；proto>=2 时事件带 proto/seq/turn_id/agent_id，seq 从 1 起在 run 内严格递增，
  根 agent_id 固定 root；同 proto 的未知非终止事件忽略，跨 proto 失败；
- 事件不放堆栈/路径/异常类型，错误只给 code + error_id（详情写面板日志）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, ClassVar, Sequence

PROTO = 2
ROOT_AGENT = "root"
FINISH_REASONS = frozenset({"stop", "length", "tool_calls", "abort", "error",
                            "guard_stop", "budget_exhausted"})
CHANNELS = frozenset({"content", "reasoning"})

class ProtocolError(ValueError):
    """事件流违反协议不变量（顺序 / 配对 / 终止）。"""

# ---------------------------------------------------------------- 事件类型

@dataclass(frozen=True)
class Event:
    """所有事件的基类：统一信封字段（关键字参数）+ 子类 `payload()`。

    信封由服务端 `Builder` 分配；直接构造时用安全缺省（root / seq=0 / proto=2），
    正式流必须通过 Builder 才能保证 seq 严格递增。
    """

    TYPE: ClassVar[str] = "event"
    proto: int = field(default=PROTO, kw_only=True)
    seq: int = field(default=0, kw_only=True)
    turn_id: str = field(default="", kw_only=True)
    agent_id: str = field(default=ROOT_AGENT, kw_only=True)

    @property
    def type(self) -> str:
        """小写别名，方便消费端统一用 `event.type`（与 `encode()["type"]` 一致）。"""
        return self.TYPE

    def payload(self) -> dict[str, Any]:
        raise NotImplementedError

    def encode(self) -> dict[str, Any]:
        """信封字段顺序固定在前，子类字段在后；键序稳定便于 golden 对比。"""
        out: dict[str, Any] = {
            "type": self.TYPE,
            "proto": int(self.proto),
            "seq": int(self.seq),
            "turn_id": self.turn_id,
            "agent_id": self.agent_id,
        }
        out.update(self.payload())
        return out

@dataclass(frozen=True)
class TurnStarted(Event):
    """回合开始：必须是流的第一条；带来源 / 编排 / 预算上限等可选信息。"""

    TYPE: ClassVar[str] = "turn.started"

    conv: str
    model: str
    source: str = ""
    orchestration: str = "linear"
    budget: dict[str, Any] | None = None

    def payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "conv": self.conv,
            "model": self.model,
            "source": self.source,
            "orchestration": self.orchestration,
        }
        if self.budget is not None:
            out["budget"] = dict(self.budget)
        return out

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

    def payload(self) -> dict[str, Any]:
        return {"channel": self.channel, "text": self.text}

@dataclass(frozen=True)
class PromptProgress(Event):
    """上游 prefill/prompt 处理进度（llama.cpp `return_progress` 的可选事件）。"""

    TYPE: ClassVar[str] = "prompt.progress"

    total: int
    cache: int = 0
    processed: int = 0
    time_ms: float = 0.0

    def payload(self) -> dict[str, Any]:
        return {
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

    def payload(self) -> dict[str, Any]:
        return {"call_id": self.call_id, "name": self.name, "arguments": dict(self.arguments)}

@dataclass(frozen=True)
class ToolResult(Event):
    """工具结果：与 `tool.call` 一一配对；`output` 就是会写进会话历史的那段文本。"""

    TYPE: ClassVar[str] = "tool.result"

    call_id: str
    ok: bool
    output: str
    truncated: bool = False

    def payload(self) -> dict[str, Any]:
        return {"call_id": self.call_id, "ok": bool(self.ok), "output": self.output,
                "truncated": bool(self.truncated)}

@dataclass(frozen=True)
class ToolApproval(Event):
    """需要人工审批：非终止事件，之后仍有同 call_id 的 tool.result。"""

    TYPE: ClassVar[str] = "tool.approval"

    call_id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    ticket: str = ""
    reason: str = ""
    risks: tuple[str, ...] = ()
    expires_in: int = 0

    def payload(self) -> dict[str, Any]:
        return {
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
    """ask_user 的澄清问题：非终止事件，之后仍有同 call_id 的 tool.result。"""

    TYPE: ClassVar[str] = "tool.ask"

    call_id: str
    question: str
    options: tuple[str, ...] = ()
    ticket: str = ""
    expires_in: int = 0

    def payload(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "question": self.question,
            "options": list(self.options),
            "ticket": self.ticket,
            "expires_in": int(self.expires_in),
        }

@dataclass(frozen=True)
class Usage(Event):
    """旧版整回合用量事件：至多一次；上游没给就不发（proto=2 起每轮用 model.usage）。"""

    TYPE: ClassVar[str] = "usage"

    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int = 0

    def payload(self) -> dict[str, Any]:
        return {
            "prompt_tokens": int(self.prompt_tokens),
            "completion_tokens": int(self.completion_tokens),
            "reasoning_tokens": int(self.reasoning_tokens),
        }

@dataclass(frozen=True)
class TurnFinished(Event):
    """回合结束：正常终点。`message` 是落库形状的助手消息（可为空 dict）。

    `usage` 保持旧语义（最终回答轮的本轮 usage）；`usage_total` 是本回合累计。
    """

    TYPE: ClassVar[str] = "turn.finished"

    finish_reason: str
    message: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] | None = None
    usage_total: dict[str, Any] | None = None
    terminated_by: dict[str, Any] | None = None
    guard: dict[str, Any] | None = None
    budget: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.finish_reason not in FINISH_REASONS:
            raise ProtocolError(
                f"turn.finished 的 finish_reason 非法：{self.finish_reason!r}"
                f"（允许 {sorted(FINISH_REASONS)}）"
            )
        if self.finish_reason == "abort" and not self.message.get("interrupted"):
            raise ProtocolError("finish_reason=abort 时 message 必须带 interrupted=True")

    def payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "finish_reason": self.finish_reason,
            "message": dict(self.message),
        }
        if self.usage is not None:
            out["usage"] = dict(self.usage)
        if self.usage_total is not None:
            out["usage_total"] = dict(self.usage_total)
        if self.terminated_by is not None:
            out["terminated_by"] = dict(self.terminated_by)
        if self.guard is not None:
            out["guard"] = dict(self.guard)
        if self.budget is not None:
            out["budget"] = dict(self.budget)
        return out

@dataclass(frozen=True)
class ErrorEvent(Event):
    """终止性错误：只给编号，不给堆栈/路径/异常类型。"""

    TYPE: ClassVar[str] = "error"

    code: str
    message: str
    error_id: str

    def payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "error_id": self.error_id}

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
    """校验一整条事件流的顺序、配对、信封与终止保证；违反即抛 `ProtocolError`。"""
    seq = list(events)
    if not seq:
        raise ProtocolError("事件流为空：至少要有一条 turn.started")

    started = False
    finished = False
    usage_seen = False
    errored = False
    calls: dict[str, bool] = {}  # call_id -> 是否已出 result
    asked: set[str] = set()      # 已经发过 tool.ask 的 call_id（每个调用至多一次）
    state: dict[str, Any] = {"calls": calls, "agents": {ROOT_AGENT}, "plans": {},
                             "finished_agents": set()}
    stream_proto: int | None = None
    turn_id = ""
    last_seq = 0
    try:
        from agent import events_v2 as v2
    except Exception:  # noqa: BLE001 - v2 辅助模块缺失时退化为忽略未知事件
        v2 = None

    for idx, ev in enumerate(seq):
        if not isinstance(ev, Event):
            raise ProtocolError(f"第 {idx} 条不是协议事件：{ev!r}")
        kind = ev.TYPE
        proto = int(getattr(ev, "proto", PROTO) or 0)

        if finished:
            raise ProtocolError(f"turn.finished 之后不能再有事件（第 {idx} 条是 {kind}）")
        if errored and kind != "turn.finished":
            raise ProtocolError(f"error 是终止事件：之后只能跟 turn.finished(error)，第 {idx} 条是 {kind}")

        if kind == "turn.started":
            if started:
                raise ProtocolError("turn.started 只能出现一次")
            if idx != 0:
                raise ProtocolError("turn.started 必须是事件流的第一条")
            if proto not in (1, 2):
                raise ProtocolError(f"不支持的事件协议版本：{proto!r}")
            if proto >= 2:
                if not ev.turn_id:
                    raise ProtocolError("turn.started 缺少 turn_id")
                if ev.agent_id != ROOT_AGENT:
                    raise ProtocolError("根回合 turn.started 的 agent_id 必须是 root")
                if int(ev.seq) < 1:
                    raise ProtocolError("turn.started 的 seq 必须从 1 开始")
            stream_proto = proto
            turn_id = ev.turn_id
            last_seq = int(ev.seq)
            started = True
            continue

        if not started:
            raise ProtocolError(f"事件流必须以 turn.started 开头（第 {idx} 条是 {kind}）")

        if proto != stream_proto:
            raise ProtocolError(
                f"跨协议事件混用：流 proto={stream_proto}，第 {idx} 条 {kind} 是 proto={proto}"
            )
        if stream_proto >= 2:
            if int(ev.seq) <= last_seq:
                raise ProtocolError(
                    f"seq 必须严格递增：第 {idx} 条 {kind} seq={ev.seq} 不大于上一条 {last_seq}"
                )
            last_seq = int(ev.seq)
            if ev.turn_id != turn_id:
                raise ProtocolError(f"第 {idx} 条 {kind} 的 turn_id 与 turn.started 不一致")
            if not ev.agent_id:
                raise ProtocolError(f"第 {idx} 条 {kind} 缺少 agent_id")
            if ev.agent_id != ROOT_AGENT and ev.agent_id not in state["agents"]:
                raise ProtocolError(f"第 {idx} 条 {kind} 的 agent_id 不存在：{ev.agent_id!r}")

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
        elif v2 is not None and v2.validate_event(ev, state):
            pass
        else:
            # 同 proto 内的未知非终止事件：前向兼容，不参与 call/result 状态机。
            continue

    if not finished and not errored:
        raise ProtocolError("事件流没有终止事件：需要 turn.finished 或 error")
    pending = [cid for cid, done in calls.items() if not done]
    if pending:
        raise ProtocolError(f"这些 tool.call 没有 tool.result：{pending}")

def validate_stream(events: Sequence[Event]) -> None:
    """`validate` 的别名（设计 §17.2 的校验器命名）。"""
    validate(events)

# ---------------------------------------------------------------- 构造器

class Builder:
    """顺序安全的工厂：每产出一个事件就分配信封并记录协议状态，用错立刻抛。"""

    def __init__(self, *, turn_id: str = "", agent_id: str = ROOT_AGENT,
                 proto: int = PROTO) -> None:
        self._started = False
        self._finished = False
        self._errored = False
        self._usage = False
        self._calls: dict[str, bool] = {}
        self._asked: set[str] = set()
        self._seq = 0
        self._turn_id = str(turn_id or "")
        self._agent_id = str(agent_id or ROOT_AGENT)
        self._proto = int(proto)

    # -- 状态（只读；收尾兜底据此判断是否已经发过终止事件） ------------------

    @property
    def errored(self) -> bool:
        return self._errored

    @property
    def is_finished(self) -> bool:
        """是否已经发过 turn.finished（只读；`finished()` 是构造终止事件的方法）。"""
        return self._finished

    def take_seq(self) -> int:
        """给无法走工厂的异常兜底事件分配下一个序号（保证 seq 仍严格递增）。"""
        self._seq += 1
        return self._seq

    # -- 内部 ----------------------------------------------------------

    def _guard(self, kind: str, *, allow_after_error: bool = False) -> None:
        if self._finished:
            raise ProtocolError(f"turn.finished 之后不能再发 {kind}")
        if self._errored and not allow_after_error:
            raise ProtocolError(f"error 之后只能发 turn.finished(error)，不能再发 {kind}")
        if not self._started and kind != "turn.started":
            raise ProtocolError(f"turn.started 之前不能发 {kind}")

    def _emit(self, cls: type[Event], **fields: Any) -> Event:
        self._seq += 1
        return cls(proto=self._proto, seq=self._seq, turn_id=self._turn_id,
                   agent_id=self._agent_id, **fields)

    # -- 事件 ----------------------------------------------------------

    def started(self, turn_id: str, conv: str, model: str, *, source: str = "",
                orchestration: str = "linear",
                budget: dict[str, Any] | None = None) -> TurnStarted:
        if self._started:
            raise ProtocolError("turn.started 只能发一次")
        if not str(turn_id or "").strip():
            raise ProtocolError("turn.started 缺少 turn_id")
        self._started = True
        self._turn_id = str(turn_id)
        self._seq += 1
        return TurnStarted(
            proto=self._proto, seq=self._seq, turn_id=self._turn_id,
            agent_id=self._agent_id, conv=conv, model=model, source=str(source or ""),
            orchestration=str(orchestration or "linear"),
            budget=dict(budget) if budget is not None else None,
        )

    def delta(self, channel: str, text: str) -> MessageDelta:
        self._guard("message.delta")
        return self._emit(MessageDelta, channel=channel, text=text)

    def progress(self, total: int, cache: int = 0, processed: int = 0,
                 time_ms: float = 0.0) -> PromptProgress:
        """上游 prompt 处理进度：可多次、非终止；只允许在 started 之后、终止事件之前。"""
        self._guard("prompt.progress")
        return self._emit(PromptProgress, total=int(total), cache=int(cache),
                          processed=int(processed), time_ms=float(time_ms))

    def tool_call(self, call_id: str, name: str, arguments: dict[str, Any] | None = None) -> ToolCall:
        self._guard("tool.call")
        if call_id in self._calls:
            raise ProtocolError(f"tool.call 的 call_id 重复：{call_id!r}")
        self._calls[call_id] = False
        return self._emit(ToolCall, call_id=call_id, name=name, arguments=dict(arguments or {}))

    def tool_result(self, call_id: str, ok: bool, output: str,
                    truncated: bool = False) -> ToolResult:
        self._guard("tool.result")
        if call_id not in self._calls:
            raise ProtocolError(f"tool.result 没有对应的 tool.call：{call_id!r}")
        if self._calls[call_id]:
            raise ProtocolError(f"tool.call {call_id!r} 只能有一个 tool.result")
        self._calls[call_id] = True
        return self._emit(ToolResult, call_id=call_id, ok=ok, output=output, truncated=truncated)

    def tool_approval(self, call_id: str, name: str, arguments: dict[str, Any] | None = None,
                      *, ticket: str = "", reason: str = "", risks: Sequence[str] = (),
                      expires_in: int = 0) -> ToolApproval:
        self._guard("tool.approval")
        if call_id not in self._calls:
            raise ProtocolError(f"tool.approval 没有对应的 tool.call：{call_id!r}")
        if self._calls[call_id]:
            raise ProtocolError(f"tool.call {call_id!r} 已经出过 tool.result，不能再要审批")
        return self._emit(ToolApproval, call_id=call_id, name=name,
                          arguments=dict(arguments or {}), ticket=ticket, reason=reason,
                          risks=tuple(risks), expires_in=expires_in)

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
        return self._emit(ToolAsk, call_id=call_id, question=str(question or ""),
                          options=tuple(str(x) for x in (options or ())), ticket=ticket,
                          expires_in=expires_in)

    def usage(self, prompt_tokens: int, completion_tokens: int,
              reasoning_tokens: int = 0) -> Usage:
        self._guard("usage")
        if self._usage:
            raise ProtocolError("usage 至多发一次")
        self._usage = True
        return self._emit(Usage, prompt_tokens=prompt_tokens,
                          completion_tokens=completion_tokens,
                          reasoning_tokens=reasoning_tokens)

    def emit(self, cls: type[Event], *, agent_id: str | None = None, **fields: Any) -> Event:
        """v2 扩展事件的统一入口：由 Builder 分配 seq，调用方不用猜序号。"""
        kind = str(getattr(cls, "TYPE", "event"))
        self._guard(kind)
        self._seq += 1
        return cls(proto=self._proto, seq=self._seq, turn_id=self._turn_id,
                   agent_id=self._agent_id if agent_id is None else str(agent_id),
                   **fields)

    def finished(self, turn_id: str, finish_reason: str,
                 message: dict[str, Any] | None = None,
                 usage: dict[str, Any] | None = None, *,
                 usage_total: dict[str, Any] | None = None,
                 terminated_by: dict[str, Any] | None = None,
                 guard: dict[str, Any] | None = None,
                 budget: dict[str, Any] | None = None) -> TurnFinished:
        self._guard("turn.finished", allow_after_error=True)
        if turn_id and self._turn_id and str(turn_id) != self._turn_id:
            raise ProtocolError("turn.finished 的 turn_id 与 turn.started 不一致")
        if self._errored and finish_reason != "error":
            raise ProtocolError(
                f"error 之后的 turn.finished 只能是 finish_reason=error，实际 {finish_reason!r}"
            )
        pending = [cid for cid, done in self._calls.items() if not done]
        if pending:
            raise ProtocolError(f"这些 tool.call 还没有 tool.result：{pending}")
        ev = self._emit(TurnFinished, finish_reason=finish_reason,
                        message=dict(message or {}), usage=usage,
                        usage_total=usage_total, terminated_by=terminated_by,
                        guard=guard, budget=budget)
        self._finished = True
        return ev

    def error(self, code: str, message: str, error_id: str) -> ErrorEvent:
        self._guard("error")
        ev = self._emit(ErrorEvent, code=code, message=message, error_id=error_id)
        self._errored = True
        return ev


def __getattr__(name: str) -> Any:
    """延迟暴露 v2 扩展事件类型（`agent.events.ModelUsage` 等），避免循环 import。"""
    from agent import events_v2
    try:
        return getattr(events_v2, name)
    except AttributeError as exc:
        raise AttributeError(name) from exc
