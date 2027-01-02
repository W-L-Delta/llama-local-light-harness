# -*- coding: utf-8 -*-
"""ContextLedger 纯内核：公式、usage 校准、工具预算顺序、窗口检查与图片策略。"""
import json
import sys
import unittest
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent.context_ledger import (  # noqa: E402
    ContextLedger,
    chars_for_tokens,
    compute_window_budget,
    estimate_tokens,
    normalize_tier,
    plan_tool_result,
)


class WindowBudgetCase(unittest.TestCase):
    def test_design_formulas_for_10000_window(self):
        budget = compute_window_budget(10000, 500, tier="tier2", n_ctx_source="props")
        self.assertEqual(budget.n_ctx, 10000)
        self.assertEqual(budget.max_tokens, 500)
        self.assertEqual(budget.tier, "t2")
        self.assertEqual(budget.output_reserve, 500)
        self.assertEqual(budget.soft_limit, 7500)
        self.assertEqual(budget.hard_limit, 9000)
        self.assertEqual(budget.tool_single_budget, 500)
        self.assertEqual(budget.tool_turn_budget, 2000)
        self.assertEqual(budget.summary_target_tokens, 300)
        self.assertEqual(budget.max_total_tokens, 100000)
        self.assertTrue(budget.n_ctx_is_actual)
        self.assertFalse(budget.n_ctx_clamped)

    def test_design_formulas_for_8192_window(self):
        budget = compute_window_budget(8192, 2048, tier="t3", n_ctx_source="card")
        self.assertEqual(budget.output_reserve, 2048)
        self.assertEqual(budget.soft_limit, 6144)
        self.assertEqual(budget.hard_limit, 5735)
        self.assertEqual(budget.tool_single_budget, 409)
        self.assertEqual(budget.tool_turn_budget, 1638)
        self.assertEqual(budget.summary_target_tokens, 256)
        self.assertEqual(budget.n_ctx_source, "card")
        self.assertFalse(budget.n_ctx_is_actual)
        self.assertFalse(budget.n_ctx_clamped)

    def test_clamps_and_actual_source(self):
        small = compute_window_budget(128, 99999, tier="t1", n_ctx_source="/props")
        self.assertEqual(small.n_ctx, 1024)
        self.assertEqual(small.max_tokens, 1024)
        self.assertTrue(small.n_ctx_clamped)
        self.assertFalse(small.n_ctx_is_actual)
        self.assertEqual(small.output_reserve, 256)
        self.assertEqual(small.soft_limit, 768)
        self.assertEqual(small.hard_limit, 512)
        self.assertEqual(small.tool_single_budget, 256)
        self.assertEqual(small.tool_turn_budget, 1024)
        self.assertEqual(small.summary_target_tokens, 256)
        self.assertEqual(small.max_total_tokens, 6 * 1024)
        big = compute_window_budget(9_999_999, 2048, tier="t4", n_ctx_source="props")
        self.assertEqual(big.n_ctx, 4_000_000)
        self.assertTrue(big.n_ctx_clamped)
        self.assertFalse(big.n_ctx_is_actual)
        self.assertEqual(big.tool_single_budget, 2048)
        self.assertEqual(big.tool_turn_budget, 8192)
        self.assertEqual(big.summary_target_tokens, 1500)
        self.assertEqual(big.max_total_tokens, 30 * 4_000_000)

    def test_missing_n_ctx_falls_back_and_tier_aliases(self):
        budget = compute_window_budget(0, 0, tier="bogus", n_ctx_source="props")
        self.assertEqual(budget.n_ctx, 4096)
        self.assertEqual(budget.max_tokens, 512)
        self.assertEqual(budget.n_ctx_source, "default")
        self.assertFalse(budget.n_ctx_is_actual)
        self.assertEqual(budget.tier, "t3")
        self.assertEqual(budget.max_total_tokens, 20 * 4096)
        self.assertEqual(normalize_tier("T1"), "t1")
        self.assertEqual(normalize_tier("tier4"), "t4")
        self.assertEqual(normalize_tier(""), "t3")

    def test_explicit_token_limit(self):
        budget = compute_window_budget(10000, 500, tier="t2", max_total_tokens=1234)
        self.assertEqual(budget.max_total_tokens, 1234)
        unlimited = compute_window_budget(10000, 500, tier="t2", max_total_tokens=0)
        self.assertEqual(unlimited.max_total_tokens, 0)

    def test_estimate_helper_boundaries(self):
        self.assertEqual(estimate_tokens("", 3.5), 0)
        self.assertEqual(estimate_tokens(0, 3.5), 0)
        self.assertEqual(estimate_tokens("a" * 3500, 3.5), 1000)
        self.assertEqual(estimate_tokens("a" * 3501, 3.5), 1001)
        self.assertEqual(chars_for_tokens(500, 3.5), 1750)


class UsageCalibrationCase(unittest.TestCase):
    def _ledger(self):
        return ContextLedger(
            8192, 512, "t2", n_ctx_source="props",
            chars_per_token=3.5, calibration_alpha=0.5,
        )

    def test_actual_usage_calibrates_ratio_and_tracks_cache(self):
        ledger = self._ledger()
        first = ledger.note_model_usage(
            {
                "prompt_tokens": 1000,
                "completion_tokens": 100,
                "prompt_tokens_details": {"cached_tokens": 600},
            },
            timings={"prompt_ms": 120.5, "predicted_per_second": 42.0},
            prompt_chars=7000,
        )
        self.assertEqual((first.index, first.kind, first.source), (1, "round", "actual"))
        self.assertEqual(
            (first.prompt_tokens, first.completion_tokens, first.cached_tokens, first.total),
            (1000, 100, 600, 1100),
        )
        self.assertEqual(first.prompt_ms, 120.5)
        self.assertEqual(first.predicted_tokens_per_second, 42.0)
        self.assertAlmostEqual(first.cache_hit_rate, 0.6)
        self.assertAlmostEqual(ledger.chars_per_token, 5.25)
        self.assertAlmostEqual(ledger.cache_hit_rate, 0.6)
        self.assertEqual(ledger.estimate_tokens(1050), 200)

        second = ledger.note_model_usage(
            {"prompt_tokens": 2000, "completion_tokens": 500, "cached_tokens": 100},
            prompt_chars=10500,
        )
        self.assertAlmostEqual(second.cache_hit_rate, 0.05)
        self.assertAlmostEqual(ledger.chars_per_token, 5.25)
        summary = ledger.summary()
        self.assertEqual(summary["rounds"], 2)
        self.assertEqual((summary["actual_rounds"], summary["estimated_rounds"]), (2, 0))
        self.assertEqual(summary["prompt_tokens"], 3000)
        self.assertEqual(summary["completion_tokens"], 600)
        self.assertEqual(summary["cached_tokens"], 700)
        self.assertEqual(summary["total_tokens"], 3600)
        self.assertEqual(summary["peak_prompt_tokens"], 2000)
        self.assertAlmostEqual(summary["cache_hit_rate"], 700 / 3000, places=4)
        calibration = ledger.calibration()
        self.assertEqual(calibration["samples"], 2)
        self.assertAlmostEqual(calibration["observed_chars_per_token"], 17500 / 3000, places=4)
        self.assertEqual(len(ledger.rounds), 2)

    def test_estimated_round_is_marked_and_does_not_calibrate(self):
        ledger = self._ledger()
        record = ledger.note_model_usage(None, prompt_chars=700, completion_chars=70)
        self.assertEqual(record.source, "estimated")
        self.assertEqual((record.prompt_tokens, record.completion_tokens, record.total), (200, 20, 220))
        self.assertEqual(ledger.chars_per_token, 3.5)
        self.assertEqual(ledger.cache_hit_rate, 0.0)
        summary = ledger.summary()
        self.assertEqual((summary["rounds"], summary["actual_rounds"], summary["estimated_rounds"]), (1, 0, 1))
        forced = ledger.note_model_usage({"prompt_tokens": 50, "completion_tokens": 5}, estimated=True)
        self.assertEqual(forced.source, "estimated")
        self.assertEqual(forced.total, 55)
        self.assertEqual(ledger.chars_per_token, 3.5)
        self.assertEqual(ledger.summary()["estimated_rounds"], 2)

    def test_speed_from_predicted_ms_and_total_only_fallback(self):
        ledger = self._ledger()
        record = ledger.note_model_usage({
            "prompt_tokens": 800,
            "completion_tokens": 20,
            "timings": {"prompt_ms": 50, "predicted_ms": 500},
        })
        self.assertEqual(record.prompt_ms, 50.0)
        self.assertAlmostEqual(record.predicted_tokens_per_second, 40.0)
        self.assertAlmostEqual(record.cache_hit_rate, 0.0)
        derived = ledger.note_model_usage({"prompt_tokens": 100, "total_tokens": 160})
        self.assertEqual((derived.prompt_tokens, derived.completion_tokens, derived.total), (100, 60, 160))
        self.assertEqual(derived.source, "actual")


class ToolBudgetCase(unittest.TestCase):
    def _ledger(self):
        return ContextLedger(10000, 500, "t3", n_ctx_source="props")

    def test_plan_tool_result_boundaries(self):
        visible = plan_tool_result(
            "a" * 1750, turn_visible_used=0, single_budget=500, turn_budget=2000,
            call_id="c0", order=0, name="read_file",
        )
        self.assertEqual(
            (visible.raw_chars, visible.raw_tokens, visible.visible_chars, visible.visible_tokens,
             visible.archived_tokens, visible.action),
            (1750, 500, 1750, 500, 0, "visible"),
        )
        self.assertFalse(visible.archive_required)
        self.assertFalse(visible.truncated)
        archived = plan_tool_result(
            "a" * 7000, turn_visible_used=0, single_budget=500, turn_budget=2000,
            call_id="c1", order=1, name="read_file",
        )
        self.assertEqual(
            (archived.raw_tokens, archived.visible_chars, archived.visible_tokens,
             archived.archived_chars, archived.archived_tokens, archived.action),
            (2000, 1750, 500, 7000, 2000, "archive"),
        )
        self.assertTrue(archived.archive_required)
        self.assertTrue(archived.truncated)
        remaining = plan_tool_result(
            "a" * 7000, turn_visible_used=1800, single_budget=500, turn_budget=2000,
        )
        self.assertEqual(
            (remaining.visible_chars, remaining.visible_tokens, remaining.action, remaining.archived_tokens),
            (700, 200, "archive", 2000),
        )
        exhausted = plan_tool_result(
            "a" * 350, turn_visible_used=2000, single_budget=500, turn_budget=2000,
        )
        self.assertEqual(
            (exhausted.raw_tokens, exhausted.visible_chars, exhausted.visible_tokens,
             exhausted.archived_tokens, exhausted.action),
            (100, 0, 0, 100, "truncate"),
        )
        self.assertTrue(exhausted.archive_required)
        recall = plan_tool_result(
            "a" * 3500, turn_visible_used=0, single_budget=500, turn_budget=2000,
            recall=True, name="recall_context",
        )
        self.assertEqual(
            (recall.visible_tokens, recall.archived_tokens, recall.action, recall.archive_required),
            (500, 0, "truncate", False),
        )

    def test_turn_visible_budget_and_archive_accounting(self):
        ledger = self._ledger()
        self.assertEqual((ledger.window.tool_single_budget, ledger.window.tool_turn_budget), (500, 2000))
        first = ledger.reserve_tool_result("a" * 1750, call_id="c1", order=0, name="read_file")
        second = ledger.reserve_tool_result("b" * 7000, call_id="c2", order=1, name="read_file")
        self.assertEqual((first.action, second.action), ("visible", "archive"))
        self.assertEqual(
            (second.visible_chars, second.visible_tokens, second.archived_chars, second.archived_tokens),
            (1750, 500, 7000, 2000),
        )
        self.assertEqual((ledger.tool_visible_tokens, ledger.tool_archived_tokens), (1000, 2000))
        third = ledger.reserve_tool_result("c" * 7000, call_id="c3", order=2, name="read_file")
        fourth = ledger.reserve_tool_result("d" * 7000, call_id="c4", order=3, name="read_file")
        self.assertEqual((third.action, fourth.action), ("archive", "archive"))
        self.assertEqual((ledger.tool_visible_tokens, ledger.tool_archived_tokens), (2000, 6000))
        fifth = ledger.reserve_tool_result("e" * 350, call_id="c5", order=4, name="read_file")
        self.assertEqual(
            (fifth.action, fifth.visible_tokens, fifth.visible_chars, fifth.archived_tokens),
            ("truncate", 0, 0, 100),
        )
        self.assertEqual(ledger.tool_visible_tokens, 2000)
        self.assertEqual(ledger.tool_archived_tokens, 6100)
        self.assertEqual(ledger.tool_calls, 5)
        self.assertEqual(ledger.tool_raw_tokens, 6600)
        self.assertEqual(len(ledger.tool_decisions), 5)
        summary = ledger.summary()
        self.assertEqual(
            (summary["tool_visible_tokens"], summary["tool_archived_tokens"], summary["tool_calls"]),
            (2000, 6100, 5),
        )

    def test_recall_pages_consume_visible_budget_without_rearchiving(self):
        ledger = self._ledger()
        recall_one = ledger.reserve_tool_result(
            "r" * 3500, call_id="rc1", order=0, name="recall_context", recall=True,
        )
        recall_two = ledger.reserve_tool_result(
            "r" * 3500, call_id="rc2", order=1, name="recall_context", recall=True,
        )
        self.assertEqual((recall_one.action, recall_one.visible_tokens, recall_one.archive_required),
                         ("truncate", 500, False))
        self.assertEqual((recall_two.action, recall_two.visible_tokens), ("truncate", 500))
        normal_one = ledger.reserve_tool_result("n" * 7000, call_id="n1", order=2, name="read_file")
        normal_two = ledger.reserve_tool_result("n" * 7000, call_id="n2", order=3, name="read_file")
        self.assertEqual((normal_one.action, normal_two.action), ("archive", "archive"))
        self.assertEqual(ledger.tool_visible_tokens, 2000)
        recall_three = ledger.reserve_tool_result(
            "r" * 350, call_id="rc3", order=4, name="recall_context", recall=True,
        )
        self.assertEqual(
            (recall_three.action, recall_three.visible_tokens, recall_three.archived_tokens,
             recall_three.archive_required),
            ("truncate", 0, 0, False),
        )
        self.assertEqual(ledger.tool_recall_visible_tokens, 1000)
        self.assertEqual(ledger.tool_archived_tokens, 4000)


class ConcurrentOrderCase(unittest.TestCase):
    def test_out_of_order_completion_settles_in_original_order(self):
        ledger = ContextLedger(10000, 500, "t3", n_ctx_source="props")
        settled = []
        settled += ledger.submit_tool_result(
            "x" * 1000, call_id="c4", order=4, name="read_file", batch="batch-1",
        )
        self.assertEqual(settled, [])
        settled += ledger.submit_tool_result(
            "x" * 7000, call_id="c2", order=2, name="read_file", batch="batch-1",
        )
        self.assertEqual(settled, [])
        first = ledger.submit_tool_result(
            "x" * 7000, call_id="c0", order=0, name="read_file", batch="batch-1",
        )
        self.assertEqual([plan.order for plan in first], [0])
        self.assertEqual(first[0].action, "archive")
        second = ledger.submit_tool_result(
            "x" * 7000, call_id="c1", order=1, name="read_file", batch="batch-1",
        )
        self.assertEqual([plan.order for plan in second], [1, 2])
        third = ledger.submit_tool_result(
            "x" * 7000, call_id="c3", order=3, name="read_file", batch="batch-1",
        )
        self.assertEqual([plan.order for plan in third], [3, 4])
        self.assertEqual(third[-1].call_id, "c4")
        self.assertEqual(third[-1].action, "truncate")
        self.assertEqual(third[-1].visible_tokens, 0)
        self.assertEqual(ledger.tool_visible_tokens, 2000)
        self.assertEqual(
            [plan.call_id for plan in ledger.tool_decisions],
            ["c0", "c1", "c2", "c3", "c4"],
        )
        self.assertEqual(
            [plan.visible_tokens for plan in ledger.tool_decisions],
            [500, 500, 500, 500, 0],
        )

    def test_batch_cursor_resets_and_duplicate_order_is_rejected(self):
        ledger = ContextLedger(10000, 500, "t3")
        self.assertEqual(len(ledger.submit_tool_result("a" * 350, order=0, batch="r1")), 1)
        self.assertEqual(len(ledger.submit_tool_result("a" * 350, order=0, batch="r1")), 1)
        self.assertEqual(ledger.submit_tool_result("a" * 350, order=1, batch="r2"), [])
        with self.assertRaises(ValueError):
            ledger.submit_tool_result("a" * 350, order=1, batch="r2")
        self.assertEqual(ledger.snapshot()["pending_tool_orders"], {"r2": [1]})


class WindowCheckCase(unittest.TestCase):
    def test_soft_and_hard_limits_actions_and_summary_target(self):
        ledger = ContextLedger(10000, 500, "t2", n_ctx_source="props")
        self.assertEqual(
            (ledger.window.soft_limit, ledger.window.hard_limit, ledger.window.summary_target_tokens),
            (7500, 9000, 300),
        )
        none = ledger.check_window(7000)
        self.assertEqual(
            (none.action, none.reason, none.over_soft, none.over_hard, none.target_reclaim_tokens),
            ("none", "", 0, 0, 0),
        )
        self.assertEqual(none.summary_target_tokens, 300)
        self.assertEqual(ledger.check_window(7500).action, "none")
        compress = ledger.check_window(7501)
        self.assertEqual(
            (compress.action, compress.reason, compress.over_soft, compress.over_hard),
            ("compress", "soft_limit", 1, 0),
        )
        trim = ledger.check_window(9500, trimmable_tokens=500)
        self.assertEqual(
            (trim.action, trim.reason, trim.over_hard, trim.target_reclaim_tokens),
            ("trim", "hard_limit_trim", 500, 500),
        )
        error = ledger.check_window(9500, trimmable_tokens=499)
        self.assertEqual((error.action, error.reason, error.over_hard),
                         ("error", "hard_limit_unreclaimable", 500))
        self.assertEqual(ledger.check_window(9500).action, "error")
        self.assertEqual(ledger.round_count, 0)

    def test_hard_line_has_priority_when_below_soft(self):
        ledger = ContextLedger(10000, 2500, "t2", n_ctx_source="props")
        self.assertEqual((ledger.window.soft_limit, ledger.window.hard_limit), (7500, 7000))
        self.assertEqual(ledger.check_window(6900).action, "none")
        trim = ledger.check_window(7200, trimmable_tokens=200)
        self.assertEqual(
            (trim.action, trim.reason, trim.over_hard, trim.over_soft),
            ("trim", "hard_limit_trim", 200, 0),
        )
        error = ledger.check_window(7200, trimmable_tokens=199)
        self.assertEqual((error.action, error.reason), ("error", "hard_limit_unreclaimable"))

    def test_estimate_from_chars_images_and_pending(self):
        ledger = ContextLedger(10000, 500, "t2", n_ctx_source="props")
        images = [
            {"path": "a.png", "tokens": 300},
            {"path": "b.png", "tokens": 400},
            {"path": "c.png", "tokens": 500},
        ]
        plan = ledger.plan_images(images)
        expected = 400 + 500 + plan.placeholder_tokens
        self.assertEqual(plan.effective_tokens, expected)
        self.assertEqual(ledger.estimate_prompt_tokens(text="a" * 3500, images=images), 1000 + expected)
        check = ledger.check_window(text="a" * 3500, images=images, pending_tokens=100)
        self.assertEqual(check.projected_prompt_tokens, 1000 + expected + 100)
        explicit = ledger.check_window(ledger.window.soft_limit - 10, pending_tokens=20)
        self.assertEqual(explicit.projected_prompt_tokens, ledger.window.soft_limit + 10)
        self.assertEqual(explicit.action, "compress")


class ImagePolicyCase(unittest.TestCase):
    def test_default_keeps_latest_two_of_five(self):
        ledger = ContextLedger(8192, 512, "t3", n_ctx_source="props")
        plan = ledger.plan_images(5)
        self.assertEqual(plan.total_images, 5)
        self.assertEqual(plan.keep_count, 2)
        self.assertEqual(plan.kept_indices, (3, 4))
        self.assertEqual(plan.omitted_indices, (0, 1, 2))
        self.assertEqual(plan.kept_tokens, 2 * 512)
        self.assertEqual(plan.omitted_image_tokens, 3 * 512)
        self.assertEqual(plan.original_tokens, 5 * 512)
        self.assertEqual(plan.placeholder_tokens, 3 * estimate_tokens("【图片已省略】", 3.5))
        self.assertEqual(plan.effective_tokens, plan.kept_tokens + plan.placeholder_tokens)
        self.assertTrue(all("图片已省略" in entry["placeholder"] for entry in plan.omitted))

    def test_metadata_placeholder_and_configurable_keep(self):
        ledger = ContextLedger(8192, 512, "t3", keep_images=1)
        images = [
            {"attachment_id": "a0", "path": "img/a0.png", "width": 640, "height": 480, "tokens": 100},
            {"attachment_id": "a1", "path": "img/a1.png", "width": 800, "height": 600, "tokens": 120},
            {"attachment_id": "a2", "path": "img/a2.png", "width": 1024, "height": 768, "tokens": 200},
        ]
        plan = ledger.plan_images(images)
        self.assertEqual(plan.kept_indices, (2,))
        self.assertEqual(plan.omitted_indices, (0, 1))
        self.assertEqual(plan.kept_tokens, 200)
        self.assertEqual(plan.omitted_image_tokens, 220)
        self.assertEqual(plan.original_tokens, 420)
        first = plan.omitted[0]
        self.assertEqual(first["attachment_id"], "a0")
        self.assertIn("图片已省略", first["placeholder"])
        self.assertIn("img/a0.png", first["placeholder"])
        self.assertIn("640×480", first["placeholder"])
        self.assertEqual(
            plan.placeholder_tokens,
            sum(estimate_tokens(entry["placeholder"], 3.5) for entry in plan.omitted),
        )
        self.assertEqual(plan.effective_tokens, 200 + plan.placeholder_tokens)
        all_omitted = ledger.plan_images(images, keep=0)
        self.assertEqual(all_omitted.kept, ())
        self.assertEqual(len(all_omitted.omitted), 3)
        all_kept = ledger.plan_images(images, keep=10)
        self.assertEqual(all_kept.keep_count, 3)
        self.assertEqual(all_kept.omitted, ())
        self.assertEqual(all_kept.effective_tokens, 420)
        encoded = plan.to_dict()
        self.assertEqual(encoded["kept_indices"], [2])
        self.assertEqual(encoded["omitted_indices"], [0, 1])
        json.dumps(encoded, ensure_ascii=False, allow_nan=False)


class BudgetStateCase(unittest.TestCase):
    def test_exhausted_from_cumulative_usage_and_limits(self):
        ledger = ContextLedger(100000, 500, "t1", max_total_tokens=60000, n_ctx_source="props")
        self.assertEqual(ledger.max_total_tokens, 60000)
        ledger.note_model_usage({"prompt_tokens": 50000, "completion_tokens": 5000})
        self.assertFalse(ledger.exhausted)
        self.assertEqual(ledger.remaining_tokens, 5000)
        self.assertFalse(ledger.is_exhausted())
        self.assertTrue(ledger.is_exhausted(50000))
        self.assertFalse(ledger.is_exhausted(0))
        ledger.note_model_usage({"prompt_tokens": 4000, "completion_tokens": 1000})
        self.assertTrue(ledger.exhausted)
        self.assertEqual(ledger.remaining_tokens, 0)
        self.assertTrue(ledger.is_exhausted(60000))
        self.assertFalse(ledger.is_exhausted(70000))
        self.assertFalse(ledger.over_hard)
        self.assertTrue(ledger.summary()["exhausted"])

    def test_unlimited_and_window_over_hard(self):
        unlimited = ContextLedger(10000, 500, "t1", max_total_tokens=0, n_ctx_source="props")
        unlimited.note_model_usage({"prompt_tokens": 100, "completion_tokens": 50})
        self.assertFalse(unlimited.exhausted)
        self.assertIsNone(unlimited.remaining_tokens)
        self.assertTrue(unlimited.is_exhausted(100))
        self.assertFalse(unlimited.is_exhausted(0))
        over = ContextLedger(10000, 2500, "t1", n_ctx_source="props")
        self.assertFalse(over.over_hard)
        over.note_model_usage({"prompt_tokens": 8000, "completion_tokens": 100})
        self.assertTrue(over.over_hard)
        self.assertTrue(over.summary()["over_hard"])
        self.assertEqual(over.rounds[0].prompt_tokens, 8000)

    def test_summary_cost_is_recorded_and_counts_toward_turn_tokens(self):
        ledger = ContextLedger(100000, 500, "t1", max_total_tokens=300, n_ctx_source="props")
        record = ledger.note_summary_cost(
            {"prompt_tokens": 300, "completion_tokens": 50},
            timings={"prompt_ms": 80.0},
        )
        self.assertEqual((record.kind, record.source, record.total), ("summary", "actual", 350))
        cost = ledger.summary_cost
        self.assertEqual(
            (cost["calls"], cost["prompt_tokens"], cost["completion_tokens"], cost["total_tokens"]),
            (1, 300, 50, 350),
        )
        self.assertEqual(cost["prompt_ms"], 80.0)
        self.assertEqual(ledger.summary()["total_tokens"], 350)
        self.assertTrue(ledger.exhausted)
        self.assertEqual(ledger.summary()["summary_cost"]["total_tokens"], 350)


class SerializationCase(unittest.TestCase):
    def test_snapshot_and_summary_are_json_serializable_with_details(self):
        ledger = ContextLedger(10000, 500, "t2", n_ctx_source="props", keep_images=2)
        ledger.note_model_usage(
            {
                "prompt_tokens": 600,
                "completion_tokens": 60,
                "prompt_tokens_details": {"cached_tokens": 240},
            },
            timings={"prompt_ms": 90.5, "predicted_per_second": 33.0},
            prompt_chars=2100,
        )
        ledger.note_model_usage(None, prompt_chars=700, completion_chars=70)
        ledger.note_summary_cost({"prompt_tokens": 200, "completion_tokens": 20})
        ledger.reserve_tool_result("a" * 7000, call_id="c0", order=0, name="read_file")
        self.assertEqual(
            ledger.submit_tool_result("b" * 350, call_id="c2", order=2, name="read_file", batch="b"),
            [],
        )
        images = ledger.plan_images([
            {"id": "i0", "tokens": 300},
            {"id": "i1", "tokens": 400},
            {"id": "i2", "tokens": 500},
        ])
        check = ledger.check_window(8000, trimmable_tokens=100)
        snapshot = ledger.snapshot()
        encoded = json.dumps(snapshot, ensure_ascii=False, allow_nan=False)
        decoded = json.loads(encoded)
        self.assertEqual(decoded["version"], 1)
        summary = decoded["summary"]
        self.assertEqual(summary["rounds"], 3)
        self.assertEqual(summary["prompt_tokens"], 600 + 200 + 200)
        self.assertEqual(summary["completion_tokens"], 60 + 20 + 20)
        self.assertEqual(summary["cached_tokens"], 240)
        self.assertEqual(summary["total_tokens"], 660 + 220 + 220)
        self.assertEqual(summary["peak_prompt_tokens"], 600)
        self.assertEqual(decoded["window"]["n_ctx"], 10000)
        self.assertEqual(decoded["window"]["n_ctx_source"], "props")
        self.assertTrue(decoded["window"]["n_ctx_is_actual"])
        self.assertEqual(decoded["calibration"]["samples"], 1)
        self.assertEqual(len(decoded["rounds"]), 3)
        first = decoded["rounds"][0]
        self.assertEqual(
            (first["source"], first["kind"], first["prompt_tokens"], first["completion_tokens"],
             first["cached_tokens"], first["total"]),
            ("actual", "round", 600, 60, 240, 660),
        )
        self.assertEqual(first["prompt_ms"], 90.5)
        self.assertEqual(first["predicted_tokens_per_second"], 33.0)
        self.assertEqual(decoded["rounds"][1]["source"], "estimated")
        self.assertEqual(decoded["rounds"][2]["kind"], "summary")
        self.assertEqual(len(decoded["tool_decisions"]), 1)
        self.assertEqual(decoded["tool_decisions"][0]["call_id"], "c0")
        self.assertEqual(summary["tool_visible_tokens"], 500)
        self.assertEqual(summary["tool_archived_tokens"], 2000)
        self.assertEqual(decoded["pending_tool_orders"], {"b": [2]})
        self.assertEqual(summary["summary_cost"]["calls"], 1)
        self.assertEqual(json.loads(ledger.to_json()), snapshot)
        json.dumps(ledger.summary(), ensure_ascii=False, allow_nan=False)
        json.dumps(images.to_dict(), ensure_ascii=False, allow_nan=False)
        json.dumps(asdict(check), ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
