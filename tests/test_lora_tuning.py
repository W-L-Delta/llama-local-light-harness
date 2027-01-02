# -*- coding: utf-8 -*-
"""LoRA 与实测精调联动：闸门/峰值/候选 argv 校验/LoRA 失败中止/结果指纹过期。"""
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from _tuner_helpers import probes_for  # noqa: E402
from core import (  # noqa: E402
    lora_budget, lora_store, tuner, tuner_cache, tuner_conf, tuner_runner,
    tuner_session,
)
from core.lora_budget import LoraBudgetError, LoraLoadError  # noqa: E402
from core.tuner_types import TuneError  # noqa: E402

MIB = 1024 * 1024
INFO = {"ctx": 8192, "ngl": 40, "ctk": "q8_0", "ctv": "q8_0", "path": "",
        "size": 4096 * MIB, "weights_size": 4096 * MIB, "batch_size": "",
        "vision_ok": False, "cpu_moe": False, "n_cpu_moe": 0}
META = {"layers": 40, "heads": 32, "heads_kv": 8, "embd": 4096,
        "experts": 0, "experts_used": 0}
HW = {"gpu_name": "RTX 5060", "vram_total_mb": 8151, "vram_used_mb": 0,
      "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_free_mb": 7000,
      "ram_total_gb": 64, "ram_used_gb": 8, "ram_bw_gbs": 50.0, "cpu_threads": 16}
PARAMS = {"cpu_moe": False, "n_cpu_moe": 0, "moe_cache_mib": 0,
          "moe_cache_cpu_share": "", "ubatch_size": "512"}


class LoraTuningBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-tune-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.file_a = self.tmp / "a.gguf"
        self.file_b = self.tmp / "b.gguf"
        self.file_a.write_bytes(b"A")
        self.file_b.write_bytes(b"B")

    def spec(self, name, scale=1.0, path=None, file_exists=True):
        path = path or str(self.tmp / (name + ".gguf"))
        return {"id": "lora_" + name, "name": name + ".gguf", "path": path,
                "size": 100 * MIB, "scale": scale, "file_exists": file_exists,
                "sha256": "x" * 64}

    def values(self, on=True, extra=""):
        gpu = {"lora_enabled": "lora_a,lora_b" if on else ""}
        if extra:
            gpu["extra_args"] = extra
        return {"models": {"active": "base"}, "gpu": gpu}

    def budget(self, specs, size_mb=100, values=None):
        values = values or self.values()
        with mock.patch.object(lora_store, "enabled_specs", return_value=specs), \
             mock.patch.object(lora_budget, "_file_stat",
                               side_effect=lambda p: (int(size_mb * MIB), 1)):
            return lora_budget.role_budget(values, "base")


class GateContextLoraTest(LoraTuningBase):
    def _gate(self, lora, hw=None):
        with mock.patch.object(tuner_conf, "card_settings", return_value={
                "vision": False, "flash_attn": True, "extra_args": ""}):
            return tuner_conf._gate_context(self.values() if lora else {"gpu": {}},
                                            "base", INFO, META, hw or HW, 3.0, lora=lora)

    def test_need_and_headroom_include_lora(self):
        off = self._gate(self.budget([], 0, values={"gpu": {}}))
        on = self._gate(self.budget([self.spec("a", scale=0.0)], 100))
        self.assertEqual(on["lora_mb"], 100)
        self.assertAlmostEqual(on["need"](PARAMS) - off["need"](PARAMS), 100, places=3)
        self.assertAlmostEqual(off["headroom_mb"] - on["headroom_mb"], 100, delta=1)
        self.assertEqual(on["lora"]["count"], 1)

    def test_fit_gate_rejects_candidate_that_only_fits_without_lora(self):
        off = self._gate(self.budget([], 0, values={"gpu": {}}))
        ok, _ = off["fits"](PARAMS)
        self.assertTrue(ok)
        used = off["need"](PARAMS)
        hw = dict(HW, vram_free_mb=int(used + 10))
        on = self._gate(self.budget([self.spec("a")], 100), hw=hw)
        ok2, why = on["fits"](PARAMS)
        self.assertFalse(ok2, "LoRA 计入后不再放得下，不能放行超显存候选")
        self.assertIn("显存", why)

    def test_ram_budget_counts_lora_for_moe(self):
        info = dict(INFO, cpu_moe=True, n_cpu_moe=0)
        meta = dict(META, experts=256, experts_used=8)
        lora = self.budget([self.spec("a")], 2000)
        with mock.patch.object(tuner_conf, "card_settings", return_value={
                "vision": False, "flash_attn": True, "extra_args": ""}):
            gate = tuner_conf._gate_context(self.values(), "base", info, meta, HW, 3.0,
                                            lora=lora)
        # 总内存 64GB，已用 8GB，预留 3GB → 余 ~53GB；权重 4GB 的 CPU 侧很小，
        # 再加 2GB LoRA 仍应 fit；但把预留拉到只剩很小余量时 LoRA 会把结果翻成溢出。
        p = {"cpu_moe": True, "n_cpu_moe": 0, "moe_cache_mib": 0,
             "moe_cache_cpu_share": "", "ubatch_size": "512"}
        self.assertTrue(gate["fits"](p)[0])
        self.assertEqual(gate["lora_mb"], 2000)


class TunerStartRejectTest(LoraTuningBase):
    def _start(self, values, specs):
        t = tuner_runner.Tuner()
        with mock.patch.object(tuner_runner, "parse_conf", return_value=values), \
             mock.patch("models.all_roles", return_value={"base": {}}), \
             mock.patch.object(tuner_runner, "build_models",
                               return_value={"base": {"exists": True}}), \
             mock.patch.object(tuner_runner, "_search_flags_in_extra", return_value=[]), \
             mock.patch.object(lora_store, "enabled_specs", return_value=specs):
            return t.start("base", {})

    def test_missing_lora_file_rejects_before_thread(self):
        specs = [self.spec("a", path=str(self.tmp / "gone.gguf"), file_exists=False)]
        with self.assertRaises(TuneError) as ctx:
            self._start(self.values(), specs)
        self.assertIn("LoRA", str(ctx.exception))
        self.assertIn("缺失", str(ctx.exception))

    def test_untrusted_extra_args_rejects_before_thread(self):
        values = self.values(False, extra="--lora-scaled x.gguf:oops")
        with self.assertRaises(TuneError) as ctx:
            self._start(values, [])
        self.assertIn("迁移", str(ctx.exception))

    def test_structured_plus_extra_conflict_rejects(self):
        values = self.values(True, extra="--lora %s" % self.file_a)
        with self.assertRaises(TuneError) as ctx:
            self._start(values, [self.spec("a", path=str(self.file_a))])
        self.assertIn("迁移", str(ctx.exception))


class LinuxCandidateArgvTest(unittest.TestCase):
    def test_print_args_is_last_so_instance_flags_still_work(self):
        done = mock.Mock(returncode=0, stdout=b"--model\nx\n", stderr=b"")
        with mock.patch.object(tuner_conf, "IS_WIN", False), \
             mock.patch.object(tuner_conf, "launcher_cmd",
                               side_effect=lambda args: ["bash", "start-llama.sh", *args]), \
             mock.patch.object(tuner_conf.subprocess, "run", return_value=done) as run:
            argv = tuner_conf._write_candidate_argv("base", Path("candidate.ini"), 18090)
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[-1], "--print-args")
        self.assertIn("--instance-role", cmd)
        self.assertIn("--instance-port", cmd)
        self.assertEqual(cmd[cmd.index("--instance-port") + 1], "18090")
        self.assertEqual(argv, ["--model", "x"])


class CandidateVerifyTest(LoraTuningBase):
    def _session(self, lora):
        return tuner_session._ProbeSession(
            "base", self.values(), {}, {"layers": 40}, {}, [],
            cancel_event=threading.Event(), deadline=time.time() + 60,
            log_fn=lambda _m: None, lora=lora)

    def test_matching_adapters_pass(self):
        b = self.budget([self.spec("a", 0.5), self.spec("b", 2.0)], 100)
        s = self._session(b)
        data = [
            {"id": 0, "path": b["items"][1]["path"], "scale": 2.0},
            {"id": 1, "path": b["items"][0]["path"], "scale": 0.5},
        ]
        with mock.patch.object(tuner_session, "http_json", return_value=data):
            s._verify_lora(18090)

    def test_wrong_scale_is_lora_load_error(self):
        b = self.budget([self.spec("a", 0.5)], 100)
        s = self._session(b)
        data = [{"id": 0, "path": b["items"][0]["path"], "scale": 1.0}]
        with mock.patch.object(tuner_session, "http_json", return_value=data):
            with self.assertRaises(LoraLoadError) as ctx:
                s._verify_lora(18090)
        self.assertIn("缩放值", str(ctx.exception))

    def test_missing_or_extra_adapter_is_error(self):
        b = self.budget([self.spec("a", 0.5)], 100)
        s = self._session(b)
        for data in ([], [{"id": 0, "path": "/other.gguf", "scale": 0.5}]):
            with mock.patch.object(tuner_session, "http_json", return_value=data):
                with self.assertRaises(LoraLoadError):
                    s._verify_lora(18090)

    def test_no_lora_skips_adapter_check(self):
        s = self._session(self.budget([], 0, values={"gpu": {}}))
        with mock.patch.object(tuner_session, "http_json") as get:
            s._verify_lora(18090)
        get.assert_not_called()

    def test_legacy_extra_args_relative_path_matches(self):
        values = self.values(False, extra="--lora-scaled a.gguf:0.5")
        with mock.patch.object(lora_budget, "ROOT", self.tmp), \
             mock.patch.object(lora_budget, "_file_stat",
                               side_effect=lambda p: (int(100 * MIB), 1)):
            b = lora_budget.role_budget(values, "base")
        s = tuner_session._ProbeSession(
            "base", values, {}, {"layers": 40}, {}, [], cancel_event=threading.Event(),
            deadline=time.time() + 60, log_fn=lambda _m: None, lora=b)
        with mock.patch.object(tuner_session, "http_json",
                               return_value=[{"id": 0, "path": "a.gguf", "scale": 0.5}]):
            s._verify_lora(18090)

    def test_weight_gpu_includes_lora_upper_bound(self):
        off = self._session({"total_mb": 0.0, "items": []})
        on = self._session({"total_mb": 120.0, "items": [self.spec("a")]})
        info = {"weights_size": int(1000 * MIB), "size": int(1000 * MIB)}
        for s in (off, on):
            s.info = info
        self.assertAlmostEqual(on._weight_gpu_mb(PARAMS) - off._weight_gpu_mb(PARAMS),
                               120.0, places=3)

    def test_lora_load_failure_in_log_is_fatal(self):
        s = self._session(self.budget([self.spec("a")], 100))
        log = self.tmp / "server.log"
        log.write_text("llama_model_load: error loading model: failed to load LoRA adapter\n",
                       encoding="utf-8")
        s._log_path = log

        class Proc:
            returncode = 1

            def poll(self):
                return 1

        with mock.patch.object(tuner_session, "health", return_value=False):
            with self.assertRaises(LoraLoadError) as ctx:
                s._wait_ready(Proc(), 18090, timeout=5)
        self.assertIn("failed to load LoRA", str(ctx.exception))

    def test_measure_marks_lora_load_errors_fatal(self):
        s = self._session(self.budget([self.spec("a")], 100))
        with mock.patch.object(s, "_start", side_effect=LoraLoadError("候选加载失败")):
            out = s.measure(PARAMS)
        self.assertFalse(out["ok"])
        self.assertTrue(out["fatal"])
        self.assertIn("候选加载失败", out["error"])


class SearchFatalTest(unittest.TestCase):
    def _metrics(self):
        return tuner.metrics_from_probes(probes_for(50))

    def test_candidate_lora_failure_aborts_search(self):
        calls = []

        def evaluate(p):
            calls.append(p)
            if len(calls) == 1:
                return {"ok": True, "metrics": self._metrics()}
            return {"ok": False, "fatal": True, "error": "候选进程加载 LoRA 失败：bad"}

        res = tuner.run_search(
            {"cpu_moe": True, "n_cpu_moe": 0, "moe_cache_mib": 0,
             "moe_cache_cpu_share": "", "ubatch_size": ""},
            layers=48, moe=True, cache_supported=False, share_supported=False,
            headroom_mb=100, ubatch_max=2048, max_candidates=8, threshold_pct=4.0,
            duel_rounds=3, fits=lambda p: (True, ""), evaluate=evaluate,
            duel=lambda *a, **k: {"ok": False}, budget_left=lambda: True,
            is_cancelled=lambda: False)
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("fatal"))
        self.assertIn("LoRA 加载失败", res["error"])
        self.assertEqual(len(calls), 2, "LoRA 加载失败后不能再把它当参数组合失败继续测")

    def test_baseline_lora_failure_is_reported_as_lora(self):
        res = tuner.run_search(
            {"cpu_moe": True, "n_cpu_moe": 0, "moe_cache_mib": 0,
             "moe_cache_cpu_share": "", "ubatch_size": ""},
            layers=48, moe=True, cache_supported=False, share_supported=False,
            headroom_mb=100, ubatch_max=2048, max_candidates=8, threshold_pct=4.0,
            duel_rounds=3, fits=lambda p: (True, ""),
            evaluate=lambda p: {"ok": False, "fatal": True, "error": "failed to load LoRA"},
            duel=lambda *a, **k: {"ok": False}, budget_left=lambda: True,
            is_cancelled=lambda: False)
        self.assertFalse(res["ok"])
        self.assertIn("LoRA 加载失败", res["error"])
        self.assertNotIn("基线测量失败", res["error"])


class LoraFingerprintTest(LoraTuningBase):
    def _fp(self, lora):
        return tuner_cache.make_fingerprint(
            {"path": str(self.file_a)}, HW, "b13880-abc", tuner.PROBES_VERSION,
            lora_fp=lora["fingerprint"])

    def test_scale_change_does_not_make_result_stale(self):
        one = self.budget([self.spec("a", 1.0), self.spec("b", 1.0)], 100)
        two = self.budget([self.spec("a", 0.25), self.spec("b", 2.0)], 100)
        self.assertEqual(one["fingerprint"], two["fingerprint"])
        entry = {}
        entry.update(tuner_cache.tune_entry(entry, self._fp(one), {}, {}, 5.0,
                                            {}, accepted=True))
        self.assertEqual(tuner_cache.stale_reasons(entry, self._fp(two)), [])

    def test_set_change_marks_result_stale(self):
        one = self.budget([self.spec("a", 1.0), self.spec("b", 1.0)], 100)
        two = self.budget([self.spec("a", 1.0)], 100)
        entry = {}
        entry.update(tuner_cache.tune_entry(entry, self._fp(one), {}, {}, 5.0,
                                            {}, accepted=True))
        reasons = tuner_cache.stale_reasons(entry, self._fp(two))
        self.assertTrue(any("LoRA 启用集合/文件" in r for r in reasons), reasons)
        self.assertEqual(entry["tune"]["lora_fp"], one["fingerprint"])
        self.assertEqual(entry["lora_fp"], one["fingerprint"])

    def test_tune_record_writes_lora_fp(self):
        lora = self.budget([self.spec("a")], 100)
        fp = self._fp(lora)
        entry = tuner_cache.tune_entry({}, fp, {}, {}, 1.0, {}, accepted=False)
        self.assertEqual(entry["tune"]["lora_fp"], lora["fingerprint"])

    def test_overview_marks_changed_lora_set_stale(self):
        lora = self.budget([self.spec("a"), self.spec("b")], 100)
        fp = self._fp(lora)
        entry = {"tune": {"model_fp": fp["model_fp"], "hw_fp": fp["hw_fp"],
                          "build": fp["build"], "probes": fp["probes"],
                          "lora_fp": fp["lora_fp"], "accepted": True,
                          "delta_pct": 1.0, "baseline": {}, "winner": {}}}
        values = self.values()
        with mock.patch.object(tuner, "parse_conf", return_value=values), \
             mock.patch.object(tuner, "all_roles", return_value={"base": {}}), \
             mock.patch.object(tuner, "build_models", return_value={"base": INFO}), \
             mock.patch.object(tuner, "hardware_snapshot", return_value=HW), \
             mock.patch.object(tuner, "server_info",
                               return_value={"running_version": "b13880-abc"}), \
             mock.patch.object(tuner_cache, "read_all", return_value={"base": entry}), \
             mock.patch.object(lora_store, "enabled_specs",
                               return_value=[self.spec("a", path=str(self.file_a))]), \
             mock.patch.object(lora_budget, "_file_stat",
                               side_effect=lambda p: (int(100 * MIB), 1)):
            out = tuner._tune_overview("base")
        self.assertTrue(out["stale"])
        self.assertTrue(any("LoRA" in r for r in out["stale_reasons"]),
                        out["stale_reasons"])
        self.assertEqual(out["lora"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
