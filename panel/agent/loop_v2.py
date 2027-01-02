# -*- coding: utf-8 -*-
"""loop 与事件协议 v2 的接线辅助：用量账本、回合元信息与终止摘要（无 IO）。"""
from __future__ import annotations

import json
from typing import Any, Mapping

from agent.context_ledger import ContextLedger
from agent.events_v2 import BudgetExhausted, ModelUsage


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _num(value: Any) -> float:
    try:
        number = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return number if number == number and number != float("inf") and number != float("-inf") else 0.0


def usage_fields(usage: Mapping[str, Any] | None, cached_fallback: int = 0) -> dict[str, int]:
    """从上游 usage 提取真实 token 字段（兼容 prompt_tokens_details / cache_n 等写法）。"""
    raw = usage or {}
    prompt = max(0, _int(raw.get("prompt_tokens")))
    completion = max(0, _int(raw.get("completion_tokens")))
    cached = max(0, _int(raw.get("cached_tokens")))
    if not cached:
        details = raw.get("prompt_tokens_details")
        if isinstance(details, Mapping):
            cached = max(0, _int(details.get("cached_tokens")))
    if not cached:
        cached = max(0, _int(raw.get("cache_n")))
    if not cached:
        cached = max(0, _int(cached_fallback))
    cached = min(cached, prompt)
    reasoning = max(0, _int(raw.get("reasoning_tokens")))
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "cached_tokens": cached, "reasoning_tokens": reasoning}


class UsageLedger:
    """本回合累计的真实用量（每轮 model.usage 同源记账）。"""

    def __init__(self) -> None:
        self.rounds = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.cached_tokens = 0
        self.reasoning_tokens = 0
        self.peak_prompt_tokens = 0

    def note(self, usage: Mapping[str, Any] | None, cached_fallback: int = 0) -> None:
        fields = usage_fields(usage, cached_fallback)
        self.rounds += 1
        self.prompt_tokens += fields["prompt_tokens"]
        self.completion_tokens += fields["completion_tokens"]
        self.cached_tokens += fields["cached_tokens"]
        self.reasoning_tokens += fields["reasoning_tokens"]
        self.peak_prompt_tokens = max(self.peak_prompt_tokens, fields["prompt_tokens"])

    def seed_snapshot(self, snapshot: Mapping[str, Any] | None) -> None:
        """把父运行/先前链路的累计用量并入本回合账本（续跑共享用量）。

        ``snapshot`` 来自 ``UsageLedger.snapshot()`` 或旧记录；缺少
        prompt/completion 明细时用 ``total_tokens`` 补齐，保证累计总量不丢。
        """
        raw = snapshot if isinstance(snapshot, Mapping) else {}
        has_prompt = "prompt_tokens" in raw
        has_completion = "completion_tokens" in raw
        prompt = _int(raw.get("prompt_tokens"))
        completion = _int(raw.get("completion_tokens"))
        total = _int(raw.get("total_tokens"))
        if not has_prompt and not has_completion:
            prompt, completion = (total, 0) if total > 0 else (0, 0)
        elif not has_prompt:
            prompt = max(0, total - completion)
        elif not has_completion:
            completion = max(0, total - prompt)
        cached = min(prompt, max(0, _int(raw.get("cached_tokens"))))
        self.rounds += max(0, _int(raw.get("rounds")))
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.cached_tokens += cached
        self.reasoning_tokens += max(0, _int(raw.get("reasoning_tokens")))
        self.peak_prompt_tokens = max(self.peak_prompt_tokens,
                                      max(0, _int(raw.get("peak_prompt_tokens"))), prompt)

    def note_summary_cost(self, cost: Mapping[str, Any] | None) -> None:
        """把回合开始前自动摘要的成本并入本回合累计（usage_total 与 TurnBudget 同源）。"""
        raw = cost if isinstance(cost, Mapping) else {}
        calls = max(0, _int(raw.get("calls")))
        if calls <= 0:
            return
        prompt = max(0, _int(raw.get("prompt_tokens")))
        completion = max(0, _int(raw.get("completion_tokens")))
        cached = max(0, _int(raw.get("cached_tokens")))
        self.rounds += calls
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.cached_tokens += min(prompt, cached)
        self.peak_prompt_tokens = max(self.peak_prompt_tokens, prompt)

    def snapshot(self) -> dict[str, int]:
        return {"prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.prompt_tokens + self.completion_tokens,
                "cached_tokens": self.cached_tokens,
                "reasoning_tokens": self.reasoning_tokens,
                "peak_prompt_tokens": self.peak_prompt_tokens,
                "rounds": self.rounds}


def init_turn_v2(t: Any) -> None:
    """初始化 v2 接线字段（budget 由 init_turn_budget 随后设置）。"""
    t.usage_ledger = UsageLedger()
    t.model_round = 0
    t.terminated_by = ""
    t.budget_reason = ""
    t.guard_summary = None
    t._resource_wait_ms = 0
    t.window_checks = []
    t.window_check = None
    t.context_degrade = []
    t.context_trim = {}
    t._context_usage_anchor = None


def _view_ctx(view: Any) -> tuple[int, str]:
    actual = int(getattr(view, "actual_ctx", 0) or 0)
    card_ctx = int(getattr(view, "ctx", 0) or 0)
    if actual > 0:
        return actual, "props"
    if card_ctx > 0:
        return card_ctx, "card"
    return 0, "default"


def _turn_token_limit(view: Any, n_ctx: int) -> int:
    override = int(getattr(view, "budget_max_total_tokens", 0) or 0)
    if override > 0:
        return override
    from core.loop_guard import defaults_for_tier

    tier = str(getattr(view, "tools_tier", "tier3") or "tier3")
    return int(defaults_for_tier(tier, n_ctx).max_total_tokens)


def make_context_ledger(view: Any, *, total_limit: int | None = None) -> ContextLedger | None:
    """按视图构造回合账本；没有可用 n_ctx 时返回 None（保留旧无 ledger 路径）。"""
    n_ctx, source = _view_ctx(view)
    if n_ctx <= 0:
        return None
    if total_limit is None:
        total_limit = _turn_token_limit(view, n_ctx)
    return ContextLedger(
        n_ctx, max_tokens=getattr(view, "max_tokens", None),
        tier=str(getattr(view, "tools_tier", "t3") or "t3"),
        n_ctx_source=source, max_total_tokens=int(total_limit or 0),
    )


def _seed_usage_from_context(t: Any, ledger: ContextLedger) -> None:
    """把摘要账本新增的成本（含 loop 中途自动摘要）并入 t.usage_ledger。

    以已同步的累计值为水位，只补差值，避免准备阶段与中途降级重复记账。
    """
    usage = getattr(t, "usage_ledger", None)
    if usage is None:
        return
    cost = getattr(ledger, "summary_cost", None)
    if not isinstance(cost, Mapping):
        return
    synced = getattr(t, "_context_summary_synced", None)
    if not isinstance(synced, Mapping):
        synced = {}
    delta = {key: max(0, _int(cost.get(key)) - _int(synced.get(key)))
             for key in ("calls", "prompt_tokens", "completion_tokens", "cached_tokens")}
    if delta["calls"] <= 0:
        return
    usage.note_summary_cost(delta)
    t._context_summary_synced = {key: _int(cost.get(key)) for key in (
        "calls", "prompt_tokens", "completion_tokens", "cached_tokens")}
    t._context_summary_seeded = True


def init_context_ledger(t: Any, view: Any) -> ContextLedger:
    """以运行实例的实际 n_ctx 为优先初始化回合上下文账本；已有实例直接复用。"""
    existing = getattr(view, "context_ledger", None)
    if existing is not None:
        t.context_ledger = existing
        _seed_usage_from_context(t, existing)
        return existing
    budget = getattr(t, "budget", None)
    total_limit = int(getattr(budget, "max_total_tokens", 0) or 0)
    n_ctx, source = _view_ctx(view)
    ledger = make_context_ledger(view, total_limit=total_limit)
    if ledger is None:
        ledger = ContextLedger(
            n_ctx, max_tokens=getattr(view, "max_tokens", None),
            tier=str(getattr(view, "tools_tier", "t3") or "t3"),
            n_ctx_source=source, max_total_tokens=total_limit,
        )
    t.context_ledger = ledger
    return ledger


def prompt_image_ids(history: Any, start: int = 0) -> list[dict[str, str]]:
    """从会话历史收集图片附件（attachment_ids 优先，旧 images 仅在缺附件 id 时计）。"""
    out: list[dict[str, str]] = []
    begin = max(0, int(start or 0))
    for message in list(history or ())[begin:]:
        if not isinstance(message, Mapping):
            continue
        ids = message.get("attachment_ids") or ()
        if isinstance(ids, str):
            ids = (ids,)
        if isinstance(ids, (list, tuple)) and ids:
            out.extend({"attachment_id": str(x)} for x in ids if str(x or ""))
            continue
        legacy = message.get("images") or ()
        if isinstance(legacy, str):
            legacy = (legacy,)
        if isinstance(legacy, (list, tuple)):
            out.extend({"path": "legacy-image"} for _ in legacy)
    return out


def _prompt_text_chars(messages: Any) -> int:
    """请求消息的文本字符估算（不含 image_url 的 base64 正文）。"""
    chars = 0
    for message in messages or ():
        if not isinstance(message, Mapping):
            continue
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, (list, tuple)):
            for part in content:
                if isinstance(part, Mapping) and part.get("type") != "image_url":
                    text = part.get("text")
                    chars += len(text) if isinstance(text, str) else 0
        calls = message.get("tool_calls")
        if calls:
            try:
                chars += len(json.dumps(calls, ensure_ascii=False))
            except (TypeError, ValueError):
                pass
        chars += len(str(message.get("role") or "")) + len(str(message.get("tool_call_id") or "")) + 4
    return chars


def precheck_window(t: Any, messages: Any) -> dict[str, Any] | None:
    """请求前一帧窗口预检：把 action/摘要目标/图片估算记入 window_checks，不阻断请求。"""
    ledger = getattr(t, "context_ledger", None)
    if ledger is None:
        return None
    try:
        chars = _prompt_text_chars(messages)
        images = prompt_image_ids(getattr(t, "msgs_history", ()),
                                  int(getattr(t, "summary_up_to", 0) or 0))
        check = ledger.check_window(prompt_chars=chars, images=images)
        plan = ledger.plan_images(images)
    except Exception:  # noqa: BLE001 - 观测失败不能影响请求
        return None
    record = {
        "round": int(getattr(t, "model_round", 0) or 0),
        "action": check.action, "reason": check.reason,
        "projected_prompt_tokens": check.projected_prompt_tokens,
        "prompt_chars": chars, "soft_limit": check.soft_limit,
        "hard_limit": check.hard_limit,
        "summary_target_tokens": check.summary_target_tokens,
        "images": plan.total_images, "image_effective_tokens": plan.effective_tokens,
    }
    checks = list(getattr(t, "window_checks", []) or [])
    checks.append(record)
    t.window_checks = checks
    t.window_check = record
    return record


def record_model_usage(t: Any, usage: Mapping[str, Any] | None, *, round_no: int | None = None,
                       cached_fallback: int = 0, agent_id: str | None = None) -> Any:
    """记入累计账本并构造本轮 model.usage 事件（seq 由 Builder 分配）。"""
    ledger = getattr(t, "usage_ledger", None)
    if ledger is None:
        ledger = UsageLedger()
        t.usage_ledger = ledger
    ledger.note(usage, cached_fallback)
    timing = getattr(t, "timing", None)
    upstream = getattr(timing, "upstream", None) or {}
    fields = usage_fields(usage, cached_fallback)
    context = getattr(t, "context_ledger", None)
    if context is not None:
        context.note_model_usage(
            usage, timings=upstream,
            prompt_chars=int(getattr(t, "_last_prompt_chars", 0) or 0),
            completion_chars=int(getattr(t, "_last_completion_chars", 0) or 0),
            kind="round")
        prompt = fields["prompt_tokens"]
        if prompt > 0:
            t._context_usage_anchor = {
                "prompt_tokens": prompt,
                "chars": int(getattr(t, "_context_last_chars", 0) or 0),
                "image_tokens": int(getattr(t, "_last_prompt_image_tokens", 0) or 0),
            }
    number = int(round_no or getattr(t, "model_round", 0) or 1)
    return t.builder.emit(
        ModelUsage, round=max(1, number), prompt_tokens=fields["prompt_tokens"],
        completion_tokens=fields["completion_tokens"], cached_tokens=fields["cached_tokens"],
        reasoning_tokens=fields["reasoning_tokens"], prompt_ms=_num(upstream.get("prompt_ms")),
        predicted_per_second=_num(upstream.get("predicted_per_second")),
        agent_id=agent_id,
    )


def budget_limits(budget: Any) -> dict[str, int] | None:
    if budget is None:
        return None
    return {"max_rounds": _int(getattr(budget, "max_rounds", 0)),
            "max_active_ms": _int(getattr(budget, "max_active_ms", 0)),
            "max_total_tokens": _int(getattr(budget, "max_total_tokens", 0))}


def turn_started_kwargs(view: Any, limits: Any, budget: Any) -> dict[str, Any]:
    """turn.started 的来源 / 编排 / 预算上限；字段缺失时给安全缺省。"""
    source = ""
    for attr in ("source", "model_source"):
        value = getattr(view, attr, "")
        if value:
            source = str(value)
            break
    if not source and isinstance(limits, Mapping):
        source = str(limits.get("source") or "")
    orchestration: Any = ""
    if isinstance(limits, Mapping):
        orchestration = limits.get("orchestration") or limits.get("strategy") or ""
    if not orchestration:
        for attr in ("orchestration", "strategy"):
            value = getattr(view, attr, "")
            if value:
                orchestration = value
                break
    if not orchestration and isinstance(limits, Mapping):
        orchestration = limits.get("orchestration") or limits.get("strategy") or ""
    if not isinstance(orchestration, str):
        orchestration = str(orchestration or "")
    return {"source": source, "orchestration": orchestration or "linear",
            "budget": budget_limits(budget)}


def budget_summary(budget: Any) -> dict[str, Any] | None:
    if budget is None:
        return None
    snapshot = budget.snapshot()
    limits = budget_limits(budget) or {}
    return {"used": {"rounds": _int(snapshot.get("rounds")),
                     "active_ms": _int(snapshot.get("active_ms")),
                     "total_tokens": _int(snapshot.get("total_tokens"))},
            "limits": limits}


def finish_extras(t: Any) -> dict[str, Any]:
    """turn.finished 的累计用量 / 守卫 / 预算 / 终止摘要（仅在有值或已触发时携带）。"""
    out: dict[str, Any] = {}
    ledger = getattr(t, "usage_ledger", None)
    if ledger is not None and int(getattr(ledger, "rounds", 0) or 0) > 0:
        out["usage_total"] = ledger.snapshot()
    guard = getattr(t, "guard_summary", None)
    if guard:
        out["guard"] = dict(guard)
    budget = budget_summary(getattr(t, "budget", None))
    if budget is not None:
        out["budget"] = budget
    kind = str(getattr(t, "terminated_by", "") or "")
    if kind:
        if kind == "budget_exhausted":
            reason = str(getattr(t, "budget_reason", "") or "")
        else:
            reason = str((guard or {}).get("reason", "") or "")
        out["terminated_by"] = {"kind": kind, "reason": reason, "scope": "turn"}
    return out


def apply_turn_meta(t: Any, message: dict[str, Any]) -> None:
    """把 terminated_by / guard / budget / usage_total 摘要写进落库消息的 meta。"""
    meta = message.get("meta")
    if not isinstance(meta, dict):
        meta = {}
        message["meta"] = meta
    extras = finish_extras(t)
    for key in ("usage_total", "guard", "budget", "terminated_by"):
        if key in extras:
            meta[key] = dict(extras[key])
    context = getattr(t, "context_ledger", None)
    if context is not None:
        summary = context.summary()
        checks = list(getattr(t, "window_checks", []) or [])
        if checks:
            summary["window_checks"] = [dict(record) for record in checks]
            summary["window_check"] = dict(checks[-1])
        degrade = list(getattr(t, "context_degrade", []) or [])
        if degrade:
            summary["degradations"] = [dict(record) for record in degrade]
            summary["degraded"] = True
        meta["context"] = summary


def budget_exhausted_event(t: Any) -> Any:
    """构造 budget.exhausted 事件（reason 来自 TurnBudget.exhausted 的原始类型）。"""
    budget = getattr(t, "budget", None)
    raw_kind = str(getattr(t, "budget_reason", "") or "rounds")
    kind = {"total_tokens": "tokens", "tokens": "tokens"}.get(raw_kind, raw_kind)
    if kind not in ("rounds", "active_ms", "tokens"):
        kind = "rounds"
    snapshot = budget.snapshot() if budget is not None else {"rounds": 0, "active_ms": 0,
                                                              "total_tokens": 0}
    limits = budget_limits(budget) or {"max_rounds": 0, "max_active_ms": 0,
                                       "max_total_tokens": 0}
    used = {"rounds": snapshot.get("rounds", 0), "active_ms": snapshot.get("active_ms", 0),
            "tokens": snapshot.get("total_tokens", 0)}[kind]
    limit = {"rounds": limits.get("max_rounds", 0),
             "active_ms": limits.get("max_active_ms", 0),
             "tokens": limits.get("max_total_tokens", 0)}[kind]
    en = str(getattr(t, "lang", "zh") or "zh").strip().lower().startswith("en")
    if en:
        text = ("[Turn budget] Budget exhausted (%s): used %s / limit %s. "
                "No new tool calls; finishing without tools." % (kind, int(used), int(limit)))
    else:
        text = ("【回合预算】预算已耗尽（%s）：已用 %s / 上限 %s；"
                "不再发起新的工具调用，转入无工具收尾。" % (kind, int(used), int(limit)))
    return t.builder.emit(BudgetExhausted, kind=kind, used=int(used), limit=int(limit),
                          scope="turn", text=text)
