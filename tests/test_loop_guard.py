# -*- coding: utf-8 -*-
"""循环守卫与回合预算纯内核（设计 §15.1）测试。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.loop_guard import (CallRecord, LoopGuard, TurnBudget,  # noqa: E402
                             canonical_hash, defaults_for_tier)


class GuardTest(unittest.TestCase):
    def test_progress_resets_no_progress(self):
        guard = LoopGuard()
        d = guard.note_round([CallRecord("write_file", "a", changed=True)])
        self.assertEqual(d.action, "continue")
        self.assertEqual(guard.no_progress_rounds, 0)
        d2 = guard.note_round([CallRecord("read_file", "b")])
        self.assertEqual(d2.action, "continue")
        self.assertEqual(guard.no_progress_rounds, 1)

    def test_two_no_progress_rounds_soft_remind_once(self):
        guard = LoopGuard()
        self.assertEqual(guard.note_round([CallRecord("read_file", "a")]).action,
                         "continue")
        d = guard.note_round([CallRecord("read_file", "b")])
        self.assertEqual(d.action, "remind")
        d2 = guard.note_round([CallRecord("read_file", "c")])
        self.assertEqual(d2.action, "continue")
        d3 = guard.note_round([CallRecord("read_file", "d")])
        self.assertEqual(d3.action, "stop")

    def test_repeated_tool_args_soft_then_hard(self):
        guard = LoopGuard()
        self.assertEqual(guard.note_round([
            CallRecord("todo_write", "same"), CallRecord("todo_write", "same")]).action,
            "remind")
        d = guard.note_round([CallRecord("todo_write", "same")])
        self.assertEqual(d.action, "stop")
        self.assertEqual(d.repeated, 3)

    def test_polling_new_information_is_not_repeated(self):
        guard = LoopGuard()
        for i in range(6):
            d = guard.note_round([CallRecord(
                "read_output", "poll", new_information=True, polling=True)])
            self.assertEqual(d.action, "continue", i)
        self.assertEqual(guard.no_progress_rounds, 0)

    def test_polling_without_new_information_enters_guard(self):
        guard = LoopGuard()
        guard.note_round([CallRecord("read_output", "poll")])
        d = guard.note_round([CallRecord("read_output", "poll")])
        self.assertEqual(d.action, "remind")
        d2 = guard.note_round([CallRecord("read_output", "poll")])
        self.assertEqual(d2.action, "stop")

    def test_plan_progress_counts_as_progress(self):
        guard = LoopGuard()
        d = guard.note_round([CallRecord("run_tests", "x", plan_progress=True)])
        self.assertEqual(d.action, "continue")
        self.assertEqual(guard.no_progress_rounds, 0)

    def test_changed_window_blocks_repeat_detection(self):
        guard = LoopGuard()
        guard.note_round([CallRecord("edit_file", "same", changed=True)])
        d = guard.note_round([CallRecord("edit_file", "same")])
        self.assertEqual(d.action, "continue")
        self.assertEqual(d.repeated, 0)

    def test_canonical_hash_is_stable(self):
        self.assertEqual(canonical_hash({"b": 1, "a": 2}),
                         canonical_hash({"a": 2, "b": 1}))
        self.assertNotEqual(canonical_hash({"a": 1}), canonical_hash({"a": 2}))


class BudgetTest(unittest.TestCase):
    def test_rounds_active_tokens_exhaustion(self):
        b = TurnBudget(max_rounds=2, max_active_ms=100, max_total_tokens=50)
        self.assertEqual(b.exhausted(), "")
        b.note_round(active_ms=40, tokens=20)
        self.assertEqual(b.exhausted(), "")
        b.note_round(active_ms=60, tokens=30)
        self.assertEqual(b.exhausted(), "rounds")
        self.assertEqual(b.snapshot(), {"rounds": 2, "active_ms": 100,
                                        "total_tokens": 50})

    def test_active_and_token_limits_independent(self):
        b = TurnBudget(max_rounds=99, max_active_ms=100, max_total_tokens=0)
        b.note_round(active_ms=120)
        self.assertEqual(b.exhausted(), "active_ms")
        b2 = TurnBudget(max_rounds=99, max_active_ms=0, max_total_tokens=10)
        b2.note_round(tokens=11)
        self.assertEqual(b2.exhausted(), "total_tokens")
        b3 = TurnBudget(max_rounds=99, max_active_ms=0, max_total_tokens=0)
        b3.note_round(active_ms=999, tokens=999)
        self.assertEqual(b3.exhausted(), "")

    def test_negative_usage_clamped(self):
        b = TurnBudget(max_rounds=99, max_active_ms=0, max_total_tokens=0)
        b.note_round(active_ms=-5, tokens=-3)
        self.assertEqual(b.active_ms, 0)
        self.assertEqual(b.total_tokens, 0)

    def test_defaults_for_tier(self):
        self.assertEqual(defaults_for_tier("tier1", 1000).max_rounds, 12)
        self.assertEqual(defaults_for_tier("tier1", 1000).max_total_tokens, 6000)
        self.assertEqual(defaults_for_tier("tier4", 1000).max_rounds, 100)
        self.assertEqual(defaults_for_tier("tier2", 0).max_total_tokens, 0)
        self.assertEqual(defaults_for_tier("unknown", 10).max_rounds, 50)


if __name__ == "__main__":
    unittest.main()
