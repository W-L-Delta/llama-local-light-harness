# -*- coding: utf-8 -*-
"""运行时装配：把"会话状态 + 配置"变成 `loop.run_turn` 需要的那几个对象。

CLI（阶段 1）和 HTTP API（阶段 2）需要的东西完全一样：会话视图、prompt 输入、工具 schema、
思考参数、transport、executor。放在这里一份，避免两边各抄一套——它们迟早会漂移。

这个模块**是**允许碰配置与执行面的（`config` / `core.panelsess` / `modelcards` / `tools`），
和 `prompt.py` / `events.py` 的"纯函数"约束不同：那两块是协议与文案，这里是接线。
依赖方向仍然是单向的：`api/cli → runtime → {view, prompt, executor, transport}`。
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any, Mapping

from agent import view as view_mod
from agent.executor import Executor
from agent.prompt import PromptInput
from agent.transport import HttpTransport
from agent.view import SessionView

DEFAULT_BASE = "http://127.0.0.1:8080"


class RuntimeError_(RuntimeError):
    """装配失败（会话不存在、配置读不出来等）——调用方应回 400/409 而不是 500。"""


# ---------------------------------------------------------------- 会话


def active_conv() -> str:
    from core import panelsess

    index = panelsess.load_index() or {}
    return str(index.get("activeConv") or "")


def resolve_view(conv: str = "") -> SessionView:
    """会话 id → `SessionView`；不给 id 就用索引里的 activeConv。"""
    conv_id = str(conv or "").strip() or active_conv()
    if not conv_id:
        raise RuntimeError_("找不到会话：请先启动面板并在聊天页建一个会话，或显式指定会话 id")
    try:
        return view_mod.resolve(conv_id)
    except view_mod.ViewError as exc:
        raise RuntimeError_(str(exc)) from exc


# ---------------------------------------------------------------- prompt


def prompt_input_for(view: SessionView) -> PromptInput:
    """会话设置 + 模型卡提示词 + 目录清单 → `PromptInput`。"""
    settings, model_prompt = _settings_and_prompt(view)
    prompt_input = PromptInput(
        model_prompt=model_prompt,
        user_system=str(settings.get("system") or ""),
        perm=view.perm,
        workspace_folder=view.workspace_folder,
        include_listing=view.include_listing,
        dir_listing="",
        workspace_note=view.workspace_note,
        sys_override=bool(settings.get("sysOverride")),
        sys_override_text=str(settings.get("sysOverrideText") or ""),
    )
    listing = listing_text(prompt_input)
    return replace(prompt_input, dir_listing=listing) if listing else prompt_input


def _settings_and_prompt(view: SessionView) -> tuple[Mapping[str, Any], str]:
    from config import parse_conf
    from core import panelsess
    from modelcards import build_models

    index = panelsess.load_index() or {}
    settings = index.get("settings") if isinstance(index.get("settings"), dict) else {}
    prompt = ""
    try:
        card = build_models(parse_conf()).get(view.role) or {}
        prompt = str(card.get("system_prompt") or "")
    except Exception:  # noqa: BLE001 - 卡读不出来就当没有模型提示词
        prompt = ""
    return settings, prompt


def listing_text(prompt_input: PromptInput) -> str:
    """`send.js:13` dirListing() 的等价实现：目录在前、文件在后，各取前 40 项。"""
    if not prompt_input.workspace_folder or not prompt_input.include_listing:
        return ""
    folder = prompt_input.workspace_folder
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return ""
    # 与浏览器不同，这里排序后再切：/api/fs 返回的是稳定顺序，scandir 不是
    dirs = sorted(e.name for e in entries if e.is_dir())
    files = sorted(e.name for e in entries if not e.is_dir())
    sep = path_sep(folder)
    return "\n".join([n + sep for n in dirs[:40]] + files[:40])


def path_sep(path: str) -> str:
    """Windows 用反斜杠、POSIX 用斜杠（与 `send.js:8` localPathSep 同口径）。"""
    text = str(path or "")
    if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
        return "\\"
    return "\\" if "\\" in text else "/"


# ---------------------------------------------------------------- 请求


def tools_schema(view: SessionView, lang: str = "zh"):
    """按**有效档位**取工具 schema（不是 CLI/API 的上限）。

    `lang` 只决定工具描述用中文还是英文——目录本身仍然只有服务端那一份。
    """
    if view.effective_perm == "off":
        return None
    try:
        import tools as local_tools

        return local_tools.tools_for(view.effective_perm, lang) or None
    except Exception:  # noqa: BLE001 - 取不到就不带工具，而不是崩
        return None


def ctx_limit(view: SessionView) -> int:
    """这张卡的上下文窗口大小（摘要触发用它当分母）。读不到就返回 0 = 不自动摘要。"""
    try:
        from config import parse_conf
        from modelcards import build_models

        card = build_models(parse_conf()).get(view.role) or {}
        return max(0, int(card.get("ctx") or 0))
    except Exception:  # noqa: BLE001
        return 0


def chat_cfg() -> dict[str, Any]:
    """`[chat]` 里的摘要开关与参数（与 /api/state 下发的是同一份）。"""
    try:
        from config import parse_conf
        from core import panelsess

        return panelsess.chat_cfg(parse_conf())
    except Exception:  # noqa: BLE001
        return {}


def thinking_kwargs(view: SessionView) -> dict[str, Any] | None:
    try:
        from config import parse_conf
        from modelcards import build_models

        card = build_models(parse_conf()).get(view.role) or {}
    except Exception:  # noqa: BLE001
        return None
    return kwargs_from_card(card)


def kwargs_from_card(card: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """`thinkingKwargs()` 的服务端等价物（pure.js:153）：auto/无变量时不传。"""
    data = card or {}
    mode = str(data.get("thinking") or "auto").lower()
    key = str(data.get("thinking_kwarg") or "")
    if not key or mode == "auto":
        return None
    levels = data.get("thinking_levels") or []
    if levels and mode not in levels:
        return None
    if mode == "off":
        off_key = data.get("thinking_off_kwarg") or (
            "enable_thinking" if data.get("thinking_both")
            else ("" if key == "reasoning_effort" else key))
        return {off_key: False} if off_key else None
    if key in ("enable_thinking", "preserve_thinking"):
        return {key: mode != "off"}
    return {key: mode}


# ---------------------------------------------------------------- 执行 / 传输


def make_executor(view: SessionView, allow_write: bool = False, allow_full: bool = False,
                  *, headless: bool = True, interactive: bool = False) -> Executor:
    from core import approval

    return Executor(
        view,
        headless=headless,
        allow_write=allow_write,
        allow_full=allow_full,
        interactive=interactive,
        precheck=approval.check,
        refuser=approval.refuse,
    )


def server_base() -> str:
    """推理服务地址：读 `[server] port`（`server_port()` 需要配置字典，不能空调用）。"""
    try:
        from config import parse_conf
        from core.panelproc import server_port

        return f"http://127.0.0.1:{server_port(parse_conf())}"
    except Exception:  # noqa: BLE001 - 配置读不出来就让上游连接失败，别在这里炸
        return DEFAULT_BASE


def make_transport(base: str = "", timeout: float = 300.0) -> HttpTransport:
    return HttpTransport(base or server_base(), timeout=timeout)
