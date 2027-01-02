# -*- coding: utf-8 -*-
"""模型信任/轮次的离线校准：纯函数、可 JSON 序列化、无随机副作用。

初判仍是 ``P_total × Q(bpw)``。本文件提供基础信号与特征：

1. 从 GGUF 元数据估算 MoE 的活跃/有效参数量；专家信息缺失时保守回退总参数。
2. 读取模型家族与 chat template 能力信号，生成固定、可解释的特征向量。

离线拟合/应用在 ``core.trust_calibration_model``，有上限的本地日志在
``core.trust_calibration_log``。拟合公式（对初始得分 E0 的对数残差做岭回归）::

    ln(E_cal / E0) = b0 + b1*ln(active_ratio) + b2*is_moe
                      + b3*is_qwen + b4*is_deepseek
                      + b5*has_tools + b6*has_thinking

其中 ``E0 = params_b * Q(bpw)``。没有模型、样本不足、坏数据导致无法求解或模型
不合法时一律保持初始判断。本模块不联网、不读配置、不写默认数据目录；校准文件和
日志只通过显式路径或环境变量启用，默认关闭。

环境变量（均为可选）：

* ``TLH_TRUST_CALIBRATION_FILE``：本地校准模型 JSON 路径；
* ``TLH_TRUST_CALIBRATION_LOG``：本地校准日志 JSON 路径；
* ``TLH_TRUST_CALIBRATION_LOG_MAX``：日志条数上限（1..1000，默认 200）。

注意：仓库不附带公开 benchmark 观测数据，默认没有拟合模型；本模块只提供离线
拟合/更新与回退机制，不会假装已有公开评测结果。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import re
from pathlib import Path

from core.recommend import active_params_b
from modelnames import base_family_of, family_of

SCHEMA = "tlh.trust_calibration.v1"
DEFAULT_MIN_SAMPLES = 8
DEFAULT_RIDGE = 1.0
MAX_LOG_ADJUST = 1.5
MAX_LOG_ENTRIES = 200
HARD_MAX_LOG_ENTRIES = 1000
MOE_NON_EXPERT_WEIGHT_SHARE = 0.04

CALIBRATION_ENV = "TLH_TRUST_CALIBRATION_FILE"
LOG_ENV = "TLH_TRUST_CALIBRATION_LOG"
LOG_MAX_ENV = "TLH_TRUST_CALIBRATION_LOG_MAX"

FEATURE_NAMES = (
    "intercept",
    "log_active_ratio",
    "is_moe",
    "is_qwen",
    "is_deepseek",
    "has_tools",
    "has_thinking",
)

# 与 trust.quant_capability 的初判口径保持一致（只有这一份表）。
QUANT_FACTORS = (
    ("iq2", 0.55), ("q2", 0.55), ("iq3", 0.80), ("q3", 0.80),
    ("iq4", 1.00), ("q4", 1.00), ("q5", 1.03), ("q6", 1.06),
    ("q8", 1.10), ("f16", 1.10), ("bf16", 1.10), ("fp16", 1.10),
)

_OFF_VALUES = {"", "0", "off", "false", "no", "none", "disabled"}
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
_DATE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,31}$")
_META_KEYS = ("experts", "experts_used", "expert_shared_count")
_TEMPLATE_KEYS = ("has_tools", "thinking_auto", "thinking_kwarg",
                  "thinking_levels", "chat_template")
_SAFE_FEATURE_KEYS = (
    "params_b", "active_params_b", "effective_params_b", "active_ratio",
    "is_moe", "is_qwen", "is_deepseek", "has_tools", "has_thinking",
    "experts", "experts_used", "expert_shared_count", "family",
    "base_family", "mode",
)
_SAFE_RESULT_KEYS = (
    "level", "max_rounds", "e_score", "calibrated_e_score",
    "calibration_applied", "calibration_status",
)


def quant_factor(quant: str) -> float:
    """GGUF 量化档 → Q(bpw) 初判系数。"""
    text = str(quant or "").lower()
    for prefix, factor in QUANT_FACTORS:
        if prefix in text:
            return factor
    return 1.00


def _finite_float(raw):
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(value):
        return None
    return value


def _nonneg_float(raw) -> float:
    value = _finite_float(raw)
    return max(0.0, value) if value is not None else 0.0


def _positive_float(raw) -> float:
    value = _finite_float(raw)
    return value if value is not None and value > 0 else 0.0


def _as_int(raw, default: int = 0) -> int:
    if isinstance(raw, bool):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return default


def _unit_float(raw) -> float:
    value = _finite_float(raw)
    if value is None:
        return 0.0
    return max(0.0, min(1.0, value))


def _round(value, digits: int = 4) -> float:
    try:
        return round(float(value), digits)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _clean_version(raw) -> str:
    text = str(raw or "").strip()
    if not text or len(text) > 80 or not _VERSION_RE.match(text):
        return ""
    return text


def _clean_date(raw) -> str:
    text = str(raw or "").strip()
    if not text or len(text) > 32 or not _DATE_RE.match(text):
        return ""
    return text


def estimate_active_params(params_b, meta=None, rel: str = "") -> dict:
    """估算稠密/MoE 的活跃（有效）参数量，返回可序列化的解释字段。

    * 稠密：活跃 = 总参数；
    * MoE 且元数据有 experts / experts_used：按
      ``总参数 × min(experts, used + shared) / experts`` 估算；名字里带 A?B 时
      取两者较大值；没有 A?B 时补 4% 非专家权重（与 recommend.active_weights_mb
      同口径）；
    * MoE 但缺少 experts_used：保守回退总参数，并标记 fallback；
    * 参数总量未知：活跃 0，并标记 fallback。
    """
    total = _nonneg_float(params_b)
    info = meta if isinstance(meta, dict) else {}
    experts = max(0, _as_int(info.get("experts")))
    used = max(0, _as_int(info.get("experts_used")))
    shared = max(0, _as_int(info.get("expert_shared_count")))
    named = _nonneg_float(active_params_b(rel)) if rel else 0.0
    out = {
        "params_b": _round(total),
        "experts": experts,
        "experts_used": used,
        "expert_shared_count": shared,
        "named_active_params_b": _round(named),
    }
    if total <= 0:
        return {
            **out, "active_params_b": 0.0, "effective_params_b": 0.0,
            "active_ratio": 0.0, "mode": "unknown", "fallback": True,
            "method": "missing_total", "basis": "fallback_total",
            "fallback_reason": "缺少总参数量",
        }
    if experts <= 0:
        return {
            **out, "active_params_b": _round(total),
            "effective_params_b": _round(total), "active_ratio": 1.0,
            "mode": "dense", "fallback": False, "method": "dense_total",
            "basis": "dense_total", "fallback_reason": "",
        }
    if used <= 0:
        return {
            **out, "active_params_b": _round(total),
            "effective_params_b": _round(total), "active_ratio": 1.0,
            "mode": "fallback_total", "fallback": True,
            "method": "missing_experts_used", "basis": "fallback_total",
            "fallback_reason": "缺少每 token 激活专家数，保守按总参数",
        }
    active_experts = min(experts, used + shared)
    ratio = total * active_experts / experts
    if named > 0:
        active = max(ratio, named)
        method = "metadata_or_name_max"
        basis = "experts_used/experts + name_A?B(max)"
    else:
        active = ratio + total * MOE_NON_EXPERT_WEIGHT_SHARE
        method = "metadata_ratio"
        basis = "experts_used/experts + non_expert_share"
    active = max(0.0, min(total, active))
    return {
        **out, "active_params_b": _round(active),
        "effective_params_b": _round(active),
        "active_ratio": _round(active / total, 6),
        "mode": "moe", "fallback": False, "method": method,
        "basis": basis, "fallback_reason": "",
    }


def family_signals(family: str = "", rel: str = "") -> dict:
    """模型家族信号：展示家族 + 底模家族（蒸馏模型以后出现的底模名为准）。"""
    raw = str(family or "").strip().lower()
    text = str(rel or "")
    low = text.lower()
    inferred = family_of(text) if text else "other"
    display = raw if raw in ("qwen", "deepseek") else (
        inferred if inferred != "other" else (raw if raw else "other"))
    if display not in ("qwen", "deepseek"):
        display = "other"
    if ("qwen" in low) or ("deepseek" in low):
        base = base_family_of(text)
    else:
        base = display
    if base not in ("qwen", "deepseek"):
        base = "other"
    return {
        "family": display,
        "base_family": base,
        "is_qwen": base == "qwen",
        "is_deepseek": base == "deepseek",
    }


def _thinking_levels(raw) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    allowed = ("off", "on", "low", "medium", "high", "xhigh")
    for item in raw[:8]:
        text = str(item or "").strip().lower()
        if text in allowed and text not in out:
            out.append(text)
    return out


def template_signals(meta=None, has_tools=None) -> dict:
    """读取 chat template 能力信号。

    ``has_tools`` 的缺省规则沿用旧调用：空元数据按“未知但宽松”判 True，非空元数据
    缺少该键判 False；如果直接给了 ``chat_template`` 原文则从原文探测。
    """
    info = meta if isinstance(meta, dict) else {}
    raw_template = info.get("chat_template")
    derived = {}
    if raw_template:
        try:
            from core.gguf import thinking_capability
            derived = thinking_capability(str(raw_template))
        except Exception:  # noqa: BLE001 - 模板探测失败只影响信号，不影响判定
            derived = {}
    tools_value = info.get("has_tools") if "has_tools" in info else None
    if has_tools is not None:
        tools = bool(has_tools)
        # 外部传入的判定值只覆盖门控结果；元数据本身没给模板信号时仍标记未知，
        # 避免把旧调用“空元数据默认宽松”误写成已知支持。
        tools_known = bool(tools_value is not None or raw_template)
    elif tools_value is not None:
        tools = bool(tools_value)
        tools_known = True
    elif raw_template:
        low = str(raw_template).lower()
        tools = ("tools" in low) or ("tool_call" in low) or ("tool-call" in low)
        tools_known = True
    else:
        tools = True if not info else False
        tools_known = False
    explicit_thinking = any(
        key in info for key in ("thinking_kwarg", "thinking_levels", "thinking_auto"))
    if explicit_thinking:
        kwarg = str(info.get("thinking_kwarg") or "").strip()[:32]
        auto = bool(info.get("thinking_auto"))
        levels = _thinking_levels(info.get("thinking_levels"))
    elif derived:
        kwarg = str(derived.get("thinking_kwarg") or "").strip()[:32]
        auto = bool(derived.get("thinking_auto"))
        levels = _thinking_levels(derived.get("thinking_levels"))
    else:
        kwarg, auto, levels = "", False, []
    has_thinking = bool(kwarg or levels or auto)
    known = bool(tools_known or explicit_thinking or raw_template)
    if not known:
        label = "unknown"
    else:
        parts = []
        if tools:
            parts.append("tools")
        if has_thinking:
            parts.append("thinking")
        label = "+".join(parts) or "none"
    return {
        "has_tools": bool(tools),
        "has_tools_known": bool(tools_known),
        "has_thinking": bool(has_thinking),
        "thinking_kwarg": kwarg,
        "thinking_levels": levels,
        "thinking_auto": bool(auto),
        "known": known,
        "label": label,
    }


def analyze_model(params_b, meta=None, family: str = "", rel: str = "",
                  has_tools=None) -> dict:
    """汇总参数量、家族与模板信号，输出推荐/日志使用的可序列化特征。"""
    info = meta if isinstance(meta, dict) else {}
    total = _nonneg_float(params_b)
    estimate = estimate_active_params(total, info, rel)
    fam = family_signals(family, rel)
    tmpl = template_signals(info, has_tools=has_tools)
    active = _nonneg_float(estimate.get("active_params_b"))
    ratio = (active / total) if total > 0 else 0.0
    return {
        "params_b": _round(total),
        "active_params_b": _round(active),
        "effective_params_b": _round(active),
        "active_ratio": _round(ratio, 6),
        "is_moe": bool(estimate.get("experts", 0) > 0),
        "experts": int(estimate.get("experts", 0)),
        "experts_used": int(estimate.get("experts_used", 0)),
        "expert_shared_count": int(estimate.get("expert_shared_count", 0)),
        "mode": str(estimate.get("mode") or "unknown"),
        "parameter_estimate": estimate,
        "family": fam["family"],
        "base_family": fam["base_family"],
        "is_qwen": fam["is_qwen"],
        "is_deepseek": fam["is_deepseek"],
        "has_tools": bool(tmpl["has_tools"]),
        "has_thinking": bool(tmpl["has_thinking"]),
        "template": tmpl,
    }


def feature_vector(analysis) -> list[float]:
    """固定顺序的特征向量；与 FEATURE_NAMES 一一对应。"""
    info = analysis if isinstance(analysis, dict) else {}
    total = _nonneg_float(info.get("params_b"))
    ratio = _nonneg_float(info.get("active_ratio"))
    if ratio <= 0 and total > 0:
        ratio = _nonneg_float(info.get("active_params_b")) / total
    ratio = min(1.0, max(0.01, ratio))
    return [
        1.0,
        math.log(ratio),
        1.0 if info.get("is_moe") else 0.0,
        1.0 if info.get("is_qwen") else 0.0,
        1.0 if info.get("is_deepseek") else 0.0,
        1.0 if info.get("has_tools") else 0.0,
        1.0 if info.get("has_thinking") else 0.0,
    ]


_MODEL_EXPORTS = {
    "fit_calibration", "update_calibration", "validate_calibration_model",
    "calibrate_score", "load_calibration", "save_calibration",
    "calibration_from_env",
}
_LOG_EXPORTS = {"CalibrationLog", "calibration_log_from_env"}


def __getattr__(name):
    """延迟转出拟合/日志入口，避免与子模块形成导入环。"""
    if name in _MODEL_EXPORTS:
        from core import trust_calibration_model
        return getattr(trust_calibration_model, name)
    if name in _LOG_EXPORTS:
        from core import trust_calibration_log
        return getattr(trust_calibration_log, name)
    raise AttributeError(name)
