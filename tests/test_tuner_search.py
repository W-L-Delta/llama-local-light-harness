# -*- coding: utf-8 -*-
"""CEN-04：精调参数归一化/候选生成、搜索编排与显存闸门。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core import tuner, tuner_conf  # noqa: E402
from _tuner_helpers import probes_for  # noqa: E402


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


class GeomeanTest(unittest.TestCase):
    """搜索 duel 评分用的几何平均：生成器只消费一次，含 <=0 或空仍返回 0.0。"""

    def test_generator_input_is_not_consumed_twice(self):
        self.assertAlmostEqual(tuner._geomean(v for v in (4.0, 9.0)), 6.0)
        self.assertAlmostEqual(tuner._geomean(iter([1.0, 1.0, 8.0])), 2.0)

    def test_non_positive_or_empty_still_returns_zero(self):
        self.assertEqual(tuner._geomean(v for v in (4.0, 0.0, 9.0)), 0.0)
        self.assertEqual(tuner._geomean(iter([4.0, -1.0])), 0.0)
        self.assertEqual(tuner._geomean(iter(())), 0.0)


if __name__ == "__main__":
    unittest.main()
