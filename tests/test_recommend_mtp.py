# -*- coding: utf-8 -*-
"""W3-17：MTP 草稿模型显存计入推荐（以及调参参考 / 实例粗估）。

验收：开 MTP 且配了独立草稿文件时，推荐预算的草稿显存 = mtp_size；
不开 MTP 时即使卡上留着草稿文件也不计；草稿文件存在但 MTP 关闭同样是 0。
"""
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

from core import panelhwinfo, tuning  # noqa: E402

MIB = 1024 * 1024
MODEL_MB = 4096
DRAFT_MB = 1024
LAYERS = 40

HW = {
    "gpu_name": "RTX 4090", "vram_total_mb": 24576, "vram_used_mb": 0,
    "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
    "vram_free_mb": 24000, "ram_total_gb": 64, "ram_used_gb": 8,
    "ram_channels": 2, "ram_bw_gbs": 80.0, "cpu_threads": 16, "disk_free_gb": 100,
}
META = {"layers": LAYERS, "heads": 32, "heads_kv": 8, "embd": 4096,
        "experts": 0, "experts_used": 0, "ctx_train": 0}
ANSWERS = {"purposes": ["chat"], "quality": 60, "ctx_per": 8192, "sessions": 1,
           "offload": True, "vision": False, "web": False}
CUR = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
       "extra_args": ""}


def _info(mtp=False, mtp_size_mb=0, size_mb=MODEL_MB, draft_type="mtp"):
    return {
        "path": "", "label": "Qwen4", "file": "q.gguf", "quant": "Q4_K_M",
        "ngl": LAYERS, "ctx": 8192, "ctk": "q8_0", "ctv": "q8_0",
        "vision_ok": False, "max_tokens": 4096, "sampling": {},
        "size": int(size_mb * MIB), "weights_size": int(size_mb * MIB),
        "engram_present": False, "engram_size": 0, "engram_mode": "",
        "mtp": bool(mtp), "mtp_size": int(mtp_size_mb * MIB),
        "draft_type": draft_type,
    }


class RecommendCardMtpTest(unittest.TestCase):
    def _rec(self, info, hw=None):
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value={"base": {}}), \
             mock.patch.object(tuning, "build_models", return_value={"base": info}), \
             mock.patch.object(tuning, "gguf_meta", return_value=META), \
             mock.patch.object(tuning, "card_settings", return_value=CUR), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=hw or HW), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.recommend_card({"model": "base", "answers": ANSWERS})

    def test_mtp_adds_draft_size_to_budget_and_peak(self):
        off = self._rec(_info(False, DRAFT_MB))
        on = self._rec(_info(True, DRAFT_MB))
        self.assertEqual(off["budget"]["mtp_mb"], 0)
        self.assertEqual(on["budget"]["mtp_mb"], DRAFT_MB)
        self.assertAlmostEqual(on["budget"]["peak_mb"] - off["budget"]["peak_mb"],
                               DRAFT_MB, delta=1)
        self.assertTrue(any("MTP" in n and str(DRAFT_MB) in n for n in on["notes"]),
                        on["notes"])

    def test_dspark_draft_counts_with_dspark_note(self):
        off = self._rec(_info(False, DRAFT_MB, draft_type="dspark"))
        on = self._rec(_info(True, DRAFT_MB, draft_type="dspark"))
        self.assertEqual(off["budget"]["mtp_mb"], 0)
        self.assertEqual(on["budget"]["mtp_mb"], DRAFT_MB)
        self.assertTrue(any("DSpark" in n and str(DRAFT_MB) in n
                            and "已计入推荐预算" in n for n in on["notes"]), on["notes"])
        self.assertFalse(any("DSpark" in n for n in off["notes"]), off["notes"])

    def test_builtin_mtp_head_without_a_file_adds_nothing(self):
        on = self._rec(_info(True, 0))
        self.assertEqual(on["budget"]["mtp_mb"], 0)

    def test_offload_plan_reserves_the_draft_model(self):
        # 先拿无 MTP 的满层峰值，再把可用显存卡在「刚好够无 MTP 满层」
        need = self._rec(_info(False, DRAFT_MB))["budget"]["peak_mb"]
        hw = dict(HW, vram_free_mb=need + 10)
        off = self._rec(_info(False, DRAFT_MB), hw=hw)
        on = self._rec(_info(True, DRAFT_MB), hw=hw)
        self.assertEqual(off["proposed"]["n_gpu_layers"], str(LAYERS))
        self.assertNotEqual(on["proposed"]["n_gpu_layers"], str(LAYERS),
                            "加了 1 GiB 草稿后不能再按无 MTP 的满层方案推荐")
        self.assertLessEqual(on["budget"]["peak_mb"], on["budget"]["available_mb"])


class TuningReferenceMtpTest(unittest.TestCase):
    def _ref(self, info):
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value={"base": {}}), \
             mock.patch.object(tuning, "build_models", return_value={"base": info}), \
             mock.patch.object(tuning, "gguf_meta", return_value=META), \
             mock.patch.object(tuning, "card_settings", return_value=CUR), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=HW), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.tuning_reference("base")

    def test_peak_includes_the_draft_model(self):
        off = self._ref(_info(False, DRAFT_MB))
        on = self._ref(_info(True, DRAFT_MB))
        self.assertEqual(off["facts"]["mtp_mb"], 0)
        self.assertEqual(on["facts"]["mtp_mb"], DRAFT_MB)
        self.assertAlmostEqual(on["facts"]["peak_mb"] - off["facts"]["peak_mb"],
                               DRAFT_MB, delta=1)


class PanelEstimateMtpTest(unittest.TestCase):
    def test_instance_vram_estimate_includes_the_draft_model(self):
        info = _info(False, DRAFT_MB)
        info.update({"ctx": 8192, "ngl": LAYERS, "ctk": "q8_0", "ctv": "q8_0"})
        with mock.patch.object(panelhwinfo, "gguf_meta", return_value=META), \
             mock.patch.object(panelhwinfo, "_moe_weights_split",
                               return_value=(1.0, 0.0, 0.0)):
            off = panelhwinfo.estimate_vram_mb({}, "base", info)
            info["mtp"] = True
            on = panelhwinfo.estimate_vram_mb({}, "base", info)
        self.assertEqual(on - off, DRAFT_MB)


class MtpRecommendationUiTest(unittest.TestCase):
    def test_hint_and_budget_are_wired(self):
        form = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
        en = console_en()
        rec = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")
        render = (ROOT / "panel" / "assets" / "ui" / "render.js").read_text(encoding="utf-8")
        doc = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
        self.assertIn("草稿头开启时一键推荐计入", form)
        self.assertNotIn("一键推荐未计入", form)
        self.assertIn('"草稿头文件额外占约 {gb} GB 显存/内存；草稿头开启时一键推荐计入":', en)
        self.assertIn('" + 草稿头 {mb}"', en)
        self.assertIn('"草稿头 {gb} GB"', en)
        self.assertIn("草稿头 {gb} GB", render)
        self.assertIn("b.mtp_mb", rec)
        self.assertIn("budget.mtp_mb", doc)


if __name__ == "__main__":
    unittest.main()
