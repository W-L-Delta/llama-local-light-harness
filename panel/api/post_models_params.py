"""模型卡请求级参数与能力开关：max_tokens/think_max_tok、思考档位、Engram 位置。"""
from __future__ import annotations

import os

from config import model_section, resolve_path
from core.engram import validate_external
from core.helpers import max_tokens_cap

def post_22_model_request_params(h, path, payload, A):
    """只写「请求级」参数（目前是 max_tokens），**不启动后台任务、不重启模型**。

    审计 §11.2：max_tokens 是请求级参数，之前只能跟着「应用并重启」走，改一次就重启
    llama-server；聊天页又靠 20s 轮询刷新，看起来像「改了不生效」。这里给它一条
    即时生效的写入路径：下一条消息就用新值。
    """
    role = str(payload.get("model") or "").strip().lower()
    values = A.parse_conf()
    if role not in A.all_roles(values):
        return h._error("未知模型：" + role, 400)
    updates = {}
    card = (A.build_models(values) or {}).get(role) or {}
    if not isinstance(card, dict):
        card = {}
    if "max_tokens" in payload:
        try:
            n = int(payload.get("max_tokens") or 0)
        except (TypeError, ValueError):
            return h._error("max_tokens 需在 16..131072 之间", 400)
        cap = max_tokens_cap(card.get("ctx"), card.get("parallel"))
        if not (16 <= n <= cap):
            return h._error(f"max_tokens 需在 16..{cap} 之间", 400)
        updates["max_tokens"] = str(n)
    if "think_max_tok" in payload:
        try:
            t = int(payload.get("think_max_tok") or 0)
        except (TypeError, ValueError):
            return h._error("think_max_tok 需在 0..65536 之间（0=不限）", 400)
        if not (0 <= t <= 65536):
            return h._error("think_max_tok 需在 0..65536 之间（0=不限）", 400)
        updates["think_max_tok"] = str(t)
    if not updates:
        return h._error("缺少要修改的项：max_tokens / think_max_tok", 400)
    A.backup_conf()
    A.update_conf({model_section(role): updates})
    cur = card

    def _as_int(value, default):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    return h._json({"ok": True, "role": role, "applies": "request",
                    "max_tokens": _as_int(updates.get("max_tokens", cur.get("max_tokens")), 4096),
                    "think_max_tok": _as_int(updates.get("think_max_tok", cur.get("think_max_tok")), 0)})


def post_24_model_thinking(h, path, payload, A):
    """设置某张卡的思考档位（W2-04）。

    合法值 = auto + 该模型模板支持的档位；非法值返回 400 且**不写配置**。
    切到不支持该档位的模型时，`thinking_fields()` 会在读侧回退 auto。
    """
    # W2-06：只接受档位，不接受直接传模板参数——否则客户端可能同时塞两个变量。
    for forbidden in ("chat_template_kwargs", "enable_thinking", "reasoning_effort"):
        if forbidden in payload:
            return h._error("只接受 thinking 档位，不接受直接传 " + forbidden + "（禁止混发）", 400)
    role = str(payload.get("model") or payload.get("role") or "").strip().lower()
    values = A.parse_conf()
    if role not in A.all_roles(values):
        return h._error("未知模型：" + role, 400)
    info = (A.build_models(values) or {}).get(role) or {}
    levels = list(info.get("thinking_levels") or [])
    mode = str(payload.get("thinking") or "").strip().lower()
    allowed = ["auto"] + levels
    if mode not in allowed:
        return h._error("不支持的思考档位：" + (mode or "(空)") +
                        "；可用：" + " / ".join(allowed), 400)
    A.backup_conf()
    A.update_conf({model_section(role): {"thinking": mode}})
    return h._json({"ok": True, "role": role, "thinking": mode,
                    "thinking_levels": levels,
                    "thinking_kwarg": info.get("thinking_kwarg") or ""})


def post_25_model_engram(h, path, payload, A):
    """设置某张卡的 Engram 位置 / 外置表（W3-07）。

    - `mode`：`""`（不启用）/ `ssd` / `ram` / `vram`；
    - `path` 非空时必须通过 `validate_external`（存在、是 GGUF、有表、不是主模型/分片、
      不与模型 split 里的内置表同时）；`path` 不传时保留卡上已配置的值；
    - 只写 conf，不自己重启：返回 `restart_required`，由控制台「应用并重启」生效。
    """
    role = str(payload.get("model") or payload.get("role") or "").strip().lower()
    values = A.parse_conf()
    if role not in A.all_roles(values):
        return h._error("未知模型：" + role, 400)
    info = (A.build_models(values) or {}).get(role) or {}
    current_mode = str(info.get("engram_mode") or "")
    mode = str(payload.get("mode", current_mode) or "").strip().lower()
    if mode not in ("", "ssd", "ram", "vram"):
        return h._error("Engram 位置只能是 ssd / ram / vram（留空 = 不启用）", 400)
    if "path" in payload:
        engram_rel = str(payload.get("path") or "").strip()
    else:
        engram_rel = str(info.get("engram_path_cfg") or "").strip()
    if engram_rel and mode:
        # B-07：空 mode = 不启用外置表；禁用时忽略路径（也不因旧路径失效而卡住「不启用」）
        err = validate_external(str(info.get("path") or ""), str(resolve_path(engram_rel)))
        if err:
            return h._error(err, 400)
    section = model_section(role)
    A.backup_conf()
    A.update_conf({section: {
        "engram_mode": mode,
        "engram_path": engram_rel.replace("/", os.sep).replace("\\", os.sep),
    }})
    return h._json({"ok": True, "role": role, "engram_mode": mode,
                    "engram_path": engram_rel, "restart_required": True})
