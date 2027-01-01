# -*- coding: utf-8 -*-
"""loop 与 ``LoopGuard`` 的接线（设计 §15.1 第一版）。

确定性近似进度信号：
- 成功写类工具（``WRITE_TOOLS``）→ ``changed=True``；
- 结果文本规范化哈希首次在本回合出现 → ``new_information=True``；
- ``POLLING_TOOLS``（watch/read_output）标 polling，有新信息时不计重复；
- ``plan_progress`` 当前恒 False（计划-执行尚未实现）。

软提醒追加到 ``t.perm_note``（进入 system）；硬停止设 ``t.guard_stop=True``，由
loop 在下一轮前 break 进入已有的无工具收尾轮（``_run_final_round``）。
"""
from __future__ import annotations

from typing import Any, Mapping

from core.loop_guard import CallRecord, LoopGuard, canonical_hash, POLLING_TOOLS

WRITE_TOOLS = frozenset({
    "write_file", "edit_file", "apply_patch", "delete_file", "move_file",
    "undo", "template", "download_file",
})

SOFT_NOTE = ("【循环守卫】最近调用重复或连续无进展。请换一种策略、缩小范围，"
             "或直接用已有信息回答；不要继续重复相同调用。")
STOP_NOTE = ("【循环守卫】检测到持续无进展，本轮已停止继续调用工具。"
             "请直接用已有信息总结，或说明还缺什么。")
SOFT_NOTE_EN = ("[Loop guard] Recent calls are repeated or show no progress. "
                "Change strategy, narrow scope, or answer with what you have; "
                "do not repeat the same call.")
STOP_NOTE_EN = ("[Loop guard] No progress detected; tool calls are stopped for this turn. "
                "Summarize with what you have or state what is missing.")


def _ensure(t: Any) -> None:
    if not hasattr(t, "guard") or t.guard is None:
        t.guard = LoopGuard()
    if not hasattr(t, "guard_round") or t.guard_round is None:
        t.guard_round = []
    if not hasattr(t, "guard_results") or t.guard_results is None:
        t.guard_results = set()
    if not hasattr(t, "guard_stop"):
        t.guard_stop = False


def guard_call(t: Any, name: str, args: Mapping[str, Any], outcome: Any) -> None:
    """把一个真实工具结果转成进度信号并追加到本轮的记录列表。"""
    _ensure(t)
    tool = str(name or "")
    output = str(getattr(outcome, "output", "") or "")
    result_hash = canonical_hash(output)
    new_info = result_hash not in t.guard_results
    t.guard_results.add(result_hash)
    changed = bool(getattr(outcome, "ok", False) and tool in WRITE_TOOLS)
    t.guard_round.append(CallRecord(
        tool=tool, args_hash=canonical_hash(dict(args or {})),
        result_hash=result_hash, changed=changed,
        new_information=new_info, plan_progress=False,
        polling=tool in POLLING_TOOLS, success=bool(getattr(outcome, "ok", False)),
    ))


def guard_finish_round(t: Any) -> Any:
    """结束一个工具轮：喂给 LoopGuard，按决策追加提醒/设置硬停止。"""
    _ensure(t)
    records = list(t.guard_round)
    t.guard_round = []
    decision = t.guard.note_round(records)
    if decision.action == "continue":
        return decision
    lang = str(getattr(t, "lang", "zh") or "zh").strip().lower()
    en = lang.startswith("en")
    if decision.action == "remind":
        note = SOFT_NOTE_EN if en else SOFT_NOTE
        t.perm_note = (str(getattr(t, "perm_note", "") or "") + "\n" + note).strip()
    elif decision.action == "stop":
        note = STOP_NOTE_EN if en else STOP_NOTE
        t.perm_note = (str(getattr(t, "perm_note", "") or "") + "\n" + note).strip()
        t.guard_stop = True
    return decision
