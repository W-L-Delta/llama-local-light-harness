# -*- coding: utf-8 -*-
"""loop 与 ``TurnQuotaLedger`` 的接线：调用前预留，按结果核销/释放。

语义（设计 §13.7）：

- 未知工具、不在当前工具面、无视觉却调 ``view_image``：不预留、不消耗配额；
- 配额足够：``admit()`` 返回预留凭证，执行开始后 ``seen()`` 核销；
- 需要审批（pending kind 非 ``ask``）：``seen()`` 释放预留，批准/拒绝都不消耗配额；
- ``ask_user`` 的 pending 是提问本身：``seen()`` 核销，超限后由 loop 传强制失败原因；
- 配额耗尽：``admit()`` 返回强制确认文案（旧提示文案保持），由执行面走审批/失败。

工具已开始后的失败、超时、取消仍算核销；只有执行前取消才由 ``abandon()`` 释放。
"""
from __future__ import annotations

from typing import Any, Mapping

from agent.loop_messages import _limit_of
from core.tool_args import static_arg_error
from core.turn_quota import QuotaReservation, TurnQuotaLedger
from tools_catalog import BY_NAME as TOOL_SCHEMAS

LIMIT_ASK = "本轮 {tool} 已调用 {n} 次（上限 {limit}），继续执行需要你确认"
LIMIT_ASK_ZERO = "本轮 {tool} 每调用一次都需要确认（上限 0）"


class QuotaGate:
    """一次回合的账本门面；由 ``_Turn`` 初始化并随回合丢弃。"""

    def __init__(self, view: Any) -> None:
        self.view = view
        self.ledger = TurnQuotaLedger(getattr(view, "tool_limits", None) or {})
        self._overflow: dict[str, int] = {}

    def args_valid(self, name: str, args: Any) -> bool:
        meta = TOOL_SCHEMAS.get(str(name or ""))
        if not meta:
            return True
        return not static_arg_error(meta.get("params"), args)

    def admit(self, name: str, args: Any = None) -> tuple[str, QuotaReservation | None]:
        """返回 (force_confirm 文案, 预留凭证)。"""
        tool = str(name or "").strip()
        allowed = set(getattr(self.view, "tool_names", ()) or ())
        if not tool or tool not in allowed:
            return "", None
        if tool == "view_image" and not bool(getattr(self.view, "vision", False)):
            return "", None
        if args is not None and not self.args_valid(tool, args):
            return "", None
        reservation = self.ledger.reserve(tool)
        if reservation is not None:
            return "", reservation
        limit = _limit_of(self.view, tool)
        if limit < 0:
            return "", None
        if limit == 0:
            return LIMIT_ASK_ZERO.format(tool=tool), None
        extra = self._overflow.get(tool, 0)
        self._overflow[tool] = extra + 1
        n = limit + extra + 1
        return LIMIT_ASK.format(tool=tool, n=n, limit=limit), None

    def seen(self, outcome: Any, reservation: QuotaReservation | None) -> None:
        """执行面返回后结算：正常/失败/提问核销；等待审批释放。"""
        if reservation is None:
            return
        pending = getattr(outcome, "pending", None)
        if pending:
            kind = str((pending or {}).get("kind") or "") if isinstance(pending, Mapping) else ""
            if kind == "ask":
                reservation.consume()
            else:
                reservation.release()
            return
        reservation.consume()

    def abandon(self, reservation: QuotaReservation | None) -> None:
        """取消/停止打断时释放尚未开始的预留（已核销/已释放幂等）。"""
        if reservation is not None:
            reservation.release()

    def reserve_batch(self, names: list[str]) -> list[QuotaReservation] | None:
        """为整批并发调用原子预留；任一调用需审批/额度不足则释放全部并返回 None。"""
        bookings = self.ledger.book_batch([{"name": str(n or "")} for n in names])
        if any(b.kind != "quota" for b in bookings):
            for b in bookings:
                if b.reservation is not None:
                    b.reservation.release()
            return None
        return [b.reservation for b in bookings]

    def abandon_many(self, reservations: list[QuotaReservation] | None) -> None:
        for reservation in reservations or []:
            self.abandon(reservation)
