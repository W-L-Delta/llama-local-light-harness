# -*- coding: utf-8 -*-
"""后台回合登记表：事件重放游标、容量、去重、取消、完成保留与异常兜底。"""

import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import runs  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402


class TurnRegistryCase(unittest.TestCase):
    def setUp(self):
        self._old_hub = runs.HUB
        runs.HUB = runs.TurnRegistry()
        self.addCleanup(self._restore)

    def _restore(self):
        runs.HUB.reset()
        runs.HUB = self._old_hub

    def test_cursor_replay_and_waiter_wakeup(self):
        job = runs.create("c1", "qwen", CancelSignal())
        started = {"type": "turn.started", "turn_id": job.turn_id, "conv": "c1", "model": "qwen", "proto": 1}
        first = {"type": "message.delta", "channel": "content", "text": "甲"}
        last = {"type": "turn.finished", "turn_id": job.turn_id, "finish_reason": "stop", "message": {}}
        job.publish(started)
        job.publish(first)
        events, done = job.wait_events(0, 0.01)
        self.assertEqual([e["type"] for e in events], ["turn.started", "message.delta"])
        self.assertFalse(done)
        self.assertEqual(job.count(), 2)

        got = []
        waiter = threading.Thread(target=lambda: got.extend(job.wait_events(2, 1.0)[0]))
        waiter.start()
        time.sleep(0.05)
        job.publish(last)
        runs.finish(job)
        waiter.join(2)
        self.assertEqual([e["type"] for e in got], ["turn.finished"], "从游标起只发新事件")
        again, done = job.wait_events(0, 0.01)
        self.assertEqual(len(again), 3)
        self.assertTrue(done)
        self.assertEqual(runs.list_active(), [])
        self.assertIs(runs.get("c1", job.turn_id), job, "结束后短暂保留供竞态重连")
        self.assertIsNone(runs.get("c1", "t_missing"))

    def test_duplicate_conversation_and_capacity(self):
        jobs = [runs.create("c%d" % i, "qwen", CancelSignal()) for i in range(runs.RUN_LIMIT)]
        with self.assertRaises(runs.TurnRejected) as dup:
            runs.create("c0", "qwen", CancelSignal())
        self.assertEqual((dup.exception.code, dup.exception.status), ("turn_busy", 409))
        with self.assertRaises(runs.TurnRejected) as full:
            runs.create("extra", "qwen", CancelSignal())
        self.assertEqual((full.exception.code, full.exception.status), ("turn_limit", 503))
        runs.drop(jobs[0])
        again = runs.create("extra", "qwen", CancelSignal())
        self.assertIn("extra", [r["conv"] for r in runs.list_active()])
        for job in jobs[1:] + [again]:
            runs.finish(job)

    def test_cancel_matches_turn_id_and_is_idempotent(self):
        job = runs.create("c1", "qwen", CancelSignal())
        self.assertIsNone(runs.cancel("c1", "t_not_this_turn"))
        self.assertFalse(job.signal.aborted)
        hit = runs.cancel("c1")
        self.assertIs(hit, job)
        self.assertTrue(job.signal.aborted)
        self.assertIs(runs.cancel("c1"), job, "回合收尾前重复取消仍是同一回合，不会报错")
        runs.finish(job)
        self.assertIsNone(runs.cancel("c1"), "结束后再取消是 no-op")

    def test_finished_jobs_expire(self):
        job = runs.create("c1", "qwen", CancelSignal())
        runs.finish(job)
        self.assertIs(runs.get("c1"), job)
        job.finished_at = time.time() - runs.FINISHED_TTL - 1
        self.assertIsNone(runs.get("c1"))
        self.assertEqual(runs.list_active(), [])

    def test_worker_exception_publishes_terminal_fallback(self):
        job = runs.create("c1", "qwen", CancelSignal())

        def boom(_job):
            raise RuntimeError("kaboom")

        runs.launch(job, boom)
        deadline = time.time() + 2
        while not job.done and time.time() < deadline:
            time.sleep(0.01)
        events, done = job.wait_events(0, 0.01)
        self.assertTrue(done)
        self.assertEqual([e["type"] for e in events], ["error", "turn.finished"])
        self.assertEqual(events[-1]["finish_reason"], "error")
        self.assertFalse(events[-1]["message"].get("interrupted"))
        self.assertTrue(events[-1]["message"].get("failed"))


if __name__ == "__main__":
    unittest.main()
