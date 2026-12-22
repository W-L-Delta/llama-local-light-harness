# -*- coding: utf-8 -*-
"""控制台 GPU 层数右侧的「最大有效 ngl」提示。

提示取模型真实层数（GGUF block_count），并说明 ngl 超过它不再有额外效果；
读不到 GGUF 头时显示「层数未知」，不假装有一个层数。
"""
import sys
import tempfile
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_css, console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_css, console_en

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from _gguf import build, kv_str, kv_u32  # noqa: E402
import models  # noqa: E402

UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
EN = console_en()


class NglMaxHintDataTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ngl-max-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"

    def _info(self, path):
        values = {"model": {"model": str(path)}}
        return models.build_models(values)["base"]

    def test_card_exposes_gguf_layer_count(self):
        self.model.write_bytes(build([], [
            kv_str("general.architecture", "gemma4"),
            kv_u32("gemma4.block_count", 48),
        ]))
        info = self._info(self.model)
        self.assertEqual(info["layers"], 48)

    def test_layer_count_follows_the_gguf_header(self):
        self.model.write_bytes(build([], [
            kv_str("general.architecture", "qwen3"),
            kv_u32("qwen3.block_count", 30),
        ]))
        self.assertEqual(self._info(self.model)["layers"], 30)

    def test_missing_file_reports_zero_layers(self):
        info = self._info(self.tmp / "missing.gguf")
        self.assertEqual(info["layers"], 0)

    def test_non_gguf_reports_zero_layers(self):
        self.model.write_bytes(b"not a gguf")
        self.assertEqual(self._info(self.model)["layers"], 0)


class NglMaxHintUiTest(unittest.TestCase):
    def test_hint_sits_in_the_same_ngl_cell_as_the_controls(self):
        self.assertIn('id="nglMaxHint"', UI)
        block = UI.split('id="nglRange"', 1)[1].split('id="ctx"', 1)[0]
        self.assertIn('data-ngl="99"', block)
        self.assertIn('id="nglMaxHint"', block)
        self.assertIn('class="hint"', block)
        css = console_css()
        self.assertIn("#nglMaxHint", css, "ngl 提示在新参数格内用 CSS 占整行")
        self.assertIn("flex-basis: 100%", css)

    def test_form_uses_model_layer_count(self):
        self.assertIn('$("#nglMaxHint")', FORM)
        self.assertIn("Number(m.layers)", FORM)
        key = "本模型最大有效 ngl：{n} 层（≥{n} 即全部上卡）"
        self.assertIn(key, FORM)
        self.assertIn('"%s"' % key, EN)
        self.assertIn('"层数未知（读不到 GGUF 头）"', EN)
        self.assertIn("层数未知（读不到 GGUF 头）", FORM)


if __name__ == "__main__":
    unittest.main()
