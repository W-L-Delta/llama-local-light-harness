# -*- coding: utf-8 -*-
"""外部审计报告（2026-12-24）P0-1 回归：Tuner.cancel() 无任务时不得自死锁。

旧实现把 ``self._lock`` 建成非可重入 ``threading.Lock``，``cancel()`` 在 ``with
self._lock:`` 内的 ``not running`` 分支调用 ``self.snapshot()``，后者再次获取同一把锁
→ 同一线程永久阻塞；对应 ``POST /api/tune/cancel`` 在精调空闲时重复点击即可拖垮并发槽。

所有被测调用都放在 daemon 线程里并用 ``Event.wait(timeout)`` 限时：修复前的旧代码会让
用例在超时后失败（而不是挂死整个测试进程）；修复后应立即返回。
"""
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuner, tuner_runner  # noqa: E402

# 无任务 cancel 正常只需微秒级；给足线程调度余量，但远低于测试进程会被卡住的时长。
CANCEL_TIMEOUT = 5.0
PROMPT_LIMIT = 3.0


class _SessionStub:
    """记录 kill_current 调用；模拟运行中的 _ProbeSession。"""

    def __init__(self, error=None):
        self.killed = 0
        self.error = error

    def kill_current(self):
        self.killed += 1
        if self.error is not None:
            raise self.error


class _TimedCall:
    """在 daemon 线程中执行 fn()；超时返回 finished=False，卡住的线程不会阻塞进程退出。"""

    def __init__(self, fn, timeout=CANCEL_TIMEOUT):
        self.box = {}
        done = threading.Event()

        def target():
            try:
                self.box["result"] = fn()
            except BaseException as exc:  # noqa: BLE001 - 线程异常交给主线程断言
                self.box["error"] = exc
            finally:
                done.set()

        self.thread = threading.Thread(target=target, daemon=True, name="tlh-test-cancel")
        started = time.monotonic()
        self.thread.start()
        self.finished = done.wait(timeout)
        self.elapsed = time.monotonic() - started
        if self.finished:
            self.thread.join(timeout)


class TunerCancelDeadlockTest(unittest.TestCase):
    def setUp(self):
        self.t = tuner_runner.Tuner()

    def _call(self, fn):
        call = _TimedCall(fn)
        self.assertTrue(
            call.finished,
            f"调用在 {CANCEL_TIMEOUT:.0f}s 内未返回：Tuner.cancel() 可能在非可重入锁上自死锁",
        )
        self.assertFalse(call.thread.is_alive(), "调用线程在返回后仍存活")
        self.assertNotIn("error", call.box, f"调用抛出异常：{call.box.get('error')!r}")
        return call.box.get("result"), call.elapsed

    def _cancel(self):
        state, elapsed = self._call(self.t.cancel)
        self.assertLess(elapsed, PROMPT_LIMIT, f"cancel() 耗时 {elapsed:.2f}s，应尽快返回")
        return state

    def test_cancel_without_task_returns_idle_snapshot(self):
        self.assertFalse(self.t.snapshot().get("running"), "前提：初始无精调任务")
        state = self._cancel()
        self.assertIsInstance(state, dict)
        self.assertFalse(state.get("running"))
        self.assertEqual(state.get("phase"), "idle")
        self.assertFalse(state.get("cancelling"))
        self.assertFalse(self.t._cancel.is_set(), "无任务 cancel 不应 set 取消事件")

    def test_cancel_without_task_is_repeatable_and_lock_is_released(self):
        for _ in range(3):
            state = self._cancel()
            self.assertFalse(state.get("running"))
        snap, _ = self._call(self.t.snapshot)
        self.assertFalse(snap.get("running"))

    def test_tune_cancel_controller_returns_ok_without_task(self):
        fresh = tuner_runner.Tuner()
        with mock.patch.object(tuner, "TUNER", fresh):
            result, _ = self._call(tuner.tune_cancel)
        self.assertEqual(result.get("ok"), True, result)
        state = result.get("state") or {}
        self.assertFalse(state.get("running"))
        self.assertEqual(state.get("phase"), "idle")
        self.assertFalse(state.get("cancelling"))

    def test_cancel_running_sets_event_marks_cancelling_and_kills_session(self):
        self.t._set(running=True, role="base", phase="搜索", cancelling=False)
        session = _SessionStub()
        self.t._session = session
        state = self._cancel()
        self.assertTrue(self.t._cancel.is_set(), "运行中 cancel 必须 set 取消事件")
        self.assertEqual(session.killed, 1, "应调用当前会话的 kill_current()")
        self.assertTrue(state.get("running"), "取消信号已发出但后台线程尚未收尾")
        self.assertTrue(state.get("cancelling"))
        self.assertEqual(state.get("role"), "base")
        # 重复 cancel 仍应快速返回（不应因锁被占而阻塞）
        again = self._cancel()
        self.assertEqual(session.killed, 2)
        self.assertTrue(again.get("cancelling"))

    def test_cancel_running_swallows_kill_current_error_and_still_returns_state(self):
        self.t._set(running=True, phase="搜索")
        session = _SessionStub(error=RuntimeError("进程已退出"))
        self.t._session = session
        state = self._cancel()
        self.assertEqual(session.killed, 1)
        self.assertTrue(state.get("cancelling"))
        self.assertTrue(self.t._cancel.is_set())


if __name__ == "__main__":
    unittest.main()
