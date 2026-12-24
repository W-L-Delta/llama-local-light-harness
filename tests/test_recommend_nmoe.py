# -*- coding: utf-8 -*-
"""REC-01 / REC-02 回归：``--n-cpu-moe`` 的 extra_args 清理与显存/内存估算。

REC-01：``_extra_without_nmoe`` 以前只删 flag 不删值，``--n-cpu-moe 37`` 会留下孤立的
``37``，第二次推荐写出 ``"37 --n-cpu-moe 37"``，llama-server 直接报未知参数退出。
REC-02：``_cpu_moe`` 不认 ``--n-cpu-moe``，8GB 卡上把 30GB 的 MoE 模型估成满卡显存
（33702 MiB）；现在按 nmoe/层数 把专家分到内存侧。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import panelhwinfo, tuning, tuning_apply  # noqa: E402

SIZE_BYTES = 30 * 1024 ** 3
LAYERS = 48
# 0.45 是 f16 KV 基线；estimate_vram_mb 默认 q8_0/q8_0 → 乘 1.0625/2。
KV_8192_48 = (8192 / 1024.0) * LAYERS * 0.45 * 1.0625 / 2
SIZE_MB = 30 * 1024.0  # 30720 MiB


class ExtraWithoutNmoeTest(unittest.TestCase):
    def test_space_separated_value_removed(self):
        self.assertEqual(tuning._extra_without_nmoe("--n-cpu-moe 37"), "")

    def test_equals_value_removed(self):
        self.assertEqual(tuning._extra_without_nmoe("--n-cpu-moe=37"), "")

    def test_other_args_preserved(self):
        self.assertEqual(
            tuning._extra_without_nmoe("--threads 8 --n-cpu-moe 37 --ctx-size 4096"),
            "--threads 8 --ctx-size 4096")
        self.assertEqual(
            tuning._extra_without_nmoe("--flash-attn on --n-cpu-moe=37"),
            "--flash-attn on")

    def test_cpu_moe_flag_removed(self):
        self.assertEqual(tuning._extra_without_nmoe("--cpu-moe --threads 8"),
                         "--threads 8")

    def test_broken_flag_without_value_keeps_following_args(self):
        self.assertEqual(tuning._extra_without_nmoe("--n-cpu-moe --threads 8"),
                         "--threads 8")

    def test_second_recommend_no_orphan_or_duplicate(self):
        first = tuning._extra_with_moe("--threads 8 --n-cpu-moe 37", 24)
        self.assertEqual(first, "--threads 8 --n-cpu-moe 24")
        second = tuning._extra_with_moe(first, 16)
        tokens = second.split()
        self.assertEqual(tokens.count("--n-cpu-moe"), 1)
        self.assertEqual(tokens[-2:], ["--n-cpu-moe", "16"])
        self.assertNotIn("37", tokens)
        self.assertNotIn("24", tokens)

    def test_zero_nmoe_drops_old_flag(self):
        self.assertEqual(
            tuning._extra_with_moe("--n-cpu-moe 37 --threads 8", 0), "--threads 8")


class RecommendCardMoeDefaultTest(unittest.TestCase):
    """MoE 装不下显存时，一键推荐直接勾「专家放内存」（一等字段），不再写 extra_args。

    2026-12-13：推荐以前把 ``--n-cpu-moe N`` 塞进 ``extra_args``，界面上
    ``cpu_moe`` / ``n_cpu_moe`` 永远是 false/0，而启动器又按「手写优先」忽略字段——
    看到的和实际跑的不是一回事。现在改成写字段，并把 extra_args 里的旧 flag 清掉。
    """

    INFO = {
        "path": "", "size": SIZE_BYTES, "ngl": LAYERS, "ctx": 32768,
        "ctk": "q8_0", "ctv": "q8_0", "label": "测试 MoE", "file": "test.gguf",
        "quant": "Q4_K_M", "vision_ok": False, "max_tokens": 4096, "sampling": {},
    }
    META = {"layers": LAYERS, "experts": 256, "experts_used": 8, "ctx_train": 131072}
    HW = {
        "gpu_name": "RTX 5060", "vram_total_mb": 8151, "vram_used_mb": 0,
        "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
        "vram_free_mb": 7000, "ram_total_gb": 32, "ram_used_gb": 8,
        "ram_channels": 2, "ram_bw_gbs": 50.0, "cpu_threads": 16, "disk_free_gb": 100,
    }
    ANSWERS = {"purposes": ["chat"], "quality": 60, "ctx_per": 32768, "sessions": 1,
               "offload": False, "vision": False, "web": False}

    def _recommend(self, extra, meta=None, hw=None, info=None, answers=None):
        cur = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
               "extra_args": extra}
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value=["base"]), \
             mock.patch.object(tuning, "build_models", return_value={"base": info or self.INFO}), \
             mock.patch.object(tuning, "gguf_meta", return_value=meta or self.META), \
             mock.patch.object(tuning, "card_settings", return_value=cur), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=hw or self.HW), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.recommend_card({"model": "base", "answers": answers or self.ANSWERS})

    def test_moe_must_fit_does_not_put_experts_in_memory(self):
        r = self._recommend("--threads 8 --n-cpu-moe 37")
        p = r["proposed"]
        self.assertEqual(p["cpu_moe"], "false", "取消「允许溢出到内存」后不能把专家塞进内存")
        self.assertEqual(p["n_cpu_moe"], "0")
        self.assertLess(int(p["n_gpu_layers"]), LAYERS)
        # 旧 flag 必须清掉：留着会被启动器的「手写优先」拿去盖掉字段
        self.assertEqual(p["extra_args"], "--threads 8")
        self.assertNotIn("--n-cpu-moe", p["extra_args"])
        self.assertFalse(r["budget"]["fits"], "部分层在 CPU 时不能再显示绿色装得下")
        self.assertTrue(r["budget"]["vram_fits"])
        self.assertIn("必须全上显存", " ".join(r["notes"]))

    def test_recommend_twice_is_idempotent(self):
        first = self._recommend("--threads 8 --n-cpu-moe=37")["proposed"]
        second = self._recommend(first["extra_args"])["proposed"]
        self.assertEqual(second["extra_args"], first["extra_args"])
        self.assertEqual(second["cpu_moe"], "false")
        self.assertEqual(second["n_cpu_moe"], "0")

    def test_rec_moe_warns_if_experts_go_to_ram_despite_must_fit(self):
        notes = []
        tuning._rec_moe(256, 8, LAYERS, LAYERS, LAYERS, False, notes)
        joined = " ".join(notes)
        self.assertIn("必须全上显存", joined)
        self.assertIn("专家", joined)

    def test_missing_metadata_uses_shared_default_layers_for_kv_and_proposed(self):
        from core.recommend import kv_cache_mb
        meta = {"ok": False}
        r = self._recommend("", meta=meta)
        p, budget = r["proposed"], r["budget"]
        self.assertEqual(budget["kv_mb"], round(kv_cache_mb(
            meta, 32768, p["cache_type_k"], p["cache_type_v"])))
        ngl = int(p["n_gpu_layers"])
        self.assertNotEqual(p["n_gpu_layers"], "99")
        self.assertLessEqual(ngl, 32, "元数据缺失时 recommend 的默认层数应与 KV 回退同为 32")
        self.assertAlmostEqual(budget["gpu_share"], round(ngl / 32.0, 3), places=3)

    def test_non_moe_card_keeps_experts_on_gpu(self):
        meta = dict(self.META, experts=0, experts_used=0)
        p = self._recommend("", meta=meta)["proposed"]
        self.assertEqual(p["cpu_moe"], "false")
        self.assertEqual(p["n_cpu_moe"], "0")

    def test_moe_that_fits_fully_stays_on_gpu(self):
        hw = dict(self.HW, vram_free_mb=90000)
        p = self._recommend("", hw=hw)["proposed"]
        self.assertEqual(p["cpu_moe"], "false", "装得下就全上卡，不要无谓地下放专家")
        self.assertEqual(p["n_gpu_layers"], str(LAYERS))
        # 没用到 CPU 专家：不自动写 ubatch_size（dense/全上卡实测 ub 无收益还费显存）。
        self.assertNotIn("ubatch_size", p)

    def test_cpu_expert_moe_gets_budget_sized_ubatch(self):
        hw = dict(self.HW, vram_free_mb=12000)
        r = self._recommend("", hw=hw, answers=dict(self.ANSWERS, offload=True))
        p = r["proposed"]
        self.assertGreater(int(p["n_cpu_moe"]), 0, "fixture 应落到 CPU 专家方案")
        self.assertEqual(p.get("ubatch_size"), "1024")
        self.assertEqual(r["budget"]["buffer_mb"], 1024)
        self.assertLessEqual(r["budget"]["peak_mb"], 12000)
        self.assertTrue(r["budget"]["fits"])
        self.assertIn("ubatch-size 1024", " ".join(r["notes"]))

    def test_cpu_expert_moe_without_slack_keeps_default_ub512(self):
        hw = dict(self.HW, vram_free_mb=7000)
        r = self._recommend("", hw=hw, answers=dict(self.ANSWERS, offload=True))
        p = r["proposed"]
        self.assertGreater(int(p["n_cpu_moe"]), 0)
        self.assertEqual(p.get("ubatch_size"), "512")
        self.assertEqual(r["budget"]["buffer_mb"], 512)

    def test_extra_args_batch_flags_disable_auto_ubatch(self):
        hw = dict(self.HW, vram_free_mb=12000)
        r = self._recommend("--ubatch-size 1024", hw=hw, answers=dict(self.ANSWERS, offload=True))
        self.assertNotIn("ubatch_size", r["proposed"])

    def test_moe_offload_true_prefers_gpu_experts(self):
        """Strata 式：允许溢出时先填满显存，再让剩余专家去内存（partial nmoe）。"""
        hw = dict(self.HW, vram_free_mb=7000)
        r = self._recommend("", hw=hw, answers=dict(self.ANSWERS, offload=True))
        p = r["proposed"]
        self.assertEqual(p["n_gpu_layers"], str(LAYERS))
        self.assertEqual(p["cpu_moe"], "false")
        self.assertGreater(int(p["n_cpu_moe"]), 0)
        self.assertLess(int(p["n_cpu_moe"]), LAYERS)
        self.assertGreater(r["budget"]["experts_ram_mb"], 0)
        self.assertEqual(r["budget"]["ram_reserve_mb"], 3 * 1024)
        self.assertEqual(r["answers"]["ram_reserve_gb"], 3)
        self.assertIn("显存优先", " ".join(r["notes"]))

    def test_ram_reserve_is_user_selectable(self):
        hw = dict(self.HW, vram_free_mb=7000)
        r = self._recommend("", hw=hw, answers=dict(self.ANSWERS, offload=True,
                                                    ram_reserve_gb=12))
        self.assertEqual(r["answers"]["ram_reserve_gb"], 12)
        self.assertEqual(r["budget"]["ram_reserve_mb"], 12 * 1024)
        self.assertIn("12 GB 操作者预留", " ".join(r["notes"]))

    def test_ram_reserve_defaults_and_clamps(self):
        self.assertEqual(tuning._rec_ram_reserve({}), 3)
        self.assertEqual(tuning._rec_ram_reserve({"ram_reserve_gb": "4.5"}), 4.5)
        self.assertEqual(tuning._rec_ram_reserve({"ram_reserve_gb": -1}), 0)
        self.assertEqual(tuning._rec_ram_reserve({"ram_reserve_gb": 999}), 256)
        self.assertEqual(tuning._rec_ram_reserve({"ram_reserve_gb": "bad"}), 3)

    def test_moe_ram_spill_is_warned(self):
        hw = dict(self.HW, vram_free_mb=7000, ram_total_gb=16)
        r = self._recommend("", hw=hw, answers=dict(self.ANSWERS, offload=True))
        self.assertFalse(r["budget"]["ram_fits"])
        self.assertGreater(r["budget"]["ram_spill_mb"], 0)
        self.assertIn("SSD", " ".join(r["notes"]))

    def test_moe_reason_mentions_detection(self):
        r = self._recommend("")
        joined = " ".join(r["reasons"] + r["notes"])
        self.assertIn("MoE", joined)
        self.assertIn("专家", joined)

    def test_engram_table_mode_is_auto_decided_to_ssd_when_ram_is_short(self):
        """专家 + 整张表放不进内存 → 整张表走 SSD 分页（不塞显存）。"""
        info = dict(self.INFO, engram_present=True, engram_embedded=True,
                    engram_size=11 * 1024 ** 3, weights_size=22 * 1024 ** 3,
                    engram_mode="")
        r = self._recommend("", info=info)
        self.assertEqual(r["proposed"]["engram_mode"], "ssd")
        self.assertIn("SSD", " ".join(r["notes"]))

    def test_engram_table_mode_is_auto_decided_to_ram_when_it_fits(self):
        """内存够装「专家 + 整张表」→ 全放内存，不用 SSD 分页。"""
        info = dict(self.INFO, engram_present=True, engram_embedded=True,
                    engram_size=11 * 1024 ** 3, weights_size=22 * 1024 ** 3,
                    engram_mode="")
        hw = dict(self.HW, ram_total_gb=128, ram_used_gb=8)
        r = self._recommend("", info=info, hw=hw)
        self.assertEqual(r["proposed"]["engram_mode"], "ram")
        self.assertIn("内存", " ".join(r["notes"]))

    def test_non_engram_card_proposes_no_engram_mode(self):
        r = self._recommend("")
        self.assertNotIn("engram_mode", r["proposed"])


class CpuMoeEstimateTest(unittest.TestCase):
    INFO = {"ctx": 8192, "ngl": LAYERS, "size": SIZE_BYTES, "layers": LAYERS, "path": ""}

    def _est(self, extra):
        values = {"gpu": {"extra_args": extra}}
        return (panelhwinfo.estimate_vram_mb(values, "base", self.INFO),
                panelhwinfo.estimate_ram_mb(values, "base", self.INFO))

    def test_n_cpu_moe_both_forms_same_split(self):
        # 旧 `_cpu_moe` helper 已删；直接测公开估算走的 `_moe_weights_split`
        info = {"layers": LAYERS}

        def split(extra):
            return panelhwinfo._moe_weights_split(
                {"gpu": {"extra_args": extra}}, "base", info)

        self.assertEqual(split("--n-cpu-moe 37"), split("--n-cpu-moe=37"))
        gpu_frac, ram_frac, kv_layers = split("--n-cpu-moe 37")
        self.assertLess(gpu_frac, 0.5)
        self.assertGreater(ram_frac, 0.5)
        self.assertEqual(kv_layers, float(LAYERS))
        self.assertEqual(split("--threads 8"), (1.0, 0.0, 0.0))

    def test_full_offload_baseline(self):
        vram, ram = self._est("")
        self.assertEqual(vram, int(SIZE_MB + KV_8192_48))
        self.assertEqual(ram, int(SIZE_MB * 0.1))

    def test_n_cpu_moe_space_splits_experts_to_ram(self):
        full_vram, _ = self._est("")
        vram, ram = self._est("--n-cpu-moe 37")
        self.assertLess(vram, full_vram * 0.5, "37/48 层专家下 CPU 后显存应远小于满卡")
        self.assertGreater(ram, SIZE_MB * 0.5, "专家权重应明显挪到内存侧（>50%）")

    def test_n_cpu_moe_equals_form_is_same_estimate(self):
        self.assertEqual(self._est("--n-cpu-moe 37"), self._est("--n-cpu-moe=37"))

    def test_cpu_moe_behavior_unchanged(self):
        vram, ram = self._est("--cpu-moe")
        self.assertEqual(vram, int(SIZE_MB * 0.05 + KV_8192_48))
        # ngl=48：没上 GPU 的层为 0，内存里只有 90% 专家权重
        self.assertEqual(ram, int(SIZE_MB * 0.9))

    def test_cpu_moe_conf_field_is_recognized(self):
        """一键推荐改成写字段后，估算必须认 cpu_moe，否则 8GB 卡又被估成满卡显存。"""
        values = {"gpu": {"cpu_moe": "true"}}
        vram = panelhwinfo.estimate_vram_mb(values, "base", self.INFO)
        self.assertEqual(vram, int(SIZE_MB * 0.05 + KV_8192_48))

    def test_n_cpu_moe_conf_field_splits_experts(self):
        values = {"gpu": {"n_cpu_moe": "37"}}
        vram = panelhwinfo.estimate_vram_mb(values, "base", self.INFO)
        ram = panelhwinfo.estimate_ram_mb(values, "base", self.INFO)
        self.assertEqual(vram, self._est("--n-cpu-moe 37")[0])
        self.assertEqual(ram, self._est("--n-cpu-moe 37")[1])

    def test_override_tensor_behavior_unchanged(self):
        self.assertEqual(self._est("--override-tensor exps=CPU"), self._est("--cpu-moe"))

    def test_layers_from_gguf_when_info_has_no_layers(self):
        info = {"ctx": 8192, "ngl": LAYERS, "size": SIZE_BYTES, "path": "dummy.gguf"}
        values = {"gpu": {"extra_args": "--n-cpu-moe 37"}}
        with mock.patch.object(panelhwinfo, "gguf_meta", return_value={"layers": LAYERS}):
            vram = panelhwinfo.estimate_vram_mb(values, "base", info)
            ram = panelhwinfo.estimate_ram_mb(values, "base", info)
        self.assertLess(vram, SIZE_MB * 0.5)
        self.assertGreater(ram, SIZE_MB * 0.5)


class RecommendApplyMoeFieldTest(unittest.TestCase):
    """推荐的结果要落进卡段的一等字段（cpu_moe / n_cpu_moe），不是只写 extra_args。"""

    def setUp(self):
        self.updates = []
        self.info = {"path": "C:/models/m.gguf", "vision_ok": False, "sampling": {},
                     "threads": 8, "parallel": 1, "batch_size": "", "ubatch_size": "",
                     "threads_batch": "", "cont_batching": True, "mtp": False,
                     "mtp_model": "", "engram_mode": "", "engram_path_cfg": "",
                     "cpu_moe": False, "n_cpu_moe": 0}
        patches = [
            mock.patch.object(tuning_apply, "parse_conf", lambda: {"models": {"active": "base"}}),
            mock.patch.object(tuning_apply, "all_roles", lambda v: {"base": {}}),
            mock.patch.object(tuning_apply, "build_models", lambda v: {"base": self.info}),
            mock.patch.object(tuning_apply, "backup_conf", lambda: None),
            mock.patch.object(tuning_apply, "update_conf", lambda upd: self.updates.append(upd)),
            mock.patch.object(tuning_apply, "log", lambda *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _apply(self, **extra):
        apply = {"n_gpu_layers": 48, "ctx_size": 32768, "parallel": 1,
                 "cache_type_k": "q8_0", "cache_type_v": "q4_0",
                 "flash_attn": "on", "extra_args": ""}
        apply.update(extra)
        return tuning_apply.apply_recommend({"model": "base", "apply": apply})

    def test_writes_cpu_moe_field(self):
        result = self._apply(cpu_moe="true", n_cpu_moe="0")
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.updates[0]["gpu"]["cpu_moe"], "true")
        self.assertEqual(self.updates[0]["gpu"]["n_cpu_moe"], "0")

    def test_both_set_is_rejected(self):
        with self.assertRaises(ValueError):
            self._apply(cpu_moe="true", n_cpu_moe="37")
        self.assertEqual(self.updates, [])

    def test_writes_engram_mode(self):
        result = self._apply(engram_mode="ssd")
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.updates[0]["gpu"]["engram_mode"], "ssd")

    def test_bad_engram_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            self._apply(engram_mode="disk")
        self.assertEqual(self.updates, [])


if __name__ == "__main__":
    unittest.main()
