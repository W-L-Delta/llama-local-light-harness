# -*- coding: utf-8 -*-
"""一键调参/控制台上下文：原生上限、动态档位、手动细调与超限提示守卫。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from _gguf import build, kv_str, kv_u32  # noqa: E402
import models  # noqa: E402
from core import tuning  # noqa: E402

UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
REC = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")
HELPER = (ROOT / "panel" / "assets" / "ui" / "recommend-ctx.js").read_text(encoding="utf-8")
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
APPLY = (ROOT / "panel" / "assets" / "ui" / "actions-apply.js").read_text(encoding="utf-8")
I18N = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")


def _answers(**over):
    ans = {"purposes": ["chat"], "quality": 60, "ctx_per": 32768, "sessions": 1,
           "offload": True, "vision": False, "web": False}
    ans.update(over)
    return tuning._rec_answers(ans, {"ctx_train": 131072})


class RecommendContextRangeTest(unittest.TestCase):
    def test_over_native_is_not_clamped_and_max_is_1m(self):
        out = _answers(ctx_per=204800)
        self.assertEqual(out[4], 204800)
        self.assertEqual(out[10], 204800)
        out = _answers(ctx_per=2000000)
        self.assertEqual(out[4], 1048576)
        out = _answers(ctx_per=100)
        self.assertEqual(out[4], 512)

    def test_parallel_slots_use_per_session_native_limit(self):
        out = _answers(ctx_per=131072, sessions=2)
        self.assertEqual((out[4], out[5], out[10]), (131072, 2, 262144))

    def test_build_models_exposes_gguf_ctx_train(self):
        tmp = Path(tempfile.mkdtemp(prefix="ctx-train-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        p = tmp / "m.gguf"
        p.write_bytes(build([("blk.0.attn_q.weight", [8, 8], 1)], [
            kv_str("general.architecture", "qwen3"),
            kv_u32("qwen3.block_count", 8),
            kv_u32("qwen3.context_length", 204800),
        ]))
        info = models.build_models({"model": {"model": str(p)}, "gpu": {}})["base"]
        self.assertEqual(info["ctx_train"], 204800)


class RecommendContextUiTest(unittest.TestCase):
    def test_helper_loads_before_recommend_and_tiers_follow_native(self):
        self.assertIn('<script src="/ui-assets/ui/recommend-ctx.js"></script>', UI)
        self.assertLess(UI.index("/ui-assets/ui/recommend-ctx.js"),
                        UI.index("/ui-assets/ui/recommend.js"))
        for needle in ("function tiers(native)", "STEPS.filter((v) => v < n)",
                       'out.push(n)', "m.ctx_train", "TLRecCtx.chipsHtml(m.ctx_train)"):
            self.assertTrue(needle in HELPER or needle in REC, needle)

    def test_tuning_ctx_is_manual_like_console_and_warns_over_native(self):
        self.assertIn('id="recCtx" min="512" max="1048576" step="1024"', REC)
        self.assertIn('id="recCtxWarn"', REC)
        self.assertIn("TLRecCtx.syncWarning", REC)
        self.assertIn("TLRecCtx.over(perCtx, native)", REC)
        self.assertIn("仍要写入这张卡吗？", REC)
        self.assertIn("TLRecCtx", REC)

    def test_console_has_nonblocking_warning_but_keeps_controls(self):
        self.assertIn('id="ctxMaxHint"', UI)
        self.assertIn('id="ctx" min="512" max="1048576"', UI)
        self.assertIn('data-ctx="8192"', UI)
        self.assertIn("ctxMaxHint", FORM)
        self.assertIn("ctx_train", FORM)
        self.assertIn("nativeCtx", APPLY)
        self.assertIn("perCtx", APPLY)
        self.assertIn("每会话上下文 {ctx} 超过模型原生上下文 {native}", I18N)


if __name__ == "__main__":
    unittest.main()
