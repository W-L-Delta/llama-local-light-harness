# -*- coding: utf-8 -*-
"""模型卡思考能力字段：从 GGUF 模板或运行中 llama-server 的 /props 推导档位。

``thinking_fields`` 与 ``_fill_thinking_from_props`` 仍由 ``modelcards_build`` re-export；
``/props`` 兜底只补卡片能力为空且路径/别名匹配的卡，读不到不影响出卡。
"""
from __future__ import annotations

from pathlib import Path

from config import cfg_get


def _facade():
    """门面模块（延迟 import：门面倒着 import 本模块，模块级反向 import 会成环）。"""
    import modelcards
    return modelcards


def thinking_fields(values: dict, section: str, path) -> dict:
    """思考模式能力 + 这张卡当前档位（W2-03 / W2-04 的字段层）。

    能力来自 chat template（`gguf_meta` 已缓存）；卡上没写 `thinking` 时按 auto，
    即「不传 kwarg，让模型自己判断」。
    """
    cap = {"thinking_kwarg": "", "thinking_levels": [], "thinking_auto": False,
           "thinking_both": False, "thinking_off_kwarg": ""}
    if path:
        try:
            meta = _facade().gguf_meta(str(path)) or {}
            cap = {key: meta.get(key, cap[key]) for key in cap}
        except Exception:  # noqa: BLE001  读不到头就当不支持，不影响出卡
            pass
    levels = list(cap.get("thinking_levels") or [])
    mode = str(cfg_get(values, section, "thinking", "auto") or "auto").strip().lower()
    # 切到不支持该档位的模型时自动回退 auto，而不是把一个无效档位传给模板（W2-04）
    if mode != "auto" and mode not in levels:
        mode = "auto"
    return {
        "thinking": mode,
        "thinking_ok": bool(levels),
        "thinking_kwarg": cap.get("thinking_kwarg") or "",
        "thinking_levels": levels,
        "thinking_auto": bool(cap.get("thinking_auto")),
        # 模板同时支持两种变量：读侧已只用 effort，标记出来便于 UI/排障（W2-06）
        "thinking_both": bool(cap.get("thinking_both")),
        # 能用来关思考的布尔变量；空表示这套模板无法强制关闭（UI 不提供「关闭」）
        "thinking_off_kwarg": cap.get("thinking_off_kwarg") or "",
    }


_THINKING_LEVELS = ("off", "low", "medium", "high", "xhigh")


def _props_thinking_capability(tpl: str, caps: dict) -> dict:
    """`/props` 的模板 + caps → 能力；模板解析不到时用新 llama.cpp 的 caps 兜底。"""
    from core.gguf import thinking_capability

    cap = thinking_capability(tpl) if tpl else {
        "thinking_kwarg": "", "thinking_levels": [], "thinking_auto": False,
        "thinking_both": False, "thinking_off_kwarg": ""}
    if cap.get("thinking_levels") or not caps.get("supports_reasoning_effort"):
        return cap
    rejected = {str(x).strip().lower() for x in (caps.get("reasoning_effort_rejected") or [])}
    levels = []
    for raw in caps.get("reasoning_effort_levels") or []:
        lv = str(raw).strip().lower()
        # off 只能走布尔变量（纯 effort 模板发 off 会 500），caps 兜底时先不提供
        if lv in _THINKING_LEVELS and lv != "off" and lv not in rejected and lv not in levels:
            levels.append(lv)
    if not levels:
        return cap
    return {"thinking_kwarg": "reasoning_effort", "thinking_levels": levels,
            "thinking_auto": True, "thinking_both": False, "thinking_off_kwarg": ""}


def _card_matches_props(card: dict, props_path: str, alias: str) -> bool:
    """只有运行中的服务就是这张卡对应的模型时才补能力，别把别的模型模板套过来。"""
    path = str(card.get("path") or "")
    if props_path and path:
        try:
            return Path(props_path).resolve() == Path(path).resolve()
        except OSError:
            return props_path == path
    return bool(alias and str(card.get("alias") or "") == alias)


def _fill_thinking_from_props(values: dict, models: dict) -> None:
    """GGUF 读不到思考开关时，用运行中 llama-server 的 /props 再补一次。

    新版 llama.cpp（/props 带 chat_template + chat_template_caps）能读到模型自己没提供、
    但服务实际使用的模板。只在卡片能力为空、且路径/别名对得上时覆盖；已有能力不覆盖。
    """
    pending = [c for c in models.values()
               if c and c.get("exists") and c.get("path") and not c.get("thinking_levels")]
    if not pending:
        return
    try:
        # 从子模块直接取函数：`from core import llama_props` 依赖 core.llama_props 已被导入，
        # 单独跑 test_module_references 时会因导入顺序误报（守卫按 hasattr(core, ...) 查）。
        from core.llama_props import props as llama_props_props
        from core.panelproc import server_port

        data = llama_props_props(server_port(values))
    except Exception:  # noqa: BLE001  读不到服务端不影响出卡
        return
    if not isinstance(data, dict) or not data:
        return
    cap = _props_thinking_capability(str(data.get("chat_template") or ""),
                                     data.get("chat_template_caps") or {})
    levels = list(cap.get("thinking_levels") or [])
    if not levels:
        return
    props_path = str(data.get("model_path") or "")
    alias = str(data.get("model_alias") or "")
    for card in pending:
        if not _card_matches_props(card, props_path, alias):
            continue
        mode = str(card.get("thinking") or "auto").strip().lower()
        if mode != "auto" and mode not in levels:
            mode = "auto"
        card.update({
            "thinking": mode,
            "thinking_ok": True,
            "thinking_kwarg": str(cap.get("thinking_kwarg") or ""),
            "thinking_levels": levels,
            "thinking_auto": bool(cap.get("thinking_auto")),
            "thinking_both": bool(cap.get("thinking_both")),
            "thinking_off_kwarg": str(cap.get("thinking_off_kwarg") or ""),
        })
