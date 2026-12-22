# -*- coding: utf-8 -*-
"""取消信号（控制面内部共用，避免 transport / executor 互相 import）。

设计文档 §4 的依赖方向只约束 `api/cli → loop → {prompt, transport, executor, sessions, events}`；
取消信号是横切关注点，放在这个独立小模块里，谁都能 import，且不引入任何依赖。

用法：

    signal = CancelSignal()
    ...
    if signal.aborted:  # 每个可能长时间阻塞的点都查一次
        raise ...
    signal.abort()      # 由 /api/agent/cancel（或后端 shutdown）调用；与订阅断开无关

线程语义：`aborted` 是**单向**的布尔量（只能从 False 变 True），`threading.Event` 保证
跨线程可见性；这里不提供"重置"，一个回合一个信号。
"""

from __future__ import annotations

import threading


class CancelSignal:
    """一个回合一个信号：`abort()` 之后 `aborted` 永远为真。"""

    __slots__ = ("_event", "reason")

    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason = ""

    @property
    def aborted(self) -> bool:
        return self._event.is_set()

    def abort(self, reason: str = "aborted") -> None:
        if not self._event.is_set():
            self.reason = reason
        self._event.set()

    def wait(self, timeout: float | None = None) -> bool:
        """阻塞到被取消（或超时）；返回是否已取消。给"等审批"这类慢路径用。"""
        return self._event.wait(timeout)
