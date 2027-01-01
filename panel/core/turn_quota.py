# -*- coding: utf-8 -*-
"""每回合每工具的免询问次数账本（系统重构设计 §13.7）。

纯内存、线程安全、不持久化：一个操作者回合一个 ``TurnQuotaLedger``，回合结束丢弃。
它只负责“预留 / 核销 / 释放”配额，不执行工具、不读配置、不碰审批票据。

语义：

- 配额按工具名分别记录；缺项/未知工具为 0（fail-closed）；``-1`` 表示不限；
- ``book_batch()`` 按原始调用顺序在一个锁内批量结算：静态预检失败（``valid=False``）
  或硬底线审批（``hard_line=True``）不消耗配额；其余调用剩余配额 > 0 时预留 1 次
  （``kind="quota"``），否则标记需审批（``kind="approval"``）；
- 只有真正开始的免询问执行才应 ``consume()`` 核销；执行前取消/停止/预检失败用
  ``release()`` 释放预留；一旦核销（工具已开始），失败/超时/取消都不退还配额；
- 需要审批的调用不消耗配额；批准一次既不返还也不增加配额；
- 预留、核销、释放都带一次性凭证对象，重复释放幂等，跨账本/跨工具伪造会抛
  ``QuotaLedgerError``。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

UNLIMITED = -1
MIN_LIMIT = -1
MAX_LIMIT = 999
DEFAULT_LIMIT = 0


class QuotaLedgerError(RuntimeError):
    """凭证与账本不匹配，或在已释放的预留上尝试核销。"""


def _limit(raw: Any) -> int:
    """归一限额：缺失/非法按 0；负数按 -1（不限）；上限 999。"""
    if isinstance(raw, bool):
        return DEFAULT_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    if value < 0:
        return UNLIMITED
    return min(MAX_LIMIT, value)


@dataclass(frozen=True)
class Booking:
    """一次批量结算的结果（``kind``：error / approval / quota）。"""

    index: int
    name: str
    kind: str
    reservation: QuotaReservation | None = None


class QuotaReservation:
    """一次免询问配额预留的凭证；状态由所属账本加锁变更。"""

    __slots__ = ("ledger", "tool", "token", "_state", "unlimited")

    def __init__(self, ledger: TurnQuotaLedger, tool: str, token: int,
                 unlimited: bool) -> None:
        self.ledger = ledger
        self.tool = tool
        self.token = token
        self._state = "reserved"
        self.unlimited = unlimited

    @property
    def state(self) -> str:
        return self._state

    @property
    def granted(self) -> bool:
        """是否曾为免询问执行（reserved 或 consumed）。"""
        return self._state in ("reserved", "consumed")

    def consume(self) -> None:
        self.ledger.consume(self)

    def release(self) -> None:
        self.ledger.release(self)


class TurnQuotaLedger:
    """一个操作者回合内所有调用共享的免询问次数账本。"""

    def __init__(self, limits: Mapping[str, Any] | None = None) -> None:
        self._lock = threading.RLock()
        self._initial: dict[str, int] = {
            str(name): _limit(raw) for name, raw in (limits or {}).items()
        }
        self._remaining: dict[str, int] = dict(self._initial)
        self._reserved: dict[int, str] = {}
        self._seq = 0

    def limit(self, tool: str) -> int:
        return self._initial.get(str(tool), DEFAULT_LIMIT)

    def remaining(self, tool: str) -> int:
        """当前剩余（含已被预留占用的部分）；未知工具 0，-1 表示不限。"""
        with self._lock:
            return self._remaining.get(str(tool), DEFAULT_LIMIT)

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._remaining)

    def _new_reservation_locked(self, tool: str) -> QuotaReservation | None:
        if tool not in self._remaining:
            return None
        rem = self._remaining[tool]
        if rem == 0:
            return None
        if rem > 0:
            self._remaining[tool] = rem - 1
        self._seq += 1
        token = self._seq
        self._reserved[token] = tool
        return QuotaReservation(self, tool, token, unlimited=(rem == UNLIMITED))

    def reserve(self, tool: str) -> QuotaReservation | None:
        """尝试为一次免询问执行预留配额；额度耗尽/未知工具返回 None（需审批）。"""
        name = str(tool or "")
        with self._lock:
            return self._new_reservation_locked(name)

    def book_batch(self, calls: Sequence[Mapping[str, Any]]) -> list[Booking]:
        """按原始顺序在一个锁内批量结算（静态预检/硬底线审批不扣配额）。"""
        out: list[Booking] = []
        with self._lock:
            for index, call in enumerate(calls or ()):
                name = str((call or {}).get("name") or "")
                if not name or (call or {}).get("valid", True) is False:
                    out.append(Booking(index=index, name=name, kind="error"))
                    continue
                if (call or {}).get("hard_line"):
                    out.append(Booking(index=index, name=name, kind="approval"))
                    continue
                reservation = self._new_reservation_locked(name)
                kind = "quota" if reservation is not None else "approval"
                out.append(Booking(index=index, name=name, kind=kind,
                                   reservation=reservation))
        return out

    def _check(self, reservation: QuotaReservation) -> None:
        if not isinstance(reservation, QuotaReservation):
            raise QuotaLedgerError("不是账本预留凭证")
        if reservation.ledger is not self:
            raise QuotaLedgerError("预留凭证不属于这个账本")
        if reservation.token not in self._reserved and reservation._state == "reserved":
            raise QuotaLedgerError("预留凭证已失效")

    def consume(self, reservation: QuotaReservation) -> None:
        """工具真正开始执行：核销。已核销幂等；已释放后再核销报错。"""
        with self._lock:
            self._check(reservation)
            if reservation._state == "released":
                raise QuotaLedgerError("已释放的预留不能核销")
            if reservation._state == "reserved":
                self._reserved.pop(reservation.token, None)
                reservation._state = "consumed"

    def release(self, reservation: QuotaReservation) -> None:
        """执行前取消/停止/预检失败：释放预留。已核销/已释放都幂等。"""
        with self._lock:
            self._check(reservation)
            if reservation._state != "reserved":
                return
            self._reserved.pop(reservation.token, None)
            if not reservation.unlimited:
                rem = self._remaining.get(reservation.tool, DEFAULT_LIMIT)
                if rem >= 0:
                    self._remaining[reservation.tool] = min(MAX_LIMIT, rem + 1)
            reservation._state = "released"
