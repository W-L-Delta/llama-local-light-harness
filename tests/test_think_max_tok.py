# -*- coding: utf-8 -*-
"""W2-11：think_max_tok 到 --reasoning-budget 的双端映射（静态守卫，跑不了真启动器）。"""
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "scripts" / "start-llama.ps1"
SH = ROOT / "scripts" / "start-llama.sh"
CONF = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8-sig")
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
ACT = actions_source()


class LauncherMappingTest(unittest.TestCase):
    def test_both_launchers_read_the_field(self):
        ps1 = PS1.read_text(encoding="utf-8-sig")
        self.assertIn("think_max_tok", ps1)
        self.assertIn("--reasoning-budget", ps1)
        if SH.exists():   # main 分支上没有这个文件
            sh = SH.read_text(encoding="utf-8")
            self.assertIn("think_max_tok", sh)
            self.assertIn("--reasoning-budget", sh)

    def test_flag_only_when_limited(self):
        # 默认不限是 llama.cpp 自己的默认值，不传 flag 才能兼容不认识它的旧 bin
        ps1 = PS1.read_text(encoding="utf-8-sig")
        self.assertIn("if ($thinkMax -gt 0) { $argList.Add('--reasoning-budget')", ps1)
        self.assertNotIn("else { -1 }", ps1)
        if SH.exists():
            sh = SH.read_text(encoding="utf-8")
            # B-01：卡段读取 + 仅 base 卡回落旧式 [model] think_max_tok（自建卡不回落）
            self.assertIn('gv "$section" think_max_tok', sh)
            self.assertIn('gv model think_max_tok', sh)
            self.assertIn('[ "$think_max" -gt 0 ] && ARGS+=(--reasoning-budget "$think_max")', sh)
            self.assertNotIn("ARGS+=(--reasoning-budget -1)", sh)

    def test_example_conf_does_not_duplicate_the_flag(self):
        self.assertNotIn("--reasoning-budget", CONF)


class ConsoleInputTest(unittest.TestCase):
    def test_input_exists_and_is_saved(self):
        self.assertIn('id="sThinkMax"', UI)
        self.assertIn("think_max_tok", ACT)

    def test_has_its_own_save_button_and_restart_hint(self):
        # 启动参数：不能和 max_tokens 共用「无需重启」的提示（审计 W2-11）
        self.assertIn('id="sThinkMaxSave"', UI)
        self.assertIn("应用并重启模型后生效", ACT)

    def test_max_tokens_editor_is_no_longer_in_console(self):
        # max_tokens 的编辑入口已移到聊天输入区；控制台只保留自己的 think_max_tok 保存。
        self.assertNotIn("sMaxTok", UI)
        self.assertNotIn("max_tokens: n", ACT)
        self.assertIn("JSON.stringify({ model: state.selected, think_max_tok: t })", ACT)
        cs = (ROOT / "web" / "assets" / "chat" / "settings.js").read_text(encoding="utf-8")
        self.assertIn('apiPost("/api/model/request-params", { model: entry.role, max_tokens: n })', cs)


if __name__ == "__main__":
    unittest.main()
