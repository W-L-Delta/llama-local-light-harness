# -*- coding: utf-8 -*-
"""Engram 预算按 ssd / ram / vram 分开（W3-05）。

验收口径（真实 Qwen4 数字）：
- 总大小 35,184,587,040 B（含表）；主干 23,664,328,992 B；表 11,520,258,048 B；
- SSD：显存/内存都不计整张表，只留 256 MiB 行缓存 → 峰值比「表当普通权重」低约 10.7 GiB；
- 内存：表加回内存预算；
- 显存：表加回显存预算，并给出「可能放不下」的警告。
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
from core.engram import ENGRAM_ROW_CACHE_MB, budget  # noqa: E402

SIZE = 35_184_587_040
WEIGHTS = 23_664_328_992
ENGRAM = 11_520_258_048
MIB = 1024 * 1024
ENGRAM_MB = ENGRAM / MIB
LAYERS = 40


def _info(mode="", present=True, size=SIZE, weights=WEIGHTS, engram=ENGRAM):
    return {"size": size, "weights_size": weights, "engram_size": engram,
            "engram_present": present, "engram_mode": mode}


class EngramBudgetTest(unittest.TestCase):
    def test_unset_mode_keeps_the_old_accounting(self):
        split = budget(_info(""))
        self.assertEqual(split["mode"], "")
        self.assertAlmostEqual(split["weights_mb"], SIZE / MIB, places=3)
        self.assertAlmostEqual(split["engram_mb"], ENGRAM_MB, places=3)
        self.assertEqual(split["gpu_mb"], 0.0)
        self.assertEqual(split["ram_mb"], 0.0)
        self.assertEqual(split["note"], "")

    def test_ssd_counts_only_the_row_cache(self):
        split = budget(_info("ssd"))
        self.assertEqual(split["mode"], "ssd")
        self.assertAlmostEqual(split["weights_mb"], WEIGHTS / MIB, places=3)
        self.assertEqual(split["gpu_mb"], 0.0)
        self.assertEqual(split["ram_mb"], float(ENGRAM_ROW_CACHE_MB))
        self.assertIn("SSD", split["note"])
        # 验收：SSD 的预算比「表当普通权重」低约 11.5GB（10.7 GiB）
        saved = (SIZE / MIB) - (split["weights_mb"] + split["ram_mb"])
        self.assertGreater(saved, 10 * 1024)
        self.assertAlmostEqual(saved, ENGRAM_MB - ENGRAM_ROW_CACHE_MB, delta=1.0)

    def test_ram_adds_the_table_to_memory(self):
        split = budget(_info("ram"))
        self.assertEqual(split["gpu_mb"], 0.0)
        self.assertAlmostEqual(split["ram_mb"], ENGRAM_MB, places=3)
        self.assertIn("内存", split["note"])
        self.assertFalse(split["vram_warning"])

    def test_vram_adds_the_table_to_gpu_and_warns(self):
        split = budget(_info("vram"))
        self.assertAlmostEqual(split["gpu_mb"], ENGRAM_MB, places=3)
        self.assertEqual(split["ram_mb"], 0.0)
        self.assertTrue(split["vram_warning"])
        self.assertIn("放不下", split["note"])

    def test_small_table_uses_its_own_size_as_cache(self):
        split = budget(_info("ssd", size=1000 * MIB, weights=900 * MIB, engram=100 * MIB))
        self.assertAlmostEqual(split["ram_mb"], 100.0, places=3)

    def test_no_engram_ignores_the_mode(self):
        split = budget(_info("vram", present=False, engram=0))
        self.assertAlmostEqual(split["weights_mb"], SIZE / MIB, places=3)
        self.assertEqual(split["gpu_mb"], 0.0)
        self.assertFalse(split["vram_warning"])

    def test_external_table_is_budgeted_the_same_way(self):
        # 外置表：weights_size == size（表不在模型文件里），但启用后表本身仍要按 mode 计
        info = _info("ram", weights=SIZE)
        info["engram_external"] = True
        split = budget(info)
        self.assertAlmostEqual(split["weights_mb"], SIZE / MIB, places=3)
        self.assertAlmostEqual(split["ram_mb"], ENGRAM_MB, places=3)

    def test_external_table_with_unset_mode_is_not_budgeted(self):
        # B-07：外置表 + engram_mode 为空 = 不启用（启动器不发 --ple）；
        # 预算不计外置表：engram_mb=0，weights_mb 就是模型自身大小，显存/内存都不加表。
        info = _info("", weights=SIZE)
        info["engram_external"] = True
        split = budget(info)
        self.assertEqual(split["mode"], "")
        self.assertEqual(split["engram_mb"], 0.0)
        self.assertAlmostEqual(split["weights_mb"], SIZE / MIB, places=3)
        self.assertEqual(split["gpu_mb"], 0.0)
        self.assertEqual(split["ram_mb"], 0.0)
        self.assertFalse(split["vram_warning"])


class PanelHwInfoEngramTest(unittest.TestCase):
    def _est(self, mode):
        info = {"ctx": 8192, "ngl": LAYERS, "layers": LAYERS, "path": "",
                **_info(mode)}
        return (panelhwinfo.estimate_vram_mb({}, "base", info),
                panelhwinfo.estimate_ram_mb({}, "base", info))

    def test_vram_estimate_follows_the_mode(self):
        base, _ = self._est("")
        ssd, _ = self._est("ssd")
        ram, _ = self._est("ram")
        vram, _ = self._est("vram")
        self.assertAlmostEqual(base - ssd, ENGRAM_MB, delta=2)
        self.assertAlmostEqual(base - ram, ENGRAM_MB, delta=2)
        self.assertEqual(vram, base)          # 表放显存 = 旧口径（表算权重）

    def test_ram_estimate_follows_the_mode(self):
        _, base = self._est("")
        _, ssd = self._est("ssd")
        _, ram = self._est("ram")
        # 普通模型按 10% 工作集计权重：SSD 少算 10% 的表、加回 256 MiB 行缓存
        self.assertAlmostEqual(base - ssd, ENGRAM_MB * 0.1 - ENGRAM_ROW_CACHE_MB, delta=3)
        self.assertAlmostEqual(ram - base, ENGRAM_MB * 0.9, delta=3)

    def test_external_table_with_unset_mode_is_not_counted(self):
        # B-07：外置表 + 空 mode 不加载；估算必须和不带表的外置模型完全一致
        info = {"ctx": 8192, "ngl": LAYERS, "layers": LAYERS, "path": "",
                "size": SIZE, "weights_size": SIZE, "engram_size": ENGRAM,
                "engram_present": True, "engram_external": True, "engram_mode": ""}
        no_table = {"ctx": 8192, "ngl": LAYERS, "layers": LAYERS, "path": "",
                    "size": SIZE, "weights_size": SIZE}
        self.assertEqual(panelhwinfo.estimate_vram_mb({}, "base", info),
                         panelhwinfo.estimate_vram_mb({}, "base", no_table))
        self.assertEqual(panelhwinfo.estimate_ram_mb({}, "base", info),
                         panelhwinfo.estimate_ram_mb({}, "base", no_table))


class TuningReferenceEngramTest(unittest.TestCase):
    HW = {
        "gpu_name": "RTX 4090", "vram_total_mb": 24576, "vram_used_mb": 0,
        "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
        "vram_free_mb": 24000, "ram_total_gb": 64, "ram_used_gb": 8,
        "ram_channels": 2, "ram_bw_gbs": 80.0, "cpu_threads": 16, "disk_free_gb": 100,
    }
    META = {"layers": LAYERS, "heads": 32, "heads_kv": 8, "embd": 4096,
            "experts": 0, "experts_used": 0, "ctx_train": 0}
    CUR = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
           "extra_args": ""}

    def _ref(self, mode):
        info = {"path": "", "label": "Qwen4", "quant": "Q4_K_M", "ngl": LAYERS,
                "ctx": 8192, "ctk": "q8_0", "ctv": "q8_0", "vision_ok": False,
                **_info(mode)}
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value={"base": {}}), \
             mock.patch.object(tuning, "build_models", return_value={"base": info}), \
             mock.patch.object(tuning, "gguf_meta", return_value=self.META), \
             mock.patch.object(tuning, "card_settings", return_value=self.CUR), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=self.HW), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.tuning_reference("base")

    def test_ssd_peak_drops_by_the_table(self):
        base = self._ref("")
        ssd = self._ref("ssd")
        self.assertAlmostEqual(base["facts"]["peak_mb"] - ssd["facts"]["peak_mb"],
                               ENGRAM_MB, delta=2)
        self.assertEqual(ssd["facts"]["engram_mode"], "ssd")
        self.assertEqual(ssd["facts"]["engram_ram_mb"], ENGRAM_ROW_CACHE_MB)
        codes = {it["code"] for it in ssd["items"]}
        self.assertIn("engram_ssd", codes)

    def test_vram_mode_surfaces_a_warning(self):
        vram = self._ref("vram")
        self.assertAlmostEqual(vram["facts"]["peak_mb"],
                               self._ref("")["facts"]["peak_mb"], delta=2)
        self.assertTrue(vram["facts"]["engram_vram_warning"])
        warns = [it for it in vram["items"] if it["code"] == "engram_vram"]
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[0]["level"], "warn")

    def test_unset_mode_explains_why(self):
        unsets = [it for it in self._ref("")["items"] if it["code"] == "engram_mode_unset"]
        self.assertEqual(len(unsets), 1)
        self.assertAlmostEqual(unsets[0]["values"]["size"], round(ENGRAM_MB / 1024, 1), places=1)


class RecommendCardEngramTest(unittest.TestCase):
    """推荐自动决定 Engram 位置（2026-12-13 既定规则）：
    内存装得下「专家 + 整张表」→ ram；装不下 → 整张表 ssd。"""

    # 显存给足（96 GiB）、内存也给足（128 GiB）：自动选 ram
    HW = {
        "gpu_name": "RTX 6000", "vram_total_mb": 98304, "vram_used_mb": 0,
        "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
        "vram_free_mb": 96000, "ram_total_gb": 128, "ram_used_gb": 8,
        "ram_channels": 2, "ram_bw_gbs": 80.0, "cpu_threads": 16, "disk_free_gb": 100,
    }
    # 内存不够（16 GiB、已用 8 GiB）：整张表只能走 SSD
    SMALL_RAM = dict(HW, ram_total_gb=16, ram_used_gb=8)
    META = {"layers": LAYERS, "experts": 0, "experts_used": 0, "ctx_train": 0}
    ANSWERS = {"purposes": ["chat"], "quality": 60, "ctx_per": 8192, "sessions": 1,
               "offload": True, "vision": False, "web": False}

    def _rec(self, mode="", hw=None, **over):
        info = {"path": "", "label": "Qwen4", "file": "q.gguf", "quant": "Q4_K_M",
                "ngl": LAYERS, "ctx": 8192, "ctk": "q8_0", "ctv": "q8_0",
                "vision_ok": False, "max_tokens": 4096, "sampling": {},
                **_info(mode), **over}
        cur = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
               "extra_args": ""}
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value={"base": {}}), \
             mock.patch.object(tuning, "build_models", return_value={"base": info}), \
             mock.patch.object(tuning, "gguf_meta", return_value=self.META), \
             mock.patch.object(tuning, "card_settings", return_value=cur), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=hw or self.HW), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.recommend_card({"model": "base", "answers": self.ANSWERS})

    def test_auto_mode_goes_to_ram_when_it_fits(self):
        r = self._rec("")
        self.assertEqual(r["proposed"]["engram_mode"], "ram")
        self.assertEqual(r["budget"]["engram_mode"], "ram")
        self.assertAlmostEqual(r["budget"]["engram_ram_mb"], round(ENGRAM_MB), delta=1)
        self.assertEqual(r["budget"]["engram_gpu_mb"], 0)

    def test_auto_mode_goes_to_ssd_when_ram_is_short(self):
        r = self._rec("", hw=self.SMALL_RAM)
        self.assertEqual(r["proposed"]["engram_mode"], "ssd")
        self.assertEqual(r["budget"]["engram_mode"], "ssd")
        # 表放 SSD 时显存里不计整张表，只留行缓存
        self.assertEqual(r["budget"]["engram_gpu_mb"], 0)

    def test_notes_explain_the_auto_mode(self):
        self.assertTrue(any("内存" in n for n in self._rec("")["notes"]))
        self.assertTrue(any("SSD" in n for n in self._rec("", hw=self.SMALL_RAM)["notes"]))

    def test_external_table_without_mode_is_not_auto_enabled(self):
        # B-07：build_models 对外置表 + 空 mode 报 present=False；一键推荐不能偷偷启用/计预算
        r = self._rec("", engram_present=False, engram_external=True,
                      weights_size=SIZE, size=SIZE)
        self.assertNotIn("engram_mode", r["proposed"])
        self.assertEqual(r["budget"]["engram_mb"], 0)
        self.assertEqual(r["budget"]["engram_mode"], "")

    def test_apply_path_keeps_the_auto_choice(self):
        """推荐给的是字段，apply 时原样落盘（不退回 extra_args）。"""
        r = self._rec("", hw=self.SMALL_RAM)
        self.assertEqual(r["proposed"]["engram_mode"], "ssd")
        self.assertNotIn("-ot", r["proposed"]["extra_args"])
        self.assertNotIn("--load-mode", r["proposed"]["extra_args"])


class EngramBudgetUiTest(unittest.TestCase):
    def test_tips_and_budget_line_are_wired(self):
        # 2026-12-22 调参参考卡删除后，Engram 提示项由后端 tuning_reference 生成（FE-08 已清前端死文案）
        ref = (ROOT / "panel/core/tuning_reference.py").read_text(encoding="utf-8")
        recommend = (ROOT / "panel/assets/ui/recommend.js").read_text(encoding="utf-8")
        i18n = console_en()
        for code in ("engram_mode_unset", "engram_ssd", "engram_ram", "engram_vram"):
            self.assertIn(code, ref, code)
        self.assertIn("b.engram_gpu_mb", recommend)
        self.assertIn('" + Engram {mb}"', i18n)


if __name__ == "__main__":
    unittest.main()
