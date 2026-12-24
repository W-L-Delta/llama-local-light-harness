# -*- coding: utf-8 -*-
"""精调总览/回退、apply_recommend 的 ubatch 与 tuned 元数据写回、控制台界面守卫。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_en

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuner, tuner_runner, tuning_apply  # noqa: E402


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
        # 操作者把卡上的 n_cpu_moe 从 25 改回 30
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
    EN = console_en()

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
