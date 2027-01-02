# -*- coding: utf-8 -*-
"""续跑共享预算：纯计算、账本注入与无父预算回落。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import orchestration_budget as budget_mod  # noqa: E402
from agent.loop_v2 import UsageLedger  # noqa: E402
from core.loop_guard import TurnBudget  # noqa: E402

PARENT = {"used": {"rounds": 5, "active_ms": 100, "total_tokens": 500},
          "limits": {"max_rounds": 24, "max_active_ms": 60000, "max_total_tokens": 10000}}


class SharedBudgetSpecCase(unittest.TestCase):
    def test_remaining_and_exhausted_follow_turn_budget_semantics(self):
        spec = budget_mod.shared_budget(PARENT)
        self.assertEqual(spec["policy"], "shared_parent_budget")
        self.assertTrue(spec["shared"])
        self.assertEqual(spec["remaining"], {"rounds": 19, "active_ms": 59900,
                                             "total_tokens": 9500})
        self.assertEqual(spec["exhausted"], "")
        for used, reason in (
                ({"rounds": 24, "active_ms": 0, "total_tokens": 0}, "rounds"),
                ({"rounds": 0, "active_ms": 60000, "total_tokens": 0}, "active_ms"),
                ({"rounds": 0, "active_ms": 0, "total_tokens": 10000}, "total_tokens")):
            exhausted = budget_mod.shared_budget(
                {"used": used, "limits": PARENT["limits"]})
            self.assertEqual(exhausted["exhausted"], reason)
            self.assertIn(0, exhausted["remaining"].values())

    def test_unlimited_and_missing_parent_budget_are_not_exhausted(self):
        unlimited = {"used": {"rounds": 99, "active_ms": 999999, "total_tokens": 999999},
                     "limits": {"max_rounds": 0, "max_active_ms": 0, "max_total_tokens": 0}}
        spec = budget_mod.shared_budget(unlimited)
        self.assertEqual(spec["exhausted"], "")
        self.assertEqual(spec["remaining"], {"rounds": None, "active_ms": None,
                                             "total_tokens": None})
        empty = budget_mod.shared_budget({})
        self.assertFalse(empty["shared"])
        self.assertEqual(empty["exhausted"], "")
        self.assertEqual(empty["remaining"]["rounds"], None)


class SeedBudgetCase(unittest.TestCase):
    def _turn(self, max_rounds=50, max_active=5000, max_tokens=2000):
        return SimpleNamespace(
            budget=TurnBudget(max_rounds=max_rounds, max_active_ms=max_active,
                              max_total_tokens=max_tokens),
            usage_ledger=UsageLedger(), max_rounds=max_rounds)

    def test_apply_seeds_used_limits_usage_and_remaining_loop_rounds(self):
        t = self._turn()
        spec = budget_mod.apply_to_turn(
            t, PARENT, {"rounds": 5, "total_tokens": 500})
        self.assertEqual(spec["used"]["rounds"], 5)
        self.assertEqual(t.budget.snapshot(), {"rounds": 5, "active_ms": 100,
                                               "total_tokens": 500})
        self.assertEqual((t.budget.max_rounds, t.budget.max_active_ms,
                          t.budget.max_total_tokens), (24, 60000, 10000))
        self.assertEqual(t.max_rounds, 19, "循环上限应为父剩余轮次")
        self.assertEqual(t._budget_usage_seen, 500)
        self.assertEqual(t.usage_ledger.snapshot()["total_tokens"], 500)
        self.assertEqual(t.usage_ledger.rounds, 5)
        # 新回合一轮 usage 只把增量加进预算，不回算父用量第二次
        t.usage_ledger.note({"prompt_tokens": 10, "completion_tokens": 4})
        self.assertEqual(t.usage_ledger.snapshot()["total_tokens"], 514)
        self.assertEqual(t._budget_usage_seen, 500)

    def test_no_parent_budget_leaves_fresh_budget_and_usage(self):
        t = self._turn()
        spec = budget_mod.apply_to_turn(t, {}, {"rounds": 5, "total_tokens": 500})
        self.assertFalse(spec["shared"])
        self.assertEqual(t.budget.snapshot(), {"rounds": 0, "active_ms": 0,
                                               "total_tokens": 0})
        self.assertEqual((t.budget.max_rounds, t.budget.max_active_ms,
                          t.budget.max_total_tokens), (50, 5000, 2000))
        self.assertEqual(t.max_rounds, 50)
        self.assertEqual(t.usage_ledger.snapshot()["total_tokens"], 0)

    def test_seed_snapshot_derives_missing_prompt_completion_from_total(self):
        ledger = UsageLedger()
        ledger.seed_snapshot({"rounds": 2, "total_tokens": 300,
                              "cached_tokens": 50, "reasoning_tokens": 7})
        snap = ledger.snapshot()
        self.assertEqual(snap["rounds"], 2)
        self.assertEqual(snap["total_tokens"], 300)
        self.assertEqual(snap["cached_tokens"], 50)
        self.assertEqual(snap["reasoning_tokens"], 7)
        self.assertEqual(snap["peak_prompt_tokens"], 300)


if __name__ == "__main__":
    unittest.main()
