# -*- coding: utf-8 -*-
"""新增采样/启动参数：清单、两端 flag、UI、回填、收集必须保持一致。"""
import sys
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from modelcards import SAMPLING_KEYS  # noqa: E402
import param_meta  # noqa: E402

NEW = [("seed", "--seed"), ("typical_p", "--typical"), ("n_predict", "--n-predict"),
       ("xtc_probability", "--xtc-probability"), ("xtc_threshold", "--xtc-threshold"),
       ("mirostat", "--mirostat"), ("mirostat_tau", "--mirostat-tau"),
       ("mirostat_eta", "--mirostat-eta"), ("dry_base", "--dry-base"),
       ("dry_allowed_length", "--dry-allowed-length"),
       ("dry_penalty_last_n", "--dry-penalty-last-n")]
PS1 = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")
SH = ROOT / "scripts" / "start-llama.sh"
SH_TXT = SH.read_text(encoding="utf-8") if SH.exists() else ""
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
ACT = actions_source()
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
I18N_EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")
CSS = (ROOT / "panel" / "assets" / "ui.css").read_text(encoding="utf-8")


class SamplingKeysTest(unittest.TestCase):
    def test_keys_are_in_the_single_list(self):
        for key, _ in NEW:
            self.assertIn(key, SAMPLING_KEYS, key)

    def test_all_are_restart_parameters(self):
        for key, _ in NEW:
            self.assertEqual(param_meta.applies_of(key), param_meta.RESTART, key)

    def test_both_launchers_have_the_flags(self):
        for key, flag in NEW:
            self.assertIn("'%s'" % key, PS1, key)
            self.assertIn("'%s'" % flag, PS1, flag)
            if SH.exists():
                self.assertIn("%s %s" % (key, flag), SH_TXT, key)

    def test_flag_order_matches(self):
        # parity 测试比的是 argv；这里再保证两端声明顺序一致，减少踩坑。
        # 注意：main 分支按设计没有 scripts/start-llama.sh（7 个 Linux-only 文件之一），
        # 此时没有「两端」可比，跳过而不是断言 [] == 11 个 flag。
        if not SH.exists():
            self.skipTest("main 分支没有 scripts/start-llama.sh，无法比较两端顺序")
        wanted = [flag for _, flag in NEW]
        ps_flags = [line.split("flag = '")[1].rstrip("' },\r\n")
                    for line in PS1.splitlines() if "flag = '" in line]
        ps_new = [f for f in ps_flags if f in wanted]
        sh_new = [line.split()[1] for line in SH_TXT.splitlines()
                  if line.split() and line.split()[0] in [k for k, _ in NEW]]
        self.assertEqual(ps_new, sh_new, "两端新增参数顺序必须一致")


class SamplingUiTest(unittest.TestCase):
    def test_controls_exist(self):
        for el in ("sSeed", "sTypical", "sNPredict", "sXtcP", "sXtcT",
                   "sMirostat", "sMirostatTau", "sMirostatEta",
                   "sDryBase", "sDryAllowed", "sDryLastN"):
            self.assertIn('id="%s"' % el, UI, el)

    def test_advanced_is_collapsed_by_default(self):
        self.assertIn('<details class="advanced"', UI)
        self.assertIn("高级采样", UI)
        # 和「采样参数」一样用粗体标题（用户要求）
        self.assertIn('<b data-i18n="高级采样">高级采样</b>', UI)
        self.assertIn('"高级采样": "Advanced sampling"', I18N_EN)

    def test_number_values_are_uniformly_black(self):
        # 用户反馈：ClearType 彩边让部分数字发红；独立图层关掉 LCD 文字后统一黑色
        self.assertIn("input[type=\"number\"] { width: 92px; font-family: var(--mono); transform: translateZ(0);", CSS)

    def test_numeric_defaults_use_the_same_color_as_values(self):
        # 同一列里 1.75/64 是 placeholder（灰）、0.0 是值（白/黑），用户要求数字统一颜色
        for el in ("sDryBase", "sDryAllowed", "sDryLastN", "sTypical",
                   "sXtcP", "sXtcT", "sMirostatTau", "sMirostatEta"):
            self.assertIn('class="ph-num" id="%s"' % el, UI, el)
        self.assertIn(
            'input[type="number"].ph-num::placeholder { color: var(--text); opacity: 1; }', CSS)

    def test_collected_and_refilled(self):
        for key, _ in NEW:
            self.assertIn("%s:" % key, ACT, key)
        for el in ("sSeed", "sMirostat", "sDryLastN"):
            self.assertIn('"%s"' % el, FORM, el)


if __name__ == "__main__":
    unittest.main()
