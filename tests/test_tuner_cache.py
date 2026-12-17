# -*- coding: utf-8 -*-
"""CEN-02：bench.json 指纹缓存（模型 × 硬件 × 构建 × 探针）。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuner_cache  # noqa: E402

HW = {
    "gpu_name": "RTX 5060", "vram_total_mb": 8151, "cpu_threads": 16,
    "ram_total_gb": 32.0, "ram_channels": 2, "ram_bw_gbs": 50.0,
}


class ModelFingerprintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tunercache-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(b"abc")

    def test_stable_and_short(self):
        a = tuner_cache.model_fingerprint({"path": str(self.model)})
        b = tuner_cache.model_fingerprint(str(self.model))
        self.assertEqual(a, b)
        self.assertEqual(len(a), 16)
        self.assertRegex(a, r"^[0-9a-f]{16}$")

    def test_changes_with_size_or_mtime(self):
        a = tuner_cache.model_fingerprint(str(self.model))
        self.model.write_bytes(b"abcdef")
        b = tuner_cache.model_fingerprint(str(self.model))
        self.assertNotEqual(a, b)
        import os
        os.utime(self.model, (1234567890, 1234567890))
        c = tuner_cache.model_fingerprint(str(self.model))
        self.assertNotEqual(b, c)

    def test_missing_file_still_returns_fingerprint(self):
        a = tuner_cache.model_fingerprint({"path": str(self.tmp / "nope.gguf"), "size": 12})
        b = tuner_cache.model_fingerprint({"path": str(self.tmp / "nope.gguf"), "size": 13})
        self.assertNotEqual(a, b)

    def test_shard_siblings_are_part_of_fingerprint(self):
        first = self.tmp / "big-00001-of-00002.gguf"
        second = self.tmp / "big-00002-of-00002.gguf"
        first.write_bytes(b"1")
        second.write_bytes(b"2")
        a = tuner_cache.model_fingerprint(str(first))
        second.write_bytes(b"2222")
        b = tuner_cache.model_fingerprint(str(first))
        self.assertNotEqual(a, b, "第二片变了，指纹也必须变")


class HardwareFingerprintTest(unittest.TestCase):
    def test_changes_with_hardware(self):
        base = tuner_cache.hw_fingerprint(HW)
        for key, value in (("gpu_name", "RTX 4090"), ("vram_total_mb", 16384),
                           ("cpu_threads", 24), ("ram_total_gb", 64),
                           ("ram_channels", 4)):
            other = dict(HW, **{key: value})
            self.assertNotEqual(base, tuner_cache.hw_fingerprint(other), key)

    def test_ignores_used_memory_and_noise(self):
        a = tuner_cache.hw_fingerprint(HW)
        b = tuner_cache.hw_fingerprint(dict(HW, ram_used_gb=9.5, vram_used_mb=3000,
                                            disk_free_gb=12, cpu_threads=16.0))
        self.assertEqual(a, b)

    def test_empty_is_stable(self):
        self.assertEqual(tuner_cache.hw_fingerprint({}),
                         tuner_cache.hw_fingerprint({}))


class BuildKeyTest(unittest.TestCase):
    def test_running_build_info(self):
        self.assertEqual(tuner_cache.build_key("b6112-abcdef1234"), "b6112-abcdef1234")

    def test_version_text(self):
        text = "version: 6112 (abcdef1234)\nbuilt with ..."
        self.assertEqual(tuner_cache.build_key(text), "b6112-abcdef1234")

    def test_server_info_dict_prefers_running(self):
        info = {"version": "b5000-old", "running_version": "b6112-new"}
        self.assertEqual(tuner_cache.build_key(info), "b6112-new")

    def test_unknown_is_trimmed_text(self):
        self.assertEqual(tuner_cache.build_key("custom backend  x"), "custom backend x")
        self.assertEqual(tuner_cache.build_key(""), "")
        self.assertEqual(tuner_cache.build_key(None), "")


class CacheFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tunerfile-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.bench = self.tmp / "bench.json"
        self.patch = mock.patch.object(tuner_cache, "BENCH_FILE", self.bench)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_save_and_load_roundtrip(self):
        tuner_cache.put_entry("base", {"tps": 42.5, "ctx": 8192})
        self.assertEqual(tuner_cache.read_all()["base"]["tps"], 42.5)

    def test_broken_file_is_ignored(self):
        self.bench.write_text("{not json", encoding="utf-8")
        self.assertEqual(tuner_cache.read_all(), {})

    def test_merge_preserves_previous_fields(self):
        tuner_cache.put_entry("base", {"tps": 42.5, "tune": {"build": "b1"}})
        tuner_cache.merge_entry("base", {"tps": 50.0, "model_fp": "x"})
        entry = tuner_cache.read_all()["base"]
        self.assertEqual(entry["tps"], 50.0)
        self.assertEqual(entry["model_fp"], "x")
        self.assertEqual(entry["tune"], {"build": "b1"}, "手动测速不能抹掉精调记录")

    def test_put_other_role_keeps_existing(self):
        tuner_cache.put_entry("base", {"tps": 1})
        tuner_cache.put_entry("qwen", {"tps": 2})
        data = tuner_cache.read_all()
        self.assertEqual(set(data), {"base", "qwen"})


def _fp(**over):
    fp = tuner_cache.make_fingerprint({"path": "m.gguf", "size": 1}, HW,
                                      "b6112-abc", "short|long|tools@v1")
    fp.update(over)
    return fp


class FingerprintRecordTest(unittest.TestCase):
    def test_make_fingerprint_fields(self):
        fp = _fp()
        self.assertEqual(fp["schema_version"], tuner_cache.SCHEMA_VERSION)
        for key in ("model_fp", "hw_fp", "build", "probes"):
            self.assertTrue(fp[key], key)
        self.assertEqual(fp["build"], "b6112-abc")

    def test_cache_key_is_stable_and_sensitive(self):
        fp = _fp()
        self.assertEqual(tuner_cache.cache_key(fp), tuner_cache.cache_key(dict(fp)))
        self.assertNotEqual(tuner_cache.cache_key(fp),
                            tuner_cache.cache_key(dict(fp, build="b6113-abc")))

    def test_probe_fingerprint_changes_with_probe_set(self):
        a = tuner_cache.probes_fingerprint("v1:short,long,tools")
        b = tuner_cache.probes_fingerprint("v2:short,long,tools")
        self.assertNotEqual(a, b)
        self.assertEqual(tuner_cache.probes_fingerprint(["short", "tools"]),
                         tuner_cache.probes_fingerprint(["short", "tools"]))


class TuneRecordTest(unittest.TestCase):
    def _entry(self):
        fp = _fp()
        entry = {}
        entry.update(tuner_cache.tune_entry(
            entry, fp, {"n_cpu_moe": 44}, {"n_cpu_moe": 40}, 7.5,
            {"short": {}}, accepted=True))
        return entry, fp

    def test_top_level_fields_and_nested_record(self):
        entry, fp = self._entry()
        self.assertEqual(entry["tuned_build"], "b6112-abc")
        self.assertEqual(entry["tuned_fp"], tuner_cache.cache_key(fp))
        self.assertEqual(entry["build"], "b6112-abc")
        self.assertEqual(entry["schema_version"], tuner_cache.SCHEMA_VERSION)
        rec = tuner_cache.tuned_record(entry)
        self.assertEqual(rec["delta_pct"], 7.5)
        self.assertTrue(rec["accepted"])
        self.assertEqual(rec["winner"], {"n_cpu_moe": 40})

    def test_not_tuned_is_not_stale(self):
        entry = {"tps": 30, "build": "b1"}
        self.assertEqual(tuner_cache.stale_reasons(entry, _fp()), [])

    def test_same_fingerprint_is_fresh(self):
        entry, fp = self._entry()
        self.assertEqual(tuner_cache.stale_reasons(entry, fp), [])

    def test_build_change_is_stale(self):
        entry, fp = self._entry()
        reasons = tuner_cache.stale_reasons(entry, dict(fp, build="b6113-def"))
        self.assertEqual(len(reasons), 1)
        self.assertIn("构建已变化", reasons[0])

    def test_manual_measurement_refreshing_top_level_does_not_hide_old_build(self):
        entry, fp = self._entry()
        entry = dict(entry, build="b6113-def")   # 手动测速刷新了顶层指纹
        reasons = tuner_cache.stale_reasons(entry, dict(fp, build="b6113-def"))
        self.assertTrue(reasons, "精调结果来自旧构建，顶层被刷新也要继续标过期")

    def test_model_hw_probe_changes_are_stale(self):
        entry, fp = self._entry()
        for key, label in (("model_fp", "模型文件"), ("hw_fp", "硬件"),
                           ("probes", "测速探针")):
            reasons = tuner_cache.stale_reasons(entry, dict(fp, **{key: "changed"}))
            self.assertTrue(any(label in r for r in reasons), (key, reasons))


class EnvTest(unittest.TestCase):
    def test_llama_arg_vars_are_removed(self):
        env = {"PATH": "x", "LLAMA_ARG_UBATCH": "1024",
               "llama_arg_ctx_size": "8", "LLAMA_ARGNOPE": "keep", "HOME": "h"}
        cleaned = tuner_cache.env_without_llama_args(env)
        self.assertNotIn("LLAMA_ARG_UBATCH", cleaned)
        self.assertNotIn("llama_arg_ctx_size", cleaned)
        self.assertEqual(cleaned["LLAMA_ARGNOPE"], "keep")
        self.assertEqual(cleaned["PATH"], "x")


if __name__ == "__main__":
    unittest.main()
