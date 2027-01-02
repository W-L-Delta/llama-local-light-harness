# -*- coding: utf-8 -*-
"""会话视图：把"这次调用用哪个权限 / 哪个工作区 / 哪张卡"从**服务端状态**推导出来。

这是 C 方案的安全核心（设计文档 §5.4、§8）：浏览器现在把
`level` / `workspace` / `role` 直接塞进 `/api/tools/exec` 的请求体，服务端只做上限校验
（`ctl.py:99-137`）。迁移后这些字段一律由本模块从会话文件 + 配置推导，
agent 层**不接受**调用方传入的权威字段。

推导规则逐条对齐前端（`web/assets/chat/tools-policy.js`），保证新旧路径同权：

- `perm_raw`      = `conv.perm || [tools] level || "off"`                 （`convPerm()` :156）
- `card_ceiling`  = `card.tools_level || [tools] level || "off"`          （`cardCeiling()` :165）
- `effective_perm`= `min(perm_raw, card_ceiling)`                           （`effectivePerm()` :176）
- `workspace`     = `workspaces[].folder || [tools] workspace`            （`sandboxRoot()` :60）
- 工具清单         = 交给 `core.tool_surface` 五维解析：新卡读 `card.tool_dims`；
                     旧卡经 `core.tool_card` 保真映射为 TLH 自定义勾选
                     `card.tools_allowed`（缺字段时取目录全部名字），结果与旧逻辑逐名等价
- `tool_limits`   = 卡上的每工具每回合免询问次数（0=每次都问；上限 999）
- `max_rounds`    = 卡段的 `max_rounds`（缺省取模型卡按 E 推荐的值，夹到 1..999）

与前端的一处**有意差异**：`role` 必须解析成功，否则 `SessionView` 直接判为不可用。
前端在 `roleOfAlias()` 找不到时会给空串，后端 `ctl.py:104` 的 `if role and role in all_roles`
于是**跳过整段卡上限检查**（fail-open）。这条在无头路径上不能留。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from agent.orchestration_state import normalize_strategy
from core import workspaceroots as wsr
from core.helpers import max_tokens_cap
from core.tool_card import resolve_card_surface
from core.tool_surface import SurfaceError
from tools_catalog import DEFAULT_META_TOOL_LIMITS

PERM_RANK = {"off": 0, "read": 1, "write": 2, "full": 3}
DEFAULT_ROUNDS = 24
MIN_ROUNDS = 1
MAX_ROUNDS = 999
DEFAULT_MAX_TOKENS = 4096


class ViewError(ValueError):
    """会话/模型卡无法确定（会话不存在、别名不认识等）——调用方应当拒绝执行。"""


@dataclass(frozen=True)
class SessionView:
    """一次工具轮次的权威参数。字段全部来自服务端状态。"""

    conv: str
    perm: str            # 原始档位（conv.perm || [tools] level）
    effective_perm: str  # 夹过卡上限后的档位（本机全局上限已删除）
    workspace: str
    workspace_note: str
    role: str            # 模型卡槽位（base / aux / ...）
    alias: str           # 该槽位的模型别名（会话里存的是它）
    max_tokens: int
    tool_names: tuple[str, ...]      # 该档位下**可用**的工具
    all_tools: tuple[str, ...] = ()  # 目录里的全部工具（区分"未知工具"与"权限不足"）
    trust_level: str = "t2"          # 卡上的信任等级（t1–t4/custom），用于提醒与并发档位
    trust_base: str = ""             # custom 的基准档位；缺失/非法时并发按关闭处理
    trust_ask: str = "quota"         # 新策略按免询问次数；旧字段只保留签名兼容
    workspace_folder: str = ""       # 工作区本级目录（build_system 判断"有没有工作区"用它）
    tool_levels: Mapping[str, str] = field(default_factory=dict)  # 工具名 → 它需要的档位
    # 每工具每轮调用上限（0=每次都问，-1=不限）；缺项按 0 处理（fail-closed）
    tool_limits: Mapping[str, int] = field(default_factory=dict)
    max_rounds: int = 24
    tools_sig: str = ""              # 会话上次请求的权限/工具签名（conv.toolsSig；W8）
    tools_notice: str = ""           # 持久化的工具权限更新说明（conv.toolsNotice；每次请求都带给模型）
    vision: bool = False             # 实际服务的模型实例是否报 modalities.vision（运行时叠加，不是静态卡配置）
    perm_ceiling: str = "off"        # 这张模型卡的工具档位上限（会话权限可设置的最大值）
    tool_parallel: Mapping[str, str] = field(default_factory=dict)  # 工具名 → 并发属性
    ctx: int = 0                     # 卡片上下文窗口（回合 token 预算默认值用）
    actual_ctx: int = 0              # 运行时 /props 的实际 n_ctx（0=未探测到，回落 ctx）
    ctx_source: str = "card"         # props / card / estimate
    tools_tier: str = "tier3"        # 卡片能力档（回合预算默认值用）
    budget_max_active_ms: int = 0    # 卡段 max_active_ms 覆盖（0 = 用 tier 默认）
    budget_max_total_tokens: int = 0  # 卡段 max_total_tokens 覆盖（0 = 用 ctx×tier）
    orchestration: str = "linear"     # linear / plan_execute / manager_worker
    context_ledger: Any = None        # 本轮复用的 ContextLedger（摘要先记账，loop 不重置）


def _rank(perm: str) -> int:
    return PERM_RANK.get(str(perm or "").strip().lower(), 0)


def _perm_or(raw: Any, fallback: str) -> str:
    """归一化一个权限档位：空值用 fallback，非法非空值一律按 off（fail-closed）。"""
    text = str(raw or "").strip().lower()
    if not text:
        return fallback
    return text if text in PERM_RANK else "off"


def _clamp_perm(mine: str, ceiling: str) -> str:
    return mine if _rank(mine) <= _rank(ceiling) else ceiling


def clamp_rounds(raw: Any) -> int:
    """回合上限：1..999，默认 24。**不接受 -1**（那是安全边界的最后一层）。"""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_ROUNDS
    return max(MIN_ROUNDS, min(MAX_ROUNDS, value))


def resolve(
    conv_id: str,
    *,
    index: Mapping[str, Any] | None = None,
    tools: Mapping[str, Any] | None = None,
    models: Mapping[str, Any] | None = None,
    active: str = "",
) -> SessionView:
    """从服务端状态推出 `SessionView`；拿不准就抛 `ViewError`（fail-closed）。

    四个可选参数只为测试注入：默认分别读会话索引、`[tools]` 状态、模型卡表、
    `[models] active`（当前激活的卡，用于老会话没记 model 时的回落）。
    """
    conv_key = str(conv_id or "").strip()
    if not conv_key:
        raise ViewError("缺少会话 id，无法确定权限与工作区")

    if index is None or tools is None or models is None or not active:
        index, tools, models, active = _load_state(index, tools, models, active)

    found = _find_conv(index, conv_key)
    if found is None:
        raise ViewError(f"会话不存在：{conv_key}")
    workspace_folder, conv_meta, ws_meta = found

    tool_state = dict(tools or {})
    global_level = _perm_or(tool_state.get("level"), "off")
    perm_raw = _perm_or(conv_meta.get("perm"), global_level)

    # 会话里记的模型优先。记了但找不到 → 拒绝（显式错误不该被静默改写成别的卡，
    # 那等于用错卡的工具上限）。没记 → 回落到控制台激活的卡（旧前端把模型存在全局，
    # 老会话本来就没有 model 字段，这是正常状态而不是错误）。
    role, alias, card = _resolve_card(conv_key, conv_meta, models or {}, active)
    card_ceiling = _perm_or(card.get("tools_level"), global_level)
    effective = _clamp_perm(perm_raw, card_ceiling)

    workspace = str(workspace_folder or tool_state.get("workspace") or "")
    # 独立白名单：即使索引被其它写入路径改成任意目录，执行面也只认允许的工作区。
    if workspace_folder and not _workspace_allowed(
            workspace_folder, index, tool_state, bool((ws_meta or {}).get("legacy"))):
        raise ViewError(
            f"会话 {conv_key} 的工作区不在允许范围内（{workspace_folder}）；"
            "请重新选择当前总工作区/默认工作区内的目录，或把旧路径工作区迁入当前总工作区"
        )
    catalog = tool_state.get("tools") or []
    try:
        surface = resolve_card_surface(card, catalog, perm_raw, permission=card_ceiling)
    except SurfaceError as exc:
        raise ViewError(f"模型卡工具维度不合法：{exc}") from exc
    names = tuple(surface.tool_names)
    all_names = tuple(str(t.get("name") or "") for t in catalog if isinstance(t, dict) and t.get("name"))
    limits = {str(k): int(v) for k, v in (card.get("trust_limits") or {}).items()}
    # 旧卡没有记录 meta 工具限额：缺省补 12（显式 0 / -1 保留）；不这样会按 0 每次强制审批。
    for meta_name, default_limit in DEFAULT_META_TOOL_LIMITS.items():
        limits.setdefault(meta_name, int(default_limit))

    return SessionView(
        conv=conv_key,
        perm=perm_raw,
        effective_perm=effective,
        workspace=workspace,
        workspace_note=str(tool_state.get("workspace_note") or ""),
        role=role,
        alias=alias,
        tool_limits=limits,
        max_rounds=clamp_rounds(card.get("max_rounds")),
        max_tokens=min(
            _int_or(card.get("max_tokens"), DEFAULT_MAX_TOKENS),
            max_tokens_cap(card.get("ctx"), card.get("parallel")),
        ),
        tool_names=names,
        all_tools=all_names,
        trust_level=str(card.get("trust") or "t2"),
        trust_base=str(card.get("trust_base") or ""),
        trust_ask="quota",
        tool_levels={str(t.get("name")): str(t.get("level") or "off") for t in catalog if isinstance(t, dict) and t.get("name")},
        workspace_folder=str(workspace_folder or ""),
        tools_sig=str(conv_meta.get("toolsSig") or ""),
        tools_notice=str(conv_meta.get("toolsNotice") or ""),
        perm_ceiling=card_ceiling,
        tool_parallel={str(t.get("name")): str(t.get("parallel") or "serial")
                       for t in catalog if isinstance(t, dict) and t.get("name")},
        ctx=_int_or(card.get("ctx"), 0),
        tools_tier=str(card.get("tools_tier") or "tier3"),
        budget_max_active_ms=_int_or(card.get("budget_max_active_ms"), 0),
        budget_max_total_tokens=_int_or(card.get("budget_max_total_tokens"), 0),
        orchestration=normalize_strategy(card.get("orchestration")),
    )


def _resolve_card(conv_key: str, conv_meta: Mapping[str, Any],
                  models: Mapping[str, Any], active: str) -> tuple[str, str, dict[str, Any]]:
    """会话记录的模型 → (槽位, 别名, 卡信息)；拿不准抛 ViewError。"""
    recorded = str(conv_meta.get("model") or "").strip()
    if recorded:
        role, card = _role_for_alias(models, recorded)
        # 规范化成卡上的别名：会话里可能存的是槽位名（如 qwen36），
        # 但发给 llama-server 的 `model` 必须是别名（qwen3.6），否则会 400。
        alias = str(card.get("alias") or recorded) if role else recorded
        if not role:
            raise ViewError(
                f"会话 {conv_key} 记录的模型 {recorded} 不在当前配置里；"
                "在聊天页重新选一次模型，或改回那张卡的别名后再发消息"
            )
        return role, alias, card
    role, card = _default_card(models, active)
    if not role:
        raise ViewError(f"会话 {conv_key} 没记录模型，配置里也没有可用的模型卡；"
                        "先在控制台选一张卡再发消息")
    return role, str(card.get("alias") or role or ""), card


def _load_card_state(tools, models, active):  # noqa: ANN001 - 内部辅助
    from config import parse_conf  # 延迟 import：只有真跑时才碰配置
    from core import panelsess

    values = parse_conf()
    if tools is None:
        tools = panelsess.tools_state()
    if models is None:
        from modelcards import build_models
        models = build_models(values)
    if not active:
        from config import cfg_get
        try:
            active = str(cfg_get(values, "models", "active", "base") or "base")
        except Exception:  # noqa: BLE001 - 配置读不出来就用 base
            active = "base"
    return tools, models, active


def _load_state(index, tools, models, active=""):  # noqa: ANN001 - 内部辅助
    from core import panelsess

    if index is None:
        index = panelsess.load_index() or {}
    tools, models, active = _load_card_state(tools, models, active)
    return index, tools, models, active


def ceiling_for_model(model: str = "", *, tools=None, models=None, active="") -> str:
    """给定会话记录的模型别名，推出这张卡的工具档位上限（缺省回落活动卡/全局档位）。"""
    tools, models, active = _load_card_state(tools, models, active)
    tool_state = dict(tools or {})
    global_level = _perm_or(tool_state.get("level"), "off")
    _role, _alias, card = _resolve_card("", {"model": str(model or "").strip()},
                                        models or {}, active)
    return _perm_or(card.get("tools_level"), global_level)


def perm_ceiling(conv_id: str, *, index=None, tools=None, models=None, active="") -> str:
    """会话所在模型卡的工具档位上限；会话或模型卡无法确定时抛 ViewError。"""
    conv_key = str(conv_id or "").strip()
    if not conv_key:
        raise ViewError("缺少会话 id，无法确定权限与工作区")
    if index is None or tools is None or models is None or not active:
        index, tools, models, active = _load_state(index, tools, models, active)
    found = _find_conv(index, conv_key)
    if found is None:
        raise ViewError(f"会话不存在：{conv_key}")
    tool_state = dict(tools or {})
    global_level = _perm_or(tool_state.get("level"), "off")
    _role, _alias, card = _resolve_card(conv_key, found[1], models or {}, active)
    return _perm_or(card.get("tools_level"), global_level)


def _workspace_allowed(folder: str, index: Mapping[str, Any],
                       tool_state: Mapping[str, Any], legacy: bool) -> bool:
    """工作区白名单：默认工作区、磁盘总工作区、legacy，或无总工作区时的既有目录。"""
    settings = index.get("settings") if isinstance(index.get("settings"), Mapping) else {}
    root = str(settings.get("rootWorkspace") or "").strip()
    default_ws = str(tool_state.get("workspace") or "").strip()
    if legacy or not root:
        return True
    if not wsr.under_any_resolved(folder, (default_ws, root)):
        return False
    # 目录已存在时再核对真实路径：总工作区里的符号链接不能把边界带到外面（短路径写法按解析后比较）。
    if wsr.existing_dir(folder):
        rf = wsr.real_path(folder)
        roots = [wsr.real_path(r) for r in (default_ws, root) if r]
        if rf and not any(r and wsr.is_under(rf, r) for r in roots):
            return False
    return True


def _find_conv(index: Mapping[str, Any], conv_id: str):
    """在索引里按会话 id 找它所属的工作区目录、会话元数据与工作区元数据。"""
    for workspace in index.get("workspaces") or []:
        if not isinstance(workspace, dict):
            continue
        for conv in workspace.get("convs") or []:
            if isinstance(conv, dict) and str(conv.get("id") or "") == conv_id:
                return str(workspace.get("folder") or ""), conv, workspace
    return None


def _card_usable(info: object) -> bool:
    """这张卡有没有可用的模型文件（空槽 / 文件不在磁盘上都跳过）。

    `exists` 缺省当作有模型：单测里的简化卡信息可能只带 path。
    """
    return (isinstance(info, dict) and not info.get("empty")
            and info.get("exists", True) is not False)


def _default_card(models: Mapping[str, Any],
                  active: str = "") -> tuple[str, dict[str, Any]]:
    """会话没记模型时用哪张卡：配置里的激活卡 → base → 第一张**有模型**的卡。

    空槽（例如被清空的 base）不参与选择；一张有模型的卡都没有时才退回旧行为，
    让调用方拿到一张卡去报错（2026-12-13 约定：base 只做空占位槽）。
    """
    if not isinstance(models, Mapping) or not models:
        return "", {}
    order = [str(active or "").strip(), "base"]
    for role in order:
        if role and _card_usable(models.get(role)):
            return role, models[role]
    for role, info in models.items():
        if _card_usable(info):
            return str(role), info
    # 全是空槽：退回原来的「激活卡 → base → 第一张」，只为让上层报清晰的错
    for role in order:
        if role and isinstance(models.get(role), dict):
            return role, models[role]
    for role, info in models.items():
        if isinstance(info, dict):
            return str(role), info
    return "", {}


def _role_for_alias(models: Mapping[str, Any], alias: str) -> tuple[str, dict[str, Any]]:
    """模型别名 → (槽位, 卡信息)。别名就是配置里的 `alias_*`，也可能直接是槽位名。"""
    if not isinstance(models, Mapping):
        return "", {}
    for role, info in models.items():
        if not isinstance(info, dict):
            continue
        if str(info.get("alias") or "") == alias or str(role) == alias:
            return str(role), info
    return "", {}


def _allowed_tools(catalog: Any, effective_perm: str, card: Mapping[str, Any]) -> list[str]:
    """旧签名保留：按有效权限与卡上清单解析工具面（已委托五维解析）。"""
    surface = resolve_card_surface(card, catalog, effective_perm,
                                   permission=effective_perm)
    return list(surface.tool_names)


def _int_or(raw: Any, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default
