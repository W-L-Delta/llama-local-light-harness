# -*- coding: utf-8 -*-
"""后台回合登记表：回答不再随 HTTP 订阅断开而中止。

一次 `/api/agent/stream` 启动一个独立线程执行 `run_turn`；事件按顺序写入内存缓冲，
HTTP 连接只是读者。页面刷新只会关闭订阅，稍后用 `/api/agent/attach` 从缓冲重放并
继续跟随。显式取消由 `/api/agent/cancel` 触发，不再把 TCP FIN 当作停止。

这里的锁只保护登记表和事件缓冲，不跨网络写、不等待模型。回合对象在结束后短暂保留，
用于补上「刚结束、页面刚好重连」的竞态；过期后由下一次登记/查询清理。
"""

from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Callable

from agent.events import encode

RUN_LIMIT = 8
FINISHED_TTL = 120.0
FINISHED_MAX = 8


class TurnRejected(RuntimeError):
    """无法创建回合；code 走既有错误事件，status 用于开流前的 JSON 错误。"""

    def __init__(self, message: str, *, code: str = "turn_busy", status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.status = int(status)


class TurnJob:
    """一个后台回合：生产者 publish，多个读者从任意 since 游标等待/重放。"""

    def __init__(self, conv: str, model: str, signal: Any) -> None:
        self.turn_id = "t_" + secrets.token_hex(5)
        self.conv = str(conv)
        self.model = str(model or "")
        self.signal = signal
        self.started_at = time.time()
        self.finished_at = 0.0
        self._events: list[dict[str, Any]] = []
        # None 表示没有落库提供者（直接 publish 的旧用法），描述符回退到当前事件数。
        self._persisted_seq: int | None = None
        self._done = False
        self._cond = threading.Condition()

    @property
    def done(self) -> bool:
        with self._cond:
            return self._done

    @property
    def terminal(self) -> bool:
        with self._cond:
            return bool(self._events and self._events[-1].get("type") == "turn.finished")

    def count(self) -> int:
        with self._cond:
            return len(self._events)

    def _cursor_locked(self) -> int:
        total = len(self._events)
        if self._persisted_seq is None:
            return total
        return max(0, min(self._persisted_seq, total))

    @property
    def persisted_seq(self) -> int:
        """可供 attach 续传的游标：已反映到落库消息的事件数（无提供者时为当前事件数）。"""
        with self._cond:
            return self._cursor_locked()

    @property
    def event_seq(self) -> int:
        """当前已缓冲的事件总数。"""
        return self.count()

    def enable_persisted_cursor(self) -> None:
        """启用落库游标追踪：在任何消息持久化之前显式从 0 开始。"""
        with self._cond:
            if self._persisted_seq is None:
                self._persisted_seq = 0

    def mark_persisted(self, seq: int | None = None) -> None:
        """记录一次消息落库：游标推进到当时已发布的事件数，只增不减并夹在缓冲范围内。"""
        with self._cond:
            total = len(self._events)
            try:
                value = total if seq is None else max(0, min(int(seq), total))
            except (TypeError, ValueError):
                value = total
            if self._persisted_seq is None or value > self._persisted_seq:
                self._persisted_seq = value

    def descriptor(self) -> dict[str, Any]:
        with self._cond:
            return {"conv": self.conv, "turn_id": self.turn_id, "model": self.model,
                    "started_at": self.started_at, "since_seq": self._cursor_locked(),
                    "event_seq": len(self._events)}

    def publish(self, event: Any) -> None:
        data = event if isinstance(event, dict) else encode(event)
        with self._cond:
            self._events.append(dict(data))
            self._cond.notify_all()

    def wait_events(self, since: int, timeout: float = 0.2) -> tuple[list[dict[str, Any]], bool]:
        """返回 since 之后的已有事件与是否已结束；没有新事件时最多等 timeout 秒。"""
        start = max(0, int(since))
        with self._cond:
            if len(self._events) <= start and not self._done:
                self._cond.wait(max(0.0, float(timeout)))
            events = [dict(item) for item in self._events[start:]]
            return events, self._done

    def finish(self) -> bool:
        with self._cond:
            if self._done:
                return False
            self._done = True
            self.finished_at = time.time()
            self._cond.notify_all()
            return True


class TurnRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active: dict[str, TurnJob] = {}
        self._finished: list[TurnJob] = []

    def reset(self) -> None:
        with self._lock:
            self._active.clear()
            self._finished.clear()

    def _prune_locked(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self._finished = [j for j in self._finished
                          if now - j.finished_at <= FINISHED_TTL][-FINISHED_MAX:]

    def create(self, conv: str, model: str, signal: Any) -> TurnJob:
        key = str(conv or "").strip()
        if not key:
            raise TurnRejected("缺少会话", code="bad_request", status=400)
        with self._lock:
            self._prune_locked()
            if key in self._active:
                raise TurnRejected("这个会话正在回答，请等它结束或刷新重连",
                                   code="turn_busy", status=409)
            if len(self._active) >= RUN_LIMIT:
                raise TurnRejected("正在生成的回合已达上限，请稍后再试",
                                   code="turn_limit", status=503)
            job = TurnJob(key, model, signal)
            self._active[key] = job
            return job

    def launch(self, job: TurnJob, worker: Callable[[TurnJob], None]) -> None:
        def run() -> None:
            try:
                worker(job)
            except Exception:  # noqa: BLE001 - 兜底下文会补终止帧；细节不能进事件
                if not job.terminal:
                    _fallback_terminal(job)
            finally:
                self.finish(job)

        thread = threading.Thread(target=run, daemon=True, name="agent-turn-" + job.turn_id)
        thread.start()

    def finish(self, job: TurnJob) -> None:
        with self._lock:
            if self._active.get(job.conv) is job:
                del self._active[job.conv]
            if job.finish() and job not in self._finished:
                self._finished.append(job)
                self._prune_locked()

    def drop(self, job: TurnJob) -> None:
        """开流失败/尚未启动的回合：归还名额，不留可重连的完成记录。"""
        with self._lock:
            if self._active.get(job.conv) is job:
                del self._active[job.conv]
        job.finish()

    def active_for(self, conv: str) -> TurnJob | None:
        with self._lock:
            self._prune_locked()
            return self._active.get(str(conv or "").strip())

    def get(self, conv: str, turn_id: str = "") -> TurnJob | None:
        key = str(conv or "").strip()
        want = str(turn_id or "").strip()
        with self._lock:
            self._prune_locked()
            hit = self._active.get(key)
            if hit is not None and (not want or hit.turn_id == want):
                return hit
            for job in reversed(self._finished):
                if job.conv == key and (not want or job.turn_id == want):
                    return job
            return None

    def list_active(self) -> list[dict[str, Any]]:
        with self._lock:
            self._prune_locked()
            return [job.descriptor() for job in self._active.values()]

    def describe(self, conv: str, turn_id: str = "") -> dict[str, Any] | None:
        """查询一个回合的描述符：活跃或已完成（TTL 内）都返回，不存在返回 None。"""
        job = self.get(conv, turn_id)
        return job.descriptor() if job is not None else None

    def cancel(self, conv: str, turn_id: str = "") -> TurnJob | None:
        with self._lock:
            hit = self._active.get(str(conv or "").strip())
            if hit is None:
                return None
            want = str(turn_id or "").strip()
            if want and hit.turn_id != want:
                return None
        hit.signal.abort("操作者停止")
        return hit


def _fallback_terminal(job: TurnJob) -> None:
    """worker 异常且没有发出终止事件时的最小兜底（正常 worker 不会走到这里）。"""
    code = "agent_internal"
    message = "服务端控制面异常"
    base = job.count()
    job.publish({"type": "error", "proto": 2, "seq": base + 1, "turn_id": job.turn_id,
                 "agent_id": "root", "code": code, "message": message,
                 "error_id": "e_" + secrets.token_hex(3)})
    job.publish({
        "type": "turn.finished", "proto": 2, "seq": base + 2, "turn_id": job.turn_id,
        "agent_id": "root", "finish_reason": "error",
        "message": {"role": "assistant", "content": "", "failed": True, "failure": message},
        "usage": None,
    })


HUB = TurnRegistry()


def create(conv: str, model: str, signal: Any) -> TurnJob:
    return HUB.create(conv, model, signal)


def launch(job: TurnJob, worker: Callable[[TurnJob], None]) -> None:
    HUB.launch(job, worker)


def finish(job: TurnJob) -> None:
    HUB.finish(job)


def drop(job: TurnJob) -> None:
    HUB.drop(job)


def active_for(conv: str) -> TurnJob | None:
    return HUB.active_for(conv)


def get(conv: str, turn_id: str = "") -> TurnJob | None:
    return HUB.get(conv, turn_id)


def list_active() -> list[dict[str, Any]]:
    return HUB.list_active()


def describe(conv: str, turn_id: str = "") -> dict[str, Any] | None:
    return HUB.describe(conv, turn_id)


def cancel(conv: str, turn_id: str = "") -> TurnJob | None:
    return HUB.cancel(conv, turn_id)
