# -*- coding: utf-8 -*-
"""模型信任等级：每回合、每工具前 N 次调用免询问（设计 §6）。

四档预设 T1–T4 的数值来自设计 §6.4；``custom`` 以一个预设为基准、逐工具覆盖。
旧 ``conservative / standard / lenient`` 只做读侧迁移（T1 / T2 / T3），旧询问模式
``trust_ask`` 不再参与判定。纯策略与判定，不读写配置、不碰进程。
"""
from __future__ import annotations

import json

from config import cfg_get
from core.recommend import quant_bpp
from core.trust_calibration import analyze_model, quant_factor
from core.trust_calibration_log import calibration_log_from_env
from core.trust_calibration_model import calibrate_score, calibration_from_env
from tools_catalog import suggest_tool_tier

TRUST_PRESETS_KEYS = ("t1", "t2", "t3", "t4")
TRUST_LEVELS = ("t1", "t2", "t3", "t4", "custom")
# 旧字段保留为兼容常量；新策略不读取 trust_ask，也不提供“同类问一次/始终允许”。
TRUST_ASK_MODES = ("always", "kind", "risk", "never")
TRUST_ALIASES = {
    "conservative": "t1", "standard": "t2", "lenient": "t3", "custom": "custom",
    "t1": "t1", "t2": "t2", "t3": "t3", "t4": "t4",
}
TRUST_LABELS = {
    "t1": "T1 谨慎", "t2": "T2 基础", "t3": "T3 熟练", "t4": "T4 充裕",
    "custom": "自定义",
}
DEFAULT_LEVEL = "t2"
# 每回合、每工具前 N 次免询问；0 = 每次都问。（设计 §4 / §6.4）
TOOL_TRUST_COUNTS = {
    "list_dir": (3, 8, 20, 60),
    "read_file": (3, 8, 25, 70),
    "write_file": (0, 2, 15, 40),
    "copy_file": (0, 2, 15, 40),
    "edit_file": (0, 2, 15, 40),
    "apply_patch": (0, 1, 12, 35),
    "delete_file": (0, 1, 8, 30),
    "move_file": (0, 1, 8, 30),
    "glob": (2, 5, 15, 40),
    "search_text": (2, 6, 20, 50),
    "grep": (2, 6, 20, 50),
    "search_codebase": (2, 6, 20, 50),
    "list_checkpoints": (1, 3, 12, 40),
    "undo": (0, 1, 12, 30),
    "diff_view": (1, 3, 12, 40),
    "template": (0, 1, 12, 30),
    "archive": (0, 1, 12, 30),
    "read_document": (2, 6, 20, 50),
    "create_docx": (0, 1, 12, 35),
    "create_xlsx": (0, 1, 12, 35),
    "create_pptx": (0, 1, 12, 30),
    "export_pdf": (0, 1, 12, 30),
    "edit_docx": (0, 1, 12, 35),
    "edit_xlsx": (0, 1, 12, 35),
    "edit_pptx": (0, 1, 12, 30),
    "pdf_pages": (0, 1, 12, 30),
    "diff_document": (1, 3, 12, 40),
    "run_command": (0, 0, 8, 40),
    "run_python": (0, 0, 5, 30),
    "run_tests": (0, 1, 15, 50),
    "run_in_background": (0, 0, 4, 25),
    "read_output": (2, 5, 20, 60),
    "stop_background": (1, 2, 12, 30),
    "list_jobs": (2, 5, 20, 50),
    "git_inspect": (2, 5, 15, 40),
    "git_commit": (0, 1, 12, 40),
    "git_branch": (0, 1, 12, 40),
    "git_clone": (0, 0, 5, 30),
    "env_info": (1, 2, 12, 30),
    "watch": (1, 2, 12, 30),
    "web_search": (3, 6, 20, 50),
    "web_fetch": (3, 6, 20, 50),
    "download_file": (0, 1, 12, 30),
    "http_request": (0, 1, 8, 30),
    "http_local": (0, 0, 5, 30),
    "view_image": (1, 4, 15, 40),
    "screenshot": (0, 2, 15, 40),
    "capture_window": (0, 1, 8, 30),
    "capture_desktop": (0, 0, 2, 20),
    "ask_user": (1, 2, 5, 10),
    "todo_write": (0, 1, 12, 30),
    "notify": (0, 1, 12, 30),
    "clipboard": (0, 1, 10, 30),
    "schedule": (0, 0, 2, 20),
    "get_time": (2, 4, 12, 30),
    "system_info": (1, 2, 12, 30),
    "recall_context": (12, 12, 12, 12),
}
TRUST_TOOL_NAMES = tuple(TOOL_TRUST_COUNTS)
ROUNDS_BY_LEVEL = {"t1": 12, "t2": 24, "t3": 50, "t4": 100}
TOOL_LIMITS = {
    level: {name: counts[i] for name, counts in TOOL_TRUST_COUNTS.items()}
    for i, level in enumerate(TRUST_PRESETS_KEYS)
}
DEFAULT_LIMITS = TOOL_LIMITS[DEFAULT_LEVEL]
LIMIT_MIN, LIMIT_MAX = 0, 999
DEFAULT_ROUNDS = ROUNDS_BY_LEVEL[DEFAULT_LEVEL]
MAX_ROUNDS = 999
TRUST_PRESETS = {
    level: {"limits": TOOL_LIMITS[level], "rounds": ROUNDS_BY_LEVEL[level]}
    for level in TRUST_PRESETS_KEYS
}
# 旧的询问策略文案保留给旧接口/旧测试夹具；新卡片不再写入/读取。
TRUST_ASK_LABELS = {"always": "每次都问", "kind": "同类问一次", "risk": "只问高危",
                    "never": "从不询问（越界路径仍会问）"}


def normalize_level(raw) -> str:
    """旧三档/新 T 档/自定义 → 新稳定 ID；未知返回空串。"""
    return TRUST_ALIASES.get(str(raw or "").strip().lower(), "")


def normalize_rounds(raw, default: int = DEFAULT_ROUNDS) -> int:
    """每卡最大工具轮次：1..999；非法值回落到默认（不接受 0 / -1）。"""
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return max(1, min(MAX_ROUNDS, value))


def quant_capability(quant: str) -> float:
    """GGUF 量化档 → Q(bpw) 初判系数（设计 §6.2；待公开评测拟合）。"""
    return quant_factor(quant)


def _level_and_rounds(score: float) -> tuple[str, int]:
    """初始得分分档；校准后仍复用同一组阈值，保证档位与轮次互相独立。"""
    if score < 9:
        return "t1", 12
    if score < 30:
        return "t2", 24
    if score <= 150:
        return "t3", 50
    return "t4", 100


def recommend_from_params(
        params_b: float, quant: str, has_tools: bool = True, *,
        meta: dict | None = None, family: str = "", rel: str = "",
        calibration=None, calibration_log=None) -> dict:
    """P_total × Q(bpw) → 推荐信任档与默认最大轮次（两者互相独立可覆盖）。

    活跃参数/家族/模板/校准字段都是附加元数据。没有有效本地校准模型时，
    原有档位、轮次、E 分数和 reasons 保持初判结果；只有拟合模型有效才按
    校准后的得分重新分档。
    """
    params = max(0.0, float(params_b or 0.0))
    q = quant_capability(quant)
    score = params * q
    analysis = analyze_model(params, meta or {}, family=family, rel=rel,
                             has_tools=has_tools)
    reasons: list[str] = []
    if not has_tools:
        level, rounds = "t1", 12
        reasons.append("模型模板里没找到工具调用支持，按 T1 保守处理")
    elif params <= 0:
        level, rounds = "t2", 24
        reasons.append("缺少参数量信息，按 T2 基础 / 24 轮兜底")
    else:
        reasons.append("模板支持工具调用")
        reasons.append("约 %.1fB" % params)
        level, rounds = _level_and_rounds(score)
    if params > 0:
        reasons.append("量化 %s ×%.2f" % (str(quant or "未知"), q))
        reasons.append("E≈%.1f" % score)
    cal = calibrate_score(score, analysis, calibration)
    if not (has_tools and params > 0):
        cal = {
            **cal, "applied": False, "score": score, "basis": "initial",
            "fallback": True,
            "fallback_reason": "无工具支持或参数量未知，不应用校准",
            "log_adjust": 0.0, "multiplier": 1.0,
        }
    calibrated = bool(cal.get("applied"))
    used_score = float(cal.get("score") or score) if calibrated else score
    if calibrated:
        level, rounds = _level_and_rounds(used_score)
        reasons.append(
            "本地观测校准 %s：样本 %s，E %.1f→%.1f（×%.2f）"
            % (str(cal.get("version") or "-"), cal.get("sample_count", 0),
               score, used_score, float(cal.get("multiplier") or 1.0)))
    rec = {
        "level": level, "label": TRUST_LABELS[level], "max_rounds": rounds,
        "params_b": round(params, 1), "quant": str(quant or ""),
        "quant_q": round(q, 2), "e_score": round(score, 1),
        "has_tools": bool(has_tools), "reasons": reasons,
        "calibrated_e_score": round(used_score, 1),
        "calibration_applied": calibrated,
        "calibration_status": str(cal.get("status") or "none"),
        "calibration_version": str(cal.get("version") or ""),
        "calibration_basis": str(cal.get("basis") or "initial"),
        "calibration": cal,
        "active_params_b": analysis["active_params_b"],
        "effective_params_b": analysis["effective_params_b"],
        "active_ratio": analysis["active_ratio"],
        "parameter_estimate": analysis["parameter_estimate"],
        "family": analysis["family"],
        "base_family": analysis["base_family"],
        "template": analysis["template"],
        "experts": analysis["experts"],
        "experts_used": analysis["experts_used"],
    }
    if calibration_log is not None:
        try:
            calibration_log.record(analysis, rec, str(cal.get("version") or ""))
        except Exception:  # noqa: BLE001 - 日志失败不能影响推荐
            pass
    return rec


def _limit(raw, default: int) -> int:
    """单个工具的免询问次数：夹到 [0, 999]；非法值回落到默认。"""
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        value = default
    return max(LIMIT_MIN, min(LIMIT_MAX, value))


def _parse_overrides(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _legacy_overrides(values: dict, section: str) -> dict:
    out = {}
    for name in TRUST_TOOL_NAMES:
        raw = cfg_get(values, section, "limit_" + name, None)
        if raw not in (None, ""):
            out[name] = raw
    return out


def trust_policy(values: dict, role: str, suggested: str | None = None) -> dict:
    """读这张卡的信任策略；缺省空闲卡片按自动判定或 T2 基线。"""
    section = "gpu" if role == "base" else role
    raw = cfg_get(values, section, "trust", "")
    level = normalize_level(raw)
    explicit = level in TRUST_LEVELS
    if not explicit:
        level = suggested if suggested in TRUST_PRESETS_KEYS else DEFAULT_LEVEL
    if level == "custom":
        base = normalize_level(cfg_get(values, section, "trust_base", ""))
        if base not in TRUST_PRESETS_KEYS:
            base = DEFAULT_LEVEL
        limits = dict(TOOL_LIMITS[base])
        raw_overrides = cfg_get(values, section, "trust_overrides", None)
        overrides = (_parse_overrides(raw_overrides) if raw_overrides not in (None, "")
                     else _legacy_overrides(values, section))
        clean: dict[str, int] = {}
        for name, value in overrides.items():
            key = str(name or "").strip()
            if not key:
                continue
            default = limits.get(key, 0)
            clean[key] = _limit(value, default)
        limits.update(clean)
        return {
            "level": "custom", "base": base, "limits": limits, "overrides": clean,
            "label": TRUST_LABELS["custom"], "explicit": explicit,
            "base_label": TRUST_LABELS[base],
            "ask": "quota", "ask_label": "按免询问次数",
        }
    limits = dict(TOOL_LIMITS[level])
    return {
        "level": level, "base": level, "limits": limits, "overrides": {},
        "label": TRUST_LABELS[level], "explicit": explicit,
        "base_label": TRUST_LABELS[level],
        "ask": "quota", "ask_label": "按免询问次数",
    }


def trust_presets_map() -> dict:
    """给控制台自定义基准使用：四档标签与逐工具次数。"""
    return {
        level: {"label": TRUST_LABELS[level], "rounds": ROUNDS_BY_LEVEL[level],
                "limits": dict(TOOL_LIMITS[level])}
        for level in TRUST_PRESETS_KEYS
    }


def apply_trust_update(payload: dict, values: dict, role: str, update: dict) -> bool:
    """校验卡片信任/自定义覆盖/每卡轮次并写入 update；返回是否有改动。"""
    raw_level = payload.get("trust")
    has_level = raw_level not in (None, "")
    raw_base = payload.get("trust_base", payload.get("base"))
    has_base = raw_base not in (None, "")
    raw_limits = payload.get("limits", payload.get("trust_overrides"))
    if raw_limits is None:
        raw_limits = payload.get("trust_limits")
    has_limits = isinstance(raw_limits, dict)
    raw_rounds = payload.get("max_rounds")
    has_rounds = raw_rounds not in (None, "")
    touched = False
    current = trust_policy(values, role)
    if has_level:
        level = normalize_level(raw_level)
        if level not in TRUST_LEVELS:
            raise ValueError("信任等级只能是 t1 / t2 / t3 / t4 / custom")
        update["trust"] = level
        touched = True
        if level == "custom":
            base = normalize_level(raw_base) if has_base else (
                current["base"] if current["level"] == "custom" else current["level"])
            if base not in TRUST_PRESETS_KEYS:
                raise ValueError("自定义信任的基准只能是 t1 / t2 / t3 / t4")
            update["trust_base"] = base
            if has_limits:
                source = raw_limits
            elif current["level"] == "custom":
                source = current["overrides"]
            else:
                source = {}
            clean = {}
            for name, value in source.items():
                key = str(name or "").strip()
                if not key or len(key) > 128:
                    raise ValueError("自定义信任里的工具名不合法")
                if isinstance(value, bool):
                    raise ValueError(f"{key} 的免询问次数必须是 0..{LIMIT_MAX} 的整数")
                try:
                    count = int(str(value).strip())
                except (TypeError, ValueError):
                    raise ValueError(
                        f"{key} 的免询问次数必须是 0..{LIMIT_MAX} 的整数") from None
                if count < LIMIT_MIN or count > LIMIT_MAX:
                    raise ValueError(f"{key} 的免询问次数必须在 0..{LIMIT_MAX} 之间")
                if count != TOOL_LIMITS[base].get(key, 0):
                    clean[key] = count
            update["trust_overrides"] = json.dumps(
                clean, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    elif has_base or has_limits:
        if current["level"] != "custom":
            raise ValueError("自定义信任覆盖只能用于 custom 信任")
        base = normalize_level(raw_base) if has_base else current["base"]
        if base not in TRUST_PRESETS_KEYS:
            raise ValueError("自定义信任的基准只能是 t1 / t2 / t3 / t4")
        update["trust_base"] = base
        if has_limits:
            clean = {}
            for name, value in raw_limits.items():
                key = str(name or "").strip()
                if not key or len(key) > 128:
                    raise ValueError("自定义信任里的工具名不合法")
                if isinstance(value, bool):
                    raise ValueError(f"{key} 的免询问次数必须是 0..{LIMIT_MAX} 的整数")
                try:
                    count = int(str(value).strip())
                except (TypeError, ValueError):
                    raise ValueError(
                        f"{key} 的免询问次数必须是 0..{LIMIT_MAX} 的整数") from None
                if count < LIMIT_MIN or count > LIMIT_MAX:
                    raise ValueError(f"{key} 的免询问次数必须在 0..{LIMIT_MAX} 之间")
                if count != TOOL_LIMITS[base].get(key, 0):
                    clean[key] = count
            update["trust_overrides"] = json.dumps(
                clean, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        touched = True
    if has_rounds:
        if isinstance(raw_rounds, bool):
            raise ValueError("max_rounds 必须是 1..999 的整数")
        try:
            rounds = int(str(raw_rounds).strip())
        except (TypeError, ValueError):
            raise ValueError("max_rounds 必须是 1..999 的整数") from None
        if rounds < 1 or rounds > MAX_ROUNDS:
            raise ValueError("max_rounds 必须是 1..999 的整数")
        update["max_rounds"] = str(rounds)
        touched = True
    return touched


_AUTO = object()


def trust_judge(meta: dict, size_bytes: int, quant: str, family: str, rel: str,
                *, calibration=_AUTO, calibration_log=_AUTO) -> dict:
    """按模型能力给自动判定：模板支持工具 + P_total × Q(bpw)。

    未传入 ``calibration`` / ``calibration_log`` 时只读取显式环境变量
    ``TLH_TRUST_CALIBRATION_FILE`` / ``TLH_TRUST_CALIBRATION_LOG``；两者默认
    未设置，因此旧调用与无本地数据的环境保持原推荐，不读写默认数据目录。
    """
    info = meta if isinstance(meta, dict) else {}
    has_tools = bool(info.get("has_tools")) if info else True
    params = (size_bytes / (quant_bpp(quant) * 1e9)) if size_bytes else 0.0
    if calibration is _AUTO:
        calibration = calibration_from_env()
    if calibration_log is _AUTO:
        calibration_log = calibration_log_from_env()
    rec = recommend_from_params(
        params, quant, has_tools=has_tools, meta=info, family=family, rel=rel,
        calibration=calibration, calibration_log=calibration_log)
    return {
        **rec,
        "experts": int(info.get("experts") or 0),
        "tools_tier": suggest_tool_tier(params, int(info.get("experts") or 0)),
    }
