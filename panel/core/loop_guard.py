# -*- coding: utf-8 -*-
"""循环守卫与回合预算纯内核（系统重构设计 §15.1）。

不读写配置、不执行工具、不持久化；调用方把每个工具轮的结果元数据喂进来。
- ``LoopGuard.note_round(calls)``：一个模型回答后的工具轮调用若干次；返回
  ``continue`` / ``remind``（软提醒，每回合最多一次）/ ``stop``（硬停止）。
- 进度信号：``changed``（成功写操作改变了工作区/状态）、``new_information``（首次出现
  的新结果）、``plan_progress``（计划步骤前进）；任一为真即本轮有进展。
- 重复判定：最近 ``SOFT_REPEAT_WINDOW``（6）次调用内，同一工具 + 规范化参数出现
  ≥2 次进入软提醒、≥3 次进入硬停止，且窗口内期间无任何进展（轮询类工具有新信息时
  不算重复）。
- 无进展轮次：连续 2 轮软提醒、连续 4 轮硬停止。
- ``TurnBudget``：``max_rounds`` / ``max_active_ms`` / ``max_total_tokens`` 三项独立
  计数，任一耗尽返回原因；活跃时间与 token 由调用方按实际值累计（等待审批/提问的
  人工时间不应计入 ``active_ms``）。
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, deque
from dataclasses import dataclass
from typing import Any, Iterable

SOFT_REPEAT_WINDOW = 6
SOFT_REPEAT_THRESHOLD = 2
HARD_REPEAT_THRESHOLD = 3
SOFT_NO_PROGRESS_ROUNDS = 2
HARD_NO_PROGRESS_ROUNDS = 4
K_HISTORY = 8

DEFAULT_MAX_ACTIVE_MS = {
    "tier1": 5 * 60 * 1000,
    "tier2": 10 * 60 * 1000,
    "tier3": 30 * 60 * 1000,
    "tier4": 60 * 60 * 1000,
}
DEFAULT_TOKEN_CTX_FACTOR = {"tier1": 6, "tier2": 10, "tier3": 20, "tier4": 30}
DEFAULT_ROUNDS = {"tier1": 12, "tier2": 24, "tier3": 50, "tier4": 100}
POLLING_TOOLS = frozenset({"watch", "read_output"})


def canonical_hash(value: Any) -> str:
    """规范化参数/结果哈希（稳定 key 顺序；不可序列化值退回 str）。"""
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        raw = str(value)
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:16]


@dataclass(frozen=True)
class CallRecord:
    """一次工具调用的确定性进度信号；由执行/loop 在真实结果后填写。"""

    tool: str
    args_hash: str = ""
    result_hash: str = ""
    changed: bool = False
    new_information: bool = False
    plan_progress: bool = False
    polling: bool = False
    success: bool = True

    @property
    def progressed(self) -> bool:
        return bool(self.changed or self.new_information or self.plan_progress)


@dataclass(frozen=True)
class GuardDecision:
    action: str = "continue"       # continue / remind / stop
    reason: str = ""
    repeated: int = 0
    no_progress_rounds: int = 0


class LoopGuard:
    """一回合一个实例；历史只保留最近 K 次调用。"""

    def __init__(self, *, window: int = SOFT_REPEAT_WINDOW,
                 soft_rounds: int = SOFT_NO_PROGRESS_ROUNDS,
                 hard_rounds: int = HARD_NO_PROGRESS_ROUNDS) -> None:
        self.window = max(2, min(K_HISTORY, int(window or SOFT_REPEAT_WINDOW)))
        self.soft_rounds = max(1, int(soft_rounds or SOFT_NO_PROGRESS_ROUNDS))
        self.hard_rounds = max(self.soft_rounds, int(hard_rounds or HARD_NO_PROGRESS_ROUNDS))
        self._calls: deque[CallRecord] = deque(maxlen=K_HISTORY)
        self.no_progress_rounds = 0
        self._soft_fired = False

    def note_round(self, calls: Iterable[CallRecord]) -> GuardDecision:
        """记录一个工具轮（可能含 0..n 次调用），返回本轮守卫决策。"""
        records = [c for c in (calls or []) if isinstance(c, CallRecord)]
        for record in records:
            self._calls.append(record)
        progressed = any(record.progressed for record in records)
        if progressed:
            self.no_progress_rounds = 0
        elif records:
            self.no_progress_rounds += 1

        recent = list(self._calls)[-self.window:]
        repeated = 0
        if len(recent) >= 2 and not any(record.progressed for record in recent):
            counts = Counter((record.tool, record.args_hash) for record in recent)
            repeated = max(counts.values()) if counts else 0
        hard = (repeated >= HARD_REPEAT_THRESHOLD
                or self.no_progress_rounds >= self.hard_rounds)
        if hard:
            reason = ("同一工具与参数重复且无状态变化" if repeated >= HARD_REPEAT_THRESHOLD
                      else "连续无进展轮次达到上限")
            return GuardDecision("stop", reason, repeated, self.no_progress_rounds)
        soft = (repeated >= SOFT_REPEAT_THRESHOLD
                or self.no_progress_rounds >= self.soft_rounds)
        if soft and not self._soft_fired:
            self._soft_fired = True
            reason = ("同一工具与参数重复且无状态变化" if repeated >= SOFT_REPEAT_THRESHOLD
                      else "连续无进展轮次达到提醒阈值")
            return GuardDecision("remind", reason, repeated, self.no_progress_rounds)
        return GuardDecision("continue", "", repeated, self.no_progress_rounds)


@dataclass
class TurnBudget:
    """回合内三类预算的累计值（初始值由调用方按能力带/卡片覆盖传入）。"""

    max_rounds: int = 50
    max_active_ms: int = DEFAULT_MAX_ACTIVE_MS["tier3"]
    max_total_tokens: int = 0      # 0 = 不限制/未配置
    rounds: int = 0
    active_ms: int = 0
    total_tokens: int = 0

    def note_round(self, *, active_ms: int = 0, tokens: int = 0) -> None:
        self.rounds += 1
        self.active_ms += max(0, int(active_ms or 0))
        self.total_tokens += max(0, int(tokens or 0))

    def exhausted(self) -> str:
        """返回先耗尽的原因（rounds / active_ms / total_tokens）；未耗尽返回空串。"""
        if self.max_rounds and self.rounds >= self.max_rounds:
            return "rounds"
        if self.max_active_ms and self.active_ms >= self.max_active_ms:
            return "active_ms"
        if self.max_total_tokens and self.total_tokens >= self.max_total_tokens:
            return "total_tokens"
        return ""

    def snapshot(self) -> dict[str, int]:
        return {"rounds": self.rounds, "active_ms": self.active_ms,
                "total_tokens": self.total_tokens}


def defaults_for_tier(tier: str, n_ctx: int = 0) -> TurnBudget:
    """按能力带给初始预算（设计 §6.2/§15.1 初值；可被卡片覆盖）。"""
    key = str(tier or "tier3").strip().lower()
    if key not in DEFAULT_ROUNDS:
        key = "tier3"
    ctx = max(0, int(n_ctx or 0))
    tokens = ctx * DEFAULT_TOKEN_CTX_FACTOR[key] if ctx else 0
    return TurnBudget(max_rounds=DEFAULT_ROUNDS[key],
                      max_active_ms=DEFAULT_MAX_ACTIVE_MS[key],
                      max_total_tokens=tokens)
