# -*- coding: utf-8 -*-
"""显式续跑的共享预算：继承父运行已用计数与剩余额度，并注入新回合账本。

只做纯计算与账本注入；不调用模型/工具、不改写父运行记录。
- 父运行有 ``budget`` 快照（``used``/``limits``）时，续跑回合沿用父运行的已用计数与
  上限，新回合的实际消耗在父运行剩余额度上继续累加；
- 父运行没有 ``budget`` 快照（旧记录）时保持新回合原有预算（与线性回合一致）；
- 父预算已耗尽由 ``orchestration_resume`` 在创建回合前拒绝；轮次/时间/token 的中途
  耗尽仍走 loop 的 ``TurnBudget``/``budget.exhausted`` 既有语义；
- ``resume_info`` 写入策略、父快照与剩余额度供审计；父记录不被改写。
"""
from __future__ import annotations

from typing import Any, Mapping

BUDGET_POLICY = "shared_parent_budget"
BUDGET_KEYS = ("rounds", "active_ms", "total_tokens")
LIMIT_KEYS = ("max_rounds", "max_active_ms", "max_total_tokens")
_BUDGET_TO_LIMIT = {"rounds": "max_rounds", "active_ms": "max_active_ms",
                    "total_tokens": "max_total_tokens"}


def _as_int(value: Any) -> int:
    try:
        if isinstance(value, bool):
            return 0
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _used(raw: Mapping[str, Any]) -> dict[str, int]:
    return {key: _as_int(raw.get(key)) for key in BUDGET_KEYS}


def _limits(raw: Mapping[str, Any]) -> dict[str, int]:
    return {key: _as_int(raw.get(key)) for key in LIMIT_KEYS}


def exhausted_reason(used: Mapping[str, Any], limits: Mapping[str, Any]) -> str:
    """返回先耗尽的预算类型（rounds/active_ms/total_tokens）；未耗尽为空串。

    与 ``TurnBudget.exhausted`` 同序同义：上限 <= 0 表示不限制。
    """
    for key in BUDGET_KEYS:
        limit = _as_int(limits.get(_BUDGET_TO_LIMIT[key]))
        if limit > 0 and _as_int(used.get(key)) >= limit:
            return key
    return ""


def remaining(used: Mapping[str, Any], limits: Mapping[str, Any]) -> dict[str, int | None]:
    """父运行剩余额度；上限 <= 0（不限制）记 None。"""
    out: dict[str, int | None] = {}
    for key in BUDGET_KEYS:
        limit = _as_int(limits.get(_BUDGET_TO_LIMIT[key]))
        out[key] = None if limit <= 0 else max(0, limit - _as_int(used.get(key)))
    return out


def shared_budget(parent_budget: Any) -> dict[str, Any]:
    """从父运行 ``budget`` 快照计算共享规格（纯函数，不写盘）。"""
    raw = _mapping(parent_budget)
    used = _used(_mapping(raw.get("used")))
    limits = _limits(_mapping(raw.get("limits")))
    shared = any(used.values()) or any(limits.values())
    return {"policy": BUDGET_POLICY, "shared": shared, "used": used, "limits": limits,
            "remaining": remaining(used, limits),
            "exhausted": exhausted_reason(used, limits)}


def _seed_limits(budget: Any, parent_budget: Mapping[str, Any],
                 limits: Mapping[str, int]) -> None:
    """父运行有 limits 快照时沿用其上限（缺某键则保留当前回合上限）。"""
    raw_limits = _mapping(_mapping(parent_budget).get("limits"))
    if "max_rounds" in raw_limits and limits["max_rounds"] > 0:
        budget.max_rounds = limits["max_rounds"]
    if "max_active_ms" in raw_limits and limits["max_active_ms"] > 0:
        budget.max_active_ms = limits["max_active_ms"]
    if "max_total_tokens" in raw_limits:
        budget.max_total_tokens = limits["max_total_tokens"]


def apply_to_turn(t: Any, parent_budget: Any, parent_usage: Any = None) -> dict[str, Any]:
    """把父运行预算/用量注入新回合账本并返回共享规格。

    - ``TurnBudget``：父已用计数覆盖为新回合起点，并沿用父 limits；此后新回合的每轮
      消耗继续累加，``budget.exhausted()`` 即按父剩余额度终止；
    - ``UsageLedger``：并入父用量（含 rounds/tokens/峰值），并把预算账本的已见水位
      设到父用量总量，避免首次记账时把父用量重复加进 ``budget.total_tokens``；
    - 没有父预算时不做任何修改。
    """
    spec = shared_budget(parent_budget)
    budget = getattr(t, "budget", None)
    if budget is None or not spec["shared"]:
        return spec
    _seed_limits(budget, parent_budget, spec["limits"])
    budget.rounds = max(int(getattr(budget, "rounds", 0) or 0), spec["used"]["rounds"])
    budget.active_ms = max(int(getattr(budget, "active_ms", 0) or 0), spec["used"]["active_ms"])
    budget.total_tokens = max(int(getattr(budget, "total_tokens", 0) or 0),
                              spec["used"]["total_tokens"])
    ledger = getattr(t, "usage_ledger", None)
    if ledger is not None and isinstance(parent_usage, Mapping) and parent_usage:
        seed = getattr(ledger, "seed_snapshot", None)
        if callable(seed):
            seed(parent_usage)
        t._budget_usage_seen = (int(getattr(ledger, "prompt_tokens", 0) or 0)
                                + int(getattr(ledger, "completion_tokens", 0) or 0))
    if "max_rounds" in _mapping(_mapping(parent_budget).get("limits")) \
            and spec["limits"]["max_rounds"] > 0:
        left = max(0, int(getattr(budget, "max_rounds", 0) or 0)
                   - int(getattr(budget, "rounds", 0) or 0))
        t.max_rounds = max(1, left)
    return spec
