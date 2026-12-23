"""模型信任等级：问不问 / 问多细 / 能连用几步（和工具权限是两回事）。

纯策略与判定，不读写配置、不碰进程。
"""
from __future__ import annotations

from config import cfg_get
from core.recommend import quant_bpp
from tools_catalog import suggest_tool_tier

TRUST_LEVELS = ("conservative", "standard", "lenient", "custom")
TRUST_ASK_MODES = ("always", "kind", "risk", "never")
# 每轮每个工具各自的调用上限（既定）。
# 0 = 每次都问；-1 = 不限。达上限后不熔断，改为"每次调用都询问"。
TOOL_LIMITS = {
    "conservative": {
        "list_dir": 5, "glob": 2, "grep": 3, "read_file": 5, "todo_write": 3,
        "write_file": 1, "edit_file": 1, "apply_patch": 1,
        "delete_file": 0, "move_file": 0, "run_command": 0, "run_python": 0,
        "run_in_background": 0, "read_output": 5, "stop_background": 2,
        "list_jobs": 5, "view_image": 4,
        "web_search": 1, "web_fetch": 1, "http_request": 0,
        "system_info": 2, "get_time": 3, "ask_user": 1,
        "download_file": 0, "list_checkpoints": 2, "undo": 1,
        "search_codebase": 2, "run_tests": 0, "diff_view": 2, "env_info": 2,
        "watch": 1, "template": 1, "notify": 2, "schedule": 0,
        "recall_context": 12,
    },
    "standard": {
        "list_dir": 10, "glob": 6, "grep": 8, "read_file": 15, "todo_write": 8,
        "write_file": 4, "edit_file": 5, "apply_patch": 3,
        "delete_file": 2, "move_file": 2, "run_command": 2, "run_python": 2,
        "run_in_background": 1, "read_output": 15, "stop_background": 5,
        "list_jobs": 15, "view_image": 8,
        "web_search": 4, "web_fetch": 5, "http_request": 4,
        "system_info": 4, "get_time": 6, "ask_user": 3,
        "download_file": 2, "list_checkpoints": 5, "undo": 2,
        "search_codebase": 6, "run_tests": 2, "diff_view": 4, "env_info": 4,
        "watch": 2, "template": 2, "notify": 4, "schedule": 1,
        "recall_context": 12,
    },
    "lenient": {
        "list_dir": 20, "glob": 12, "grep": 16, "read_file": 30, "todo_write": 15,
        "write_file": 8, "edit_file": 10, "apply_patch": 6,
        "delete_file": 4, "move_file": 4, "run_command": 5, "run_python": 5,
        "run_in_background": 3, "read_output": 30, "stop_background": 10,
        "list_jobs": 30, "view_image": 12,
        "web_search": 10, "web_fetch": 15, "http_request": 10,
        "system_info": 8, "get_time": 12, "ask_user": 5,
        "download_file": 5, "list_checkpoints": 10, "undo": 4,
        "search_codebase": 12, "run_tests": 5, "diff_view": 8, "env_info": 8,
        "watch": 4, "template": 4, "notify": 8, "schedule": 2,
        "recall_context": 12,
    },
}
DEFAULT_LIMITS = TOOL_LIMITS["standard"]
LIMIT_MIN, LIMIT_MAX = -1, 999
TRUST_PRESETS = {k: {"ask": a} for k, a in
                 (("conservative", "always"), ("standard", "kind"),
                  ("lenient", "risk"))}
TRUST_PRESETS["conservative"]["limits"] = TOOL_LIMITS["conservative"]
TRUST_PRESETS["standard"]["limits"] = TOOL_LIMITS["standard"]
TRUST_PRESETS["lenient"]["limits"] = TOOL_LIMITS["lenient"]
TRUST_LABELS = {"conservative": "保守", "standard": "标准", "lenient": "宽松", "custom": "自定义"}
TRUST_ASK_LABELS = {"always": "每次都问", "kind": "同类问一次", "risk": "只问高危",
                    "never": "从不询问（越界路径仍会问）"}
# 已知工具调用比较稳的家族（只用于「自动判定」，不参与安全边界）
KNOWN_TOOL_FAMILIES = ("qwen", "llama", "deepseek", "mistral", "glm", "gemma",
                       "granite", "phi", "minicpm", "internlm")


def _limit(raw, default: int) -> int:
    """单个工具的上限：夹到 [-1, 999]；读不出来就用默认值。"""
    value = _as_int(raw, default)
    return max(LIMIT_MIN, min(LIMIT_MAX, value))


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
    # 询问策略可以独立于等级调整（控制台把下拉放到自定义档外面）：任何等级都优先读卡上的
    # trust_ask 覆盖值；没写/写坏才回落到该等级默认。限额仍按等级走（custom 才逐工具配）。
    raw_ask = cfg_get(values, section, "trust_ask", "").strip().lower()
    override = raw_ask if raw_ask in TRUST_ASK_MODES else ""
    if level == "custom":
        ask = override or "kind"
        limits = {name: _limit(cfg_get(values, section, "limit_" + name, str(default)),
                               default)
                  for name, default in DEFAULT_LIMITS.items()}
    else:
        ask = override or TRUST_PRESETS[level]["ask"]
        limits = dict(TOOL_LIMITS[level])
    return {"level": level, "ask": ask, "limits": limits,
            "label": TRUST_LABELS[level], "ask_label": TRUST_ASK_LABELS[ask],
            "explicit": bool(raw)}


def trust_judge(meta: dict, size_bytes: int, quant: str, family: str, rel: str) -> dict:
    """按模型能力给「自动判定」：模板支持工具 + 参数量 + 家族。

    自动判定最多给到「标准」；宽松只能自己选（lenient_ok 只用来提示）。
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
        "experts": int(meta.get("experts") or 0),
        "tools_tier": suggest_tool_tier(params_b, int(meta.get("experts") or 0)),
        "reasons": reasons,
    }
