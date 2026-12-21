# -*- coding: utf-8 -*-
"""CEN-03/04/05：精调探针、duel、搜索、临时 conf 与写回。"""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuner, tuner_conf, tuner_runner, tuning_apply  # noqa: E402


def probes_for(metric: float) -> dict:
    """构造三类 probe 结果，使 probe_metric 都等于 metric。"""
    total_ms = 20000.0 / max(metric, 0.001) if metric > 0 else 0.0
    return {
        "short": {"ok": True, "decode_tps": metric},
        "long": {"ok": True, "decode_tps": metric, "prefill_tps": metric},
        "tools": {"ok": True, "prompt_n": 10, "predicted_n": 10, "total_ms": total_ms},
    }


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


class ParamsTest(unittest.TestCase):
    def test_normalize_and_keys(self):
        p = tuner.normalized_params({"cpu_moe": "true", "n_cpu_moe": "3",
                                     "moe_cache_mib": "6000"})
        self.assertTrue(p["cpu_moe"])
        self.assertEqual(p["n_cpu_moe"], 3)
        self.assertEqual(p["moe_cache_mib"], 6000)
        self.assertEqual(tuner.params_key({"ubatch_size": ""}),
                         tuner.params_key({"ubatch_size": "512"}))
        self.assertEqual(tuner.params_key({"moe_cache_cpu_share": ""}),
                         tuner.params_key({"moe_cache_cpu_share": "0"}))

    def test_make_candidate_all_layers_becomes_cpu_moe(self):
        base = {"cpu_moe": False, "n_cpu_moe": 4, "_layers": 48}
        p = tuner.make_candidate(base, nmoe=48)
        self.assertTrue(p["cpu_moe"])
        self.assertEqual(p["n_cpu_moe"], 0)
        p2 = tuner.make_candidate(base, nmoe=12)
        self.assertFalse(p2["cpu_moe"])
        self.assertEqual(p2["n_cpu_moe"], 12)

    def test_candidate_lists(self):
        cc = tuner.cache_candidates(0, 6000)
        self.assertIn(0, cc)
        self.assertTrue(all(v % 256 == 0 for v in cc))
        self.assertTrue(all(v <= 6000 for v in cc))
        self.assertEqual(len(cc), len(set(cc)))
        nc = tuner.nmoe_candidates(20, 48)
        self.assertIn(0, nc)
        self.assertIn(48, nc)
        self.assertIn(20, nc)
        self.assertEqual(tuner.nmoe_neighbors(24, 48), [25, 23, 26, 22])
        self.assertEqual(tuner.nmoe_neighbors(0, 48), [1, 2])
        ub = tuner.ubatch_candidates("768")
        self.assertIn("768", ub)
        for v in ("256", "512", "1024", "2048"):
            self.assertIn(v, ub)
        sh = tuner.share_candidates("")
        self.assertEqual(sh, ["0", "0.5", "0.95"])

    def test_base_params_from_info_launcher_precedence(self):
        p = tuner.base_params_from_info({"n_cpu_moe": 7, "cpu_moe": True,
                                         "moe_cache_mib": 1000,
                                         "moe_cache_cpu_share": "0.5"})
        self.assertFalse(p["cpu_moe"], "n_cpu_moe > 0 时启动器不传 cpu_moe")
        self.assertEqual(p["n_cpu_moe"], 7)
        p2 = tuner.base_params_from_info({"cpu_moe": True, "n_cpu_moe": 0})
        self.assertTrue(p2["cpu_moe"])

    def test_actual_params_restore_empty_defaults(self):
        base = {"ubatch_size": "", "moe_cache_cpu_share": ""}
        p = tuner._actual_params({"ubatch_size": "512", "moe_cache_cpu_share": "0"}, base)
        self.assertEqual(p["ubatch_size"], "")
        self.assertEqual(p["moe_cache_cpu_share"], "")
        q = tuner._actual_params({"ubatch_size": "1024", "moe_cache_cpu_share": "0.5"}, base)
        self.assertEqual(q["ubatch_size"], "1024")
        self.assertEqual(q["moe_cache_cpu_share"], "0.5")


class SearchTest(unittest.TestCase):
    """注入假 evaluate/duel，只验证搜索编排、闸门、预算与判定衔接。"""

    BASE = {"cpu_moe": False, "n_cpu_moe": 40, "moe_cache_mib": 0,
            "moe_cache_cpu_share": "", "ubatch_size": ""}

    IDEAL = {"nmoe": 18, "cache": 768, "ubatch": "1024", "share": "0.5"}

    def _score(self, p):
        # 与维度可分离的得分：越接近理想值越快
        def close(a, b, span):
            return 1.0 / (1.0 + abs(a - b) / span)
        nmoe = 48 if p["cpu_moe"] else p["n_cpu_moe"]
        v = close(nmoe, self.IDEAL["nmoe"], 12)
        v *= 0.6 + 0.4 * close(p["moe_cache_mib"], self.IDEAL["cache"], 1500)
        v *= 0.6 + 0.4 * close(int(p["ubatch_size"] or 512), int(self.IDEAL["ubatch"]), 1024)
        v *= 0.6 + 0.4 * close(tuner._share_value(p["moe_cache_cpu_share"]), 0.5, 0.5)
        return v * 100.0

    def _run(self, *, max_candidates=20, budget=99, cache_supported=True,
             share_supported=True, fits_ok=True, moe=True, duel_rounds=3,
             threshold=4.0, duel_ok=True):
        calls = []
        fits_calls = []
        duel_calls = []

        def fits(p):
            fits_calls.append(p)
            if not fits_ok:
                return False, "显存超出"
            return True, ""

        def evaluate(p):
            calls.append(p)
            m = self._score(p)
            return {"ok": True, "metrics": {n: m for n in tuner.PROBE_NAMES},
                    "probes": probes_for(m), "params": p}

        def duel(b, c, rounds):
            duel_calls.append((b, c, rounds))
            if not duel_ok:
                return {"ok": False, "error": "boom"}
            bm, cm = self._score(b), self._score(c)
            return {"ok": True,
                    "base_rounds": [probes_for(bm) for _ in range(rounds)],
                    "cand_rounds": [probes_for(cm) for _ in range(rounds)]}

        budget_state = {"left": budget}

        def budget_left():
            if budget_state["left"] <= 0:
                return False
            budget_state["left"] -= 1
            return True

        base = dict(self.BASE)
        if not moe:
            base.update({"cpu_moe": False, "n_cpu_moe": 0, "moe_cache_mib": 0,
                         "moe_cache_cpu_share": ""})
        result = tuner.run_search(
            base, layers=48, moe=moe, cache_supported=cache_supported,
            share_supported=share_supported, headroom_mb=3000, ubatch_max=2048,
            max_candidates=max_candidates, threshold_pct=threshold,
            duel_rounds=duel_rounds, fits=fits, evaluate=evaluate, duel=duel,
            budget_left=budget_left, is_cancelled=lambda: False)
        return result, calls, fits_calls, duel_calls

    def test_finds_ideal_and_accepts(self):
        result, calls, fits_calls, duel_calls = self._run()
        self.assertTrue(result["ok"])
        self.assertEqual(result["used"], len(calls) - 1)
        self.assertTrue(result["accepted"], result.get("reason"))
        w = result["winner"]
        self.assertEqual(w["n_cpu_moe"], self.IDEAL["nmoe"])
        self.assertEqual(w["moe_cache_mib"], self.IDEAL["cache"])
        self.assertEqual(w["ubatch_size"], "1024")
        self.assertEqual(w["moe_cache_cpu_share"], "0.5")
        self.assertEqual(len(duel_calls), 1)
        self.assertEqual(duel_calls[0][2], 3)
        self.assertGreater(result["delta_pct"], 4.0)
        self.assertTrue(fits_calls, "候选必须先过闸门")

    def test_failed_gate_never_measured(self):
        result, calls, fits_calls, _ = self._run(fits_ok=False)
        self.assertTrue(result["ok"])
        self.assertFalse(result["accepted"])
        self.assertEqual(calls, [self._base_search()], "除基线外不进入测速")
        self.assertTrue(fits_calls)

    def test_budget_stops_search(self):
        result, calls, _, _ = self._run(max_candidates=20, budget=2)
        self.assertTrue(result["ok"])
        self.assertLessEqual(result["used"], 2)
        self.assertEqual(len(calls) - 1, result["used"])
        self.assertFalse(result["accepted"], "时间预算不足时没进最终复测，保留基线")
        self.assertIn("时间预算", result["reason"])

    def test_candidate_cap_still_duels_while_time_remains(self):
        result, calls, _, duel_calls = self._run(max_candidates=2)
        self.assertTrue(result["ok"])
        self.assertLessEqual(result["used"], 2)
        self.assertEqual(len(duel_calls), 1, "候选数上限只限制搜索，不阻止最终复测")

    def test_cache_and_share_only_when_supported(self):
        result, calls, _, _ = self._run(cache_supported=False, share_supported=True)
        for p in calls[1:]:
            self.assertEqual(p["moe_cache_mib"], 0)
            self.assertEqual(tuner._share_value(p["moe_cache_cpu_share"]), 0.0)
        result2, calls2, _, _ = self._run(cache_supported=True, share_supported=False)
        # cache 搜索仍进行，但没有 cpu-share 阶段
        self.assertTrue(any(p["moe_cache_mib"] > 0 for p in calls2[1:]))
        self.assertTrue(all(p["moe_cache_cpu_share"] == "0" for p in calls2[1:]))

    def test_dense_model_skips_moe_and_ubatch_phases(self):
        # 实测 dense 全 GPU 在 ub>=512 后 prefill 已平台、ub 只费显存；自动精调跳过 ubatch。
        result, calls, _, duel_calls = self._run(moe=False)
        self.assertEqual(len(calls), 1, "稠密模型只测基线，不再搜 ubatch")
        self.assertEqual(calls[0], tuner.search_params_from_base(dict(
            self.BASE, cpu_moe=False, n_cpu_moe=0, moe_cache_mib=0, moe_cache_cpu_share="")))
        self.assertFalse(result["accepted"])
        self.assertIn("公式基线已足够好", result["reason"])
        self.assertEqual(duel_calls, [])
        for p in calls:
            self.assertEqual(p["moe_cache_mib"], 0)
            self.assertFalse(p["cpu_moe"])
            self.assertEqual(p["n_cpu_moe"], 0)
            self.assertEqual(tuner._share_value(p["moe_cache_cpu_share"]), 0.0)

    def test_duel_failure_keeps_baseline(self):
        result, _, _, _ = self._run(duel_ok=False)
        self.assertTrue(result["ok"])
        self.assertFalse(result["accepted"])
        self.assertIn("最终复测失败", result["reason"])

    def test_baseline_measurement_failure_reported(self):
        result = tuner.run_search(
            self.BASE, layers=48, moe=True, cache_supported=True,
            share_supported=True, headroom_mb=100, ubatch_max=2048,
            max_candidates=5, threshold_pct=4.0, duel_rounds=3,
            fits=lambda p: (True, ""), evaluate=lambda p: {"ok": False, "error": "OOM"},
            duel=lambda *a, **k: {"ok": False},
            budget_left=lambda: True, is_cancelled=lambda: False)
        self.assertFalse(result["ok"])
        self.assertIn("基线测量失败", result["error"])

    def _base_search(self):
        return tuner.search_params_from_base(self.BASE)


class ConfRewriteTest(unittest.TestCase):
    SAMPLE = ("\ufeff[models]\nactive = base\n\n[gpu]\nn_gpu_layers = 20\n"
              "ctx_size = 8192\n\n[extra]\nargs = --no-warmup\n")

    def test_update_existing_and_insert_missing(self):
        text = self.SAMPLE.lstrip("\ufeff")
        out = tuner.rewrite_conf_text(text, {"gpu": {
            "n_gpu_layers": "30", "moe_cache_mib": "6000",
            "ubatch_size": "1024", "moe_cache_cpu_share": "0.5"}})
        self.assertIn("n_gpu_layers = 30", out)
        self.assertIn("ctx_size = 8192", out)
        self.assertIn("moe_cache_mib = 6000", out)
        self.assertIn("ubatch_size = 1024", out)
        self.assertIn("moe_cache_cpu_share = 0.5", out)
        self.assertEqual(out.count("[gpu]"), 1)
        self.assertNotIn("[gpu]\n[gpu]", out)

    def test_missing_section_is_appended(self):
        out = tuner.rewrite_conf_text(self.SAMPLE.lstrip("\ufeff"),
                                      {"qwen4": {"moe_cache_mib": "256"}})
        self.assertIn("[qwen4]\nmoe_cache_mib = 256", out)

    def test_crlf_preserved(self):
        out = tuner.rewrite_conf_text(self.SAMPLE.lstrip("\ufeff").replace("\n", "\r\n"),
                                      {"gpu": {"n_gpu_layers": "5"}})
        self.assertIn("\r\n", out)
        self.assertIn("n_gpu_layers = 5", out)

    def test_write_candidate_conf_keeps_bom_and_does_not_touch_source(self):
        tmp = Path(tempfile.mkdtemp(prefix="tuner-conf-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        src = tmp / "live.ini"
        src.write_text(self.SAMPLE, encoding="utf-8")
        before = src.read_bytes()
        dst = tmp / "cand.ini"
        tuner.write_candidate_conf(dst, src, "base", {
            "cpu_moe": False, "n_cpu_moe": "24", "moe_cache_mib": "768",
            "moe_cache_cpu_share": "0.5", "ubatch_size": "1024"})
        self.assertTrue(dst.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertEqual(src.read_bytes(), before, "候选 conf 不能改正式配置")
        text = dst.read_text(encoding="utf-8-sig")
        self.assertIn("n_cpu_moe = 24", text)
        self.assertIn("moe_cache_mib = 768", text)
        self.assertIn("ubatch_size = 1024", text)
        self.assertIn("cpu_moe = false", text)
        self.assertIn("moe_cache_cpu_share = 0.5", text)

    def test_params_conf_updates_use_card_section(self):
        self.assertEqual(list(tuner._params_conf_updates("base", {})), ["gpu"])
        self.assertEqual(list(tuner._params_conf_updates("qwen4", {})), ["qwen4"])

    def test_search_flags_in_extra_detected(self):
        values = {"gpu": {"extra_args": "--threads 8 --n-cpu-moe 7"},
                  "extra": {"args": ""}}
        self.assertEqual(tuner._search_flags_in_extra(values, "base"), ["--n-cpu-moe"])
        values2 = {"gpu": {"extra_args": ""}, "extra": {"args": "--moe-cache-mib=1000 -ub 512"}}
        self.assertEqual(set(tuner._search_flags_in_extra(values2, "base")),
                         {"--moe-cache-mib", "-ub"})
        values3 = {"gpu": {"extra_args": "--threads 8 --mlock"}}
        self.assertEqual(tuner._search_flags_in_extra(values3, "base"), [])


class OverflowTest(unittest.TestCase):
    def test_parse_buffer_sums_all_lines(self):
        log_text = ("llama_kv_cache:      CUDA0 KV buffer size =  11.25 MiB\n"
                    "sched_reserve:      CUDA0 compute buffer size = 288.28 MiB\n"
                    "sched_reserve:  CUDA_Host compute buffer size =  30.34 MiB\n")
        self.assertAlmostEqual(tuner.parse_buffer_mb(log_text), 329.87, places=2)
        self.assertEqual(tuner.parse_buffer_mb(""), 0.0)

    def test_spill_by_keyword(self):
        d = tuner.spill_detected("CUDA error: out of memory", 5000, 1000)
        self.assertTrue(d["overflow"])

    def test_spill_by_buffers_plus_weights(self):
        log_text = "sched_reserve: CUDA0 compute buffer size = 4000.00 MiB\n"
        d = tuner.spill_detected(log_text, 5000, 2000)
        self.assertTrue(d["overflow"], d)
        d2 = tuner.spill_detected(log_text, 8000, 2000)
        self.assertFalse(d2["overflow"], d2)

    def test_no_buffer_lines_is_not_failure(self):
        d = tuner.spill_detected("started ok", 5000, 1000)
        self.assertFalse(d["overflow"])
        self.assertIn("跳过", d["reason"])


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


class GateTest(unittest.TestCase):
    INFO = {"ctx": 8192, "ngl": 48, "ctk": "q8_0", "ctv": "q8_0", "path": "",
            "size": 30 * 1024 ** 3, "batch_size": "", "vision_ok": False,
            "cpu_moe": True, "n_cpu_moe": 0}
    META = {"layers": 48, "experts": 256, "heads": 8, "heads_kv": 8, "embd": 4096}
    HW = {"gpu_name": "RTX 5060", "vram_total_mb": 8151, "vram_used_mb": 0,
          "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_free_mb": 7000,
          "ram_total_gb": 64, "ram_used_gb": 8, "ram_bw_gbs": 50.0, "cpu_threads": 16}

    def _gate(self, ram_reserve=3.0):
        with mock.patch.object(tuner_conf, "card_settings", return_value={
                "vision": False, "flash_attn": True, "extra_args": ""}):
            return tuner._gate_context({"gpu": {}}, "base", self.INFO, self.META,
                                       self.HW, ram_reserve)

    def test_headroom_and_gate(self):
        g = self._gate()
        self.assertGreater(g["headroom_mb"], 0)
        self.assertEqual(g["ubatch_max"], 2048)
        ok, _ = g["fits"]({"cpu_moe": True, "n_cpu_moe": 0, "moe_cache_mib": 0,
                           "moe_cache_cpu_share": "", "ubatch_size": "512"})
        self.assertTrue(ok)
        bad, why = g["fits"]({"cpu_moe": False, "n_cpu_moe": 0,
                              "moe_cache_mib": g["headroom_mb"] + 5000,
                              "moe_cache_cpu_share": "", "ubatch_size": "512"})
        self.assertFalse(bad)
        self.assertIn("显存", why)

    def test_ubatch_buffer_is_accounted(self):
        g = self._gate()
        low = g["need"]({"cpu_moe": True, "n_cpu_moe": 0, "moe_cache_mib": 0,
                         "moe_cache_cpu_share": "", "ubatch_size": "512"})
        high = g["need"]({"cpu_moe": True, "n_cpu_moe": 0, "moe_cache_mib": 0,
                          "moe_cache_cpu_share": "", "ubatch_size": "2048"})
        self.assertGreater(high, low)

    def test_ram_reserve_reduces_room(self):
        g3 = self._gate(3.0)
        g40 = self._gate(40.0)
        params = {"cpu_moe": True, "n_cpu_moe": 0, "moe_cache_mib": 0,
                  "moe_cache_cpu_share": "", "ubatch_size": "512"}
        # 64GB 机器上默认 3GB 预留能装下；40GB 预留只剩 16GB 内存，装不下 27GB CPU 专家
        self.assertTrue(g3["fits"](params)[0])
        self.assertFalse(g40["fits"](params)[0])


class KeywordArgsTest(unittest.TestCase):
    def test_truthy(self):
        self.assertTrue(tuner._truthy("on"))
        self.assertFalse(tuner._truthy(""))
        self.assertFalse(tuner._truthy("false"))


class TuneOverviewTest(unittest.TestCase):
    INFO = {"path": "m.gguf", "size": 1, "ngl": 30, "ctx": 32768,
            "cpu_moe": False, "n_cpu_moe": 25, "moe_cache_mib": 1000,
            "moe_cache_cpu_share": "0.5", "ubatch_size": "1024",
            "batch_size": "", "vision_ok": False, "sampling": {}}
    HW = {"gpu_name": "RTX 5060", "vram_total_mb": 8151, "cpu_threads": 16,
          "ram_total_gb": 32, "ram_channels": 2, "ram_bw_gbs": 50}
    BUILD = "b6112-abcdef"

    def _fp(self):
        return tuner.tuner_cache.make_fingerprint(self.INFO, self.HW, self.BUILD,
                                                   tuner.PROBES_VERSION)

    def _matching_entry(self):
        fp = self._fp()
        return {"tune": {
            "schema_version": 2, "model_fp": fp["model_fp"], "hw_fp": fp["hw_fp"],
            "build": fp["build"], "probes": fp["probes"], "accepted": True,
            "delta_pct": 8.5, "baseline": {"n_cpu_moe": 30}, "winner": {
                "cpu_moe": False, "n_cpu_moe": 25, "moe_cache_mib": 1000,
                "moe_cache_cpu_share": "0.5", "ubatch_size": "1024"},
            "formula_baseline": {"cpu_moe": False, "n_cpu_moe": 30,
                                 "moe_cache_mib": 0, "moe_cache_cpu_share": "",
                                 "ubatch_size": ""},
        }}

    def _overview(self, entry):
        fp = self._fp()
        patches = [
            mock.patch.object(tuner, "parse_conf", return_value={"models": {"active": "base"}}),
            mock.patch.object(tuner, "all_roles", return_value={"base": {}}),
            mock.patch.object(tuner, "build_models", return_value={"base": self.INFO}),
            mock.patch.object(tuner, "hardware_snapshot", return_value=self.HW),
            mock.patch.object(tuner, "server_info", return_value={
                "running_version": self.BUILD}),
            mock.patch.object(tuner.tuner_cache, "read_all", return_value={"base": entry}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        out = tuner._tune_overview("base")
        for p in patches:
            p.stop()
        return out, fp

    def test_no_tune_record(self):
        out, _ = self._overview({})
        self.assertIsNone(out["tuned"])
        self.assertFalse(out["stale"])
        self.assertFalse(out["has_baseline"])

    def test_matching_record_is_fresh(self):
        out, fp = self._overview(self._matching_entry())
        self.assertTrue(out["has_baseline"])
        self.assertFalse(out["stale"], out["stale_reasons"])
        self.assertEqual(out["tuned"]["delta_pct"], 8.5)
        self.assertEqual(out["current_build"], "b6112-abcdef")

    def test_build_change_marks_stale(self):
        entry = {"tune": {
            "schema_version": 2,
            "model_fp": tuner.tuner_cache.model_fingerprint(self.INFO),
            "hw_fp": tuner.tuner_cache.hw_fingerprint(self.HW),
            "build": "b6099-abcdef",
            "probes": tuner.tuner_cache.probes_fingerprint(tuner.PROBES_VERSION),
            "accepted": True, "delta_pct": 5.0,
            "baseline": {}, "winner": {
                "cpu_moe": False, "n_cpu_moe": 25, "moe_cache_mib": 1000,
                "moe_cache_cpu_share": "0.5", "ubatch_size": "1024"},
        }}
        out, _ = self._overview(entry)
        self.assertTrue(out["stale"])
        self.assertTrue(any("构建" in r for r in out["stale_reasons"]))

    def test_params_changed_on_card_marks_stale(self):
        entry = self._matching_entry()
        out, _ = self._overview(entry)
        self.assertFalse(out["stale"])
        # 用户把卡上的 n_cpu_moe 从 25 改回 30
        self.INFO["n_cpu_moe"] = 30
        try:
            out2, _ = self._overview(entry)
        finally:
            self.INFO["n_cpu_moe"] = 25
        self.assertTrue(out2["stale"])
        self.assertTrue(any("改动" in r for r in out2["stale_reasons"]))


class TuneRevertTest(unittest.TestCase):
    def test_revert_restores_formula_baseline_and_clears_tune(self):
        info = {"path": "m.gguf", "ngl": 30, "ctx": 8192, "ctk": "q8_0",
                "ctv": "q8_0", "max_tokens": 4096, "vision_ok": False,
                "engram_mode": "", "sampling": {}, "cpu_moe": False,
                "n_cpu_moe": 25, "moe_cache_mib": 1000, "moe_cache_cpu_share": "0.5",
                "ubatch_size": "1024"}
        rec = {"accepted": True, "build": "b1", "delta_pct": 6.0,
               "baseline": {"n_cpu_moe": 30},
               "formula_baseline": {"cpu_moe": False, "n_cpu_moe": 30,
                                    "moe_cache_mib": 0, "moe_cache_cpu_share": "",
                                    "ubatch_size": ""},
               "winner": {"n_cpu_moe": 25}}
        captured = {}
        patches = [
            mock.patch.object(tuner, "parse_conf", return_value={"models": {"active": "base"}}),
            mock.patch.object(tuner, "all_roles", return_value={"base": {}}),
            mock.patch.object(tuner, "build_models", return_value={"base": info}),
            mock.patch.object(tuner_runner, "card_settings", return_value={
                "parallel": 1, "flash_attn": True, "vision": False, "web": False,
                "extra_args": ""}),
            mock.patch.object(tuner.tuner_cache, "read_all",
                              return_value={"base": {"tune": rec}}),
            mock.patch.object(tuner.tuner_cache, "clear_tune",
                              side_effect=lambda r: captured.setdefault("cleared", r)),
            mock.patch.object(tuner, "apply_recommend",
                              side_effect=lambda payload: captured.setdefault("payload", payload)
                              or {"ok": True, "written": payload["apply"]}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        result = tuner.tune_revert("base")
        self.assertTrue(result["ok"], result)
        apply = captured["payload"]["apply"]
        self.assertEqual(apply["n_cpu_moe"], "30")
        self.assertEqual(apply["moe_cache_mib"], "0")
        self.assertEqual(apply["ubatch_size"], "")
        self.assertEqual(apply["tuned_build"], "")
        self.assertEqual(apply["tuned_at"], "")
        self.assertEqual(apply["tuned_fp"], "")
        self.assertEqual(captured["cleared"], "base")

    def test_revert_without_record_is_rejected(self):
        patches = [
            mock.patch.object(tuner, "parse_conf", return_value={"models": {"active": "base"}}),
            mock.patch.object(tuner, "all_roles", return_value={"base": {}}),
            mock.patch.object(tuner.tuner_cache, "read_all", return_value={}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with self.assertRaises(ValueError):
            tuner.tune_revert("base")


class ApplyTunedFieldsTest(unittest.TestCase):
    """apply_recommend 补充：ubatch_size 与 tuned_build/at/fp 写回（CEN-03）。"""

    def setUp(self):
        from core import tuning
        self.tuning = tuning_apply
        self.updates = []
        self.info = {"path": "C:/models/m.gguf", "vision_ok": False, "sampling": {},
                     "threads": 8, "parallel": 1, "batch_size": "2048",
                     "ubatch_size": "", "threads_batch": "", "cont_batching": True,
                     "mtp": False, "mtp_model": "", "engram_mode": "",
                     "engram_path_cfg": "", "cpu_moe": False, "n_cpu_moe": 0,
                     "moe_cache_mib": 0, "moe_cache_cpu_share": ""}
        patches = [
            mock.patch.object(tuning_apply, "parse_conf",
                              lambda: {"models": {"active": "base"}}),
            mock.patch.object(tuning_apply, "all_roles", lambda v: {"base": {}}),
            mock.patch.object(tuning_apply, "build_models",
                              lambda v: {"base": self.info}),
            mock.patch.object(tuning_apply, "backup_conf", lambda: None),
            mock.patch.object(tuning_apply, "update_conf",
                              lambda upd: self.updates.append(upd)),
            mock.patch.object(tuning_apply, "log", lambda *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _apply(self, **extra):
        apply = {"n_gpu_layers": 30, "ctx_size": 32768, "parallel": 1,
                 "cache_type_k": "q8_0", "cache_type_v": "q4_0",
                 "flash_attn": "on", "extra_args": ""}
        apply.update(extra)
        return self.tuning.apply_recommend({"model": "base", "apply": apply})

    def test_ubatch_and_tuned_metadata_written(self):
        result = self._apply(ubatch_size="1024", n_cpu_moe="25",
                             moe_cache_mib="1000", moe_cache_cpu_share="0.5",
                             tuned_build="b6112-abcdef", tuned_at="1760000000",
                             tuned_fp="fp-1")
        self.assertTrue(result.get("ok"), result)
        gpu = self.updates[0]["gpu"]
        self.assertEqual(gpu["ubatch_size"], "1024")
        self.assertEqual(gpu["moe_cache_mib"], "1000")
        self.assertEqual(gpu["moe_cache_cpu_share"], "0.5")
        self.assertEqual(gpu["tuned_build"], "b6112-abcdef")
        self.assertEqual(gpu["tuned_at"], "1760000000")
        self.assertEqual(gpu["tuned_fp"], "fp-1")

    def test_empty_metadata_clears_fields(self):
        result = self._apply(tuned_build="", tuned_at="", tuned_fp="")
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.updates[0]["gpu"]["tuned_build"], "")
        self.assertEqual(self.updates[0]["gpu"]["tuned_at"], "")
        self.assertEqual(self.updates[0]["gpu"]["tuned_fp"], "")

    def test_ubatch_larger_than_batch_rejected(self):
        with self.assertRaises(ValueError):
            self._apply(ubatch_size="4096")
        self.assertEqual(self.updates, [])

    def test_missing_ubatch_key_does_not_write(self):
        self._apply()
        self.assertNotIn("ubatch_size", self.updates[0]["gpu"])


class TuneUiTest(unittest.TestCase):
    JS = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")
    EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")

    def test_tune_endpoints_and_controls_exist(self):
        for needle in ("/api/tune/status", "/api/tune/start", "/api/tune/cancel",
                       "/api/tune/revert", "recTuneStart", "recTuneRevert",
                       "recTuneCancel", "开始精调", "重新精调", "回退公式基线"):
            self.assertIn(needle, self.JS, needle)

    def test_tune_summary_warns_about_stale(self):
        self.assertIn("精调结果可能过期：{reasons}", self.JS)
        self.assertIn("精调结果可能过期：{reasons}", self.EN)
        self.assertIn("上次精调：{build} · 中位提速 {delta}% · {status}", self.EN)
        for key in ("自动精调（实测）", "取消精调",
                    "精调会短暂停止正在运行的服务以释放显存，结束后恢复；期间请勿聊天。继续？"):
            self.assertIn('"%s"' % key, self.EN, key)


if __name__ == "__main__":
    unittest.main()
