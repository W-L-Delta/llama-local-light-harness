# -*- coding: utf-8 -*-
"""控制面主循环：一个回合的多轮工具调用。对应 `web/assets/chat/tools.js:414-589`。

`run_turn()` 只做编排，所有外部效应都通过注入对象完成：

    transport.stream(payload, signal) -> Iterator[MessageDelta | StreamEnd]
    executor.run(name, args, signal=)  -> ToolOutcome(ok, output, truncated)
    session.append(message)            -> None（可选的落库回调）

所以 `loop` 不 import HTTP、不 import 执行面、不读全局配置（设计文档 §4 的依赖方向）。
它唯一读的状态是 `SessionView`（服务端推导的权威）与注入的 `limits`。

回合结构：

    turn.started
      ├─ round 0..max_rounds-1
      │    message.delta*  +（tool.call / tool.result）*
      └─ turn.finished（stop / length / tool_calls / abort / error）

不能丢的语义：

- **步数**：`steps_left` 每真正执行一次工具扣 1；用完后不再执行，把"步数已用尽"当作工具结果
  回给模型，并追加一条 `【系统提醒】…`（`role=user`，因为 Qwen 模板禁止中途插 system）。
- **收尾轮**：轮数用尽仍在调工具时，强制再发一轮**不带 tools** 的请求，保证一定有回答。
- **中断**：用户取消 / 断流且已有内容 → 保留半截回答与思考，落一条 `interrupted: true` 的助手
  消息，`turn.finished(finish_reason="abort")`；已发出但没执行的工具调用要补 `tool.result` 占位，
  否则历史里会留下没有回执的 tool_calls。
- **失败**：上游 HTTP 错误 / 一个字都没收到就断了 → 先发 `error`（只给编号），再发
  `turn.finished(finish_reason="error")`，落一条 `failed: true` 的助手消息。
- **web 配额**：`web_search` 用满 3 次、`web_fetch` 用满 4 次就从本轮 tools 里摘掉，
  但**不清空** tools（否则小模型会把 `<tool_call>` 当正文吐出来）。
"""

from __future__ import annotations

import json
import secrets
import time
from itertools import count
from typing import Any, Iterator, Mapping, Sequence

from agent.events import Builder, Event, MessageDelta
from agent.executor import ExecutionCancelled, ToolOutcome
from agent.prompt import PromptInput, assemble, build_system, cap_reasoning, sanitize_answer
from agent.transport import StreamAborted, StreamEnd, StreamInterrupted, TransportError
from agent.view import SessionView

WEB_SEARCH_CAP = 3
WEB_FETCH_CAP = 4
CANCEL_NOTE = "（已取消：用户停止）"
STEP_EXHAUSTED_HINT = "直接用已经拿到的信息回答，不要再调用工具"

# 镜像 panel/trust.py 的 TRUST_LABELS（只用于给模型的提醒文案，不参与判定）
TRUST_LABELS = {"conservative": "保守", "standard": "标准", "lenient": "宽松", "custom": "自定义"}

STEP_WARNING = ("【系统提醒】工具步数已用尽（信任等级：{label}，最多 {steps} 步）。"
                "不要再调用工具，直接根据已有信息回答用户。")
SEARCH_WARNING = ("【系统提醒】已经检索到足够资料。请直接根据上面的搜索结果回答用户，"
                  "不要再调用搜索工具；信息不足就说明不足。")
FINAL_WARNING = ("【系统提醒】工具预算已经用完，这一轮不允许再调用工具。"
                 "请直接用已经拿到的信息回答用户；信息不足就明说。")
STEP_EXHAUSTED = "工具步数已用尽（信任等级：{label}，最多 {steps} 步）"

_TURN_IDS = count(1)


def run_turn(
    *,
    view: SessionView,
    user_message: Mapping[str, Any],
    transport: Any,
    executor: Any,
    prompt_input: PromptInput | None = None,
    summary: str = "",
    perm_note: str = "",
    history: Sequence[Mapping[str, Any]] = (),
    summary_up_to: int = 0,
    tools: Sequence[Mapping[str, Any]] | None = None,
    chat_template_kwargs: Mapping[str, Any] | None = None,
    session: Any = None,
    limits: Mapping[str, Any] | None = None,
    signal: Any = None,
    turn_id: str = "",
    error_id_factory=None,
) -> Iterator[Event]:
    """跑一个回合，逐个产出协议事件（生成器）。

    调用方负责消费事件、把 `turn.finished.message` 落库（或直接用 `session` 回调）。
    """
    builder = Builder()
    timing = _Timing()
    turn = turn_id or f"t_{next(_TURN_IDS):04d}"
    yield builder.started(turn, view.conv, view.alias)

    max_steps = max(0, _int_or((limits or {}).get("max_steps"), view.trust_steps))
    max_rounds = max(1, _int_or((limits or {}).get("max_rounds"), max_steps + 1))
    steps_left = max_steps
    steps_warned = False
    search_warned = False
    searched = 0
    fetched = 0
    turn_msgs: list[dict[str, Any]] = []
    msgs_history = list(history) + [dict(user_message)]
    usage_seen: Mapping[str, Any] | None = None
    usage_sent = False

    system = build_system(prompt_input) if prompt_input is not None else ""
    label = TRUST_LABELS.get(view.trust_level, view.trust_level or "standard")

    for _round in range(max_rounds):
        # 每轮一份计时：多轮工具对话不能把整轮时间摊到最后一轮 token 上
        timing = _Timing()
        if _aborted(signal):
            yield from _finish_abort(builder, session, turn, "", "", "", usage_seen, timing)
            return
        messages = assemble(
            system=system, summary=summary, perm_note=perm_note,
            history=msgs_history, summary_up_to=summary_up_to, turn_msgs=turn_msgs,
        )
        payload = _payload(view, messages, _filter_tools(tools, searched, fetched),
                           chat_template_kwargs)

        answer = ""
        reasoning = ""
        end: StreamEnd | None = None
        try:
            for item in transport.stream(payload, signal):
                if isinstance(item, StreamEnd):
                    end = item
                    timing.absorb(item.timings)
                    continue
                if isinstance(item, MessageDelta):
                    timing.mark_first()
                    if item.channel == "reasoning":
                        reasoning += item.text
                    else:
                        answer += item.text
                    yield item
        except StreamAborted:
            yield from _finish_abort(builder, session, turn, answer, reasoning, "", usage_seen, timing)
            return
        except StreamInterrupted as exc:
            if not answer and not reasoning:
                yield from _fail(builder, session, turn, "upstream_interrupted", str(exc),
                                 error_id_factory, usage_seen, timing)
                return
            yield from _finish_abort(builder, session, turn, answer, reasoning, str(exc), usage_seen, timing)
            return
        except TransportError as exc:
            yield from _fail(builder, session, turn, _error_code(exc), str(exc),
                             error_id_factory, usage_seen, timing)
            return

        if end is None:
            yield from _fail(builder, session, turn, "upstream_empty", "上游没有返回结束标记",
                             error_id_factory, usage_seen, timing)
            return
        if end.usage and not usage_sent:
            usage_sent = True
            usage_seen = end.usage
            yield _usage_event(builder, end.usage)
        if end.interrupted:
            yield from _finish_abort(builder, session, turn, answer, reasoning, end.failure, usage_seen, timing)
            return

        calls = [c for c in (end.tool_calls or []) if isinstance(c, Mapping)]
        if not calls:
            message = _final_message(view, sanitize_answer(answer), reasoning, usage_seen, timing)
            _persist(session, message)
            yield builder.finished(turn, _finish_reason(end.finish_reason), message,
                                   usage=_usage_payload(usage_seen))
            return

        # ---- 工具轮 ----
        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": sanitize_answer(answer),
            "tool_calls": [_normalize_call(c, i) for i, c in enumerate(calls)],
        }
        if reasoning:
            assistant_msg["reasoning"] = cap_reasoning(reasoning)
        msgs_history.append(assistant_msg)
        _persist(session, assistant_msg)

        for index, call in enumerate(assistant_msg["tool_calls"]):
            name = str(call["function"].get("name") or "")
            args = _parse_arguments(call["function"].get("arguments"))
            if _aborted(signal):
                yield from _cancel_calls(builder, session, msgs_history,
                                         assistant_msg["tool_calls"][index:], turn, usage_seen, timing)
                return
            yield builder.tool_call(call["id"], name, args)
            if steps_left <= 0:
                outcome = _local_failure(
                    name, STEP_EXHAUSTED.format(label=label, steps=max_steps), STEP_EXHAUSTED_HINT)
            else:
                steps_left -= 1
                try:
                    outcome = executor.run(name, args, signal=signal)
                    if outcome.pending:
                        # 需要人工审批：先把票据发给前端，再等它回决定（不阻塞事件流）
                        pending = outcome.pending
                        yield builder.tool_approval(
                            call["id"], name, args,
                            ticket=str(pending.get("ticket") or ""),
                            reason=str(pending.get("reason") or ""),
                            risks=tuple(pending.get("risks") or ()),
                            expires_in=int(pending.get("expires_in") or 0),
                        )
                        outcome = executor.resume(pending, signal=signal)
                except ExecutionCancelled:
                    yield builder.tool_result(call["id"], False, CANCEL_NOTE, False)
                    _append_tool(msgs_history, session, call["id"], CANCEL_NOTE)
                    yield from _cancel_calls(builder, session, msgs_history,
                                             assistant_msg["tool_calls"][index + 1:],
                                             turn, usage_seen, timing)
                    return
            yield builder.tool_result(call["id"], outcome.ok, outcome.output, outcome.truncated)
            _append_tool(msgs_history, session, call["id"], outcome.output)
            if name == "web_search":
                searched += 1
            elif name == "web_fetch":
                fetched += 1

        if steps_left <= 0 and not steps_warned:
            steps_warned = True
            turn_msgs.append({"role": "user",
                              "content": STEP_WARNING.format(label=label, steps=max_steps)})
        if not search_warned and searched >= WEB_SEARCH_CAP:
            search_warned = True
            turn_msgs.append({"role": "user", "content": SEARCH_WARNING})

    # 轮数用尽仍在调工具：强制一轮不带 tools 的收尾，保证一定有回答
    turn_msgs.append({"role": "user", "content": FINAL_WARNING})
    messages = assemble(
        system=system, summary=summary, perm_note=perm_note,
        history=msgs_history, summary_up_to=summary_up_to, turn_msgs=turn_msgs,
    )
    payload = _payload(view, messages, None, chat_template_kwargs)
    timing = _Timing()
    answer = ""
    reasoning = ""
    end = None
    try:
        for item in transport.stream(payload, signal):
            if isinstance(item, StreamEnd):
                end = item
                timing.absorb(item.timings)
                continue
            if isinstance(item, MessageDelta):
                timing.mark_first()
                if item.channel == "reasoning":
                    reasoning += item.text
                else:
                    answer += item.text
                yield item
    except StreamAborted:
        yield from _finish_abort(builder, session, turn, answer, reasoning, "", usage_seen, timing)
        return
    except StreamInterrupted as exc:
        yield from _finish_abort(builder, session, turn, answer, reasoning, str(exc), usage_seen, timing)
        return
    except TransportError as exc:
        yield from _fail(builder, session, turn, _error_code(exc), str(exc),
                         error_id_factory, usage_seen, timing)
        return

    if end is not None and end.usage and not usage_sent:
        usage_sent = True
        usage_seen = end.usage
        yield _usage_event(builder, end.usage)
    message = _final_message(view, sanitize_answer(answer), reasoning, usage_seen, timing)
    _persist(session, message)
    yield builder.finished(turn, _finish_reason(None if end is None else end.finish_reason),
                           message, usage=_usage_payload(usage_seen))


# ---------------------------------------------------------------- 收尾


def _finish_abort(builder: Builder, session: Any, turn: str, answer: str, reasoning: str,
                  failure: str, usage: Mapping[str, Any] | None,
                  timing: "_Timing | None" = None) -> Iterator[Event]:
    message = _abort_message(sanitize_answer(answer), reasoning, failure, timing)
    _persist(session, message)
    yield builder.finished(turn, "abort", message, usage=_usage_payload(usage))


def _fail(builder: Builder, session: Any, turn: str, code: str, detail: str,
          error_id_factory, usage: Mapping[str, Any] | None,
          timing: "_Timing | None" = None) -> Iterator[Event]:
    """失败收尾：先发 error（只给编号），再发 finish_reason=error 的 turn.finished。"""
    factory = error_id_factory or _default_error_id
    error_id = str(factory())
    yield builder.error(code, str(detail)[:300], error_id)
    message = _failed_message(detail)
    _persist(session, message)
    yield builder.finished(turn, "error", message, usage=_usage_payload(usage))


def _cancel_calls(builder: Builder, session: Any, msgs_history: list[dict[str, Any]],
                  pending: Sequence[Mapping[str, Any]], turn: str,
                  usage: Mapping[str, Any] | None,
                  timing: "_Timing | None" = None) -> Iterator[Event]:
    """取消剩余工具：每个 call 都要有 result，历史里也要补上占位。"""
    for call in pending:
        yield builder.tool_call(call["id"], str(call["function"].get("name") or ""),
                                _parse_arguments(call["function"].get("arguments")))
        yield builder.tool_result(call["id"], False, CANCEL_NOTE, False)
        _append_tool(msgs_history, session, call["id"], CANCEL_NOTE)
    yield from _finish_abort(builder, session, turn, "", "", "", usage, timing)


# ---------------------------------------------------------------- 消息形状


def _local_failure(name: str, error: str, hint: str) -> ToolOutcome:
    """本地构造的工具失败（步数用尽等）：文本格式与执行面返回的失败完全一致。"""
    text = f"❌ {name} 失败：{error}"
    if hint:
        text += f"\n提示：{hint}"
    return ToolOutcome(ok=False, output=text)


def _append_tool(msgs_history: list[dict[str, Any]], session: Any,
                 call_id: str, content: str) -> None:
    """工具消息同时进本次请求历史与落库通道（前端每个 push 后面都跟一次 save）。"""
    message = {"role": "tool", "tool_call_id": call_id, "content": content}
    msgs_history.append(message)
    _persist(session, message)


def _payload(view: SessionView, messages: Sequence[Mapping[str, Any]],
             tools: Sequence[Mapping[str, Any]] | None,
             chat_template_kwargs: Mapping[str, Any] | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": view.alias,
        "messages": list(messages),
        "max_tokens": view.max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        payload["tools"] = list(tools)
        payload["tool_choice"] = "auto"
    if chat_template_kwargs:
        payload["chat_template_kwargs"] = dict(chat_template_kwargs)
    return payload


def _filter_tools(tools: Sequence[Mapping[str, Any]] | None, searched: int,
                  fetched: int) -> list[dict[str, Any]] | None:
    """联网工具用满配额就摘掉；其余保留（不清空，见模块注释）。"""
    if not tools:
        return None
    out: list[dict[str, Any]] = []
    for tool in tools:
        name = str(((tool or {}).get("function") or {}).get("name") or "")
        if name == "web_search" and searched >= WEB_SEARCH_CAP:
            continue
        if name == "web_fetch" and fetched >= WEB_FETCH_CAP:
            continue
        out.append(dict(tool))
    return out or None


def _normalize_call(call: Mapping[str, Any], index: int) -> dict[str, Any]:
    """把上游的 tool_call 规整成会话里的形状；缺 id 的补一个稳定值。"""
    function = call.get("function") if isinstance(call.get("function"), Mapping) else {}
    arguments = function.get("arguments")
    return {
        "id": str(call.get("id") or f"call_{index + 1}"),
        "type": "function",
        "function": {
            "name": str(function.get("name") or ""),
            "arguments": arguments if isinstance(arguments, str) else json.dumps(
                dict(arguments or {}), ensure_ascii=False),
        },
    }


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def _final_message(view: SessionView, answer: str, reasoning: str,
                   usage: Mapping[str, Any] | None,
                   timing: "_Timing | None" = None) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant", "content": answer, "model": view.alias, "meta": _meta(usage, timing),
    }
    if reasoning:
        message["reasoning"] = cap_reasoning(reasoning)
    return message


def _abort_message(answer: str, reasoning: str, failure: str = "",
                   timing: "_Timing | None" = None) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant", "content": answer, "interrupted": True, "meta": _meta(None, timing),
    }
    if reasoning:
        message["reasoning"] = cap_reasoning(reasoning)
    if failure:
        message["failure"] = str(failure)[:200]
    return message


def _failed_message(failure: str, timing: "_Timing | None" = None) -> dict[str, Any]:
    return {
        "role": "assistant", "content": "", "failed": True,
        "failure": str(failure)[:600], "meta": _meta(None, timing),
    }


class _Timing:
    """一轮的计时：总耗时 / 首字延迟 / 解码速度（写进落库的 meta，刷新后仍在）。

    旧路径用浏览器的 performance.now() 量；控制面搬到服务端之后只能在这里量。
    速度按"首字之后"算，与旧路径的 decodeTps(completion, decode_ms) 同口径。
    """

    __slots__ = ("t0", "first", "end", "timings")

    def __init__(self) -> None:
        self.t0 = time.monotonic()
        self.first = 0.0
        self.end = 0.0
        # 上游最后一块里的权威计时（llama.cpp 的 timings），有就优先用
        self.timings: dict[str, Any] | None = None

    def mark_first(self) -> None:
        """第一个 delta 到达（思考通道也算：用户已经看到东西了）。"""
        if not self.first:
            self.first = time.monotonic()

    def absorb(self, timings: Mapping[str, Any] | None) -> None:
        """收下上游给的 timings；同一轮里以后到的为准。"""
        if timings:
            self.timings = dict(timings)

    def meta(self, completion: int) -> dict[str, Any]:
        self.end = self.end or time.monotonic()
        ms = max(1, int(round((self.end - self.t0) * 1000)))
        ttft = int(round((self.first - self.t0) * 1000)) if self.first else 0
        decode_ms = (self.end - self.first) * 1000 if self.first else 0
        spd = round(completion / (decode_ms / 1000), 1) if decode_ms > 0 and completion else 0
        # 上游算了就用上游的：墙钟在多轮/短回答上都会偏（分别偏低/偏高）
        upstream = self.timings or {}
        if upstream.get("predicted_per_second"):
            spd = round(float(upstream["predicted_per_second"]), 1)
        if upstream.get("prompt_ms"):
            ttft = int(round(float(upstream["prompt_ms"])))
        return {"ms": ms, "spd": spd, "ttft": max(0, ttft), "at": int(time.time() * 1000)}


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


def _int_or(raw: Any, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default
