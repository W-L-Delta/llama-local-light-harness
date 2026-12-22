# -*- coding: utf-8 -*-
"""CEN-01：`--moe-cache-mib` / `--moe-cache-cpu-share` 一等字段与显存预算闸门。

验收点：
* 卡上写 ``moe_cache_mib = 6000`` 时 ``need_mb()`` / ``pick_offload()`` 的峰值随之变化；
* 一键推荐保留该字段并把它计入 ``budget.peak_mb``，不会推荐超过可用显存的值；
* 两个字段是卡段一等字段（回落 ``[server]``），启动器两端同序输出，extra_args 手写优先；
* 模型卡保存路径（/api/apply、/api/recommend/apply）校验范围并写回。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from tests._console import actions_source
except ImportError:
    from _console import actions_source

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from _gguf import build  # noqa: E402
import models  # noqa: E402
import ops  # noqa: E402
import param_meta  # noqa: E402
from core import tuning  # noqa: E402
from core.extra_args import card_flags, conflicts  # noqa: E402
from core.panelhwinfo import estimate_vram_mb  # noqa: E402
from core.recommend import need_mb, pick_offload  # noqa: E402

PS1 = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")
SH_PATH = ROOT / "scripts" / "start-llama.sh"
SH = SH_PATH.read_text(encoding="utf-8") if SH_PATH.exists() else ""
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
ACTIONS = actions_source()
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
REC_JS = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")
I18N_EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")


class MoeCacheBudgetTest(unittest.TestCase):
    def test_need_mb_adds_the_cache(self):
        base = need_mb(5000, 500, 32, 32, buffer_mb=400)
        with_cache = need_mb(5000, 500, 32, 32, buffer_mb=400, moe_cache_mib=6000)
        self.assertAlmostEqual(with_cache - base, 6000.0, places=6)

    def test_cache_does_not_scale_with_offload_or_layers(self):
        for nmoe in (0, 8, 16, 32):
            without = need_mb(5000, 500, 32, 32, nmoe=nmoe, experts=32)
            with_cache = need_mb(5000, 500, 32, 32, nmoe=nmoe, experts=32,
                                 moe_cache_mib=1000)
            self.assertAlmostEqual(with_cache - without, 1000.0, places=6)
        self.assertAlmostEqual(
            need_mb(0, 0, 0, 32, moe_cache_mib=1000), 1000.0, places=6)

    def test_bad_cache_values_never_go_negative(self):
        base = need_mb(1000, 100, 32, 32)
        self.assertAlmostEqual(need_mb(1000, 100, 32, 32, moe_cache_mib=-6000), base)
        self.assertAlmostEqual(need_mb(1000, 100, 32, 32, moe_cache_mib=None), base)

    def test_pick_offload_counts_cache_and_shrinks_experts_on_gpu(self):
        # 无 cache 时 nmoe=16 刚好可行；加 1000 MiB cache 后必须多下放专家
        avail = 5000 * 0.55 + 500 + 400 + 1
        without = pick_offload(5000, 500, 32, 32, avail, 400, 0, True)
        with_cache = pick_offload(5000, 500, 32, 32, avail, 400, 0, True,
                                  moe_cache_mib=1000)
        self.assertEqual(without["nmoe"], 16)
        self.assertIsNotNone(with_cache)
        self.assertGreater(with_cache["nmoe"], without["nmoe"],
                           "cache 占显存后应当把更多专家层放到内存")
        peak = need_mb(5000, 500, 32, 32, nmoe=with_cache["nmoe"], experts=32,
                       buffer_mb=400, moe_cache_mib=1000)
        self.assertLessEqual(peak, avail)

    def test_cache_eating_all_budget_returns_none(self):
        self.assertIsNone(pick_offload(5000, 500, 32, 32, 5000 + 500 + 400 + 500,
                                       400, 0, True, moe_cache_mib=6000))

    def test_moe_must_fit_with_cache_does_not_put_experts_in_ram(self):
        avail = 5000 * 0.1 + 500 + 400 + 1000
        cfg = pick_offload(5000, 500, 32, 32, avail, 400, 0, False, moe_cache_mib=1000)
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg["nmoe"], 0, "不允许溢出时缓存占用也只能降低 ngl，不能把专家放内存")
        self.assertLess(cfg["ngl"], 32)
        peak = need_mb(5000, 500, cfg["ngl"], 32, buffer_mb=400, moe_cache_mib=1000)
        self.assertLessEqual(peak, avail)


class MoeCacheModelFieldsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="moecache-model-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))

    def _info(self, **sections):
        values = {"model": {"model": str(self.model)}}
        values.update(sections)
        return models.build_models(values)["base"]

    def test_defaults(self):
        info = self._info(gpu={}, server={})
        self.assertEqual(info["moe_cache_mib"], 0)
        self.assertEqual(info["moe_cache_cpu_share"], "")

    def test_card_value_wins_over_server(self):
        info = self._info(
            gpu={"moe_cache_mib": "6000", "moe_cache_cpu_share": "0.5"},
            server={"moe_cache_mib": "1000", "moe_cache_cpu_share": "0.9"})
        self.assertEqual(info["moe_cache_mib"], 6000)
        self.assertEqual(info["moe_cache_cpu_share"], "0.5")

    def test_server_fallback(self):
        info = self._info(gpu={}, server={"moe_cache_mib": "2048",
                                          "moe_cache_cpu_share": "0.25"})
        self.assertEqual(info["moe_cache_mib"], 2048)
        self.assertEqual(info["moe_cache_cpu_share"], "0.25")

    def test_mib_is_clamped(self):
        self.assertEqual(self._info(gpu={"moe_cache_mib": "-9"})["moe_cache_mib"], 0)
        self.assertEqual(self._info(gpu={"moe_cache_mib": "99999999"})["moe_cache_mib"], 1048576)

    def test_param_meta_marks_restart(self):
        for key in ("moe_cache_mib", "moe_cache_cpu_share"):
            self.assertEqual(param_meta.applies_of(key), param_meta.RESTART, key)

    def test_estimated_instance_vram_includes_cache(self):
        values = {"gpu": {"moe_cache_mib": "6000"}}
        info = {"ctx": 8192, "ngl": 32, "size": 0, "layers": 32, "path": ""}
        with mock.patch("core.panelhwinfo.gguf_meta", return_value={}):
            base = estimate_vram_mb({"gpu": {}}, "base", info)
            with_cache = estimate_vram_mb(values, "base", info)
        self.assertEqual(with_cache - base, 6000)

    def test_extra_args_handwritten_cache_wins_in_estimator(self):
        values = {"gpu": {"moe_cache_mib": "6000", "extra_args": "--moe-cache-mib 1000"}}
        info = {"ctx": 8192, "ngl": 32, "size": 0, "layers": 32, "path": ""}
        with mock.patch("core.panelhwinfo.gguf_meta", return_value={}):
            base = estimate_vram_mb({"gpu": {}}, "base", info)
            with_extra = estimate_vram_mb(values, "base", info)
        self.assertEqual(with_extra - base, 1000)


class MoeCacheWiringTest(unittest.TestCase):
    def test_launchers_emit_both_flags(self):
        for text, name in ((PS1, "ps1"), (SH, "sh")):
            if not text:
                continue
            for flag in ("--moe-cache-mib", "--moe-cache-cpu-share"):
                self.assertIn(flag, text, name)
            self.assertIn("moe_cache_mib", text, name)
            self.assertIn("moe_cache_cpu_share", text, name)

    def test_card_flags_and_conflicts(self):
        effective = {"moe_cache_mib": 6000, "moe_cache_cpu_share": "0.5"}
        flags = card_flags(effective)
        self.assertEqual(flags["--moe-cache-mib"][0], "6000")
        self.assertEqual(flags["--moe-cache-cpu-share"][0], "0.5")
        rows = conflicts(effective, "--moe-cache-mib 1000")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["flag"], "--moe-cache-mib")
        self.assertEqual(rows[0]["card"], "6000")
        self.assertEqual(rows[0]["extra"], "1000")

    def test_zero_cache_is_not_announced_as_a_card_flag(self):
        flags = card_flags({"moe_cache_mib": 0, "moe_cache_cpu_share": ""})
        self.assertNotIn("--moe-cache-mib", flags)
        self.assertNotIn("--moe-cache-cpu-share", flags)

    def test_console_fields_and_recommend_rows(self):
        for el in ("moeCacheMib", "moeCacheCpuShare"):
            self.assertIn('id="%s"' % el, UI, el)
        self.assertIn("moe_cache_mib", ACTIONS)
        self.assertIn("moe_cache_cpu_share", ACTIONS)
        self.assertIn("m.moe_cache_mib", FORM)
        self.assertIn("m.moe_cache_cpu_share", FORM)
        self.assertIn("moe_cache_mib", REC_JS)
        self.assertIn("moe_cache_cpu_share", REC_JS)
        for zh in ("MoE 专家与缓存",
                   "MoE 缓存 MiB（0=不启用）",
                   "CPU 份额（留空=默认）",
                   "MoE 缓存会占用显存；改完需要应用并重启",
                   "专家放内存的层数（0=不启用）"):
            self.assertIn('"%s"' % zh, I18N_EN, zh)
        self.assertIn('data-i18n-placeholder="MoE 缓存 MiB（0=不启用）"', UI)
        self.assertIn('data-i18n-placeholder="CPU 份额（留空=默认）"', UI)


class MoeCacheApplyTest(unittest.TestCase):
    class _Handler(ops.OpsMixin):
        def __init__(self):
            self.sent = None

        def _error(self, msg, code=400):
            self.sent = ("error", msg, code)
            return self.sent

        def _json(self, body, code=200):
            self.sent = ("json", body, code)
            return self.sent

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="moecache-apply-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))
        self.values = {"models": {"active": "base"}, "gpu": {}, "server": {"threads": "8"}}
        self.updates = []
        self.h = self._Handler()
        patches = [
            mock.patch.object(ops, "parse_conf", lambda *a, **k: self.values),
            mock.patch.object(ops, "all_roles",
                              lambda v: {"base": {"label": "Base", "switch": "base",
                                                  "file_key": "model", "alias_key": "alias"}}),
            mock.patch.object(ops, "build_models",
                              lambda v: {"base": {"path": str(self.model), "vision_ok": True}}),
            mock.patch.object(ops, "save_vision", lambda *a, **k: None),
            mock.patch.object(ops, "backup_conf", lambda: None),
            mock.patch.object(ops, "update_conf", lambda upd: self.updates.append(upd)),
            mock.patch.object(ops, "pool_cfg", lambda v: {"enabled": False}),
            mock.patch.object(ops.JOB, "snapshot", lambda: {"running": False}),
            mock.patch.object(ops.JOB, "start", lambda *a, **k: True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _apply(self, **extra):
        payload = {"model": "base", "ngl": 10, "ctx": 4096, "threads": 8, "parallel": 1,
                   "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False}
        payload.update(extra)
        return self.h._apply(payload)

    def test_fields_are_written(self):
        result = self._apply(moe_cache_mib="6000", moe_cache_cpu_share="0.5")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["moe_cache_mib"], "6000")
        self.assertEqual(self.updates[0]["gpu"]["moe_cache_cpu_share"], "0.5")

    def test_empty_values_clear_the_fields(self):
        self._apply(moe_cache_mib="", moe_cache_cpu_share="")
        self.assertEqual(self.updates[0]["gpu"]["moe_cache_mib"], "0")
        self.assertEqual(self.updates[0]["gpu"]["moe_cache_cpu_share"], "")

    def test_ranges_are_enforced(self):
        for bad in ("-1", "1048577", "abc", "3.5"):
            result = self._apply(moe_cache_mib=bad)
            self.assertEqual(result[0], "error", (bad, result))
            self.assertIn("0..1048576", result[1])
        for bad in ("-0.1", "1.1", "abc", "nan"):
            result = self._apply(moe_cache_cpu_share=bad)
            self.assertEqual(result[0], "error", (bad, result))
            self.assertIn("0..1", result[1])
        self.assertEqual(self.updates, [])

    def test_missing_keys_do_not_touch_conf(self):
        self._apply()
        self.assertNotIn("moe_cache_mib", self.updates[0]["gpu"])
        self.assertNotIn("moe_cache_cpu_share", self.updates[0]["gpu"])


class RecommendMoeCachePeakTest(unittest.TestCase):
    """验收：卡上写 6000 时推荐峰值变化，且推荐值仍不超过可用显存。"""

    INFO = {
        "path": "", "size": 30 * 1024 ** 3, "ngl": 48, "ctx": 32768,
        "ctk": "q8_0", "ctv": "q8_0", "label": "测试 MoE", "file": "test.gguf",
        "quant": "Q4_K_M", "vision_ok": False, "max_tokens": 4096, "sampling": {},
    }
    META = {"layers": 48, "experts": 256, "experts_used": 8, "ctx_train": 131072}
    HW = {
        "gpu_name": "RTX 5060", "vram_total_mb": 8151, "vram_used_mb": 0,
        "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
        "vram_free_mb": 7000, "ram_total_gb": 32, "ram_used_gb": 8,
        "ram_channels": 2, "ram_bw_gbs": 50.0, "cpu_threads": 16, "disk_free_gb": 100,
    }
    ANSWERS = {"purposes": ["chat"], "quality": 60, "ctx_per": 32768, "sessions": 1,
               "offload": True, "vision": False, "web": False}

    def _recommend(self, info=None, hw=None):
        cur = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
               "extra_args": ""}
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value=["base"]), \
             mock.patch.object(tuning, "build_models", return_value={"base": info or self.INFO}), \
             mock.patch.object(tuning, "gguf_meta", return_value=self.META), \
             mock.patch.object(tuning, "card_settings", return_value=cur), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=hw or self.HW), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.recommend_card({"model": "base", "answers": self.ANSWERS})

    def test_peak_and_proposed_grow_with_card_cache(self):
        # 显存很宽裕：加 cache 不会触发重新分摊，峰值应当正好多 6000
        wide = dict(self.HW, vram_free_mb=90000)
        base = self._recommend(hw=wide)
        cached_info = dict(self.INFO, moe_cache_mib=6000, moe_cache_cpu_share="0.5")
        cached = self._recommend(info=cached_info, hw=wide)
        self.assertEqual(cached["budget"]["moe_cache_mib"], 6000)
        self.assertEqual(cached["proposed"]["moe_cache_mib"], "6000")
        self.assertEqual(cached["proposed"]["moe_cache_cpu_share"], "0.5")
        self.assertAlmostEqual(cached["budget"]["peak_mb"] - base["budget"]["peak_mb"],
                               6000, delta=2)
        self.assertIn("MoE 专家 GPU 缓存", " ".join(cached["notes"]))

    def test_tight_budget_rebalances_and_still_fits(self):
        base = self._recommend()
        # 2000 MiB cache 仍留得下可行解，但必须多把专家层放到内存
        cached_info = dict(self.INFO, moe_cache_mib=2000, moe_cache_cpu_share="0.5")
        cached = self._recommend(info=cached_info)
        self.assertNotEqual(cached["budget"]["peak_mb"], base["budget"]["peak_mb"])
        # 推荐出的值必须装得下（缓存占显存后自动多下放专家层）
        self.assertLessEqual(cached["budget"]["peak_mb"], cached["budget"]["available_mb"] + 1)
        layers = int(self.META["layers"])
        name = "cpu_moe"
        base_off = layers if base["proposed"].get(name) == "true" else int(
            base["proposed"]["n_cpu_moe"])
        cached_off = layers if cached["proposed"].get("cpu_moe") == "true" else int(
            cached["proposed"]["n_cpu_moe"])
        self.assertGreater(cached_off, base_off)

    def test_proposed_keeps_cache_when_it_changes_nothing(self):
        base = self._recommend()
        self.assertEqual(base["proposed"]["moe_cache_mib"], "0")
        self.assertEqual(base["proposed"]["moe_cache_cpu_share"], "")

    def test_cache_larger_than_headroom_shows_the_overrun(self):
        cached_info = dict(self.INFO, moe_cache_mib=60000, moe_cache_cpu_share="0.5")
        r = self._recommend(info=cached_info)
        self.assertGreater(r["budget"]["peak_mb"], r["budget"]["available_mb"])


if __name__ == "__main__":
    unittest.main()
