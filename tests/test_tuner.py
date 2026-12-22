# -*- coding: utf-8 -*-
"""CEN-03/04/05：精调探针、进度解析、指标、duel 判定与探针会话。

搜索编排见 `test_tuner_search.py`；conf 改写与溢出判定见 `test_tuner_conf.py`；
总览/回退/写回/界面见 `test_tuner_overview.py`。共享构造器在 `_tuner_helpers.py`。
"""
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core import tuner  # noqa: E402
from _tuner_helpers import probes_for  # noqa: E402


class ProbeSpecTest(unittest.TestCase):
    def test_three_probes_in_order(self):
        specs = tuner.probe_specs(32768, 1)
        self.assertEqual([s["name"] for s in specs], ["short", "long", "tools"])
        self.assertEqual(specs[0]["n_predict"], 128)
        self.assertEqual(specs[1]["n_predict"], 128)
        self.assertEqual(specs[2]["n_predict"], 96)
        for spec in specs:
            self.assertTrue(spec["prompt"])
            self.assertGreater(spec["timeout"], 0)

    def test_long_prompt_scales_with_ctx_and_parallel(self):
        small = tuner.probe_specs(8192, 1)[1]["prompt"]
        big = tuner.probe_specs(32768, 1)[1]["prompt"]
        self.assertGreater(len(big), len(small) * 2)
        # 每会话 ctx = ctx / parallel：并发 4 时长 prompt 应显著变短
        parallel = tuner.probe_specs(32768, 4)[1]["prompt"]
        self.assertLess(len(parallel), len(big))
        self.assertGreaterEqual(len(parallel), 512 * 3.5 * 0.8)

    def test_short_and_tools_prompts_are_stable_fixtures(self):
        self.assertEqual(tuner.probe_specs(32768, 1)[0]["prompt"],
                         tuner.probe_specs(131072, 8)[0]["prompt"])
        self.assertIn("search_docs", tuner.probe_specs(32768, 1)[2]["prompt"])
        self.assertGreaterEqual(len(tuner.probe_specs(32768, 1)[0]["prompt"]), 600,
                                "短问答 prompt 应接近 128~256 token")

    def test_long_prompt_calibrated_with_tokenize(self):
        s = tuner._ProbeSession(
            "base", {}, {}, {"layers": 30}, {},
            [{"name": "long", "prompt": "fallback", "n_predict": 8, "timeout": 10,
              "target_tokens": 1000}],
            cancel_event=threading.Event(), deadline=time.time() + 60,
            log_fn=lambda m: None)
        sample = tuner._LONG_BASE * 3
        with mock.patch.object(s, "_tokenize_len",
                               side_effect=lambda port, text:
                               len(sample) // 5 if text == sample else len(text) // 5):
            prompt = s._calibrated_long_prompt(12345, s.specs[0])
        tokens = len(prompt) // 5
        self.assertTrue(920 <= tokens <= 1120, tokens)
        with mock.patch.object(s, "_tokenize_len", return_value=0):
            self.assertEqual(s._calibrated_long_prompt(12345, s.specs[0]), "fallback")


class ParseCompletionTest(unittest.TestCase):
    def test_reads_llama_timings(self):
        data = {"timings": {
            "prompt_n": 100, "prompt_ms": 200.0, "prompt_per_second": 500.0,
            "predicted_n": 64, "predicted_ms": 640.0, "predicted_per_second": 100.0,
        }}
        r = tuner.parse_completion(data, 0.9)
        self.assertTrue(r["ok"])
        self.assertEqual(r["prompt_n"], 100)
        self.assertEqual(r["predicted_n"], 64)
        self.assertAlmostEqual(r["decode_tps"], 100.0, places=2)
        self.assertAlmostEqual(r["prefill_tps"], 500.0, places=2)
        self.assertAlmostEqual(r["ttft_ms"], 200.0, places=1)
        self.assertAlmostEqual(r["total_ms"], 840.0, places=1)

    def test_falls_back_to_counts_and_elapsed(self):
        data = {"usage": {"prompt_tokens": 50, "completion_tokens": 20}}
        r = tuner.parse_completion(data, 2.0)
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(r["decode_tps"], 10.0, places=2)
        self.assertAlmostEqual(r["total_ms"], 2000.0, places=1)

    def test_missing_tokens_is_failure(self):
        self.assertFalse(tuner.parse_completion({}, 1.0)["ok"])
        self.assertFalse(tuner.parse_completion({"timings": {"predicted_n": 0}}, 1.0)["ok"])


class MetricTest(unittest.TestCase):
    def test_metrics_match_definition(self):
        p = probes_for(50.0)
        m = tuner.metrics_from_probes(p)
        self.assertAlmostEqual(m["short"], 50.0, places=6)
        self.assertAlmostEqual(m["long"], 50.0, places=6)
        self.assertAlmostEqual(m["tools"], 50.0, places=6)
        self.assertAlmostEqual(tuner.score_metrics(m), 50.0, places=6)

    def test_failed_or_zero_probe_gives_zero(self):
        p = probes_for(50.0)
        p["long"]["ok"] = False
        self.assertEqual(tuner.metrics_from_probes(p)["long"], 0.0)
        self.assertEqual(tuner.score_metrics(tuner.metrics_from_probes(p)), 0.0)

    def test_tools_metric_rewards_lower_ttft(self):
        fast = {"ok": True, "prompt_n": 100, "predicted_n": 10, "total_ms": 1000.0}
        slow = dict(fast, total_ms=2000.0)
        self.assertGreater(tuner.probe_metric("tools", fast),
                           tuner.probe_metric("tools", slow))

    def test_summarize_rounds_uses_medians(self):
        rounds = [probes_for(10.0), probes_for(30.0), probes_for(20.0)]
        s = tuner.summarize_probe_rounds(rounds)
        self.assertEqual(s["short"]["rounds"], 3)
        self.assertAlmostEqual(s["short"]["decode_tps"], 20.0, places=2)
        self.assertFalse(tuner.summarize_probe_rounds([{}])["short"]["ok"])


class DuelVerdictTest(unittest.TestCase):
    def _verdict(self, base, cand, threshold=4.0):
        return tuner.duel_verdict([probes_for(m) for m in base],
                                  [probes_for(m) for m in cand], threshold)

    def test_clear_win_is_accepted(self):
        v = self._verdict([100, 100, 100], [110, 110, 110])
        self.assertTrue(v["accepted"])
        self.assertAlmostEqual(v["delta_pct"], 10.0, places=1)
        self.assertEqual(v["rounds"], 3)

    def test_below_four_percent_is_rejected(self):
        v = self._verdict([100, 100, 100], [103, 103, 103])
        self.assertFalse(v["accepted"])
        self.assertAlmostEqual(v["delta_pct"], 3.0, places=1)
        self.assertIn("4%", v["reason"])

    def test_noisy_result_uses_paired_median(self):
        v = self._verdict([100, 100, 100], [130, 100, 100])
        self.assertFalse(v["accepted"], "只有一轮暴涨不能算稳定领先")

    def test_majority_must_be_positive(self):
        # 2 轮：[1.10, 0.99] 中位数 ≈ +4.5%，但只有 1 轮为正 → 拒绝
        v = self._verdict([100, 100], [110, 99], threshold=4.0)
        self.assertFalse(v["accepted"])
        self.assertFalse(v["majority_positive"])

    def test_probe_regression_blocks_acceptance(self):
        base = probes_for(100.0)
        cand = probes_for(110.0)
        cand["long"] = {"ok": True, "decode_tps": 70.0, "prefill_tps": 70.0}
        rounds_b = [base, base, base]
        rounds_c = [cand, cand, cand]
        v = tuner.duel_verdict(rounds_b, rounds_c, 4.0)
        self.assertFalse(v["accepted"])
        self.assertLess(v["probe_deltas"]["long"], -3.0)
        self.assertIn("退步", v["reason"])

    def test_missing_or_mismatched_rounds_rejected(self):
        self.assertFalse(tuner.duel_verdict([], [probes_for(1)], 4.0)["accepted"])
        self.assertFalse(tuner.duel_verdict([probes_for(1)], [probes_for(2), probes_for(2)],
                                            4.0)["accepted"])

    def test_empty_probe_round_rejected(self):
        v = tuner.duel_verdict([probes_for(10)], [{}], 4.0)
        self.assertFalse(v["accepted"])
        self.assertIn("不完整", v["reason"])


class ProbeSessionTest(unittest.TestCase):
    def _session(self, specs=None):
        return tuner._ProbeSession(
            "base", {"models": {"active": "base"}}, {}, {"layers": 48}, {},
            specs or [{"name": n, "prompt": f"p-{n}", "n_predict": 8, "timeout": 10}
                      for n in ("short", "long", "tools")],
            cancel_event=threading.Event(), deadline=time.time() + 60,
            log_fn=lambda m: None)

    def test_warmup_then_discard_first_then_three_probes(self):
        s = self._session()
        calls = []
        results = {"Hello": {"ok": True}, "p-short": {"ok": True, "decode_tps": 10},
                   "p-long": {"ok": True, "decode_tps": 10}, "p-tools": {"ok": True}}

        def completion(port, prompt, n_predict, timeout):
            calls.append((prompt, n_predict))
            if prompt == "p-short" and n_predict == 16:
                return {"ok": True, "decode_tps": 999}   # 被丢弃的冷启动结果
            return results[prompt]

        with mock.patch.object(s, "_start", return_value=(12345, "b1")), \
             mock.patch.object(s, "_stop") as stop, \
             mock.patch.object(s, "_completion", side_effect=completion):
            out = s.measure({"cpu_moe": False, "n_cpu_moe": 24,
                             "moe_cache_mib": 1000, "moe_cache_cpu_share": "0.5",
                             "ubatch_size": "1024"})
        self.assertTrue(out["ok"], out)
        self.assertEqual([c[0] for c in calls],
                         ["Hello", "Hello", "p-short", "p-short", "p-long", "p-tools"])
        self.assertEqual(calls[2][1], 16, "首个正式结果必须丢弃")
        self.assertEqual(out["build"], "b1")
        self.assertEqual(set(out["probes"]), {"short", "long", "tools"})
        self.assertEqual(out["probes"]["short"]["decode_tps"], 10,
                         "丢弃的结果不能进入指标")
        stop.assert_called_once()

    def test_probe_failure_is_reported_and_process_stopped(self):
        s = self._session()
        with mock.patch.object(s, "_start", return_value=(12345, "b1")), \
             mock.patch.object(s, "_stop") as stop, \
             mock.patch.object(s, "_completion",
                               side_effect=[{"ok": True}, {"ok": True},
                                            {"ok": True}, {"ok": False}]) as comp:
            out = s.measure({"cpu_moe": False, "n_cpu_moe": 0, "moe_cache_mib": 0,
                             "moe_cache_cpu_share": "", "ubatch_size": ""})
        self.assertFalse(out["ok"])
        self.assertIn("probe 失败", out["error"])
        stop.assert_called_once()

    def test_start_failure_is_reported(self):
        s = self._session()
        with mock.patch.object(s, "_start", side_effect=tuner.TuneError("OOM")), \
             mock.patch.object(s, "_stop") as stop:
            out = s.measure({"cpu_moe": False, "n_cpu_moe": 0, "moe_cache_mib": 0,
                             "moe_cache_cpu_share": "", "ubatch_size": ""})
        self.assertFalse(out["ok"])
        self.assertIn("OOM", out["error"])
        stop.assert_called_once()


class KeywordArgsTest(unittest.TestCase):
    def test_truthy(self):
        self.assertTrue(tuner._truthy("on"))
        self.assertFalse(tuner._truthy(""))
        self.assertFalse(tuner._truthy("false"))

if __name__ == "__main__":
    unittest.main()
