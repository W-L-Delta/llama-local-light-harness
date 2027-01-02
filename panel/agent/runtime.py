# -*- coding: utf-8 -*-
"""运行时装配：把"会话状态 + 配置"变成 `loop.run_turn` 需要的那几个对象。

CLI（阶段 1）和 HTTP API（阶段 2）需要的东西完全一样：会话视图、prompt 输入、工具 schema、
思考参数、transport、executor。放在这里一份，避免两边各抄一套——它们迟早会漂移。

这个模块**是**允许碰配置与执行面的（`config` / `core.panelsess` / `modelcards` / `tools`），
和 `prompt.py` / `events.py` 的"纯函数"约束不同：那两块是协议与文案，这里是接线。
依赖方向仍然是单向的：`api/cli → runtime → {view, prompt, executor, transport}`。
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Mapping, Sequence

from agent import prompt as prompt_mod
from agent import orchestration_tools
from agent import view as view_mod
from agent.executor import Executor
from agent.prompt import PromptInput
from agent.transport import HttpTransport
from agent.view import SessionView

DEFAULT_BASE = "http://127.0.0.1:8080"


def tools_signature(view: SessionView, *, perm: str = "",
                    tools: Sequence[str] | None = None) -> str:
    """这次请求的权限/工具/信任签名（W8-01）。

    `perm` / `tools` 可覆盖：CLI 无头运行会把上限夹到 read，签名必须反映**模型真正
    收到的那套工具**，不能拿会话的原始档位糊弄。
    """
    versions: dict[str, str] = {}
    try:
        import tools as local_tools
        from core import source_runtime
        versions = {"catalog": str(local_tools.CATALOG_VERSION)}
        versions.update(source_runtime.source_versions())
    except Exception:  # noqa: BLE001 - 版本读取失败不阻断签名基础字段
        pass
    return prompt_mod.permission_signature(
        str(perm or view.effective_perm or "off"),
        tuple(tools) if tools is not None else tuple(view.tool_names or ()),
        trust=view.trust_level,
        ask=view.trust_ask,
        limits=view.tool_limits,
        versions=versions,
    )


def permission_note_for(view: SessionView, *, perm: str = "",
                        tools: Sequence[str] | None = None, persist: bool = True,
                        lang: str = "zh") -> str:
    """权限/工具变化时返回本轮的**工具差异**提醒（语言跟随 lang）。

    第一次见到会话只记录签名、不提醒；只改信任/询问/限额或只改了一个不改变工具
    列表的权限档时没有文案。签名变化仍清「同类已问过」。
    权限、可用工具或信任询问模式比上次更严（降权 / 移除工具 / 询问更频繁 / 限额
    降低）时，同时撤销本会话的「始终允许」授权；升权或只是放宽时不撤销。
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
    allowed = set(tools) if tools is not None else set(view.tool_names or ())
    # 没有可比的旧签名时（首次记录 / 旧数据损坏），至少把当前已不存在的工具授权收掉，
    # 不让旧「始终允许」在工具回来时复活；旧签名正常时只按「变严」判定。
    baseline = _signature_parts(previous) is not None
    stale = _has_unavailable_grant(view.conv, allowed)
    if _tightened(previous, signature) or (not baseline and stale):
        _revoke_grants(view.conv)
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


# 询问模式的严格程度：never 最宽（不弹窗），always 最严（每次都问）。
_ASK_STRICTNESS = {"never": 0, "risk": 1, "kind": 2, "always": 3}


def _signature_parts(raw: Any) -> dict[str, Any] | None:
    """签名 JSON → dict（兼容历史数组形状 `[perm, tools]`）；坏数据返回 None。"""
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if isinstance(value, list):
        value = {"perm": value[0] if value else "",
                 "tools": value[1] if len(value) > 1 else []}
    return value if isinstance(value, dict) else None


def _limits_tightened(old: Any, new: Any) -> bool:
    """每工具每轮上限是否被调低（0=每次问，-1=不限）；旧签名没记限额时不算。"""
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    for key, before in old.items():
        if key not in new:
            continue
        try:
            if int(new[key]) < int(before):
                return True
        except (TypeError, ValueError):
            continue
    return False


def _tightened(previous: str, current: str) -> bool:
    """本次签名变化是否让权限/工具/信任比上次更严。

    只认「缩小/变更到更严」：有效权限降级、可用工具被移除、询问模式更频繁、
    每工具限额降低。升权、工具增加、询问放宽、仅改无关字段都返回 False。
    旧签名缺失或无法解析时无从比较，这里返回 False（调用方会按当前工具集合
    清理已经不存在的旧授权）。
    """
    old = _signature_parts(previous)
    new = _signature_parts(current)
    if old is None or new is None:
        return False
    old_rank = int(view_mod.PERM_RANK.get(str(old.get("perm") or "").strip().lower(), 0))
    new_rank = int(view_mod.PERM_RANK.get(str(new.get("perm") or "").strip().lower(), 0))
    if new_rank < old_rank:
        return True
    old_tools = {str(name) for name in (old.get("tools") or [])}
    new_tools = {str(name) for name in (new.get("tools") or [])}
    if old_tools - new_tools:
        return True
    old_ask = str(old.get("ask") or "").strip().lower()
    new_ask = str(new.get("ask") or "").strip().lower()
    if old_ask in _ASK_STRICTNESS and new_ask in _ASK_STRICTNESS:
        if _ASK_STRICTNESS[new_ask] > _ASK_STRICTNESS[old_ask]:
            return True
    return _limits_tightened(old.get("limits"), new.get("limits"))


def _has_unavailable_grant(conv: str, allowed: set[str]) -> bool:
    """本会话的「始终允许」里有没有当前工具集合之外的项。"""
    try:
        from core import approval

        grants = approval.snapshot(conv).get("grants") or []
    except Exception as exc:  # noqa: BLE001
        _log_quiet(f"读取会话自动批准失败：{exc}")
        return False
    return any(str(name) not in allowed for name in grants)


def _revoke_grants(conv: str) -> bool:
    """撤销本会话的「始终允许」授权（权限/工具/信任变严时）；失败不挡本轮请求。"""
    try:
        from core import approval

        return bool(approval.revoke(conv).get("ok"))
    except Exception as exc:  # noqa: BLE001
        _log_quiet(f"撤销会话自动批准失败：{exc}")
        return False


def _log_quiet(message: str) -> None:
    try:
        from core.panelpaths import log

        log(message)
    except Exception:  # noqa: BLE001 - 日志本身坏了也不能拖垮请求
        pass


def sync_lora_for_turn(view) -> list[str]:
    """回合开始前同步运行中实例的 LoRA 缩放（HTTP API / CLI 共用）。

    失败抛 ``RuntimeError_``（可见地拒绝本回合）；已启用但实例尚未加载的适配器
    不阻塞本回合，其提示写入面板日志，需应用并重启后才会生效。
    """
    from core import lora_runtime

    try:
        result = lora_runtime.sync_for_turn(view)
    except lora_runtime.LoraSyncError as exc:
        raise RuntimeError_(str(exc)) from exc
    messages = [str(msg) for msg in (result.get("messages") or []) if str(msg).strip()]
    for message in messages:
        _log_quiet("LoRA 缩放同步：" + message)
    return messages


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
        vision = runtime_vision(resolved)
        _, actual_ctx = runtime_props(resolved)
        return replace(resolved, vision=vision, actual_ctx=actual_ctx,
                       ctx_source="props" if actual_ctx else "card")
    except Exception:  # noqa: BLE001 - 能力探测失败时 fail-closed（vision=False）
        return resolved


def _runtime_props(view: SessionView) -> Mapping[str, Any]:
    """取当前卡实际实例的 `/props`；读不到返回空 dict。"""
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
                    return {}
        except Exception:  # noqa: BLE001 - 读不到池配置时不凭池猜测
            return {}
        if not port:
            port = urlparse(server_base_for(view)).port
        if not port:
            return {}
        data = llama_props.props(int(port))
        return data if isinstance(data, Mapping) else {}
    except Exception:  # noqa: BLE001
        return {}


def runtime_props(view: SessionView) -> tuple[bool, int]:
    """返回 (实际视觉能力, 实际 n_ctx)；读不到或非法字段时 fail-closed。"""
    props = _runtime_props(view)
    if not props:
        return False, 0
    vision = False
    try:
        modalities = props.get("modalities") if isinstance(props, dict) else None
        vision = isinstance(modalities, Mapping) and bool(modalities.get("vision"))
        caps = props.get("chat_template_caps") if isinstance(props, dict) else None
        if isinstance(caps, Mapping) and caps.get("supports_tools") is False:
            vision = False
    except Exception:  # noqa: BLE001
        vision = False
    actual = 0
    try:
        dgs = props.get("default_generation_settings")
        raw = (dgs or {}).get("n_ctx") if isinstance(dgs, Mapping) else None
        if raw in (None, ""):
            raw = props.get("n_ctx") or props.get("context_size") or 0
        actual = int(raw or 0)
    except (TypeError, ValueError):
        actual = 0
    return vision, max(0, actual)


def runtime_vision(view: SessionView) -> bool:
    """当前实际服务的模型实例是否具备视觉输入能力（兼容旧调用）。"""
    return bool(runtime_props(view)[0])


# ---------------------------------------------------------------- prompt


def prompt_input_for(view: SessionView, lang: str = "zh") -> PromptInput:
    """会话设置 + 模型卡提示词 → `PromptInput`（不注入目录清单）。"""
    settings, model_prompt = _settings_and_prompt(view)
    return PromptInput(
        lang=str(lang or "zh"),
        model_prompt=model_prompt,
        user_system=str(settings.get("system") or ""),
        perm=view.perm,
        workspace_folder=view.workspace_folder,
        workspace_note=view.workspace_note,
        sys_override=bool(settings.get("sysOverride")),
        sys_override_text=str(settings.get("sysOverrideText") or ""),
    )


def skill_block_for(view: SessionView, values: Mapping[str, Any] | None = None) -> str:
    """按模型卡保存的 skills_enabled 组装本轮技能段（独立于 build_system）。

    无启用技能返回空串；技能缺失/不可读/清单损坏抛 `RuntimeError_`，让回合在
    准备阶段可见地失败，而不是静默当作没启用。技能不改变工具/权限/信任。
    """
    from config import parse_conf
    from core import skill_store

    try:
        conf = values if values is not None else parse_conf()
        ids = skill_store.card_selection(conf, getattr(view, "role", "") or "base")["ids"]
        if not ids:
            return ""
        return skill_store.build_skill_block(ids)
    except skill_store.SkillError as exc:
        raise RuntimeError_("技能加载失败：" + str(exc)) from exc
    except OSError as exc:
        raise RuntimeError_("技能读取失败：" + str(exc)) from exc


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


# ---------------------------------------------------------------- 请求


def tools_schema(view: SessionView, lang: str = "zh", level: str = "", *,
                 interactive: bool = True):
    """按**有效档位**取工具 schema（不是 CLI/API 的上限）。

    `lang` 只决定工具描述用中文还是英文——目录本身仍然只有服务端那一份。
    `level` 可传 executor.cap（无头时更低）；默认用会话的有效档位。
    工具清单还要经过 `view.tool_names`：它已按当前权限上限与卡级工具档位筛过
    （`[web] enabled` 与卡段 web 字段仅为兼容保留，不再决定工具可见性）；
    `tools_for()` 自己并不知道这些。
    """
    level = str(level or view.effective_perm or "off").strip().lower()
    if level == "off":
        return None
    try:
        import tools as local_tools

        schema = local_tools.tools_for(level, lang) or []
        try:
            from core import source_runtime
            schema = list(schema) + source_runtime.openai_tools(lang=lang, level=level)
        except Exception:  # noqa: BLE001 - 动态来源读取失败不影响内置工具
            pass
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
        return orchestration_tools.with_internal_tools(view, schema or None, lang)
    except Exception:  # noqa: BLE001 - 取不到就不带工具，而不是崩
        return None


def ctx_limit(view: SessionView) -> int:
    """当前实际 n_ctx 优先，读不到再用卡片 ctx；都没有返回 0。"""
    actual = int(getattr(view, "actual_ctx", 0) or 0)
    if actual > 0:
        return actual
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


def thinking_off_from_card(card: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """摘要请求用的「强制关闭思考」kwargs；只对模板确实支持关闭的卡生效。

    复用 `kwargs_from_card` 的能力门控：纯 reasoning_effort 模板传 off 会让
    llama-server 500，所以这类卡返回 None；无思考变量的模板同样不传。
    """
    data = dict(card or {})
    data["thinking"] = "off"
    # 摘要要的是「关思考」这一件事：即使模板的多档列表没列 off，只要卡片明确
    # 给了 thinking_off_kwarg（双变量模板的 enable_thinking=false）就允许尝试；
    # 纯 reasoning_effort 模板没有布尔关闭变量，kwargs_from_card 仍会返回 None。
    levels = data.get("thinking_levels")
    if isinstance(levels, (list, tuple)) and levels and "off" not in levels:
        data["thinking_levels"] = list(levels) + ["off"]
    try:
        return kwargs_from_card(data)
    except Exception:  # noqa: BLE001 - 摘要不该因卡片元数据异常而失败
        return None


def thinking_off_kwargs(view: SessionView) -> dict[str, Any] | None:
    """按会话所在这张卡的 chat template 能力推导摘要用的关思考参数。"""
    try:
        from config import parse_conf
        from modelcards import build_models

        card = build_models(parse_conf()).get(view.role) or {}
    except Exception:  # noqa: BLE001
        return None
    return thinking_off_from_card(card)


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
        context_archive_enabled=bool(chat_cfg().get("context_archive", True)),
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
