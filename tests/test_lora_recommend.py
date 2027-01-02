# -*- coding: utf-8 -*-
"""一键推荐/调参参考纳入 LoRA：预算/峰值/是否放得下/速度口径/摘要/缺文件与旧式参数。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import lora_budget, lora_store, tuning  # noqa: E402
from core.lora_budget import LoraBudgetError  # noqa: E402

MIB = 1024 * 1024
MODEL_MB = 4096
LAYERS = 40
SIZES = {"a.gguf": 100 * MIB, "b.gguf": 50 * MIB}


def _hw(vram_free=24000):
    return {
        "gpu_name": "RTX 4090", "vram_total_mb": 24576, "vram_used_mb": 0,
        "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
        "vram_free_mb": vram_free, "ram_total_gb": 64, "ram_used_gb": 8,
        "ram_channels": 2, "ram_bw_gbs": 80.0, "cpu_threads": 16, "disk_free_gb": 100,
    }


META = {"layers": LAYERS, "heads": 32, "heads_kv": 8, "embd": 4096,
        "experts": 0, "experts_used": 0, "ctx_train": 0}
ANSWERS = {"purposes": ["chat"], "quality": 60, "ctx_per": 8192, "sessions": 1,
           "offload": True, "vision": False, "web": False}
CUR = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
       "extra_args": ""}


def _info():
    return {
        "path": "", "label": "Qwen4", "file": "q.gguf", "quant": "Q4_K_M",
        "ngl": LAYERS, "ctx": 8192, "ctk": "q8_0", "ctv": "q8_0",
        "vision_ok": False, "max_tokens": 4096, "sampling": {},
        "size": int(MODEL_MB * MIB), "weights_size": int(MODEL_MB * MIB),
        "engram_present": False, "engram_size": 0, "engram_mode": "",
        "mtp": False, "mtp_size": 0, "draft_type": "mtp",
    }


class LoraRecommendBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-rec-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.file_a = self.tmp / "a.gguf"
        self.file_b = self.tmp / "b.gguf"
        self.file_a.write_bytes(b"A")
        self.file_b.write_bytes(b"B")
        self.sizes = {str(self.file_a): SIZES["a.gguf"],
                      str(self.file_b): SIZES["b.gguf"]}

    def specs(self, scale_a=1.0, scale_b=1.0):
        return [
            {"id": "lora_a", "name": "a.gguf", "path": str(self.file_a),
             "size": SIZES["a.gguf"], "scale": scale_a, "file_exists": True,
             "sha256": "aa"},
            {"id": "lora_b", "name": "b.gguf", "path": str(self.file_b),
             "size": SIZES["b.gguf"], "scale": scale_b, "file_exists": True,
             "sha256": "bb"},
        ]

    def values(self, on=True, extra=""):
        gpu = {"lora_enabled": "lora_a,lora_b" if on else ""}
        if extra:
            gpu["extra_args"] = extra
        return {"models": {"active": "base"}, "gpu": gpu}

    def patch_env(self, values, specs, hw=None):
        patches = [
            mock.patch.object(tuning, "parse_conf", return_value=values),
            mock.patch.object(tuning, "all_roles", return_value={"base": {}}),
            mock.patch.object(tuning, "build_models", return_value={"base": _info()}),
            mock.patch.object(tuning, "gguf_meta", return_value=META),
            mock.patch.object(tuning, "card_settings", return_value=CUR),
            mock.patch.object(tuning, "hardware_snapshot", return_value=hw or _hw()),
            mock.patch.object(tuning, "load_bench", return_value={}),
            mock.patch.object(lora_store, "enabled_specs", return_value=specs),
            mock.patch.object(lora_budget, "_file_stat",
                              side_effect=lambda p: (self.sizes.get(str(p), 0), 1)),
        ]
        return patches

    def rec(self, on=True, hw=None, extra="", specs=None, values=None, answers=None):
        values = values if values is not None else self.values(on, extra)
        specs = specs if specs is not None else (self.specs() if on else [])
        patches = self.patch_env(values, specs, hw)
        for p in patches:
            p.start()
        try:
            return tuning.recommend_card({"model": "base", "answers": answers or ANSWERS})
        finally:
            for p in patches:
                p.stop()

    def ref(self, on=True, specs=None):
        values = self.values(on)
        specs = specs if specs is not None else (self.specs() if on else [])
        patches = self.patch_env(values, specs)
        for p in patches:
            p.start()
        try:
            return tuning.tuning_reference("base")
        finally:
            for p in patches:
                p.stop()


class RecommendLoraTest(LoraRecommendBase):
    def test_budget_peak_and_summary_include_lora(self):
        off = self.rec(False)
        on = self.rec(True, specs=self.specs(scale_a=0.0, scale_b=2.0))
        self.assertEqual(off["budget"]["lora_mb"], 0)
        self.assertEqual(on["budget"]["lora_mb"], 150)
        self.assertAlmostEqual(on["budget"]["peak_mb"] - off["budget"]["peak_mb"],
                               150, delta=1)
        self.assertEqual(on["lora"]["count"], 2)
        self.assertEqual(on["lora"]["total_mb"], 150.0)
        names = [i["name"] for i in on["budget"]["lora_items"]]
        self.assertEqual(names, ["a.gguf", "b.gguf"], "scale=0 的启用项也要列出/计入")
        self.assertTrue(any("a.gguf" in n and "150.0 MiB" in n and "scale=0" in n
                            for n in on["notes"]), on["notes"])
        self.assertIn("LoRA 额外计算开销未计入速度估算",
                      on["estimate"]["tps_src"])
        self.assertNotIn("LoRA 额外计算开销未计入速度估算",
                         off["estimate"]["tps_src"])

    def test_lora_reduces_offload_when_vram_tight(self):
        answers = dict(ANSWERS, quality=90)
        off = self.rec(False, hw=_hw(24000), answers=answers)
        off_peak = off["budget"]["peak_mb"]
        hw = _hw(vram_free=off_peak + 10)
        off2 = self.rec(False, hw=hw, answers=answers)
        on = self.rec(True, hw=hw, answers=answers)
        self.assertEqual(off2["proposed"]["n_gpu_layers"], str(LAYERS))
        self.assertNotEqual(on["proposed"]["n_gpu_layers"], str(LAYERS),
                            "加入 150 MiB LoRA 后不能继续按无 LoRA 的满层方案推荐")
        self.assertLessEqual(on["budget"]["peak_mb"], on["budget"]["available_mb"])

    def test_no_gpu_result_still_reports_lora(self):
        hw = dict(_hw(), vram_total_mb=0, vram_free_mb=0)
        out = self.rec(True, hw=hw)
        self.assertTrue(out.get("gpu_missing"))
        self.assertEqual(out["budget"]["lora_mb"], 150)
        self.assertEqual(out["lora"]["count"], 2)
        self.assertTrue(any("LoRA" in n for n in out["notes"]))

    def test_missing_lora_file_rejects_recommendation(self):
        specs = self.specs()
        specs[0]["path"] = str(self.tmp / "gone.gguf")
        with self.assertRaises(LoraBudgetError) as ctx:
            self.rec(True, specs=specs)
        self.assertIn("a.gguf", str(ctx.exception))

    def test_legacy_extra_args_lora_is_counted(self):
        values = self.values(False, extra="--lora %s" % self.file_a)
        out = self.rec(values=values, extra="--lora %s" % self.file_a, specs=[])
        self.assertEqual(out["budget"]["lora_mb"], 100)
        self.assertTrue(out["budget"]["lora_extra_args"])
        self.assertEqual(out["lora"]["items"][0]["source"], "extra_args")

    def test_untrusted_extra_args_rejects_recommendation(self):
        with self.assertRaises(LoraBudgetError) as ctx:
            self.rec(values=self.values(False, extra="--lora-scaled x.gguf:oops"),
                     specs=[])
        self.assertIn("迁移", str(ctx.exception))

    def test_structured_plus_extra_conflict_rejects(self):
        with self.assertRaises(LoraBudgetError) as ctx:
            self.rec(True, extra="--lora %s" % self.file_a)
        self.assertIn("迁移", str(ctx.exception))


class TuningReferenceLoraTest(LoraRecommendBase):
    def test_reference_peak_facts_and_summary_include_lora(self):
        off = self.ref(False)
        on = self.ref(True)
        self.assertEqual(off["facts"]["lora_mb"], 0)
        self.assertEqual(on["facts"]["lora_mb"], 150)
        self.assertEqual(on["facts"]["lora_count"], 2)
        self.assertAlmostEqual(on["facts"]["peak_mb"] - off["facts"]["peak_mb"],
                               150, delta=1)
        self.assertEqual(on["lora"]["total_mb"], 150.0)
        self.assertTrue(any(it["code"] == "lora" for it in on["items"]))

    def test_reference_rejects_missing_file(self):
        specs = self.specs()
        specs[0]["path"] = str(self.tmp / "gone.gguf")
        with self.assertRaises(LoraBudgetError):
            self.ref(True, specs=specs)


if __name__ == "__main__":
    unittest.main()
