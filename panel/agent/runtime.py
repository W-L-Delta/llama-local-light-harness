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
from typing import Any, Mapping, Sequence

from agent import prompt as prompt_mod
from agent import view as view_mod
from agent.executor import Executor
from agent.prompt import PromptInput
from agent.transport import HttpTransport
from agent.view import SessionView
from core.sandbox.contract import SANDBOX_TMP_PREFIX

DEFAULT_BASE = "http://127.0.0.1:8080"


def tools_signature(view: SessionView, *, perm: str = "",
                    tools: Sequence[str] | None = None) -> str:
    """这次请求的权限/工具/信任签名（W8-01）。

    `perm` / `tools` 可覆盖：CLI 无头运行会把上限夹到 read，签名必须反映**模型真正
    收到的那套工具**，不能拿会话的原始档位糊弄。
    """
    return prompt_mod.permission_signature(
        str(perm or view.effective_perm or "off"),
        tuple(tools) if tools is not None else tuple(view.tool_names or ()),
        trust=view.trust_level,
        ask=view.trust_ask,
        limits=view.tool_limits,
    )


def permission_note_for(view: SessionView, *, perm: str = "",
                        tools: Sequence[str] | None = None, persist: bool = True,
                        lang: str = "zh") -> str:
    """权限/工具变化时返回本轮的**工具差异**提醒（语言跟随 lang）。

    第一次见到会话只记录签名、不提醒；只改信任/询问/限额或只改了一个不改变工具
    列表的权限档时没有文案。签名变化仍清「同类已问过」。
    `conv.toolsNotice` 只留作记录，**不再每轮重复注入**——每轮请求已经带当前
    tools schema，重复旧 delta 只会浪费上下文，语言切换后还会串语言。
    `persist=False` 只读不写（CLI 没加 `--save` 时保持「不碰会话文件」的承诺）。
    """
    signature = tools_signature(view, perm=perm, tools=tools)
    previous = str(view.tools_sig or "")
    if previous == signature:
        return ""
    notice = prompt_mod.permission_notice(previous, signature, lang=lang) if previous else ""
    if not persist:
        return notice
    if not previous:
        # 第一次见到会话：只记录签名，并清掉可能存在的陈旧说明。
        _store_tools_state(view.conv, signature, "")
        return ""
    # 真正的权限/工具变化替换提醒；只变信任/询问/限额（notice 为空）时保留原说明。
    _store_tools_state(view.conv, signature, notice or None)
    _clear_asked(view.conv)
    return notice


def tools_notice_for(view: SessionView, change_note: str = "", lang: str = "zh") -> str:
    """本轮 system 的工具说明：只有工具集合真正变化的这一轮返回 delta。

    后续轮次由 tools schema 自身表达当前可用工具；不再沿用旧的 delta/旧语言说明。
    """
    return str(change_note or "")


def remember_tools_notice(view: SessionView, notice: str) -> bool:
    """把旧会话补发的当前状态说明落盘（不改变签名，已有说明时不覆盖）。"""
    if not view.tools_sig or view.tools_notice or not notice:
        return False
    return _store_tools_state(view.conv, view.tools_sig, notice)


def model_tools_notice(text: str, lang: str = "zh") -> str:
    """给模型的说明加一个显式系统提醒抬头（语言跟随 lang）。"""
    value = str(text or "").strip()
    if not value:
        return ""
    heading = ("[System reminder] Tool settings notice:\n" if prompt_mod.is_en_lang(lang)
               else "【系统提醒】工具设置通知：\n")
    return heading + value if not value.startswith(heading) else value


def _store_tools_state(conv: str, signature: str, notice: str | None = None) -> bool:
    """写索引里的 `toolsSig` / `toolsNotice`，不碰 `updatedAt`（避免浏览器误判成别的窗口更新）。"""
    try:
        from core import panelsess

        return panelsess.set_conv_tools_state(conv, signature, notice)
    except Exception as exc:  # noqa: BLE001 - 签名写不进去不能挡住对话
        _log_quiet(f"保存会话工具状态失败：{exc}")
        return False


def _clear_asked(conv: str) -> None:
    """签名变化时重置本会话的「已问过」；失败不影响本轮请求。"""
    try:
        from core import approval

        approval.clear_asked(conv)
    except Exception as exc:  # noqa: BLE001
        _log_quiet(f"重置会话已问过失败：{exc}")


def _log_quiet(message: str) -> None:
    try:
        from core.panelpaths import log

        log(message)
    except Exception:  # noqa: BLE001 - 日志本身坏了也不能拖垮请求
        pass


def schema_tool_names(schema: Sequence[Mapping[str, Any]] | None) -> tuple[str, ...]:
    """从 tools schema 提取工具名（与真正发给模型的列表同一来源）。"""
    names: list[str] = []
    for item in schema or ():
        if not isinstance(item, Mapping):
            continue
        function = item.get("function")
        name = str(function.get("name") or "") if isinstance(function, Mapping) else ""
        if name:
            names.append(name)
    return tuple(names)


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
        resolved = view_mod.resolve(conv_id)
    except view_mod.ViewError as exc:
        raise RuntimeError_(str(exc)) from exc
    try:
        return replace(resolved, vision=runtime_vision(resolved))
    except Exception:  # noqa: BLE001 - 能力探测失败时 fail-closed（vision=False）
        return resolved


def runtime_vision(view: SessionView) -> bool:
    """当前实际服务的模型实例是否具备视觉输入能力。

    以目标实例（常驻池按卡路由）的 `/props.modalities.vision` 为准，不拿静态卡片
    `vision=true` 或模型名猜；服务未起、加载中、旧版无字段、模板不支持工具调用都按 False。
    """
    try:
        from urllib.parse import urlparse
        from core import llama_props

        port = None
        try:
            from config import parse_conf
            from core.panelproc import health, pool_cfg, pool_port_map

            values = parse_conf()
            if pool_cfg(values).get("enabled"):
                # 常驻池：本卡实例没在跑/没启动就不能借用别的端口的能力。
                role = str(getattr(view, "role", "") or "")
                candidate = pool_port_map(values).get(role)
                if candidate and health(candidate):
                    port = int(candidate)
                else:
                    return False
        except Exception:  # noqa: BLE001 - 读不到池配置时不凭池猜测
            return False
        if not port:
            port = urlparse(server_base_for(view)).port
        if not port:
            return False
        props = llama_props.props(int(port))
        modalities = props.get("modalities") if isinstance(props, dict) else None
        if not isinstance(modalities, Mapping) or not bool(modalities.get("vision")):
            return False
        caps = props.get("chat_template_caps") if isinstance(props, dict) else None
        if isinstance(caps, Mapping) and caps.get("supports_tools") is False:
            return False
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- prompt


def prompt_input_for(view: SessionView, lang: str = "zh") -> PromptInput:
    """会话设置 + 模型卡提示词 → `PromptInput`（目录清单功能已删除，不再自动注入）。"""
    settings, model_prompt = _settings_and_prompt(view)
    return PromptInput(
        lang=str(lang or "zh"),
        model_prompt=model_prompt,
        user_system=str(settings.get("system") or ""),
        perm=view.perm,
        workspace_folder=view.workspace_folder,
        include_listing=False,
        dir_listing="",
        workspace_note=view.workspace_note,
        sys_override=bool(settings.get("sysOverride")),
        sys_override_text=str(settings.get("sysOverrideText") or ""),
    )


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
        with os.scandir(folder) as it:
            entries = [e for e in it if not e.name.startswith(SANDBOX_TMP_PREFIX)]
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


def tools_schema(view: SessionView, lang: str = "zh", level: str = "", *,
                 interactive: bool = True):
    """按**有效档位**取工具 schema（不是 CLI/API 的上限）。

    `lang` 只决定工具描述用中文还是英文——目录本身仍然只有服务端那一份。
    `level` 可传 executor.cap（无头时更低）；默认用会话的有效档位。
    工具清单还要经过 `view.tool_names`：它包含“这张卡有没有开联网”等卡级限制，
    `tools_for()` 自己并不知道这些。
    """
    level = str(level or view.effective_perm or "off").strip().lower()
    if level == "off":
        return None
    try:
        import tools as local_tools

        schema = local_tools.tools_for(level, lang) or []
        allowed = set(view.tool_names or ())
        # 始终应用交集：空的自定义工具清单必须得到「没有工具」，不能 fail-open。
        schema = [t for t in schema
                  if str(((t.get("function") or {}).get("name")) or "") in allowed]
        if not interactive:
            schema = [t for t in schema
                      if str(((t.get("function") or {}).get("name")) or "") != "ask_user"]
        if not bool(getattr(view, "vision", False)):
            # 配置/档位里的 view_image 始终可见可改；实际下发要等运行时探测到视觉。
            schema = [t for t in schema
                      if str(((t.get("function") or {}).get("name")) or "") != "view_image"]
        return schema or None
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
    if key in ("enable_thinking", "preserve_thinking", "thinking"):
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


def server_base_for(view: SessionView) -> str:
    """按会话模型选推理实例；常驻池里每个模型各有端口，不能都打 8080。"""
    try:
        from config import parse_conf
        from core.panelproc import health, pool_cfg, pool_port_map

        values = parse_conf()
        cfg = pool_cfg(values)
        if cfg.get("enabled"):
            role = str(getattr(view, "role", "") or "")
            port = pool_port_map(values).get(role)
            if port and health(port):
                return f"http://127.0.0.1:{port}"
    except Exception:  # noqa: BLE001 - 池信息读不到就退回单实例地址
        pass
    return server_base()


def make_transport(base: str = "", timeout: float = 300.0) -> HttpTransport:
    return HttpTransport(base or server_base(), timeout=timeout)


def image_resolver(ident: Any) -> str | None:
    """附件 id → data URL（只在组装请求时调用；不把结果写回会话）。"""
    from agent import attachments

    return attachments.data_url(ident)
