"""模型信任等级：问不问 / 问多细 / 能连用几步（和工具权限是两回事）。

纯策略与判定，不读写配置、不碰进程。
"""
from __future__ import annotations

from config import cfg_get
from core.recommend import quant_bpp

TRUST_LEVELS = ("conservative", "standard", "lenient", "custom")
TRUST_ASK_MODES = ("always", "kind", "risk", "never")
TRUST_PRESETS = {
    "conservative": {"ask": "always", "steps": 3},
    "standard": {"ask": "kind", "steps": 8},
    "lenient": {"ask": "risk", "steps": 15},
}
TRUST_LABELS = {"conservative": "保守", "standard": "标准", "lenient": "宽松", "custom": "自定义"}
TRUST_ASK_LABELS = {"always": "每次都问", "kind": "同类问一次", "risk": "只问高危",
                    "never": "从不询问（高危除外）"}
# 已知工具调用比较稳的家族（只用于「自动判定」，不参与安全边界）
KNOWN_TOOL_FAMILIES = ("qwen", "llama", "deepseek", "mistral", "glm", "gemma",
                       "granite", "phi", "minicpm", "internlm")


def _as_int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def trust_policy(values: dict, role: str) -> dict:
    """读这张卡的信任等级；没写默认「标准」。"""
    section = "gpu" if role == "base" else role
    raw = cfg_get(values, section, "trust", "").strip().lower()
    level = raw if raw in TRUST_LEVELS else "standard"
    if level == "custom":
        ask = cfg_get(values, section, "trust_ask", "kind").strip().lower()
        if ask not in TRUST_ASK_MODES:
            ask = "kind"
        steps = max(1, min(50, _as_int(cfg_get(values, section, "trust_steps", "8"), 8)))
    else:
        ask, steps = TRUST_PRESETS[level]["ask"], TRUST_PRESETS[level]["steps"]
    return {"level": level, "ask": ask, "steps": steps,
            "label": TRUST_LABELS[level], "ask_label": TRUST_ASK_LABELS[ask],
            "explicit": bool(raw)}


def trust_judge(meta: dict, size_bytes: int, quant: str, family: str, rel: str) -> dict:
    """按模型能力给「自动判定」：模板支持工具 + 参数量 + 家族。

    自动判定最多给到「标准」；宽松只能用户自己选（lenient_ok 只用来提示）。
    """
    has_tools = bool(meta.get("has_tools"))
    bpp = quant_bpp(quant)
    params_b = (size_bytes / (bpp * 1e9)) if size_bytes else 0.0
    name = ((family or "") + " " + (rel or "")).lower()
    known = any(k in name for k in KNOWN_TOOL_FAMILIES)
    reasons = []
    if not has_tools:
        level = "conservative"
        reasons.append("模型模板里没找到工具调用支持")
    elif params_b and params_b < 4:
        level = "conservative"
        reasons.append("模板支持工具，但只有约 %.1fB，工具调用容易跑偏" % params_b)
    else:
        level = "standard"
        reasons.append("模板支持工具调用")
        if known:
            reasons.append("主流家族，工具调用相对稳定")
        if params_b:
            reasons.append("约 %.1fB" % params_b)
    return {
        "level": level,
        "label": TRUST_LABELS[level],
        "lenient_ok": bool(has_tools and known and params_b >= 10),
        "has_tools": has_tools,
        "params_b": round(params_b, 1),
        "reasons": reasons,
    }
