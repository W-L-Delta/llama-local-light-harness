# -*- coding: utf-8 -*-
"""信任/轮次校准的定向测试：活跃参数、家族/模板信号、拟合回退、兼容与日志。"""
import json
import math
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.recommend import quant_bpp  # noqa: E402
from core.trust_calibration import (FEATURE_NAMES, analyze_model,  # noqa: E402
                                    estimate_active_params, family_signals,
                                    feature_vector, quant_factor,
                                    template_signals)
from core.trust_calibration_log import (CalibrationLog,  # noqa: E402
                                        calibration_log_from_env)
from core.trust_calibration_model import (calibrate_score,  # noqa: E402
                                          calibration_from_env,
                                          fit_calibration, load_calibration,
                                          save_calibration, update_calibration,
                                          validate_calibration_model)
from trust import recommend_from_params, trust_judge  # noqa: E402

ENV_KEYS = ("TLH_TRUST_CALIBRATION_FILE", "TLH_TRUST_CALIBRATION_LOG",
            "TLH_TRUST_CALIBRATION_LOG_MAX")


def _size(params_b, quant="Q4_K_M"):
    return int(params_b * quant_bpp(quant) * 1e9)


def _observations(count=8, params_b=40.0, observed=20.0, **over):
    base = {
        "params_b": params_b, "quant": "Q4_K_M", "observed_e_score": observed,
        "family": "qwen", "has_tools": True, "has_thinking": False,
    }
    base.update(over)
    return [dict(base) for _ in range(count)]


class _EnvIsolated(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {key: "" for key in ENV_KEYS})
        self._env.start()
        self.addCleanup(self._env.stop)


class ActiveParamsTest(unittest.TestCase):
    def test_dense_uses_total_params(self):
        out = estimate_active_params(30.0, {"experts": 0}, "Qwen3-30B-Q4_K_M.gguf")
        self.assertEqual(out["mode"], "dense")
        self.assertEqual(out["active_params_b"], 30.0)
        self.assertEqual(out["effective_params_b"], 30.0)
        self.assertEqual(out["active_ratio"], 1.0)
        self.assertFalse(out["fallback"])

    def test_moe_metadata_and_name_takes_larger(self):
        meta = {"experts": 256, "experts_used": 8, "expert_shared_count": 1}
        out = estimate_active_params(35.0, meta, "Qwen4-35B-A3B-UD-Q4_K_M.gguf")
        self.assertEqual(out["mode"], "moe")
        self.assertEqual(out["active_params_b"], 3.0)
        self.assertAlmostEqual(out["active_ratio"], 3.0 / 35.0, places=5)
        self.assertFalse(out["fallback"])
        self.assertEqual(out["method"], "metadata_or_name_max")
        self.assertIn("name_A?B", out["basis"])

    def test_moe_metadata_without_name_adds_non_expert_share(self):
        meta = {"experts": 64, "experts_used": 4, "expert_shared_count": 1}
        out = estimate_active_params(30.0, meta, "GLM-4.7-Flash-Q4_K_M.gguf")
        expected = 30.0 * 5 / 64 + 30.0 * 0.04
        self.assertEqual(out["mode"], "moe")
        self.assertAlmostEqual(out["active_params_b"], expected, places=3)
        self.assertFalse(out["fallback"])
        self.assertEqual(out["method"], "metadata_ratio")

    def test_moe_missing_used_falls_back_to_total(self):
        out = estimate_active_params(35.0, {"experts": 256},
                                     "Qwen4-35B-A3B-Q4_K_M.gguf")
        self.assertEqual(out["active_params_b"], 35.0)
        self.assertEqual(out["effective_params_b"], 35.0)
        self.assertEqual(out["active_ratio"], 1.0)
        self.assertEqual(out["mode"], "fallback_total")
        self.assertTrue(out["fallback"])
        self.assertIn("激活专家数", out["fallback_reason"])

    def test_missing_total_falls_back_safely(self):
        out = estimate_active_params(0, {"experts": 256, "experts_used": 8})
        self.assertEqual(out["active_params_b"], 0.0)
        self.assertEqual(out["mode"], "unknown")
        self.assertTrue(out["fallback"])
        self.assertEqual(out["fallback_reason"], "缺少总参数量")


class SignalsTest(unittest.TestCase):
    def test_family_distill_prefers_later_base_family(self):
        out = family_signals("", "DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf")
        self.assertEqual(out["family"], "deepseek")
        self.assertEqual(out["base_family"], "qwen")
        self.assertTrue(out["is_qwen"])
        self.assertFalse(out["is_deepseek"])

    def test_family_explicit_param_when_name_is_generic(self):
        out = family_signals("qwen", "M.gguf")
        self.assertEqual(out["family"], "qwen")
        self.assertEqual(out["base_family"], "qwen")
        self.assertTrue(out["is_qwen"])

    def test_template_thinking_and_tools_signals(self):
        meta = {"has_tools": True, "thinking_kwarg": "reasoning_effort",
                "thinking_levels": ["low", "high"], "thinking_auto": True}
        out = template_signals(meta)
        self.assertTrue(out["has_tools"])
        self.assertTrue(out["has_thinking"])
        self.assertTrue(out["known"])
        self.assertEqual(out["label"], "tools+thinking")
        self.assertEqual(out["thinking_levels"], ["low", "high"])

    def test_template_empty_keeps_legacy_tools_default_and_unknown_label(self):
        out = template_signals({})
        self.assertTrue(out["has_tools"])
        self.assertFalse(out["has_tools_known"])
        self.assertFalse(out["known"])
        self.assertEqual(out["label"], "unknown")

    def test_template_can_derive_from_raw_chat_template(self):
        raw = ("{% if tools %}{{ tools }}{% endif %}"
               "{% if enable_thinking %}think{% endif %}")
        out = template_signals({"chat_template": raw})
        self.assertTrue(out["has_tools"])
        self.assertTrue(out["has_thinking"])
        self.assertEqual(out["thinking_kwarg"], "enable_thinking")
        self.assertEqual(out["label"], "tools+thinking")

    def test_template_explicit_no_tools_is_known(self):
        out = template_signals({"has_tools": False})
        self.assertFalse(out["has_tools"])
        self.assertTrue(out["has_tools_known"])
        self.assertTrue(out["known"])
        self.assertEqual(out["label"], "none")

    def test_analyze_model_exposes_feature_vector(self):
        meta = {"has_tools": True, "experts": 256, "experts_used": 8,
                "expert_shared_count": 1, "thinking_auto": True,
                "thinking_kwarg": "enable_thinking"}
        out = analyze_model(35.0, meta, family="qwen",
                            rel="Qwen4-35B-A3B-Q4_K_M.gguf")
        self.assertEqual(out["active_params_b"], 3.0)
        self.assertTrue(out["is_moe"])
        self.assertTrue(out["has_thinking"])
        self.assertEqual(out["template"]["label"], "tools+thinking")
        vector = feature_vector(out)
        self.assertEqual(len(vector), len(FEATURE_NAMES))
        self.assertEqual(vector[0], 1.0)
        self.assertAlmostEqual(vector[1], math.log(3.0 / 35.0), places=5)
        self.assertEqual(vector[2:], [1.0, 1.0, 0.0, 1.0, 1.0])


class FitTest(unittest.TestCase):
    def test_quant_table_matches_initial_judgment(self):
        for quant, factor in (("Q2_K", 0.55), ("Q3_K_M", 0.80),
                              ("Q4_K_M", 1.0), ("Q5_K_M", 1.03),
                              ("Q6_K", 1.06), ("Q8_0", 1.10),
                              ("F16", 1.10)):
            with self.subTest(quant=quant):
                self.assertAlmostEqual(quant_factor(quant), factor)

    def test_no_observations_returns_fallback_model(self):
        model = fit_calibration([], date="2026-01-01")
        self.assertEqual(model["status"], "fallback")
        self.assertTrue(model["fallback"])
        self.assertEqual(model["sample_count"], 0)
        self.assertEqual(model["date"], "2026-01-01")
        self.assertEqual(model["min_samples"], 8)
        self.assertEqual(model["confidence"], 0.0)
        self.assertIn("有效样本不足", model["fallback_reason"])
        self.assertEqual(model["coefficients"], {name: 0.0 for name in FEATURE_NAMES})
        self.assertTrue(model["version"].startswith("local-20260101-"))
        json.dumps(model)
        self.assertFalse(validate_calibration_model(model)[0])

    def test_main_module_reexports_model_entry_points(self):
        from core import trust_calibration
        self.assertIs(trust_calibration.fit_calibration, fit_calibration)
        self.assertIs(trust_calibration.calibrate_score, calibrate_score)

    def test_insufficient_samples_keeps_initial_judgment(self):
        model = fit_calibration(_observations(2), date="2026-01-01")
        self.assertEqual(model["status"], "fallback")
        self.assertEqual(model["sample_count"], 2)
        self.assertIn("2/8", model["fallback_reason"])
        base = trust_judge({"has_tools": True}, _size(40), "Q4_K_M",
                           "qwen", "M-Q4_K_M.gguf")
        judged = trust_judge({"has_tools": True}, _size(40), "Q4_K_M",
                             "qwen", "M-Q4_K_M.gguf", calibration=model)
        self.assertEqual(judged["level"], base["level"])
        self.assertEqual(judged["max_rounds"], base["max_rounds"])
        self.assertEqual(judged["e_score"], base["e_score"])
        self.assertFalse(judged["calibration_applied"])
        self.assertEqual(judged["calibration_status"], "fallback")
        self.assertEqual(judged["calibration_basis"], "initial")

    def test_bad_rows_are_counted_and_dropped(self):
        rows = [None, {}, {"params_b": 10, "quant": "Q4_K_M",
                           "observed_e_score": -1},
                {"params_b": 10, "quant": "Q4_K_M",
                 "observed_e_score": "bad"}, _observations(1)[0]]
        model = fit_calibration(rows, date="2026-01-01")
        self.assertEqual(model["sample_count"], 1)
        self.assertEqual(model["dropped_samples"], 4)
        self.assertEqual(model["status"], "fallback")
        self.assertIn("坏数据", model["fallback_reason"])
        self.assertTrue(validate_calibration_model("not-a-model")[0] is False)
        self.assertFalse(validate_calibration_model({"schema": "bad"})[0])

    def test_fitted_model_is_deterministic_and_json_serializable(self):
        first = fit_calibration(_observations(8), date="2026-01-01")
        second = fit_calibration(_observations(8), date="2026-01-01")
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "fitted")
        self.assertFalse(first["fallback"])
        self.assertEqual(first["sample_count"], 8)
        self.assertEqual(first["dropped_samples"], 0)
        self.assertEqual(first["confidence"], 0.25)
        self.assertAlmostEqual(first["coefficients"]["intercept"],
                               math.log(0.5), places=6)
        for name in FEATURE_NAMES[1:]:
            self.assertAlmostEqual(first["coefficients"][name], 0.0, places=6)
        self.assertEqual(first["fit_rmse"], 0.0)
        self.assertTrue(first["version"].startswith("local-20260101-"))
        self.assertEqual(json.loads(json.dumps(first)), first)
        ok, reason = validate_calibration_model(first)
        self.assertTrue(ok, reason)

    def test_calibrate_score_applies_log_ratio(self):
        model = fit_calibration(_observations(8), date="2026-01-01")
        analysis = analyze_model(40.0, {"has_tools": True}, family="qwen")
        out = calibrate_score(40.0, analysis, model)
        self.assertTrue(out["applied"])
        self.assertAlmostEqual(out["multiplier"], 0.5, places=5)
        self.assertAlmostEqual(out["score"], 20.0, places=3)
        self.assertEqual(out["basis"], "local_observations")
        # 极端观测只会得到被夹住的倍率，不会无限外推。
        far = fit_calibration(
            _observations(8, observed=40.0 * 10), date="2026-01-01")
        extreme = calibrate_score(40.0, analysis, far)
        self.assertLessEqual(extreme["log_adjust"], 1.5)
        self.assertAlmostEqual(extreme["multiplier"], math.exp(1.5), places=4)

    def test_update_accumulates_partial_model(self):
        partial = fit_calibration(_observations(4), date="2026-01-01")
        self.assertEqual(partial["status"], "fallback")
        self.assertEqual(partial["sample_count"], 4)
        updated = update_calibration(partial, _observations(4),
                                     date="2026-01-01")
        self.assertEqual(updated["status"], "fitted")
        self.assertEqual(updated["sample_count"], 8)
        self.assertNotEqual(updated["version"], partial["version"])
        self.assertAlmostEqual(updated["coefficients"]["intercept"],
                               math.log(0.5), places=6)


class JudgeIntegrationTest(_EnvIsolated):
    def test_old_call_without_calibration_keeps_original_result(self):
        rec = trust_judge({"has_tools": True}, _size(40), "Q4_K_M",
                          "qwen", "M-Q4_K_M.gguf")
        old = recommend_from_params(40.0, "Q4_K_M", has_tools=True)
        self.assertEqual(rec["level"], "t3")
        self.assertEqual(rec["max_rounds"], 50)
        self.assertEqual(rec["e_score"], 40.0)
        self.assertEqual(rec["level"], old["level"])
        self.assertEqual(rec["max_rounds"], old["max_rounds"])
        self.assertFalse(rec["calibration_applied"])
        self.assertEqual(rec["calibration_status"], "none")
        self.assertEqual(rec["calibration_version"], "")
        self.assertEqual(rec["calibration_basis"], "initial")
        json.dumps(rec)

    def test_metadata_is_returned_without_changing_old_bands(self):
        meta = {"has_tools": True, "experts": 256, "experts_used": 8,
                "expert_shared_count": 1, "thinking_auto": True,
                "thinking_kwarg": "enable_thinking", "thinking_levels": ["off", "on"]}
        rec = trust_judge(meta, _size(35), "Q4_K_M", "qwen",
                          "Qwen4-35B-A3B-Q4_K_M.gguf")
        self.assertEqual(rec["level"], "t3")
        self.assertEqual(rec["max_rounds"], 50)
        self.assertEqual(rec["active_params_b"], 3.0)
        self.assertEqual(rec["effective_params_b"], 3.0)
        self.assertAlmostEqual(rec["active_ratio"], 3.0 / 35.0, places=5)
        self.assertEqual(rec["parameter_estimate"]["mode"], "moe")
        self.assertFalse(rec["parameter_estimate"]["fallback"])
        self.assertEqual(rec["family"], "qwen")
        self.assertEqual(rec["base_family"], "qwen")
        self.assertEqual(rec["template"]["label"], "tools+thinking")
        self.assertEqual(rec["experts"], 256)
        self.assertEqual(rec["experts_used"], 8)

    def test_empty_meta_keeps_unknown_template_signal(self):
        rec = trust_judge({}, _size(40), "Q4_K_M", "", "")
        self.assertTrue(rec["has_tools"], "旧调用空元数据仍按宽松默认")
        self.assertFalse(rec["template"]["known"])
        self.assertEqual(rec["template"]["label"], "unknown")
        self.assertEqual(rec["family"], "other")

    def test_fitted_model_can_change_band_but_keeps_base_score(self):
        model = fit_calibration(_observations(8), date="2026-01-01")
        rec = trust_judge({"has_tools": True}, _size(40), "Q4_K_M",
                          "qwen", "M-Q4_K_M.gguf", calibration=model)
        self.assertEqual(rec["level"], "t2")
        self.assertEqual(rec["max_rounds"], 24)
        self.assertEqual(rec["e_score"], 40.0)
        self.assertEqual(rec["calibrated_e_score"], 20.0)
        self.assertTrue(rec["calibration_applied"])
        self.assertEqual(rec["calibration_basis"], "local_observations")
        self.assertEqual(rec["calibration_version"], model["version"])
        self.assertEqual(rec["calibration"]["sample_count"], 8)
        self.assertTrue(any("本地观测校准" in reason for reason in rec["reasons"]))

    def test_calibration_does_not_override_no_tools_caution(self):
        model = fit_calibration(_observations(8), date="2026-01-01")
        rec = trust_judge({"has_tools": False}, _size(40), "Q4_K_M",
                          "qwen", "M-Q4_K_M.gguf", calibration=model)
        self.assertEqual(rec["level"], "t1")
        self.assertEqual(rec["max_rounds"], 12)
        self.assertFalse(rec["calibration_applied"])
        self.assertEqual(rec["calibration_basis"], "initial")

    def test_env_calibration_file_is_explicit_opt_in(self):
        tmp = Path(tempfile.mkdtemp(prefix="trust-cal-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        model = fit_calibration(_observations(8), date="2026-01-01")
        path = tmp / "calibration.json"
        save_calibration(path, model)
        self.assertEqual(load_calibration(path)["version"], model["version"])
        with mock.patch.dict(os.environ,
                             {"TLH_TRUST_CALIBRATION_FILE": str(path)}):
            self.assertEqual(calibration_from_env()["version"], model["version"])
            rec = trust_judge({"has_tools": True}, _size(40), "Q4_K_M",
                              "qwen", "M-Q4_K_M.gguf")
        self.assertTrue(rec["calibration_applied"])
        self.assertEqual(rec["level"], "t2")
        with mock.patch.dict(os.environ,
                             {"TLH_TRUST_CALIBRATION_FILE": "off"}):
            self.assertIsNone(calibration_from_env())


class LogTest(_EnvIsolated):
    def _tmp(self):
        tmp = Path(tempfile.mkdtemp(prefix="trust-log-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        return tmp

    def test_log_is_disabled_by_default_and_does_not_write(self):
        tmp = self._tmp()
        path = tmp / "log.json"
        log = CalibrationLog(path=path)
        self.assertFalse(log.enabled)
        self.assertFalse(log.record({"params_b": 1}, {"level": "t2"}, "v1"))
        self.assertEqual(log.entries, [])
        self.assertFalse(path.exists())

    def test_log_is_bounded_and_reloads_last_entries(self):
        tmp = self._tmp()
        path = tmp / "log.json"
        log = CalibrationLog(path=path, enabled=True, max_entries=2)
        for version in ("v1", "v2", "v3"):
            self.assertTrue(log.record({"params_b": 40, "active_params_b": 20},
                                       {"level": "t2", "max_rounds": 24},
                                       version))
        stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(stored), 2)
        self.assertEqual([item["version"] for item in stored], ["v2", "v3"])
        self.assertEqual(CalibrationLog(path=path, enabled=True,
                                        max_entries=2).entries, stored)

    def test_log_drops_paths_and_unknown_keys(self):
        tmp = self._tmp()
        path = tmp / "log.json"
        log = CalibrationLog(path=path, enabled=True, max_entries=5)
        log.record({"family": "C:/secret", "mode": "tools/secret",
                    "params_b": 40, "path": "C:/secret",
                    "api_key": "secret"}, {"level": "t2", "max_rounds": 24,
                                           "api_key": "secret"},
                   "v1")
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn("secret", raw)
        self.assertNotIn("api_key", raw)
        entry = json.loads(raw)[0]
        self.assertEqual(entry["features"]["family"], "")
        self.assertEqual(entry["features"]["mode"], "")
        self.assertEqual(entry["features"]["params_b"], 40.0)
        self.assertEqual(entry["result"]["level"], "t2")

    def test_log_env_defaults_off_and_honors_max(self):
        self.assertIsNone(calibration_log_from_env({}))
        self.assertIsNone(calibration_log_from_env(
            {"TLH_TRUST_CALIBRATION_LOG": "off"}))
        log = calibration_log_from_env(
            {"TLH_TRUST_CALIBRATION_LOG": "x.json",
             "TLH_TRUST_CALIBRATION_LOG_MAX": "5"})
        self.assertTrue(log.enabled)
        self.assertEqual(log.max_entries, 5)

    def test_trust_judge_can_record_sanitized_entry(self):
        tmp = self._tmp()
        path = tmp / "log.json"
        model = fit_calibration(_observations(8), date="2026-01-01")
        log = CalibrationLog(path=path, enabled=True, max_entries=5)
        rel = "M-Q4_K_M.gguf"
        trust_judge({"has_tools": True, "experts": 0}, _size(40), "Q4_K_M",
                    "qwen", rel, calibration=model, calibration_log=log)
        self.assertEqual(len(log.entries), 1)
        entry = log.entries[0]
        self.assertEqual(entry["version"], model["version"])
        self.assertEqual(entry["result"]["max_rounds"], 24)
        self.assertTrue(entry["result"]["calibration_applied"])
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn(rel, raw)
        self.assertNotIn(str(tmp), raw)


if __name__ == "__main__":
    unittest.main()
