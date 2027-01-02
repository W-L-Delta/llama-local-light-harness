# -*- coding: utf-8 -*-
"""编排策略的内部工具 schema：只随策略下发，不计入能力工具目录。"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from agent.orchestration_state import normalize_strategy

UPDATE_PLAN = "update_plan"
SPAWN_AGENT = "spawn_agent"
INTERNAL_TOOL_NAMES = frozenset({UPDATE_PLAN, SPAWN_AGENT})


def _update_plan_schema() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": UPDATE_PLAN,
            "description": (
                "Update the current plan. Use action=complete/fail for the running step "
                "with evidence, or action=replan with a new goal and steps. "
                "Internal tool available only under the plan_execute strategy."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["complete", "fail", "replan"]},
                    "step_id": {"type": "string"},
                    "evidence": {"type": "string"},
                    "error": {"type": "string"},
                    "goal": {"type": "string"},
                    "steps": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "acceptance": {"type": "string"},
                                "tools": {"type": "array",
                                          "items": {"type": "string"}},
                            },
                            "required": ["title"],
                        },
                    },
                },
                "required": ["action"],
            },
        },
    }


def _spawn_agent_schema() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": SPAWN_AGENT,
            "description": (
                "Dispatch one serial, read-only worker for a bounded subtask. "
                "tools must be a strict subset of the parent capability tools and "
                "must stay inside the worker read-only allowlist. Workers cannot "
                "dispatch further agents. Their summary is returned as the tool result. "
                "Internal tool available only under the manager_worker strategy."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "Self-contained subtask"},
                    "tools": {"type": "array", "items": {"type": "string"}},
                    "role": {"type": "string"},
                    "max_rounds": {"type": "integer", "minimum": 1, "maximum": 6},
                },
                "required": ["task", "tools"],
            },
        },
    }


def internal_tool_schema(name: str) -> dict[str, Any] | None:
    """按名称返回内部工具 schema 的深拷贝；未知名称返回 None。"""
    import copy

    source = {UPDATE_PLAN: _update_plan_schema,
              SPAWN_AGENT: _spawn_agent_schema}.get(str(name or ""))
    return copy.deepcopy(source()) if source is not None else None


def names_for_strategy(strategy: str) -> tuple[str, ...]:
    value = normalize_strategy(strategy)
    if value == "plan_execute":
        return (UPDATE_PLAN,)
    if value == "manager_worker":
        return (SPAWN_AGENT,)
    return ()


def with_internal_tools(view: Any, schema: Sequence[Mapping[str, Any]] | None,
                        lang: str = "zh") -> list[dict[str, Any]] | None:
    """把当前策略允许的内部工具追加到真实下发的 tools schema。

    没有能力工具（off/空工具面）时不追加：内部工具不能单独绕开权限档位。
    """
    if not schema:
        return None
    out = [dict(item) for item in schema]
    existing = {
        str((item.get("function") or {}).get("name") or "")
        for item in out if isinstance(item, Mapping)
    }
    for name in names_for_strategy(getattr(view, "orchestration", "linear")):
        if name in existing:
            continue
        item = internal_tool_schema(name)
        if item is not None:
            out.append(item)
    return out or None
