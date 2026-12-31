# -*- coding: utf-8 -*-
"""测速口径回归：记录实际测试深度、旧记录不冒充实测 ctx、last_eval 带时间、气泡只显示 completion。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import proc_server, tuning  # noqa: E402


class LastEvalTimeTest(unittest.TestCase):
    def test_last_eval_reports_log_mtime(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            log = tmp / "llama-server.err.log"
            log.write_text(
                "prompt eval time = 1000.00 ms /   50 tokens ( 20.00 ms per token,   50.00 tokens per second)\n"
                "eval time = 1000.00 ms /   41 tokens ( 24.39 ms per token,   41.00 tokens per second)\n",
                encoding="utf-8")
            os.utime(log, (1700000000, 1700000000))
            with mock.patch.object(proc_server, "LOGS", tmp):
                out = proc_server.last_eval()
            self.assertIsNotNone(out)
            self.assertEqual(out["tps"], 41.0)
            self.assertEqual(out["tokens"], 41)
            self.assertEqual(out["prompt_tps"], 50.0)
            self.assertEqual(out["prompt_tokens"], 50)
            self.assertEqual(out["at"], 1700000000 * 1000)

    def test_missing_log_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(proc_server, "LOGS", Path(d)):
                self.assertIsNone(proc_server.last_eval())


class RecSpeedSourceTest(unittest.TestCase):
    def _src(self, bench, ctx=32768, info=None, hw=None, *, layers=0, ngl=0, nmoe=0,
             weights_mb=0, experts=0, experts_used=0, quant="", shared_experts=0,
             ctk="", ctv=""):
        hw = hw or {"gpu_name": "RTX 5060 Laptop", "ram_bw_gbs": 50.0}
        with mock.patch.object(tuning, "load_bench", return_value={"base": bench}):
            tps, src = tuning._rec_speed(
                "base", info or {}, quant, weights_mb, experts, experts_used,
                hw, ngl, layers, nmoe, ctx, shared_experts=shared_experts,
                ctk=ctk, ctv=ctv)
        return tps, src

    def test_new_record_reports_measured_depth_not_server_max_ctx(self):
        tps, src = self._src({"tps": 41.7, "tested_depth": 20, "max_ctx": 32768, "ctx": 20})
        self.assertEqual(tps, 41.7)
        self.assertIn("约 20 tokens", src)
        self.assertIn("32768", src)
        self.assertIn("未实测", src)
        self.assertNotIn("实测（ctx 32768）", src)
        self.assertIn("未记录 KV 配置", src)

    def test_short_depth_does_not_claim_ctx_32768_measured(self):
        tps, src = self._src({"tps": 41.7, "tested_depth": 68, "max_ctx": 32768})
        self.assertIn("约 68 tokens", src)
        self.assertNotIn("实测（ctx 32768）", src)

    def test_legacy_record_marked_unknown_length(self):
        tps, src = self._src({"tps": 43.7, "ctx": 32768})
        self.assertEqual(tps, 43.7)
        self.assertIn("旧实测", src)
        self.assertIn("长度未知", src)
        self.assertNotIn("32768", src)
        self.assertIn("未记录 KV 配置", src)

    def test_matching_kv_record_is_used(self):
        bench = {"tps": 51.0, "tested_depth": 1000, "ctk": "q8_0", "ctv": "q4_0"}
        info = {"ctk": "q8_0", "ctv": "q4_0"}
        tps, src = self._src(bench, ctx=1000, info=info)
        self.assertEqual(tps, 51.0)
        self.assertIn("约 1000 tokens", src)
        self.assertNotIn("不一致", src)
        self.assertNotIn("未记录 KV", src)

    def test_mismatched_kv_record_is_ignored_and_falls_back_to_bandwidth(self):
        bench = {"tps": 30.2, "tested_depth": 1000, "ctk": "q8_0", "ctv": "q4_0"}
        info = {"ctk": "q8_0", "ctv": "q8_0"}
        tps, src = self._src(bench, ctx=1000, info=info)
        self.assertNotEqual(tps, 30.2)
        self.assertIn("不一致，已忽略", src)
        self.assertIn("KV", src)
        self.assertNotIn("约 1000 tokens", src)

    def test_mismatch_only_on_one_side_is_enough(self):
        bench = {"tps": 30.2, "tested_depth": 1000, "ctk": "q4_0", "ctv": "q8_0"}
        info = {"ctk": "q8_0", "ctv": "q8_0"}
        tps, src = self._src(bench, ctx=1000, info=info)
        self.assertNotEqual(tps, 30.2)
        self.assertIn("q4_0/q8_0", src)
        self.assertIn("q8_0/q8_0", src)

    def test_bench_from_other_ngl_is_ignored(self):
        """GLM 旧实测 ngl=13（14.0）不能冒充 ngl=47 + n-cpu-moe 43 的预期速度。"""
        bench = {"tps": 14.0, "tested_depth": 74, "ctk": "q8_0", "ctv": "q8_0", "ngl": 13}
        info = {"ctk": "q8_0", "ctv": "q8_0",
                "label": "GLM-4.7-Flash Q4_K_M", "file": "GLM-4.7-Flash.gguf"}
        tps, src = self._src(bench, ctx=131072, info=info, layers=47, ngl=47, nmoe=43,
                             weights_mb=17293, experts=64, experts_used=4,
                             shared_experts=1, quant="Q4_K_M")
        self.assertNotEqual(tps, 14.0)
        self.assertIn("ngl 13", src)
        self.assertIn("47", src)
        self.assertIn("不一致，已忽略", src)
        self.assertIn("专家下 CPU", src)
        self.assertGreaterEqual(tps, 15.0)
        self.assertLessEqual(tps, 19.0)

    def test_bench_with_same_ngl_and_expert_offload_is_used(self):
        bench = {"tps": 17.5, "tested_depth": 74, "ctk": "q8_0", "ctv": "q8_0",
                 "ngl": 47, "cpu_moe": False, "n_cpu_moe": 43}
        info = {"ctk": "q8_0", "ctv": "q8_0"}
        tps, src = self._src(bench, ctx=131072, info=info, layers=47, ngl=47, nmoe=43)
        self.assertEqual(tps, 17.5)
        self.assertNotIn("不一致", src)
        self.assertIn("约 74 tokens", src)

    def test_bench_with_other_expert_offload_is_ignored(self):
        # cpu_moe=true（专家全在内存）的实测不能拿来当 --n-cpu-moe 43 的预期
        bench = {"tps": 10.0, "tested_depth": 74, "ctk": "q8_0", "ctv": "q8_0",
                 "ngl": 47, "cpu_moe": True, "n_cpu_moe": 0}
        info = {"ctk": "q8_0", "ctv": "q8_0"}
        tps, src = self._src(bench, ctx=131072, info=info, layers=47, ngl=47, nmoe=43)
        self.assertNotEqual(tps, 10.0)
        self.assertIn("专家卸载", src)
        self.assertIn("不一致，已忽略", src)

    def test_legacy_bench_without_ngl_or_offload_fields_is_still_used(self):
        bench = {"tps": 43.7, "tested_depth": 68, "ctk": "q8_0", "ctv": "q8_0"}
        info = {"ctk": "q8_0", "ctv": "q8_0"}
        tps, src = self._src(bench, ctx=32768, info=info, layers=47, ngl=47, nmoe=43)
        self.assertEqual(tps, 43.7)
        self.assertIn("约 68 tokens", src)
        self.assertNotIn("ngl", src)

    def test_bench_kv_is_checked_against_proposed_kv(self):
        """比较对象应是建议配置的 KV，而不是卡上现值。"""
        bench = {"tps": 30.2, "tested_depth": 1000, "ctk": "q8_0", "ctv": "q8_0", "ngl": 47,
                 "cpu_moe": False, "n_cpu_moe": 43}
        info = {"ctk": "q8_0", "ctv": "q4_0"}
        tps, src = self._src(bench, ctx=131072, info=info, layers=47, ngl=47, nmoe=43,
                             ctk="q4_0", ctv="q4_0")
        self.assertNotEqual(tps, 30.2)
        self.assertIn("q8_0/q8_0", src)
        self.assertIn("q4_0/q4_0", src)
        self.assertIn("不一致，已忽略", src)


class DisplayCopyTest(unittest.TestCase):
    def test_bubble_badge_uses_completion_tokens_only(self):
        js = (ROOT / "web" / "assets" / "chat" / "render-meta.js").read_text(encoding="utf-8")
        self.assertIn("const tok = cTok > 0 ? cTok : totalTok;", js)
        self.assertIn("⚡ 为 completion tokens（{c}）；prompt {p} 另计", js)
        i18n = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")
        self.assertIn('"⚡ 为 completion tokens（{c}）；prompt {p} 另计"', i18n)

    def test_tuning_advice_uses_test_depth_not_max_ctx(self):
        # 2026-12-22 两栏改版删除了左侧「调参参考」卡：旧 TIP_TEXT 长句不再渲染（FE-08 已清死数据），
        # 后端仍按实测深度（不是 server max ctx）生成 bench 提示项。
        status = (ROOT / "panel" / "assets" / "ui" / "render-status.js").read_text(encoding="utf-8")
        self.assertNotIn("记录于 ctx", status)
        self.assertNotIn("实测深度约 {depth} tokens", status, "调参参考死文案应已随卡删除")
        self.assertIn('item("bench", "info", {"tps": round(float(bench["tps"]), 1),\n'
                      '                                    "depth": int(depth) if depth else "—"})',
                      (ROOT / "panel" / "core" / "tuning_reference.py").read_text(encoding="utf-8"))

    def test_console_labels_explain_decode_and_log_scope(self):
        ui = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
        self.assertIn('data-i18n="解码 ms"', ui)
        self.assertIn('data-i18n="最近日志速度"', ui)
        self.assertIn('data-i18n-title="3 次采样取中位，短文本解码抽检；不代表长上下文速度"', ui)
        self.assertNotIn("上次生成速度", ui)
        self.assertNotIn("总耗时 ms", ui)


if __name__ == "__main__":
    unittest.main()
