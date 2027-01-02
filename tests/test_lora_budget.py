# -*- coding: utf-8 -*-
"""LoRA 预算汇总：结构化/旧式 extra_args、scale=0、文件缺失、集合指纹与资源估算。"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import lora_budget, lora_store, resource_estimates, resource_runtime  # noqa: E402
from core.lora_budget import LoraBudgetError, looks_like_lora_load_error  # noqa: E402

MIB = 1024 * 1024


def values_with(ids=(), scales=None, extra="", extra_args=""):
    scales = scales or {}
    section = {
        "lora_enabled": ",".join(ids),
        "lora_scales": json.dumps(scales, sort_keys=True, separators=(",", ":")),
    }
    if extra_args:
        section["extra_args"] = extra_args
    return {"models": {"active": "base"}, "gpu": section,
            "extra": {"args": extra}}


class LoraBudgetBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-budget-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        lora_store.set_data_dir(self.tmp / "data")
        self.addCleanup(lora_store.set_data_dir, None)
        src = self.tmp / "src"
        src.mkdir()
        self.src_a = src / "a.gguf"
        self.src_b = src / "b.gguf"
        self.src_a.write_bytes(b"A" * 4096)
        self.src_b.write_bytes(b"B" * 2048)
        self.ids = []
        for path in (self.src_a, self.src_b):
            res = lora_store.import_paths([path])[0]
            self.assertTrue(res["ok"], res)
            self.ids.append(res["id"])
        self.id_a, self.id_b = self.ids
        self.specs = lora_store.enabled_specs(
            values_with(self.ids, {self.id_a: 1.0, self.id_b: 1.0}), "base")

    def budget(self, ids=None, scales=None, **kw):
        ids = self.ids if ids is None else ids
        scales = scales if scales is not None else {self.id_a: 1.0, self.id_b: 1.0}
        return lora_budget.role_budget(values_with(ids, scales, **kw), "base")


class RoleBudgetTest(LoraBudgetBase):
    def test_structured_items_order_scale0_counted(self):
        b = self.budget(scales={self.id_a: 1.0, self.id_b: 0})
        self.assertEqual([i["id"] for i in b["items"]], [self.id_a, self.id_b])
        self.assertEqual([i["source"] for i in b["items"]], ["card", "card"])
        self.assertEqual(b["items"][1]["scale"], 0.0)
        self.assertEqual(b["total_bytes"], 4096 + 2048)
        self.assertAlmostEqual(b["total_mb"], (4096 + 2048) / MIB)
        s = lora_budget.public_summary(b)
        self.assertEqual(s["count"], 2)
        self.assertEqual(s["total_bytes"], 6144)
        self.assertIn("a.gguf", lora_budget.lora_note(b))
        self.assertIn("scale 0", lora_budget.lora_note(b))

    def test_scale_only_change_keeps_fingerprint(self):
        one = self.budget(scales={self.id_a: 1.0, self.id_b: 1.0})
        two = self.budget(scales={self.id_a: 0.25, self.id_b: 2.0})
        self.assertEqual(one["fingerprint"], two["fingerprint"],
                         "只改 scale 不应让基于显存的精调结果过期")
        self.assertEqual([i["scale"] for i in two["items"]], [0.25, 2.0])

    def test_set_or_file_change_changes_fingerprint(self):
        one = self.budget(scales={self.id_a: 1.0, self.id_b: 1.0})
        only_a = self.budget(ids=[self.id_a], scales={self.id_a: 1.0})
        self.assertNotEqual(one["fingerprint"], only_a["fingerprint"])
        copy = Path(self.specs[0]["path"])
        copy.write_bytes(b"Z" * 4096)
        changed = self.budget(scales={self.id_a: 1.0, self.id_b: 1.0})
        self.assertNotEqual(one["fingerprint"], changed["fingerprint"],
                            "文件变化（大小/mtime/sha）必须让结果过期")

    def test_unknown_id_is_explicit_error(self):
        with self.assertRaises(LoraBudgetError) as ctx:
            self.budget(ids=[self.id_a, "lora_0000000000000000"],
                        scales={self.id_a: 1.0})
        self.assertIn("lora_0000000000000000", str(ctx.exception))
        self.assertIn("缺失或未知", str(ctx.exception))

    def test_missing_managed_file_is_error(self):
        Path(self.specs[0]["path"]).unlink()
        with self.assertRaises(LoraBudgetError) as ctx:
            self.budget()
        self.assertIn("a.gguf", str(ctx.exception))
        self.assertIn("文件缺失", str(ctx.exception))

    def test_enabled_tokens_without_any_valid_id_fail_closed(self):
        values = values_with(["bad token!"], {})
        with self.assertRaises(LoraBudgetError) as ctx:
            lora_budget.role_budget(values, "base")
        self.assertIn("没有任何可识别", str(ctx.exception))

    def test_extra_args_legacy_is_counted(self):
        text = "--lora %s --lora-scaled %s:0.5" % (self.src_a, self.src_b)
        b = self.budget(ids=[], scales={}, extra=text)
        self.assertEqual([i["source"] for i in b["items"]], ["extra_args", "extra_args"])
        self.assertEqual([i["scale"] for i in b["items"]], [1.0, 0.5])
        self.assertEqual(b["total_bytes"], 4096 + 2048)
        self.assertTrue(b["has_extra_args_lora"])

    def test_extra_args_legacy_scale_change_keeps_fingerprint(self):
        one = self.budget(ids=[], scales={}, extra="--lora-scaled %s:1" % self.src_a)
        two = self.budget(ids=[], scales={}, extra="--lora-scaled %s:0.25" % self.src_a)
        self.assertEqual(one["fingerprint"], two["fingerprint"])
        self.assertEqual(two["items"][0]["scale"], 0.25)

    def test_structured_and_extra_conflict_is_refused(self):
        with self.assertRaises(LoraBudgetError) as ctx:
            self.budget(extra="--lora %s" % self.src_a)
        self.assertIn("迁移", str(ctx.exception))
        self.assertIn("--lora", str(ctx.exception))

    def test_untrusted_extra_is_refused_with_migration_hint(self):
        for extra in ("--lora-scaled %s:oops" % self.src_a, "--lora-mystery x",
                      "--lora-scaled %s:0.5," % self.src_a):
            with self.assertRaises(LoraBudgetError) as ctx:
                self.budget(ids=[], scales={}, extra=extra)
            self.assertIn("迁移", str(ctx.exception), extra)

    def test_missing_extra_file_is_refused(self):
        with self.assertRaises(LoraBudgetError) as ctx:
            self.budget(ids=[], scales={}, extra="--lora %s" % (self.tmp / "nope.gguf"))
        self.assertIn("不存在", str(ctx.exception))

    def test_save_guard_includes_global_and_card_extra_args(self):
        values = values_with([self.id_a], {self.id_a: 1.0})
        values["extra"]["args"] = "--lora %s" % self.src_a
        out = lora_budget.save_guard(values, "base")
        self.assertTrue(out["blocked"])
        self.assertIn("冲突", out["message"])
        # payload 这次取消全部启用后不再冲突（旧式 extra 单独存在是合法兼容）
        ok = lora_budget.save_guard(values, "base", enabled_specs=[])
        self.assertFalse(ok["blocked"])
        # payload 带上的卡段 extra_args 也参与检查
        values2 = values_with([self.id_a], {self.id_a: 1.0})
        bad = lora_budget.save_guard(values2, "base",
                                     extra_card_text="--lora-scaled x.gguf:oops")
        self.assertTrue(bad["blocked"])

    def test_relative_extra_path_resolves_against_root(self):
        values = values_with(ids=[], scales={}, extra="--lora src/a.gguf")
        with mock.patch.object(lora_budget, "ROOT", self.tmp):
            b = lora_budget.role_budget(values, "base")
        self.assertEqual(b["total_bytes"], 4096)
        self.assertEqual(Path(b["items"][0]["path"]).resolve(), self.src_a.resolve())


class ResourceEstimateLoraTest(LoraBudgetBase):
    def test_estimate_model_load_adds_full_lora_upper_bound(self):
        base = {"role": "base", "size": 100 * MIB, "ngl": 32, "ctx": 8192,
                "parallel": 1, "ctk": "q8_0", "ctv": "q8_0"}
        meta = {"layers": 32, "heads": 32, "heads_kv": 8, "embd": 4096,
                "experts": 0, "experts_used": 0}
        off = resource_estimates.estimate_model_load(dict(base), meta)
        budget = self.budget(scales={self.id_a: 0, self.id_b: 2})
        on = resource_estimates.estimate_model_load(
            dict(base, lora_budget=budget), meta)
        self.assertEqual(on["lora_bytes"], 6144)
        self.assertEqual(on["lora_mb"], round(6144 / MIB, 1))
        self.assertEqual(on["lora_digest"], budget["fingerprint"])
        self.assertGreaterEqual(on["ram_bytes"] - off["ram_bytes"], 6144)
        self.assertGreaterEqual(on["vram_bytes"] - off["vram_bytes"], 6144)
        self.assertEqual(on["weights_bytes"] - off["weights_bytes"], 6144)

    def test_estimate_model_load_without_lora_is_unchanged(self):
        info = {"role": "base", "size": 100 * MIB, "ngl": 30, "ctx": 8192,
                "parallel": 1, "ctk": "q8_0", "ctv": "q8_0"}
        meta = {"layers": 32, "heads": 32, "heads_kv": 8, "embd": 4096}
        out = resource_estimates.estimate_model_load(info, meta)
        self.assertEqual(out["lora_bytes"], 0)
        self.assertEqual(out["lora_mb"], 0.0)

    def test_model_load_plan_attaches_lora_budget(self):
        values = values_with([self.id_a], {self.id_a: 1.0})
        info = {"role": "base", "size": 100 * MIB, "ngl": 32, "ctx": 8192,
                "parallel": 1, "ctk": "q8_0", "ctv": "q8_0", "path": ""}
        plan = resource_runtime.model_load_plan("base", values=values, info=info)
        self.assertEqual(plan["lora_bytes"], 4096)
        self.assertGreater(plan["vram_bytes"], 0)

    def test_model_load_plan_refuses_broken_lora(self):
        values = values_with(["lora_0000000000000000"], {})
        info = {"role": "base", "size": 100 * MIB, "path": ""}
        with self.assertRaises(LoraBudgetError):
            resource_runtime.model_load_plan("base", values=values, info=info)


class LoraLogPatternTest(unittest.TestCase):
    def test_detects_load_failures(self):
        for text in (
            "llama_model_load: error loading model: failed to load LoRA adapter",
            "error applying lora adapter: path not found",
            "unsupported lora type in adapter",
            "failed to apply LoRA adapter 'x.gguf'",
        ):
            self.assertTrue(looks_like_lora_load_error(text), text)

    def test_ignores_normal_logs(self):
        for text in (
            "loading LoRA adapter from 'x.gguf'",
            "llama_model_loader: loaded meta data",
            "LoRA adapter loaded, scale 1.0",
            "model loaded successfully",
        ):
            self.assertFalse(looks_like_lora_load_error(text), text)


if __name__ == "__main__":
    unittest.main()
