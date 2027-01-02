# -*- coding: utf-8 -*-
"""stdio MCP 客户端的空闲退出计时混入。

计时器与客户端操作共用同一把可重入锁：活跃调用期间回调会等待，不会终止
正在使用的进程；每次操作结束都会刷新活动时间并重新计时。
"""
from __future__ import annotations

import threading
import time
from typing import Any


class IdleExitMixin:
    """只依赖宿主客户端提供的锁、健康检查与清理方法。"""

    _idle_timeout_s: float
    _idle_timer: Any
    _last_activity: float
    _idle_exit_count: int
    _active_ops: int
    _op_lock: Any
    _server: str
    _proc: Any

    @property
    def idle_timeout_s(self) -> float:
        return self._idle_timeout_s

    @property
    def idle_exit_count(self) -> int:
        return self._idle_exit_count

    def _cancel_idle_timer_locked(self) -> None:
        timer = self._idle_timer
        self._idle_timer = None
        if timer is not None and timer is not threading.current_thread():
            timer.cancel()

    def _schedule_idle_locked(self, delay: float) -> None:
        self._cancel_idle_timer_locked()
        timer = threading.Timer(max(0.001, float(delay)), self._idle_check)
        timer.daemon = True
        timer.name = f"mcp-{self._server}-idle"
        self._idle_timer = timer
        timer.start()

    def _after_operation_locked(self) -> None:
        self._last_activity = time.monotonic()
        if self._idle_timeout_s > 0 and self._healthy_locked():
            self._schedule_idle_locked(self._idle_timeout_s)
        else:
            self._cancel_idle_timer_locked()

    def _idle_check(self) -> None:
        with self._op_lock:
            if self._idle_timer is threading.current_thread():
                self._idle_timer = None
            if self._idle_timeout_s <= 0 or not self._healthy_locked():
                return
            idle = time.monotonic() - self._last_activity
            if idle + 0.001 < self._idle_timeout_s:
                self._schedule_idle_locked(self._idle_timeout_s - idle)
                return
            if self._active_ops > 0:
                self._schedule_idle_locked(self._idle_timeout_s)
                return
            proc = self._proc
            if proc is not None and proc.poll() is not None:
                self._cancel_idle_timer_locked()
                return
            self._idle_exit_count += 1
            self._terminate_locked()
