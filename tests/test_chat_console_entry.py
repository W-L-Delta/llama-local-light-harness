# -*- coding: utf-8 -*-
"""守卫：纯浏览器里必须有「控制台」入口，且只在没有原生外壳时出现。

背景（2026-12）：控制台入口原来只在外壳（Windows 工具栏 / GTK 外壳标签）里。
用浏览器直接打开 `8090/chat` 时，没有任何入口去看模型、参数、服务状态。
现在设置弹窗里放一个，并用 `inNativeShell()` 在原生壳里隐藏，避免和外壳自带的
工具栏重复。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"


def read(name):
    return (CHAT / name).read_text(encoding="utf-8")


class ConsoleEntryTest(unittest.TestCase):
    def test_settings_dialog_has_console_entry(self):
        text = read("settings-markup.js")
        self.assertIn('id="sConsoleRow"', text, "设置弹窗里没有控制台入口")
        self.assertIn('id="sOpenConsole"', text, "控制台入口缺少按钮")
        row = re.search(r'<div class="fld" id="sConsoleRow"[^>]*>', text)
        self.assertIsNotNone(row, "sConsoleRow 不是 .fld 结构")
        self.assertIn("hidden", row.group(0), "入口应默认隐藏，再按环境打开（避免闪一下）")

    def test_visibility_uses_the_shared_detection(self):
        text = read("events-settings.js")
        self.assertIn("inNativeShell(", text, "应该复用 inNativeShell，不要另写一套壳探测")
        self.assertRegex(text, r"row\.hidden\s*=\s*inNativeShell\(",
                         "入口显隐必须由 inNativeShell 决定")

    def test_open_button_calls_open_console(self):
        text = read("events-settings.js")
        self.assertRegex(text, r'\$\("sOpenConsole"\)\.onclick\s*=\s*\(\)\s*=>\s*openConsole\(\)',
                         "按钮没有接 openConsole（外壳内切标签 / 浏览器里开新标签）")

    def test_detection_helper_is_pure_and_exported(self):
        pure = read("pure.js")
        self.assertIn("function inNativeShell(", pure, "检测函数应在 pure.js，便于 node 单测")
        self.assertIn("window.inNativeShell = inNativeShell;", pure, "inNativeShell 没有导出")

    def test_hidden_attribute_is_not_overridden(self):
        css = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
        self.assertIn(".fld[hidden]{display:none}", css,
                      "缺这条规则时，别的 display 规则会把 hidden 盖掉，入口会一直显示")


if __name__ == "__main__":
    unittest.main()
