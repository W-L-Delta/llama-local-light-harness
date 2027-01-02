# -*- coding: utf-8 -*-
"""上下文与 token 账本纯内核（系统重构设计 §15.2 / §17.2）。

只做记账与预算计算：不读写配置、不改消息、不归档、不持久化。接线时由 loop 每轮喂
真实 usage/timings，在工具结果落库前结算可见预算，下一轮请求前做窗口与图片预检。

设计公式（W = live_n_ctx，R = 卡片 max_tokens）::
    output_reserve = min(R, max(256, floor(0.25 * W)))
    soft_limit     = floor(0.75 * W)
    hard_limit     = W - output_reserve - max(256, floor(0.05 * W))
    单条工具可见预算 = clamp(floor(0.05 * W), 256, 2048)
    回合工具可见预算 = clamp(floor(0.20 * W), 1024, 8192)
    摘要目标长度     = clamp(floor(0.03 * W), 256, 1500)
``hard_limit`` 与 ``soft_limit`` 的先后取决于 R：预检硬线优先，超硬线先建议 trim
（可回收量足够）否则 error，软硬线之间才建议 compress。``recall_context`` 回读计入
回合可见预算与 hard_limit，但不再次归档。
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from typing import Any, Mapping

LEDGER_VERSION = 1
MIN_N_CTX, MAX_N_CTX, DEFAULT_N_CTX = 1024, 4_000_000, 4096
DEFAULT_MAX_TOKENS, DEFAULT_TIER, MIN_OUTPUT_RESERVE = 512, "t3", 256
TOOL_SINGLE_MIN, TOOL_SINGLE_MAX = 256, 2048
TOOL_TURN_MIN, TOOL_TURN_MAX = 1024, 8192
SUMMARY_MIN, SUMMARY_MAX = 256, 1500
DEFAULT_CHARS_PER_TOKEN = 3.5
MIN_CHARS_PER_TOKEN, MAX_CHARS_PER_TOKEN = 1.0, 16.0
DEFAULT_CALIBRATION_ALPHA = 0.5
DEFAULT_KEEP_IMAGES, MAX_KEEP_IMAGES, DEFAULT_IMAGE_TOKENS = 2, 32, 512
MAX_IMAGE_TOKENS, CACHE_HIGH_HIT_RATE = 1_000_000, 0.5
_TIER_ALIASES = {"t1": "t1", "tier1": "t1", "1": "t1", "t2": "t2", "tier2": "t2", "2": "t2",
                 "t3": "t3", "tier3": "t3", "3": "t3", "t4": "t4", "tier4": "t4", "4": "t4"}
TOKEN_LIMIT_FACTOR = {"t1": 6, "t2": 10, "t3": 20, "t4": 30}
N_CTX_SOURCES = frozenset({"props", "card", "estimate", "default", "unknown"})

def _as_int(value: Any, default: int = 0) -> int:
    try:
        return default if isinstance(value, bool) else int(value)
    except (TypeError, ValueError, OverflowError):
        return default
def _nonneg_int(value: Any) -> int:
    return max(0, _as_int(value, 0))
def _nonneg_float(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0
def _first_number(*values: Any) -> float:
    for value in values:
        number = _nonneg_float(value)
        if number > 0:
            return number
    return 0.0
def _round(value: Any, digits: int = 4) -> float:
    return round(_nonneg_float(value), digits)
def _clamp_int(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))
def _clamp_ratio(value: Any) -> float:
    if isinstance(value, bool):
        value = DEFAULT_CHARS_PER_TOKEN
    try:
        ratio = float(value)
    except (TypeError, ValueError, OverflowError):
        ratio = DEFAULT_CHARS_PER_TOKEN
    if not math.isfinite(ratio) or ratio <= 0:
        ratio = DEFAULT_CHARS_PER_TOKEN
    return min(MAX_CHARS_PER_TOKEN, max(MIN_CHARS_PER_TOKEN, ratio))
def normalize_tier(tier: Any) -> str:
    return _TIER_ALIASES.get(str(tier or "").strip().lower(), DEFAULT_TIER)
def normalize_n_ctx_source(source: Any) -> str:
    key = str(source or "").strip().lower()
    if key == "/props":
        key = "props"
    return key if key in N_CTX_SOURCES else "unknown"
def estimate_tokens_from_chars(chars: Any, chars_per_token: float = DEFAULT_CHARS_PER_TOKEN) -> int:
    count = _nonneg_int(chars)
    return max(1, int(math.ceil(count / _clamp_ratio(chars_per_token)))) if count > 0 else 0
def chars_for_tokens(tokens: Any, chars_per_token: float = DEFAULT_CHARS_PER_TOKEN) -> int:
    return int(math.floor(_nonneg_int(tokens) * _clamp_ratio(chars_per_token) + 1e-9))
def estimate_tokens(text_or_chars: Any, chars_per_token: float = DEFAULT_CHARS_PER_TOKEN) -> int:
    chars = len(text_or_chars) if isinstance(text_or_chars, str) else _nonneg_int(text_or_chars)
    return estimate_tokens_from_chars(chars, chars_per_token)
@dataclass(frozen=True)
class WindowBudget:
    n_ctx: int
    max_tokens: int
    tier: str
    n_ctx_source: str
    n_ctx_is_actual: bool
    n_ctx_clamped: bool
    output_reserve: int
    soft_limit: int
    hard_limit: int
    tool_single_budget: int
    tool_turn_budget: int
    summary_target_tokens: int
    max_total_tokens: int
def compute_window_budget(
    n_ctx: Any,
    max_tokens: Any = None,
    *,
    tier: Any = DEFAULT_TIER,
    n_ctx_source: Any = "unknown",
    max_total_tokens: int | None = None,
) -> WindowBudget:
    """按设计公式计算窗口预算并做上下限保护。
    n_ctx 缺失或非正时回退 4096 且来源标 default（不声称来自 /props）；有效值夹在
    [1024, 4000000]，被夹取时不算实际值。max_tokens 缺失或非正时回退 512 并夹在
    [1, n_ctx]。max_total_tokens 为 None 时按 tier 的 K 倍 n_ctx 取默认；<=0 不限。
    """
    tier_key = normalize_tier(tier)
    raw_ctx = _as_int(n_ctx, 0)
    if raw_ctx <= 0:
        used_ctx, source, clamped, actual = DEFAULT_N_CTX, "default", False, False
    else:
        used_ctx = _clamp_int(raw_ctx, MIN_N_CTX, MAX_N_CTX)
        source = normalize_n_ctx_source(n_ctx_source)
        clamped = used_ctx != raw_ctx
        actual = source == "props" and not clamped
    raw_output = _as_int(max_tokens, 0)
    output = _clamp_int(raw_output if raw_output > 0 else DEFAULT_MAX_TOKENS, 1, used_ctx)
    output_reserve = min(output, max(MIN_OUTPUT_RESERVE, used_ctx // 4))
    safety = max(MIN_OUTPUT_RESERVE, used_ctx // 20)
    if max_total_tokens is None:
        token_limit = used_ctx * TOKEN_LIMIT_FACTOR[tier_key]
    else:
        token_limit = max(0, _as_int(max_total_tokens, 0))
    return WindowBudget(
        used_ctx, output, tier_key, source, actual, clamped, output_reserve,
        max(1, (used_ctx * 3) // 4), max(1, used_ctx - output_reserve - safety),
        _clamp_int(used_ctx // 20, TOOL_SINGLE_MIN, TOOL_SINGLE_MAX),
        _clamp_int(used_ctx // 5, TOOL_TURN_MIN, TOOL_TURN_MAX),
        _clamp_int((used_ctx * 3) // 100, SUMMARY_MIN, SUMMARY_MAX), token_limit,
    )
@dataclass(frozen=True)
class ToolBudgetPlan:
    call_id: str
    order: int
    name: str
    recall: bool
    raw_chars: int
    raw_tokens: int
    visible_chars: int
    visible_tokens: int
    archived_chars: int
    archived_tokens: int
    action: str
    archive_required: bool
    @property
    def truncated(self) -> bool:
        return self.action != "visible"
def plan_tool_result(
    text_or_chars: Any,
    *,
    turn_visible_used: int,
    single_budget: int,
    turn_budget: int,
    chars_per_token: float = DEFAULT_CHARS_PER_TOKEN,
    call_id: str = "",
    order: int = 0,
    name: str = "",
    recall: bool = False,
) -> ToolBudgetPlan:
    """纯结算一条工具结果：返回 visible / archive / truncate 计划，不改文本。
    可见额度 = min(单条预算, 回合剩余预算)。超额度时完整原文需要归档（recall 来自归档、
    不再次归档），可见字符按额度向下折算；回合剩余为 0 时 action=truncate。
    """
    ratio = _clamp_ratio(chars_per_token)
    raw_chars = len(text_or_chars) if isinstance(text_or_chars, str) else _nonneg_int(text_or_chars)
    raw_tokens = estimate_tokens_from_chars(raw_chars, ratio)
    used = _nonneg_int(turn_visible_used)
    per_turn, per_item = _nonneg_int(turn_budget), _nonneg_int(single_budget)
    allowed = min(per_item, max(0, per_turn - used))
    if raw_tokens <= allowed:
        visible_chars, visible_tokens, action, archive_required = raw_chars, raw_tokens, "visible", False
    else:
        visible_chars = min(raw_chars, chars_for_tokens(allowed, ratio))
        visible_tokens = estimate_tokens_from_chars(visible_chars, ratio)
        if allowed <= 0:
            action, archive_required = "truncate", not bool(recall)
        elif recall:
            action, archive_required = "truncate", False
        else:
            action, archive_required = "archive", True
    return ToolBudgetPlan(
        str(call_id or ""), _as_int(order, 0), str(name or ""), bool(recall),
        raw_chars, raw_tokens, visible_chars, visible_tokens,
        raw_chars if archive_required else 0, raw_tokens if archive_required else 0,
        action, archive_required,
    )
@dataclass(frozen=True)
class ImagePlan:
    """图片保留/占位计划；effective_tokens 可直接计入下一次 prompt 估算。"""
    total_images: int
    keep_count: int
    kept: tuple[dict[str, Any], ...]
    omitted: tuple[dict[str, Any], ...]
    kept_tokens: int
    omitted_image_tokens: int
    placeholder_tokens: int
    effective_tokens: int
    original_tokens: int
    @property
    def kept_indices(self) -> tuple[int, ...]:
        return tuple(entry["index"] for entry in self.kept)
    @property
    def omitted_indices(self) -> tuple[int, ...]:
        return tuple(entry["index"] for entry in self.omitted)
    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["kept_indices"] = [entry["index"] for entry in self.kept]
        out["omitted_indices"] = [entry["index"] for entry in self.omitted]
        return out
def _image_mapping(item: Any) -> Mapping[str, Any]:
    if isinstance(item, Mapping):
        return item
    if isinstance(item, str):
        return {"path": item}
    keys = ("attachment_id", "id", "image_id", "path", "width", "height", "tokens", "image_tokens")
    return {key: getattr(item, key) for key in keys if hasattr(item, key)}
def _image_placeholder(path: str, attachment_id: str, width: int, height: int) -> str:
    bits = [path] if path else (["id=" + attachment_id] if attachment_id else [])
    if width or height:
        bits.append(f"{width}×{height}")
    return "【图片已省略：" + "（".join(bits) + "）】" if bits else "【图片已省略】"
def plan_image_context(
    images: Any,
    *,
    keep: int = DEFAULT_KEEP_IMAGES,
    image_tokens: int = DEFAULT_IMAGE_TOKENS,
    chars_per_token: float = DEFAULT_CHARS_PER_TOKEN,
) -> ImagePlan:
    """默认保留最近 2 张，更早的替换为“已省略 + 路径/尺寸”文本占位。
    images 可为历史图片数量、元数据映射序列（attachment_id/id/path/width/height/
    tokens）或路径字符串序列。每条图片 token 取 tokens（缺省 image_tokens），占位按
    chars/token 估算；effective_tokens = 保留图片 token + 占位 token。
    """
    if isinstance(images, int) and not isinstance(images, bool):
        items: list[Mapping[str, Any]] = [{} for _ in range(_nonneg_int(images))]
    elif isinstance(images, str):
        items = [_image_mapping(images)]
    else:
        items = [_image_mapping(item) for item in (images or ())]
    count = len(items)
    ratio = _clamp_ratio(chars_per_token)
    default_tokens = _clamp_int(_nonneg_int(image_tokens) or DEFAULT_IMAGE_TOKENS, 1, MAX_IMAGE_TOKENS)
    keep_count = _clamp_int(_as_int(keep, DEFAULT_KEEP_IMAGES), 0, min(MAX_KEEP_IMAGES, count))
    split = count - keep_count
    kept: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    kept_tokens = omitted_image_tokens = placeholder_tokens = original_tokens = 0
    for index, item in enumerate(items):
        attachment_id = str(item.get("attachment_id") or item.get("id") or item.get("image_id") or "")
        path = str(item.get("path") or "")
        width, height = _nonneg_int(item.get("width")), _nonneg_int(item.get("height"))
        raw_tokens = _first_number(item.get("tokens"), item.get("image_tokens"))
        tokens = _clamp_int(int(raw_tokens) if raw_tokens else default_tokens, 1, MAX_IMAGE_TOKENS)
        original_tokens += tokens
        entry = {"index": index, "attachment_id": attachment_id, "path": path, "width": width,
                 "height": height, "tokens": tokens, "placeholder": ""}
        if index < split:
            placeholder = _image_placeholder(path, attachment_id, width, height)
            entry["placeholder"] = placeholder
            omitted.append(entry)
            omitted_image_tokens += tokens
            placeholder_tokens += estimate_tokens_from_chars(len(placeholder), ratio)
        else:
            kept.append(entry)
            kept_tokens += tokens
    return ImagePlan(
        count, keep_count, tuple(kept), tuple(omitted), kept_tokens, omitted_image_tokens,
        placeholder_tokens, kept_tokens + placeholder_tokens, original_tokens,
    )
@dataclass(frozen=True)
class RoundUsage:
    index: int
    kind: str
    source: str
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    total: int
    prompt_ms: float
    predicted_tokens_per_second: float
    cache_hit_rate: float
@dataclass(frozen=True)
class WindowCheck:
    action: str
    reason: str
    projected_prompt_tokens: int
    soft_limit: int
    hard_limit: int
    summary_target_tokens: int
    over_soft: int
    over_hard: int
    target_reclaim_tokens: int
class ContextLedger:
    """一回合一个账本：逐轮 usage、校准、工具可见预算、摘要成本与窗口预检。"""
    def __init__(self, n_ctx: Any, max_tokens: Any = None, tier: Any = DEFAULT_TIER, *,
                 n_ctx_source: Any = "unknown", max_total_tokens: int | None = None,
                 chars_per_token: float = DEFAULT_CHARS_PER_TOKEN,
                 calibration_alpha: float = DEFAULT_CALIBRATION_ALPHA,
                 keep_images: int = DEFAULT_KEEP_IMAGES,
                 image_tokens: int = DEFAULT_IMAGE_TOKENS) -> None:
        self.window = compute_window_budget(
            n_ctx, max_tokens, tier=tier, n_ctx_source=n_ctx_source,
            max_total_tokens=max_total_tokens,
        )
        self.tier, self.n_ctx, self.max_tokens = self.window.tier, self.window.n_ctx, self.window.max_tokens
        self.max_total_tokens = self.window.max_total_tokens
        self.initial_chars_per_token = _clamp_ratio(chars_per_token)
        self.chars_per_token = self.initial_chars_per_token
        self.calibration_alpha = min(1.0, _nonneg_float(calibration_alpha))
        self.keep_images = _clamp_int(_as_int(keep_images, DEFAULT_KEEP_IMAGES), 0, MAX_KEEP_IMAGES)
        self.image_tokens = _clamp_int(_nonneg_int(image_tokens) or DEFAULT_IMAGE_TOKENS, 1, MAX_IMAGE_TOKENS)
        self.rounds: list[RoundUsage] = []
        self.tool_decisions: list[ToolBudgetPlan] = []
        self._prompt_tokens = self._completion_tokens = self._cached_tokens = self._total_tokens = 0
        self._peak_prompt_tokens = self._actual_rounds = self._estimated_rounds = 0
        self._prompt_ms = self._last_predicted = 0.0
        self._calibration_samples = self._observed_chars_total = self._observed_tokens_total = 0
        self._last_observed_chars_per_token = 0.0
        self.summary_cost: dict[str, Any] = {
            "calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
            "cached_tokens": 0, "total_tokens": 0, "prompt_ms": 0.0,
        }
        self.tool_visible_tokens = self.tool_archived_tokens = self.tool_raw_tokens = self.tool_calls = 0
        self.tool_recall_visible_tokens = 0
        self._pending: dict[str, dict[int, dict[str, Any]]] = {}
        self._pending_next: dict[str, int] = {}
    @property
    def round_count(self) -> int:
        return len(self.rounds)
    @property
    def cache_hit_rate(self) -> float:
        return self._cached_tokens / self._prompt_tokens if self._prompt_tokens > 0 else 0.0
    @property
    def exhausted(self) -> bool:
        """回合 token 预算耗尽状态（累计 prompt+completion 达到 limit）。"""
        return self.is_exhausted()
    def is_exhausted(self, limit_tokens: int | None = None) -> bool:
        limit = self.max_total_tokens if limit_tokens is None else _as_int(limit_tokens, 0)
        return limit > 0 and self._total_tokens >= limit
    @property
    def over_hard(self) -> bool:
        """历史实际峰值 prompt 是否已越过 hard_limit。"""
        return self._peak_prompt_tokens > self.window.hard_limit
    @property
    def remaining_tokens(self) -> int | None:
        if self.max_total_tokens <= 0:
            return None
        return max(0, self.max_total_tokens - self._total_tokens)
    def estimate_tokens(self, text_or_chars: Any) -> int:
        return estimate_tokens(text_or_chars, self.chars_per_token)
    def calibrate(self, prompt_chars: Any, prompt_tokens: Any) -> float:
        """用真实 prompt 的字符数/token 数校准 chars/token（EMA，受上下限约束）。"""
        chars, tokens = _nonneg_int(prompt_chars), _nonneg_int(prompt_tokens)
        if chars <= 0 or tokens <= 0:
            return self.chars_per_token
        observed = min(MAX_CHARS_PER_TOKEN, max(MIN_CHARS_PER_TOKEN, chars / tokens))
        self._observed_chars_total += chars
        self._observed_tokens_total += tokens
        self._calibration_samples += 1
        self._last_observed_chars_per_token = observed
        alpha = self.calibration_alpha
        self.chars_per_token = _clamp_ratio((1.0 - alpha) * self.chars_per_token + alpha * observed)
        return self.chars_per_token
    def calibration(self) -> dict[str, Any]:
        observed = self._observed_chars_total / self._observed_tokens_total if self._observed_tokens_total else 0.0
        return {
            "chars_per_token": _round(self.chars_per_token),
            "initial_chars_per_token": _round(self.initial_chars_per_token),
            "alpha": _round(self.calibration_alpha), "samples": self._calibration_samples,
            "last_observed_chars_per_token": _round(self._last_observed_chars_per_token),
            "observed_chars_per_token": _round(observed),
            "observed_prompt_chars": self._observed_chars_total,
            "observed_prompt_tokens": self._observed_tokens_total,
        }
    def note_model_usage(
        self,
        usage: Mapping[str, Any] | None = None,
        *,
        timings: Mapping[str, Any] | None = None,
        prompt_chars: Any = 0,
        completion_chars: Any = 0,
        estimated: bool | None = None,
        kind: str = "round",
    ) -> RoundUsage:
        """记录一轮模型调用；无真实 usage 时按字符估算并标 source=estimated。
        支持 prompt_tokens / completion_tokens / cached_tokens（或
        prompt_tokens_details.cached_tokens）与 timings 的 prompt_ms / predicted_ms /
        predicted_per_second；timings 也可内嵌在 usage 中。
        """
        raw: Mapping[str, Any] = usage if isinstance(usage, Mapping) else {}
        merged: dict[str, Any] = {}
        if isinstance(raw.get("timings"), Mapping):
            merged.update(raw["timings"])
        if isinstance(timings, Mapping):
            merged.update(timings)
        has_prompt = _as_int(raw.get("prompt_tokens"), -1) >= 0
        has_completion = _as_int(raw.get("completion_tokens"), -1) >= 0
        total_hint = _as_int(raw.get("total", raw.get("total_tokens")), -1)
        has_total = total_hint >= 0
        actual = (has_prompt or has_completion or has_total) if estimated is None else not bool(estimated)
        source = "actual" if actual else "estimated"
        p_chars, c_chars = _nonneg_int(prompt_chars), _nonneg_int(completion_chars)
        prompt, completion = _nonneg_int(raw.get("prompt_tokens")), _nonneg_int(raw.get("completion_tokens"))
        if not actual:
            if not has_prompt:
                prompt = estimate_tokens_from_chars(p_chars, self.chars_per_token)
            if not has_completion:
                completion = estimate_tokens_from_chars(c_chars, self.chars_per_token)
        elif has_total:
            if not has_prompt and not has_completion:
                prompt, completion = max(0, total_hint), 0
            elif not has_completion:
                completion = max(0, total_hint - prompt)
            elif not has_prompt:
                prompt = max(0, total_hint - completion)
        total = prompt + completion
        details = raw.get("prompt_tokens_details")
        cached = 0
        for candidate in (raw.get("cached_tokens"),
                          details.get("cached_tokens") if isinstance(details, Mapping) else None,
                          raw.get("cache_n"), merged.get("cache_n")):
            cached = _nonneg_int(candidate)
            if cached:
                break
        cached = min(prompt, cached)
        prompt_ms = _first_number(merged.get("prompt_ms"), raw.get("prompt_ms"))
        predicted_ms = _first_number(merged.get("predicted_ms"), raw.get("predicted_ms"))
        speed = _first_number(merged.get("predicted_per_second"), raw.get("predicted_per_second"),
                              raw.get("tokens_per_second"))
        if speed <= 0 and predicted_ms > 0 and completion > 0:
            speed = completion * 1000.0 / predicted_ms
        hit_rate = cached / prompt if prompt > 0 else 0.0
        if actual and p_chars > 0 and prompt > 0:
            self.calibrate(p_chars, prompt)
        kind_key = "summary" if str(kind or "").strip().lower() == "summary" else "round"
        record = RoundUsage(len(self.rounds) + 1, kind_key, source, prompt, completion,
                            cached, total, prompt_ms, speed, hit_rate)
        self.rounds.append(record)
        self._prompt_tokens += prompt
        self._completion_tokens += completion
        self._cached_tokens += cached
        self._total_tokens += total
        self._peak_prompt_tokens = max(self._peak_prompt_tokens, prompt)
        self._prompt_ms += prompt_ms
        self._last_predicted = speed
        if actual:
            self._actual_rounds += 1
        else:
            self._estimated_rounds += 1
        if kind_key == "summary":
            cost = self.summary_cost
            cost["calls"] += 1
            cost["prompt_tokens"] += prompt
            cost["completion_tokens"] += completion
            cost["cached_tokens"] += cached
            cost["total_tokens"] += total
            cost["prompt_ms"] = _round(cost["prompt_ms"] + prompt_ms, 3)
        return record
    def note_summary_cost(self, usage: Mapping[str, Any] | None = None, *,
                          timings: Mapping[str, Any] | None = None, prompt_chars: Any = 0,
                          completion_chars: Any = 0, estimated: bool | None = None) -> RoundUsage:
        """记一次摘要请求；它同时进入轮次明细与回合 token 累计。"""
        return self.note_model_usage(usage, timings=timings, prompt_chars=prompt_chars,
                                     completion_chars=completion_chars, estimated=estimated,
                                     kind="summary")
    def reserve_tool_result(self, text_or_chars: Any = "", *, call_id: str = "",
                            order: int = 0, name: str = "", recall: bool = False) -> ToolBudgetPlan:
        """按当前回合剩余可见预算结算一条结果并记账。"""
        plan = plan_tool_result(
            text_or_chars, turn_visible_used=self.tool_visible_tokens,
            single_budget=self.window.tool_single_budget, turn_budget=self.window.tool_turn_budget,
            chars_per_token=self.chars_per_token, call_id=call_id, order=order,
            name=name, recall=recall,
        )
        self.tool_decisions.append(plan)
        self.tool_calls += 1
        self.tool_visible_tokens += plan.visible_tokens
        self.tool_archived_tokens += plan.archived_tokens
        self.tool_raw_tokens += plan.raw_tokens
        if plan.recall:
            self.tool_recall_visible_tokens += plan.visible_tokens
        return plan
    def submit_tool_result(self, text_or_chars: Any = "", *, call_id: str = "",
                           order: int = 0, name: str = "", recall: bool = False,
                           batch: str = "") -> list[ToolBudgetPlan]:
        """并发完成时逐条提交；只有 order 前缀连续时按序结算并返回新计划。"""
        key = str(batch or "")
        pending = self._pending.setdefault(key, {})
        order_i = _as_int(order, 0)
        if order_i in pending:
            raise ValueError(f"工具结果 order 重复：{order_i}")
        pending[order_i] = {"text": text_or_chars, "call_id": call_id, "name": name, "recall": recall}
        next_order = self._pending_next.get(key, 0)
        settled: list[ToolBudgetPlan] = []
        while next_order in pending:
            row = pending.pop(next_order)
            settled.append(self.reserve_tool_result(
                row["text"], call_id=row["call_id"], order=next_order,
                name=row["name"], recall=row["recall"],
            ))
            next_order += 1
        if pending:
            self._pending_next[key] = next_order
        else:
            self._pending.pop(key, None)
            self._pending_next.pop(key, None)
        return settled
    def plan_images(self, images: Any, *, keep: int | None = None,
                    image_tokens: int | None = None) -> ImagePlan:
        return plan_image_context(
            images, keep=self.keep_images if keep is None else keep,
            image_tokens=self.image_tokens if image_tokens is None else image_tokens,
            chars_per_token=self.chars_per_token,
        )
    def estimate_prompt_tokens(self, *, text: str = "", chars: Any = None,
                               images: Any = (), pending_tokens: Any = 0) -> int:
        """估算下一次 prompt：文本字符 + 图片保留/占位有效 token + 待定文本 token。"""
        char_count = _nonneg_int(chars) if chars is not None else len(text or "")
        return (estimate_tokens_from_chars(char_count, self.chars_per_token)
                + self.plan_images(images).effective_tokens + _nonneg_int(pending_tokens))
    def check_window(self, projected_prompt_tokens: Any = None, *, text: str = "",
                     prompt_chars: Any = None, images: Any = (), pending_tokens: Any = 0,
                     trimmable_tokens: Any = 0) -> WindowCheck:
        """预检下一次 prompt：none / compress / trim / error，并给出摘要长度目标。
        projected_prompt_tokens 为 None 时按 text/prompt_chars + images 的保留策略估算，
        再加 pending_tokens；显式传入时以其为基准（仍加 pending_tokens）。硬线优先：
        超 hard 且可回收量足够 -> trim，否则 error；软硬线之间 -> compress。缓存命中高
        时调用方可自行延后 compress（账本只给建议，不改消息）。
        """
        if projected_prompt_tokens is None:
            char_count = len(text or "") if text else _nonneg_int(prompt_chars)
            projected = estimate_tokens_from_chars(char_count, self.chars_per_token)
            projected += self.plan_images(images).effective_tokens
        else:
            projected = _nonneg_int(projected_prompt_tokens)
        projected += _nonneg_int(pending_tokens)
        trim = _nonneg_int(trimmable_tokens)
        soft, hard = self.window.soft_limit, self.window.hard_limit
        over_soft, over_hard = max(0, projected - soft), max(0, projected - hard)
        if over_hard > 0:
            if trim >= over_hard:
                action, reason = "trim", "hard_limit_trim"
            else:
                action, reason = "error", "hard_limit_unreclaimable"
        elif over_soft > 0:
            action, reason = "compress", "soft_limit"
        else:
            action, reason = "none", ""
        return WindowCheck(action, reason, projected, soft, hard, self.window.summary_target_tokens,
                           over_soft, over_hard, over_hard if action in ("trim", "error") else 0)
    def summary(self) -> dict[str, Any]:
        """适合写入消息元数据/UI 的紧凑摘要（JSON 可序列化）。"""
        return {
            "n_ctx": self.n_ctx, "n_ctx_source": self.window.n_ctx_source,
            "n_ctx_is_actual": self.window.n_ctx_is_actual, "tier": self.tier,
            "soft_limit": self.window.soft_limit, "hard_limit": self.window.hard_limit,
            "summary_target_tokens": self.window.summary_target_tokens,
            "chars_per_token": _round(self.chars_per_token), "rounds": self.round_count,
            "actual_rounds": self._actual_rounds, "estimated_rounds": self._estimated_rounds,
            "prompt_tokens": self._prompt_tokens, "completion_tokens": self._completion_tokens,
            "cached_tokens": self._cached_tokens, "total_tokens": self._total_tokens,
            "peak_prompt_tokens": self._peak_prompt_tokens,
            "cache_hit_rate": _round(self.cache_hit_rate),
            "last_cache_hit_rate": _round(self.rounds[-1].cache_hit_rate if self.rounds else 0.0),
            "prompt_ms": _round(self._prompt_ms, 3),
            "last_predicted_tokens_per_second": _round(self._last_predicted, 3),
            "tool_visible_tokens": self.tool_visible_tokens,
            "tool_archived_tokens": self.tool_archived_tokens, "tool_calls": self.tool_calls,
            "summary_cost": dict(self.summary_cost), "max_total_tokens": self.max_total_tokens,
            "remaining_tokens": self.remaining_tokens, "exhausted": self.exhausted,
            "over_hard": self.over_hard,
        }
    def snapshot(self) -> dict[str, Any]:
        """完整账本快照（含逐轮明细与工具结算明细，JSON 可序列化）。"""
        return {
            "version": LEDGER_VERSION,
            "window": asdict(self.window),
            "calibration": self.calibration(),
            "summary": self.summary(),
            "rounds": [asdict(record) for record in self.rounds],
            "tool_decisions": [asdict(decision) for decision in self.tool_decisions],
            "pending_tool_orders": {key: sorted(value) for key, value in self._pending.items()},
        }
    def to_json(self, *, indent: int | None = None) -> str:
        return json.dumps(self.snapshot(), ensure_ascii=False, sort_keys=True,
                          allow_nan=False, indent=indent)
