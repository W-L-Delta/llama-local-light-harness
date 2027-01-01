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

- **每工具限额**：本轮每个工具各自计数；达到上限后**不熔断**，而是每一次调用都发起审批
  （上限 0 = 每次都问；-1 = 不限）。审批由执行面发票据、前端弹窗决定。
- **收尾轮**：每卡 `max_rounds`（按模型 E 推荐，可 1..999 覆盖）用尽仍在调工具时，强制再发一轮**不带 tools**
  的请求，保证一定有回答。
- **中断**：取消 / 断流且已有内容 → 保留半截回答与思考，落一条 `interrupted: true` 的助手
  消息，`turn.finished(finish_reason="abort")`；已发出但没执行的工具调用要补 `tool.result` 占位，
  否则历史里会留下没有回执的 tool_calls。
- **失败**：上游 HTTP 错误 / 一个字都没收到就断了 → 先发 `error`（只给编号），再发
  `turn.finished(finish_reason="error")`，落一条 `failed: true` 的助手消息。
- **工具超限**：某个工具本轮调用次数超过上限（或上限为 0）时，不是拒绝，而是强制一次审批；
  允许后照常执行，下次再调再问。审批不写 `asked`，避免一次批准绕过限额。

纯数据形状辅助（消息 / 工具参数 / 请求 payload）在 `agent.loop_messages`，收尾纯辅助在
`agent.loop_finalize`；本模块只保留状态编排、流式回合与工具轮处理。
"""

from __future__ import annotations

import time
from itertools import count
from typing import Any, Iterator, Mapping, Sequence

from agent.events import Builder, ErrorEvent, Event, MessageDelta, PromptProgress, TurnFinished
from agent.executor import ExecutionCancelled
from agent.loop_guard_wire import budget_finish_round, guard_call, guard_finish_round, init_turn_budget, wait_call
from agent.loop_parallel import run_parallel_round
from agent.quota_gate import QuotaGate
from agent.prompt import (SEP, PromptInput, assemble, build_system, cap_reasoning,
                          is_en_lang, sanitize_answer)
from agent.transport import StreamAborted, StreamEnd, StreamInterrupted, TransportError
from agent.view import SessionView
from core.loop_guard import LoopGuard

from agent.loop_finalize import (
    _aborted,
    _final_message,
    _default_error_id,
    _error_code,
    _finish_reason,
    _int_or,
    _meta,
    _persist,
    _rollback_user,
    _usage_event,
    _usage_payload,
)
from agent.loop_messages import (
    TRIM_KEEP,
    _append_tool,
    _cancel_messages,
    _created_item,
    _failed_message,
    _normalize_call,
    _parse_arguments,
    _payload,
    _persist_round,
    _tool_message,
    _trim_written_args,
)

CANCEL_NOTE = "（已取消：操作者停止）"

FINAL_WARNING = ("【系统提醒】本轮工具回合已达上限，这一轮不允许再调用工具。"
                 "请直接用已经拿到的信息回答操作者；信息不足就明说。")
FINAL_WARNING_EN = ("[System reminder] This turn's tool-round limit has been reached; no more tools may be called. "
                    "Answer the user using the information already available; say so if it is insufficient.")

_TURN_IDS = count(1)


class _Turn:
    """一个回合的可变状态。

    原来这些都散在 `run_turn` 的局部变量里（15 个），拆函数时要么传十几个参数，
    要么用状态对象；这里选后者，字段与原来的局部变量一一对应。
    """

    def __init__(self, *, view, user_message, transport, executor, prompt_input,
                 summary, perm_note, history, summary_up_to, tools,
                 chat_template_kwargs, session, limits, signal, turn_id,
                 error_id_factory, image_resolver) -> None:
        self.builder = Builder()
        self.view = view
        self.transport = transport
        self.executor = executor
        self.session = session
        self.signal = signal
        self.error_id_factory = error_id_factory
        self.image_resolver = image_resolver
        self.summary = summary
        self.perm_note = perm_note
        self.summary_up_to = summary_up_to
        self.tools = tools
        self.lang = str(getattr(prompt_input, "lang", "zh") or "zh")
        self.chat_template_kwargs = chat_template_kwargs
        self.turn = turn_id or f"t_{next(_TURN_IDS):04d}"
        self.max_rounds = max(1, _int_or((limits or {}).get("max_rounds"), view.max_rounds))
        self.quota = QuotaGate(view)
        self.guard = LoopGuard(); self.guard_round = []; self.guard_results = set(); self.guard_stop = False
        init_turn_budget(self, view, self.max_rounds)
        # 工具变更说明只进 system（assemble 的 perm_note）；**绝不能伪装成 user 消息**，
        # 否则模型会把它当成操作者刚说的新指令，反复确认工具集或把说明当成新要求。
        self.msgs_history: list[dict[str, Any]] = list(history) + [dict(user_message)]
        self.usage: Mapping[str, Any] | None = None
        self.usage_sent = False
        # 本轮新建/修改的文件（旧路径的 turnFiles → msg.created，前端画文件药丸）
        self.created: list[dict[str, str]] = []
        # 已发出 tool.call、还没发 tool.result 的 call_id：异常收尾时要补回执
        self.open_calls: list[str] = []
        self.system = build_system(prompt_input) if prompt_input is not None else ""
        # 每轮在 run_turn 里新建一份（多轮不能互相摊时间）；这里先占位。
        self.timing: _Timing | None = None

    def messages(self, tools):  # noqa: ANN001, ANN201 - 内部辅助
        return assemble(
            system=self.system, summary=self.summary, perm_note=self.perm_note,
            history=self.msgs_history, summary_up_to=self.summary_up_to,
            image_resolver=self.image_resolver, lang=self.lang,
        )


class _Round:
    """一轮上游流的结果（`_stream_round` 的返回值）。"""

    __slots__ = ("answer", "reasoning", "end", "calls")

    def __init__(self, answer: str, reasoning: str, end, calls) -> None:  # noqa: ANN001
        self.answer = answer
        self.reasoning = reasoning
        self.end = end
        self.calls = calls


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
    image_resolver: Any = None,
) -> Iterator[Event]:
    """跑一个回合，逐个产出协议事件（生成器）。

    调用方负责消费事件、把 `turn.finished.message` 落库（或直接用 `session` 回调）。
    """
    t = _Turn(
        view=view, user_message=user_message, transport=transport, executor=executor,
        prompt_input=prompt_input, summary=summary, perm_note=perm_note, history=history,
        summary_up_to=summary_up_to, tools=tools, chat_template_kwargs=chat_template_kwargs,
        session=session, limits=limits, signal=signal, turn_id=turn_id,
        error_id_factory=error_id_factory, image_resolver=image_resolver,
    )
    yield t.builder.started(t.turn, view.conv, view.alias)
    try:
        yield from _run_rounds(t)
    except Exception as exc:  # noqa: BLE001 - 控制面/落库/协议异常都要有终止帧并落失败占位
        yield from _crash_finish(t, exc)


def _run_rounds(t: _Turn):  # noqa: ANN201 - 生成器，产出协议事件
    """正常的多轮循环（含轮数用尽后的强制收尾轮）；异常由 `run_turn` 统一收尾。"""
    for round_no in range(t.max_rounds):
        # 每轮一份计时和 usage：多轮工具对话不能把上一轮的时间/token 混到最后一轮
        t.timing = _Timing()
        t.usage = None
        if _aborted(t.signal):
            # 请求还没真正发出（第 0 轮、除了提问什么都没写）：把提问回滚掉，
            # 与旧 `rollbackBeforeStart()` 一致；之后的轮次已有真实历史，只补中断占位。
            rolled_back = round_no == 0 and _rollback_user(t.session)
            yield from _finish_abort(
                t.builder, t.session, t.turn, "", "", "", t.usage, t.timing,
                created=t.created, persist=not rolled_back, rolled_back=rolled_back,
            )
            return

        result = yield from _stream_round(t, tools=t.tools, final=False)
        if result is None:
            return                      # 已经产出终止事件（中断 / 失败）

        if not result.calls:
            # usage 事件至多一次：只在真正产出最终回答的这一轮、与最终 message.meta
            # 用同一份 usage 发出（工具轮的 usage 不外发，也不会顶替最终回答的计数）。
            if t.usage and not t.usage_sent:
                t.usage_sent = True
                yield _usage_event(t.builder, t.usage)
            yield from _finish_answer(
                t, answer=result.answer, reasoning=result.reasoning,
                finish_reason=result.end.finish_reason,
            )
            return

        if (yield from _run_tool_round(t, result)):
            return                      # 工具阶段被取消 / 中断
        if t.guard_stop or budget_finish_round(t):
            break                       # 循环守卫/回合预算停止：走无工具收尾轮

    # 轮数用尽仍在调工具：强制一轮不带 tools 的收尾，保证一定有回答
    yield from _run_final_round(t)


def _stream_round(t: _Turn, *, tools, final: bool):  # noqa: ANN001, ANN201
    """跑一轮上游流：产出 `message.delta`（和一次 `usage`），返回 `_Round`。

    产出终止事件（abort / error / upstream_empty）时返回 None，调用方直接收尾。
    `final=True` 是强制收尾轮：没有 tools、end 可以为 None、断流一律按中断落库。
    """
    payload = _payload(t.view, t.messages(tools), tools, t.chat_template_kwargs)
    answer = ""
    reasoning = ""
    end: StreamEnd | None = None
    try:
        for item in t.transport.stream(payload, t.signal):
            if isinstance(item, StreamEnd):
                end = item
                t.timing.absorb(item.timings)
                continue
            if isinstance(item, PromptProgress):
                yield t.builder.progress(item.total, item.cache, item.processed, item.time_ms)
                continue
            if isinstance(item, MessageDelta):
                t.timing.mark_first()
                if item.channel == "reasoning":
                    reasoning += item.text
                else:
                    answer += item.text
                yield item
    except StreamAborted:
        yield from _finish_abort(t.builder, t.session, t.turn, answer, reasoning, "",
                                 t.usage, t.timing, created=t.created)
        return None
    except StreamInterrupted as exc:
        if not final and not answer and not reasoning:
            yield from _fail(t.builder, t.session, t.turn, "upstream_interrupted", str(exc),
                             t.error_id_factory, t.usage, t.timing)
            return None
        yield from _finish_abort(t.builder, t.session, t.turn, answer, reasoning, str(exc),
                                 t.usage, t.timing, created=t.created)
        return None
    except TransportError as exc:
        yield from _fail(t.builder, t.session, t.turn, _error_code(exc), str(exc),
                         t.error_id_factory, t.usage, t.timing)
        return None

    if end is None and not final:
        yield from _fail(t.builder, t.session, t.turn, "upstream_empty", "上游没有返回结束标记",
                         t.error_id_factory, t.usage, t.timing)
        return None
    # 本轮自己的 usage（包括没有 usage 时清空）：最终 message.meta 的 p/c/t 必须
    # 和本轮 timing 同源；工具轮的 usage 不能被后面的最终回答借用。
    t.usage = end.usage if end is not None and end.usage else None
    if not final and end is not None and end.interrupted:
        yield from _finish_abort(t.builder, t.session, t.turn, answer, reasoning, end.failure,
                                 t.usage, t.timing, created=t.created)
        return None

    calls = [c for c in ((getattr(end, "tool_calls", None) or []) if end is not None else [])
             if isinstance(c, Mapping)]
    return _Round(answer=answer, reasoning=reasoning, end=end, calls=calls)


def _run_tool_round(t: _Turn, result: _Round):  # noqa: ANN201
    """执行这一轮的工具调用；返回 True 表示已经产出终止事件，调用方要收尾。"""
    assistant_msg: dict[str, Any] = {
        "role": "assistant",
        "content": sanitize_answer(result.answer),
        "model": t.view.alias,
        "tool_calls": [_normalize_call(c, i) for i, c in enumerate(result.calls)],
    }
    if result.reasoning:
        assistant_msg["reasoning"] = cap_reasoning(result.reasoning)
    t.msgs_history.append(assistant_msg)
    # 落库推迟到这轮工具跑完：write/edit 的参数要等执行结果才知道能不能裁剪
    # （旧路径 `trimWrittenArgs`，tools.js:536），裁剪后再按原顺序写盘。
    round_tools: list[dict[str, Any]] = []
    parallel_result = yield from run_parallel_round(t, assistant_msg, round_tools)
    if parallel_result is not None:
        return parallel_result

    for index, call in enumerate(assistant_msg["tool_calls"]):
        name = str(call["function"].get("name") or "")
        args = _parse_arguments(call["function"].get("arguments"))
        if _aborted(t.signal):
            pending_calls = assistant_msg["tool_calls"][index:]
            # 一次写入：assistant(全部 calls) + 已完成的回执 + 未执行调用的取消回执。
            _persist_round(t.session, assistant_msg,
                           [*round_tools, *_cancel_messages(pending_calls, CANCEL_NOTE)])
            yield from _cancel_calls(t.builder, t.session, t.msgs_history,
                                     pending_calls, t.turn, t.usage, t.timing,
                                     created=t.created, persist=False,
                                     open_calls=t.open_calls)
            return True

        call_event = t.builder.tool_call(call["id"], name, args)
        t.open_calls.append(call_event.call_id)
        yield call_event
        force, reservation = t.quota.admit(name, args)
        try:
            outcome = t.executor.run(name, args, signal=t.signal, force_confirm=force)
            t.quota.seen(outcome, reservation)
            if outcome.pending:
                # 需要人工审批/操作者回答：先把票据发给前端，再等它回决定（不阻塞事件流）
                pending = outcome.pending
                if str(pending.get("kind") or "") == "ask":
                    yield t.builder.tool_ask(
                        call["id"], str(pending.get("question") or ""),
                        tuple(pending.get("options") or ()),
                        ticket=str(pending.get("ticket") or ""),
                        expires_in=int(pending.get("expires_in") or 0),
                    )
                    outcome = wait_call(t, t.executor.resume_ask, pending, signal=t.signal)
                else:
                    yield t.builder.tool_approval(
                        call["id"], name, args,
                        ticket=str(pending.get("ticket") or ""),
                        reason=str(pending.get("reason") or ""),
                        risks=tuple(pending.get("risks") or ()),
                        expires_in=int(pending.get("expires_in") or 0),
                    )
                    outcome = wait_call(t, t.executor.resume, pending, signal=t.signal)
        except ExecutionCancelled:
            t.quota.abandon(reservation)
            pending_calls = assistant_msg["tool_calls"][index + 1:]
            # 当前调用与剩余未执行调用都补取消回执，和 assistant 一起一次落库。
            _persist_round(t.session, assistant_msg,
                           [*round_tools, _tool_message(call["id"], CANCEL_NOTE),
                            *_cancel_messages(pending_calls, CANCEL_NOTE)])
            yield t.builder.tool_result(call["id"], False, CANCEL_NOTE, False)
            if call["id"] in t.open_calls:
                t.open_calls.remove(call["id"])
            t.msgs_history.append(_tool_message(call["id"], CANCEL_NOTE))
            yield from _cancel_calls(t.builder, t.session, t.msgs_history, pending_calls,
                                     t.turn, t.usage, t.timing, created=t.created,
                                     persist=False, open_calls=t.open_calls)
            return True

        result_event = t.builder.tool_result(call["id"], outcome.ok, outcome.output,
                                             outcome.truncated)
        if call["id"] in t.open_calls:
            t.open_calls.remove(call["id"])
        yield result_event
        # 旧路径在工具成功后做两件事：把写/改的正文参数裁成摘要（省上下文），
        # 并记下新建文件给前端画药丸。顺序与旧 `tools.js` 一致。
        _trim_written_args(call, args, outcome)
        item = _created_item(name, outcome)
        if item:
            t.created.append(item)
        result_msg = {"role": "tool", "tool_call_id": call["id"], "content": outcome.output}
        if outcome.images:
            # 会话里只存附件 id；下一轮请求前由 image_resolver 编成 image_url。
            result_msg["attachment_ids"] = list(outcome.images)
        t.msgs_history.append(result_msg)
        round_tools.append(result_msg)
        guard_call(t, name, args, outcome)

    guard_finish_round(t)
    _persist_round(t.session, assistant_msg, round_tools)
    return False


def _finish_answer(t: _Turn, *, answer: str, reasoning: str, finish_reason):  # noqa: ANN001, ANN201
    """产出最终回答：落库 + `turn.finished`。"""
    budget_finish_round(t)
    message = _final_message(t.view, sanitize_answer(answer), reasoning, t.usage, t.timing,
                             created=t.created)
    _persist(t.session, message)
    yield t.builder.finished(t.turn, _finish_reason(finish_reason), message,
                             usage=_usage_payload(t.usage))


def _run_final_round(t: _Turn):  # noqa: ANN201
    """轮数用尽：再发一轮**不带 tools** 的请求，保证这一回合一定有回答。

    上限提示并入 system 的 perm_note（assemble 会排在 system/摘要之后），同样不能
    作为 user 消息注入——模型会误以为是操作者说的“工具回合上限到了”。
    """
    warning = FINAL_WARNING_EN if is_en_lang(t.lang) else FINAL_WARNING
    t.perm_note = (str(t.perm_note) + SEP + warning) if t.perm_note else warning
    t.timing = _Timing()
    t.usage = None
    result = yield from _stream_round(t, tools=None, final=True)
    if result is None:
        return
    if t.usage and not t.usage_sent:
        t.usage_sent = True
        yield _usage_event(t.builder, t.usage)
    yield from _finish_answer(
        t, answer=result.answer, reasoning=result.reasoning,
        finish_reason=None if result.end is None else result.end.finish_reason,
    )


# ---------------------------------------------------------------- 收尾


def _finish_abort(builder: Builder, session: Any, turn: str, answer: str, reasoning: str,
                  failure: str, usage: Mapping[str, Any] | None,
                  timing: "_Timing | None" = None,
                  created: Sequence[Mapping[str, str]] | None = None,
                  persist: bool = True,
                  rolled_back: bool = False) -> Iterator[Event]:
    message = _abort_message(sanitize_answer(answer), reasoning, failure, timing,
                             created, usage=usage, rolled_back=rolled_back)
    if persist:
        _persist(session, message)
    yield builder.finished(turn, "abort", message, usage=_usage_payload(usage))


def _fail(builder: Builder, session: Any, turn: str, code: str, detail: str,
          error_id_factory, usage: Mapping[str, Any] | None,
          timing: "_Timing | None" = None) -> Iterator[Event]:
    """失败收尾：先发 error（只给编号），再发 finish_reason=error 的 turn.finished。

    `error.message` 只放固定文案；detail 可能含上游路径/内部文本，留给日志，
    不进入事件（设计 §3.2）。
    """
    factory = error_id_factory or _default_error_id
    error_id = str(factory())
    yield builder.error(code, _error_text(code), error_id)
    message = _failed_message(detail)
    _persist(session, message)
    yield builder.finished(turn, "error", message, usage=_usage_payload(usage))


def _error_text(code: str) -> str:
    return {
        "upstream_http": "上游请求失败",
        "upstream_unreachable": "连不上推理服务",
        "upstream_interrupted": "上游连接中断",
        "upstream_empty": "上游没有返回结束标记",
    }.get(str(code), "服务端控制面失败")


def _cancel_calls(builder: Builder, session: Any, msgs_history: list[dict[str, Any]],
                  pending: Sequence[Mapping[str, Any]], turn: str,
                  usage: Mapping[str, Any] | None,
                  timing: "_Timing | None" = None,
                  created: Sequence[Mapping[str, str]] | None = None,
                  *, persist: bool = True,
                  open_calls: list[str] | None = None) -> Iterator[Event]:
    """取消剩余工具：每个 call 都要有 result，历史里也要补上占位。

    persist=False：调用方已用 `_persist_round` 一次写完全部取消回执，这里只发事件、
    改内存历史；open_calls 用于异常兜底时知道还有哪些调用没回执。
    """
    for call in pending:
        call_id = str(call["id"])
        call_event = builder.tool_call(call_id, str(call["function"].get("name") or ""),
                                       _parse_arguments(call["function"].get("arguments")))
        if open_calls is not None:
            open_calls.append(call_event.call_id)
        yield call_event
        result_event = builder.tool_result(call_id, False, CANCEL_NOTE, False)
        if open_calls is not None and call_id in open_calls:
            open_calls.remove(call_id)
        yield result_event
        if persist:
            _append_tool(msgs_history, session, call_id, CANCEL_NOTE)
        else:
            msgs_history.append(_tool_message(call_id, CANCEL_NOTE))
    yield from _finish_abort(builder, session, turn, "", "", "", usage, timing, created=created)


def _crash_finish(t: _Turn, exc: BaseException) -> Iterator[Event]:
    """未预期异常的统一收尾：补 tool 回执 → error → failed 占位落库 → turn.finished(error)。

    落库失败 / 重复 call_id / 执行面 bug 等非 transport 异常若直接向外抛，会话会停在
    「有 tool_calls 无回执」或只剩孤提问。这里按 `_fail` 的语义收尾，并用事件对象直接
    兜底，保证消费方一定能拿到终止帧。
    """
    detail = "服务端控制面异常：" + (str(exc) or type(exc).__name__)
    builder = t.builder
    if builder.is_finished:
        return
    # 已发出但还没回执的 tool.call：协议要求每个 call 都有 result
    for call_id in list(t.open_calls):
        try:
            event = builder.tool_result(call_id, False, CANCEL_NOTE, False)
        except Exception:  # noqa: BLE001 - builder 状态已不可用
            break
        if call_id in t.open_calls:
            t.open_calls.remove(call_id)
        t.msgs_history.append(_tool_message(call_id, CANCEL_NOTE))
        yield event
    error_id = str((t.error_id_factory or _default_error_id)())
    if not builder.errored:
        try:
            yield builder.error("agent_internal", _error_text("agent_internal"), error_id)
        except Exception:  # noqa: BLE001 - 已有终止状态时退回直接构造事件
            yield ErrorEvent(code="agent_internal",
                             message=_error_text("agent_internal"), error_id=error_id)
    message = _failed_message(detail, t.timing)
    try:
        _persist(t.session, message)
    except Exception:  # noqa: BLE001 - 收尾落库也失败时仍必须发终止帧
        pass
    usage = _usage_payload(t.usage)
    try:
        yield builder.finished(t.turn, "error", message, usage=usage)
    except Exception:  # noqa: BLE001 - builder 不可用（例如仍有未闭合调用）时直接构造
        yield TurnFinished(turn_id=t.turn, finish_reason="error", message=message, usage=usage)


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
