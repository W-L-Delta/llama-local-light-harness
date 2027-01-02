# -*- coding: utf-8 -*-
"""计划阶段的提示词、JSON 解析与安全降级（单次调用，不循环重试）。"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

from agent.orchestration_model import last_operator_text
from agent.orchestration_state import Plan
from agent.prompt import is_en_lang

MAX_STEPS = 12
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _system_prompt(en: bool, names: list[str]) -> str:
    available = ", ".join(names) if names else "（无）" if not en else "(none)"
    if en:
        return (
            "You are the planning stage. Reply with one JSON object only, without "
            "Markdown fences or commentary. Shape: "
            '{"goal":"...","steps":[{"title":"...","acceptance":"...",'
            '"tools":["tool_name"]}]}. Give 1 to 12 steps, each with a non-empty '
            "title and acceptance criteria. Choose tools only from this list: "
            + available + ". Do not call tools or perform the task; only plan it."
        )
    return (
        "你是计划阶段。只输出一个 JSON 对象，不要输出 Markdown 围栏或额外说明。"
        '结构：{"goal":"...","steps":[{"title":"...","acceptance":"...",'
        '"tools":["工具名"]}]}。步骤 1 到 12 个，每步 title 与验收条件非空；'
        "tools 只能从以下清单选择：" + available + "。不要调用工具，也不要执行任务，"
        "只生成可核验的计划。"
    )


def planning_messages(t: Any, *, tool_names: Iterable[str], max_replans: int) -> list[dict[str, str]]:
    names = sorted({str(x) for x in tool_names if str(x or "").strip()})
    en = is_en_lang(getattr(t, "lang", "zh"))
    request = last_operator_text(t) or "（缺少任务文本）"
    summary = str(getattr(t, "summary", "") or "").strip()
    horizon = ("最多允许重规划 %d 次。" % max_replans) if not en else (
        "At most %d replans are allowed." % max_replans)
    context = ("对话摘要：\n" + summary + "\n\n") if summary and not en else (
        "Conversation summary:\n" + summary + "\n\n" if summary else "")
    task = ("操作者请求：\n" + request) if not en else ("Operator request:\n" + request)
    return [
        {"role": "system", "content": _system_prompt(en, names) + "\n" + horizon},
        {"role": "user", "content": context + task},
    ]


def _loads_object(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    candidates = [raw]
    for match in _FENCE.finditer(raw):
        candidates.append(match.group(1).strip())
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        candidates.append(raw[start:end + 1])
    for item in candidates:
        try:
            value = json.loads(item)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("计划输出不是合法 JSON 对象")


def normalize_steps(raw_steps: Any, *, allowed_tools: Iterable[str]) -> list[dict[str, Any]]:
    """把模型给的步骤列表规整为 PlanStep 可接受的对象；工具只保留当前允许集。"""
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("计划缺少非空 steps")
    allowed = {str(x) for x in allowed_tools}
    steps: list[dict[str, Any]] = []
    for index, item in enumerate(raw_steps[:MAX_STEPS], 1):
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            raise ValueError("计划步骤必须是对象")
        title = str(item.get("title") or "").strip()
        if not title:
            raise ValueError("计划步骤缺少 title")
        tools = item.get("tools") if isinstance(item.get("tools"), list) else []
        kept = [str(name) for name in tools if str(name) in allowed]
        steps.append({
            "id": "s%d" % index,
            "title": title[:500],
            "acceptance": str(item.get("acceptance")
                               or item.get("acceptance_criteria") or "").strip()[:1000],
            "tools": list(dict.fromkeys(kept)),
        })
    if not steps:
        raise ValueError("计划没有可用步骤")
    return steps


def parse_plan(answer: str, *, allowed_tools: Iterable[str],
               max_replans: int = 2) -> Plan:
    """解析并校验计划 JSON；失败抛 ValueError，由调用方降级线性且只调用一次。"""
    data = _loads_object(answer)
    goal = str(data.get("goal") or "").strip()
    if not goal:
        raise ValueError("计划缺少 goal")
    steps = normalize_steps(data.get("steps"), allowed_tools=allowed_tools)
    return Plan.new(goal[:2000], steps, max_replans=max_replans)


def event_steps(plan: Plan) -> tuple[dict[str, Any], ...]:
    return tuple(step.to_dict() for step in plan.steps)
