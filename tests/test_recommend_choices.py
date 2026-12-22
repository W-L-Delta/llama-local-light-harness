# -*- coding: utf-8 -*-
"""推荐询问页的 KV / 并发槽选项，以及「并发槽 > 1 时同模型多会话」的显示与准入。"""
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

from core import tuning  # noqa: E402

REC_JS = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")
FORM_JS = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
STATUS_JS = (ROOT / "panel" / "assets" / "ui" / "render-status.js").read_text(encoding="utf-8")
CONSOLE_EN = console_en()
CONSOLE_UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
CHAT_CORE = (ROOT / "web" / "assets" / "chat" / "core.js").read_text(encoding="utf-8")
CHAT_I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")

KV_TYPES = ("f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl")


class RecommendKvChoiceTest(unittest.TestCase):
    def _answers(self, **over):
        ans = {"purposes": ["chat"], "quality": 60, "ctx_per": 8192, "sessions": 1,
               "offload": True, "vision": False, "web": False}
        ans.update(over)
        return tuning._rec_answers(ans, {"ctx_train": 0})

    def test_auto_uses_symmetric_kv_only(self):
        # auto 的对称档：≥33 先用 q8_0/q8_0（中间档之后按预算退回 q4_0/q4_0），<33 用 q4_0/q4_0。
        out = self._answers(kv="auto")
        self.assertEqual((out[11], out[12]), ("q8_0", "q8_0"))
        out2 = self._answers(kv="auto", quality=80)
        self.assertEqual((out2[11], out2[12]), ("q8_0", "q8_0"))
        out3 = self._answers(kv="auto", quality=20)
        self.assertEqual((out3[11], out3[12]), ("q4_0", "q4_0"))
        self.assertEqual(self._answers(kv="auto", quality=32)[11:13], ("q4_0", "q4_0"))
        self.assertEqual(self._answers(kv="auto", quality=33)[11:13], ("q8_0", "q8_0"))
        # 旧的 q8_0/q4_0 混合中间档不再自动产出。
        self.assertEqual(self._answers(kv="auto", quality=60)[11:13], ("q8_0", "q8_0"))

    def test_explicit_kv_sets_both_k_and_v(self):
        for kv in KV_TYPES:
            out = self._answers(kv=kv, quality=20)
            self.assertEqual((out[11], out[12]), (kv, kv), kv)

    def test_invalid_or_missing_kv_falls_back_to_quality(self):
        self.assertEqual(self._answers(kv="nope")[11:13], ("q8_0", "q8_0"))
        self.assertEqual(self._answers(kv="")[11:13], ("q8_0", "q8_0"))
        ans = {"purposes": ["chat"], "quality": 60, "ctx_per": 8192}
        self.assertEqual(tuning._rec_answers(ans, {"ctx_train": 0})[11:13], ("q8_0", "q8_0"))

    def test_sessions_accepts_1_to_8(self):
        for n in range(1, 9):
            out = self._answers(sessions=n, ctx_per=8192)
            self.assertEqual(out[5], n)
            self.assertEqual(out[10], 8192 * n)
        self.assertEqual(self._answers(sessions=99)[5], 8)
        self.assertEqual(self._answers(sessions=0)[5], 1)


class RecommendKvBudgetFallbackTest(unittest.TestCase):
    """auto 中间质量档：q8_0/q8_0 全上卡装不下时，若 q4_0/q4_0 能全上卡就先用 q4_0/q4_0。"""

    META = {"layers": 10, "heads": 10, "heads_kv": 2, "embd": 1280,
            "key_len": 128, "value_len": 128, "ctx_train": 0}
    INFO = {"path": "", "size": 4000 * 1024 ** 2, "ngl": 10, "ctx": 32768,
            "ctk": "q8_0", "ctv": "q8_0", "label": "测试 dense", "file": "test.gguf",
            "quant": "Q4_K_M", "vision_ok": False, "max_tokens": 4096, "sampling": {}}
    HW = {"gpu_name": "RTX 5060", "vram_total_mb": 8151, "vram_used_mb": 0,
          "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
          "vram_free_mb": 4650, "ram_total_gb": 32, "ram_used_gb": 8,
          "ram_channels": 2, "ram_bw_gbs": 50.0, "cpu_threads": 16, "disk_free_gb": 100}
    ANSWERS = {"purposes": ["chat"], "quality": 60, "ctx_per": 32768, "sessions": 1,
               "offload": False, "vision": False, "web": False}

    def _recommend(self, vram_free_mb=4650, **ans_over):
        # 该 fixture 下 32K 全上卡：q8/q8 = 4000+170+512 = 4682 MiB；q4/q4 = 4000+90+512 = 4602 MiB。
        # 4650 MiB 时只有 q4/q4 能全上卡。
        cur = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
               "extra_args": ""}
        ans = dict(self.ANSWERS, **ans_over)
        with mock.patch.object(tuning, "parse_conf", return_value={"models": {"active": "base"}}), \
             mock.patch.object(tuning, "all_roles", return_value=["base"]), \
             mock.patch.object(tuning, "build_models", return_value={"base": self.INFO}), \
             mock.patch.object(tuning, "gguf_meta", return_value=self.META), \
             mock.patch.object(tuning, "card_settings", return_value=cur), \
             mock.patch.object(tuning, "hardware_snapshot",
                               return_value=dict(self.HW, vram_free_mb=vram_free_mb)), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.recommend_card({"model": "base", "answers": ans})

    def test_mid_quality_falls_back_to_q4_when_only_q4_fits_full_gpu(self):
        r = self._recommend(4650)
        p = r["proposed"]
        self.assertEqual((p["cache_type_k"], p["cache_type_v"]), ("q4_0", "q4_0"))
        self.assertEqual(p["ctx_size"], "32768")
        self.assertEqual(p["n_gpu_layers"], "10")
        self.assertTrue(r["budget"]["fits"])
        self.assertIn("自动改用 q4_0/q4_0", " ".join(r["notes"]))

    def test_mid_quality_keeps_q8_when_full_gpu_fits(self):
        r = self._recommend(5000)
        p = r["proposed"]
        self.assertEqual((p["cache_type_k"], p["cache_type_v"]), ("q8_0", "q8_0"))
        self.assertEqual(p["n_gpu_layers"], "10")
        self.assertNotIn("自动改用 q4_0/q4_0", " ".join(r["notes"]))
        # dense 全 GPU：实测 ub>=512 后无收益，一键推荐不写 ubatch_size（保持默认/现值）。
        self.assertNotIn("ubatch_size", p)

    def test_high_quality_keeps_q8_even_if_only_q4_would_fix_full(self):
        r = self._recommend(4650, quality=80)
        p = r["proposed"]
        self.assertEqual((p["cache_type_k"], p["cache_type_v"]), ("q8_0", "q8_0"))
        self.assertNotIn("自动改用 q4_0/q4_0", " ".join(r["notes"]))

    def test_explicit_kv_is_not_auto_downgraded(self):
        r = self._recommend(4650, kv="q8_0")
        p = r["proposed"]
        self.assertEqual((p["cache_type_k"], p["cache_type_v"]), ("q8_0", "q8_0"))
        self.assertNotIn("自动改用 q4_0/q4_0", " ".join(r["notes"]))

    def test_low_quality_uses_q4(self):
        p = self._recommend(4650, quality=20)["proposed"]
        self.assertEqual((p["cache_type_k"], p["cache_type_v"]), ("q4_0", "q4_0"))


class RecommendUiChoiceTest(unittest.TestCase):
    def test_kv_choices_cover_all_supported_types(self):
        self.assertIn('const REC_KV = ["auto", ...KV_TYPES];', REC_JS)
        self.assertIn('const KV_TYPES = ["f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"];',
                      REC_JS)
        self.assertIn("REC_KV.map", REC_JS)

    def test_sessions_choices_cover_1_to_8(self):
        self.assertIn("const REC_SESSIONS = [1, 2, 3, 4, 5, 6, 7, 8];", REC_JS)
        self.assertIn("REC_SESSIONS.map", REC_JS)
        self.assertIn("Math.min(8, Number(m.parallel) || 1)", REC_JS)

    def test_explicit_kv_reaches_backend_answers(self):
        self.assertIn("kv: $(\"#recKv\").value", REC_JS)
        self.assertIn('kv_choice in CACHE_TYPES', (ROOT / "panel" / "core" /
                                                  "tuning_recommend.py").read_text(encoding="utf-8"))


class ConsoleCtxPresetTest(unittest.TestCase):
    """控制台「上下文」快捷档：8k/16k/32k/64k/128k/256k/512k/1m。"""

    def test_chips_cover_up_to_1m_in_order(self):
        expected = [
            ('8192', '8k'), ('16384', '16k'), ('32768', '32k'), ('65536', '64k'),
            ('131072', '128k'), ('262144', '256k'), ('524288', '512k'),
            ('1048576', '1m'),
        ]
        pos = 0
        for value, label in expected:
            token = '<button data-ctx="%s">%s</button>' % (value, label)
            idx = CONSOLE_UI.find(token, pos)
            self.assertGreaterEqual(idx, 0, token)
            pos = idx + len(token)
        self.assertNotIn('data-ctx="163840"', CONSOLE_UI)
        self.assertNotIn('>160k<', CONSOLE_UI)

    def test_input_max_allows_1m(self):
        self.assertIn('id="ctx" min="512" max="1048576"', CONSOLE_UI)


class ParallelConsoleDisplayTest(unittest.TestCase):
    def test_status_fact_and_form_hint_exist(self):
        self.assertIn('id="fParallel"', CONSOLE_UI)
        self.assertIn('data-i18n="并发会话"', CONSOLE_UI)
        self.assertIn('id="parallelHint"', CONSOLE_UI)
        self.assertIn('$("#fParallel")', STATUS_JS)
        self.assertIn("liveCard.parallel", STATUS_JS)
        self.assertIn("loaded && loaded.n_ctx", STATUS_JS)
        self.assertIn("{n} 槽 · 每会话 {ctx}", STATUS_JS)
        self.assertIn("function updateParallelHint", FORM_JS)
        self.assertIn("fmtNum(per)", FORM_JS)
        self.assertIn('T("并发 {n} 槽：同一模型可同时在 {n} 个会话回答；每会话上下文 {ctx}"', FORM_JS)
        self.assertIn('T("单会话：同一模型同一时间只回答一个会话")', FORM_JS)

    def test_console_i18n_entries(self):
        for key in ("并发会话", "{n} 槽 · 每会话 {ctx}", "单会话", "按实例",
                    "同一模型可同时在 {n} 个会话中回答；每会话上下文 = 总上下文 / 并发槽",
                    "并发 {n} 槽：同一模型可同时在 {n} 个会话回答；每会话上下文 {ctx}",
                    "单会话：同一模型同一时间只回答一个会话"):
            self.assertIn('"%s"' % key, CONSOLE_EN, key)

    def test_chat_gate_knows_model_slots(self):
        self.assertIn("function modelParallel", CHAT_CORE)
        self.assertIn("function canStartTurn", CHAT_CORE)
        self.assertIn("hit && hit.parallel", CHAT_CORE)
        self.assertIn("sameBusy >= slots", CHAT_CORE)
        self.assertIn("window.modelParallel", CHAT_CORE)
        msg = "这个模型的并发槽已满（{n} 个会话正在回答）：请等一个会话结束，或到控制台把「并发槽」调大后再发。"
        self.assertIn(msg, CHAT_CORE)
        self.assertIn('"%s"' % msg, CHAT_I18N)


class ApplyNoteLifecycleWiringTest(unittest.TestCase):
    """截图里的「一键推荐已写入（未重启）…」必须随应用/重启成功或切卡清掉。"""

    def setUp(self):
        self.core = (ROOT / "panel" / "assets" / "ui" / "core.js").read_text(encoding="utf-8")
        self.apply = (ROOT / "panel" / "assets" / "ui" / "actions-apply.js").read_text(encoding="utf-8")
        self.pool = (ROOT / "panel" / "assets" / "ui" / "actions-pool.js").read_text(encoding="utf-8")

    def test_status_helpers_and_state(self):
        self.assertIn('applyNote: ""', self.core)
        self.assertIn("function setApplyNote", STATUS_JS)
        self.assertIn("function clearApplyNoteAfterJob", STATUS_JS)
        self.assertIn('new Set(["apply", "restart", "pool-apply", "pool-restart"])', STATUS_JS)
        self.assertIn("renderApplyNote();", STATUS_JS)
        self.assertIn('state.applyNote === "recommend"', STATUS_JS)

    def test_recommend_sets_pending_and_job_success_clears_it(self):
        self.assertIn('setApplyNote("recommend")', REC_JS)
        self.assertIn("clearApplyNoteAfterJob(job.kind, true)", self.apply)
        self.assertIn('setApplyNote("")', self.apply)
        # 切卡 / promote-base 改选中卡时清掉
        self.assertGreaterEqual(self.pool.count('setApplyNote("")'), 2)

    def test_js_runtime_test_exists(self):
        test = ROOT / "tests" / "js" / "console_apply_note.test.cjs"
        self.assertTrue(test.is_file())
        text = test.read_text(encoding="utf-8")
        self.assertIn("clearApplyNoteAfterJob", text)
        self.assertIn("一键推荐已写入（未重启）", text)


if __name__ == "__main__":
    unittest.main()
