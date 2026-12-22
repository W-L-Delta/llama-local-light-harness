# -*- coding: utf-8 -*-
"""CEN-05：候选 conf 改写/写盘与溢出（buffer / spill）判定。"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuner  # noqa: E402


class ConfRewriteTest(unittest.TestCase):
    SAMPLE = ("\ufeff[models]\nactive = base\n\n[gpu]\nn_gpu_layers = 20\n"
              "ctx_size = 8192\n\n[extra]\nargs = --no-warmup\n")

    def test_update_existing_and_insert_missing(self):
        text = self.SAMPLE.lstrip("\ufeff")
        out = tuner.rewrite_conf_text(text, {"gpu": {
            "n_gpu_layers": "30", "moe_cache_mib": "6000",
            "ubatch_size": "1024", "moe_cache_cpu_share": "0.5"}})
        self.assertIn("n_gpu_layers = 30", out)
        self.assertIn("ctx_size = 8192", out)
        self.assertIn("moe_cache_mib = 6000", out)
        self.assertIn("ubatch_size = 1024", out)
        self.assertIn("moe_cache_cpu_share = 0.5", out)
        self.assertEqual(out.count("[gpu]"), 1)
        self.assertNotIn("[gpu]\n[gpu]", out)

    def test_missing_section_is_appended(self):
        out = tuner.rewrite_conf_text(self.SAMPLE.lstrip("\ufeff"),
                                      {"qwen4": {"moe_cache_mib": "256"}})
        self.assertIn("[qwen4]\nmoe_cache_mib = 256", out)

    def test_crlf_preserved(self):
        out = tuner.rewrite_conf_text(self.SAMPLE.lstrip("\ufeff").replace("\n", "\r\n"),
                                      {"gpu": {"n_gpu_layers": "5"}})
        self.assertIn("\r\n", out)
        self.assertIn("n_gpu_layers = 5", out)

    def test_write_candidate_conf_keeps_bom_and_does_not_touch_source(self):
        tmp = Path(tempfile.mkdtemp(prefix="tuner-conf-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        src = tmp / "live.ini"
        src.write_text(self.SAMPLE, encoding="utf-8")
        before = src.read_bytes()
        dst = tmp / "cand.ini"
        tuner.write_candidate_conf(dst, src, "base", {
            "cpu_moe": False, "n_cpu_moe": "24", "moe_cache_mib": "768",
            "moe_cache_cpu_share": "0.5", "ubatch_size": "1024"})
        self.assertTrue(dst.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertEqual(src.read_bytes(), before, "候选 conf 不能改正式配置")
        text = dst.read_text(encoding="utf-8-sig")
        self.assertIn("n_cpu_moe = 24", text)
        self.assertIn("moe_cache_mib = 768", text)
        self.assertIn("ubatch_size = 1024", text)
        self.assertIn("cpu_moe = false", text)
        self.assertIn("moe_cache_cpu_share = 0.5", text)

    def test_params_conf_updates_use_card_section(self):
        self.assertEqual(list(tuner._params_conf_updates("base", {})), ["gpu"])
        self.assertEqual(list(tuner._params_conf_updates("qwen4", {})), ["qwen4"])

    def test_search_flags_in_extra_detected(self):
        values = {"gpu": {"extra_args": "--threads 8 --n-cpu-moe 7"},
                  "extra": {"args": ""}}
        self.assertEqual(tuner._search_flags_in_extra(values, "base"), ["--n-cpu-moe"])
        values2 = {"gpu": {"extra_args": ""}, "extra": {"args": "--moe-cache-mib=1000 -ub 512"}}
        self.assertEqual(set(tuner._search_flags_in_extra(values2, "base")),
                         {"--moe-cache-mib", "-ub"})
        values3 = {"gpu": {"extra_args": "--threads 8 --mlock"}}
        self.assertEqual(tuner._search_flags_in_extra(values3, "base"), [])


class OverflowTest(unittest.TestCase):
    def test_parse_buffer_sums_all_lines(self):
        log_text = ("llama_kv_cache:      CUDA0 KV buffer size =  11.25 MiB\n"
                    "sched_reserve:      CUDA0 compute buffer size = 288.28 MiB\n"
                    "sched_reserve:  CUDA_Host compute buffer size =  30.34 MiB\n")
        self.assertAlmostEqual(tuner.parse_buffer_mb(log_text), 329.87, places=2)
        self.assertEqual(tuner.parse_buffer_mb(""), 0.0)

    def test_spill_by_keyword(self):
        d = tuner.spill_detected("CUDA error: out of memory", 5000, 1000)
        self.assertTrue(d["overflow"])

    def test_spill_by_buffers_plus_weights(self):
        log_text = "sched_reserve: CUDA0 compute buffer size = 4000.00 MiB\n"
        d = tuner.spill_detected(log_text, 5000, 2000)
        self.assertTrue(d["overflow"], d)
        d2 = tuner.spill_detected(log_text, 8000, 2000)
        self.assertFalse(d2["overflow"], d2)

    def test_no_buffer_lines_is_not_failure(self):
        d = tuner.spill_detected("started ok", 5000, 1000)
        self.assertFalse(d["overflow"])
        self.assertIn("跳过", d["reason"])

if __name__ == "__main__":
    unittest.main()
