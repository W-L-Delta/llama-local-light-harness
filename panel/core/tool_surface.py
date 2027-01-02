# -*- coding: utf-8 -*-
"""五维工具面解析（系统重构设计 §2–§6）的纯函数骨架。

本模块只回答“这张卡在当前会话权限下，模型能看到哪些工具名”：不读写配置、
不启动服务、不改变现有运行时。卡片五维的稳定 ID：

- source：``tlh`` / ``mcp``（单选、取代关系）；
- mode：TLH 用途包 ``standard`` / ``office`` / ``code`` / ``custom``；
- tier：能力档 ``tier1`` / ``tier2`` / ``tier3``（自定义模式不参与过滤）；
- trust：``t1``–``t4`` / ``custom``；只影响询问次数，不参与可见性；
- permission：卡片权限上限 ``off`` / ``read`` / ``write`` / ``full``。

会话权限独立传入，``effective_perm = min(card.permission, session_permission)``；
缺省或非法的权限按 ``off`` 处理（fail-closed）。未知来源、未知用途包、非自定义
模式缺少有效能力档、缺少有效信任档时抛 ``SurfaceError``，由调用方拒绝或显式回退。

卡片映射键：``source`` / ``mode`` / ``tier`` / ``trust`` / ``permission``；
TLH 自定义模式的勾选名单位于 ``custom_tools``，MCP 勾选名单位于 ``mcp_tools``
（序列或逗号分隔字符串均可）。``source`` 缺省 ``tlh``，``mode`` 缺省
``standard``；能力档与信任档必须显式给出有效值（推荐值由卡片创建流程计算）。
TLH 标准/办公/代码模式若要把自定义工具加入工具面，必须写入卡片级
``extra_custom_tools`` 显式名单，且该工具的 ``tags`` 需声明支持当前模式与能力档；
缺省为空，不会自动注入。

工具记录是普通映射：

- ``name``：工具名（必填）；
- ``source``：``tlh`` / ``mcp``，缺省 ``tlh``；其它来源不进入当前工具面；
- ``level``：read / write / full；缺省或非法时不可见；
- ``tags``：``{mode: min_tier}``，min_tier 为 1..3；MCP 工具与全局 meta 工具不需要；
- ``meta``：全局 meta 工具（当前只有 ``recall_context``）：所有 TLH 模式附带，
  不受用途包/能力档/自定义勾选限制，仍受有效权限约束，且排在普通工具之后。

MCP 记录由来源适配器把 ``level`` 设为 ``max(server 档案, 工具更严格标注)``；
``mcp_tool_level()`` 提供同一下限规则，避免适配器各自实现。输出顺序按目录中
首次出现的可见记录排列，重名只保留一条。CLI / 运行时尚未接入。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

SOURCE_TLH = "tlh"
SOURCE_MCP = "mcp"
SOURCES = (SOURCE_TLH, SOURCE_MCP)

MODE_STANDARD = "standard"
MODE_OFFICE = "office"
MODE_CODE = "code"
MODE_CUSTOM = "custom"
BUILTIN_MODES = (MODE_STANDARD, MODE_OFFICE, MODE_CODE)
MODES = BUILTIN_MODES + (MODE_CUSTOM,)

TIER_IDS = ("tier1", "tier2", "tier3")
TIER_RANK = {"tier1": 1, "tier2": 2, "tier3": 3}

TRUST_IDS = ("t1", "t2", "t3", "t4", "custom")

PERM_RANK = {"off": 0, "read": 1, "write": 2, "full": 3}
TOOL_LEVELS = ("read", "write", "full")


class SurfaceError(ValueError):
    """卡片维度或目录形状不合法；调用方应拒绝，不猜测。"""


@dataclass(frozen=True)
class ToolSurface:
    """一次解析的结果；``tool_names`` 含全局 meta 工具，``meta_names`` 是其中子集。"""

    source: str
    mode: str
    tier: str
    trust: str
    card_permission: str
    session_permission: str
    effective_perm: str
    tool_names: tuple[str, ...]
    meta_names: tuple[str, ...] = ()


def _text(raw: Any) -> str:
    return str(raw or "").strip().lower()


def normalize_permission(raw: Any, default: str = "off") -> str:
    """归一权限档位：空值用 default，非法值按 off（fail-closed）。"""
    text = _text(raw)
    if not text:
        return default
    return text if text in PERM_RANK else "off"


def effective_permission(card_permission: Any, session_permission: Any) -> str:
    """有效权限 = min(卡片权限上限, 会话权限)；缺省/非法按 off。"""
    card = normalize_permission(card_permission, "off")
    session = normalize_permission(session_permission, "off")
    return card if PERM_RANK[card] <= PERM_RANK[session] else session


def mcp_tool_level(server_profile: Any, tool_level: Any = None) -> str:
    """MCP 工具所需权限 = max(server 执行档案, 工具更严格标注)。

    server 档案只接受 read / write / full；缺省或非法（含 off）返回 off，表示该
    server 的工具不可见。tool_level 为空表示没有额外标注；非空则必须也是
    read / write / full，否则 fail-closed 返回 off。远端 MCP 由适配器传 full。
    """
    server = _text(server_profile)
    if server not in TOOL_LEVELS:
        return "off"
    annotation = _text(tool_level)
    if not annotation:
        return server
    if annotation not in TOOL_LEVELS:
        return "off"
    return server if PERM_RANK[server] >= PERM_RANK[annotation] else annotation


def _names(raw: Any) -> frozenset[str]:
    """卡片勾选名单：接受逗号分隔字符串或序列，只用于成员判断。"""
    if isinstance(raw, str):
        parts: Iterable[Any] = raw.split(",")
    elif isinstance(raw, (list, tuple, set, frozenset)):
        parts = raw
    else:
        return frozenset()
    return frozenset(str(p).strip() for p in parts if str(p or "").strip())


def _tag_min_tier(raw: Any) -> int:
    """标签里的最低档位（1..3）；布尔、非法值、越界值都当无标签。"""
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and raw.strip().isdigit():
        value = int(raw.strip())
    else:
        return 0
    return value if value in TIER_RANK.values() else 0


def _tags_allow(tags: Any, mode: str, card_tier_rank: int) -> bool:
    if not isinstance(tags, Mapping):
        return False
    rank = _tag_min_tier(tags.get(mode))
    return 0 < rank <= card_tier_rank


def _card_dimensions(card: Any) -> tuple[
        str, str, str, str, str, frozenset[str], frozenset[str]]:
    if not isinstance(card, Mapping):
        raise SurfaceError("卡片维度必须是映射")
    source = _text(card.get("source")) or SOURCE_TLH
    if source not in SOURCES:
        raise SurfaceError(f"未知来源：{source}")
    permission = normalize_permission(card.get("permission"), "off")
    trust = _text(card.get("trust"))
    if trust not in TRUST_IDS:
        raise SurfaceError(f"缺少有效的信任档：{trust or '空'}")

    mode = ""
    tier = ""
    selected: frozenset[str] = frozenset()
    extra: frozenset[str] = frozenset()
    if source == SOURCE_TLH:
        mode = _text(card.get("mode")) or MODE_STANDARD
        if mode not in MODES:
            raise SurfaceError(f"未知用途包：{mode}")
        extra = _names(card.get("extra_custom_tools"))
        if mode == MODE_CUSTOM:
            selected = _names(card.get("custom_tools"))
            raw_tier = _text(card.get("tier"))
            # 自定义模式的能力档只是参考标签；非法/缺失不参与过滤。
            tier = raw_tier if raw_tier in TIER_RANK else ""
        else:
            tier = _text(card.get("tier"))
            if tier not in TIER_RANK:
                raise SurfaceError(f"缺少有效的能力档：{tier or '空'}")
    else:
        # MCP 是整张卡替代 TLH：TLH 用途包/能力档不参与，勾选来自 MCP 工具清单。
        selected = _names(card.get("mcp_tools"))
    return source, mode, tier, trust, permission, selected, extra


def resolve_tool_surface(
    card: Mapping[str, Any],
    session_permission: Any,
    tools: Iterable[Mapping[str, Any]],
) -> ToolSurface:
    """按键裁剪出模型可见的工具面。

    TLH 标准/办公/代码：工具可见 ⇔ 来源是 TLH、带该模式标签且标签最低档不超过
    卡片能力档、工具所需权限不超过 effective_perm。TLH 自定义：勾选名单 + 有效权限
    （能力档不参与）。MCP：来源为 MCP、在 ``mcp_tools`` 勾选名单内、权限足够
    （勾选默认空）。信任档只校验并回显，不影响可见性。
    """
    source, mode, tier, trust, card_perm, selected, extra = _card_dimensions(card)
    session_perm = normalize_permission(session_permission, "off")
    effective = card_perm if PERM_RANK[card_perm] <= PERM_RANK[session_perm] else session_perm
    limit = PERM_RANK[effective]
    tier_rank = TIER_RANK.get(tier, 0)

    regular: list[str] = []
    meta: list[str] = []
    seen: set[str] = set()
    for record in tools or ():
        if not isinstance(record, Mapping):
            continue
        name = str(record.get("name") or "").strip()
        if not name or name in seen:
            continue
        rec_source = _text(record.get("source")) or SOURCE_TLH
        if rec_source != source:
            continue
        level = _text(record.get("level"))
        if level not in TOOL_LEVELS or PERM_RANK[level] > limit:
            continue
        if source == SOURCE_TLH and bool(record.get("meta")):
            meta.append(name)
            seen.add(name)
            continue
        if source == SOURCE_TLH:
            if mode == MODE_CUSTOM:
                if name not in selected:
                    continue
            elif str(record.get("origin") or "") == "user":
                # 自定义工具默认只在自定义模式显式勾选；标准/办公/代码模式还须
                # 卡片级 extra_custom_tools 显式列出，且标签声明支持当前模式与档位。
                if name not in extra or not _tags_allow(record.get("tags"), mode, tier_rank):
                    continue
            elif not _tags_allow(record.get("tags"), mode, tier_rank):
                continue
        elif name not in selected:
            continue
        regular.append(name)
        seen.add(name)

    return ToolSurface(
        source=source,
        mode=mode,
        tier=tier,
        trust=trust,
        card_permission=card_perm,
        session_permission=session_perm,
        effective_perm=effective,
        tool_names=tuple(regular + meta),
        meta_names=tuple(meta),
    )
