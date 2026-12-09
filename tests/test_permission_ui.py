# -*- coding: utf-8 -*-
"""工具权限：本机上限（全局）+ 自定义草稿 + 主题化下拉（2026-12-05 用户反馈）。

用户现象：卡上限设成「可执行」、信任调成「宽松」，会话里仍然选不到「完全」——
根因是 `[tools] ceiling` 的本机上限（示例配置默认 write）在卡上限之外又收了一层，
控制台却没有任何地方能改它，报错还只怪「这张卡上限」。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402

UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
TRUST = (ROOT / "panel" / "assets" / "ui" / "trust.js").read_text(encoding="utf-8")
DROPDOWN = (ROOT / "panel" / "assets" / "ui" / "dropdown.js").read_text(encoding="utf-8")
CSS = (ROOT / "panel" / "assets" / "ui.css").read_text(encoding="utf-8")
POLICY = (ROOT / "web" / "assets" / "chat" / "tools-policy.js").read_text(encoding="utf-8")


class ToolCeilingTest(unittest.TestCase):
    def _apply(self, payload):
        with mock.patch.object(ctl, "update_conf") as upd, \
             mock.patch.object(ctl, "tools_state", return_value={"ceiling": "full"}):
            out = ctl.apply_tool_config(payload)
        return out, upd

    def test_ceiling_only(self):
        out, upd = self._apply({"ceiling": "full"})
        self.assertEqual(upd.call_args[0][0], {"tools": {"ceiling": "full"}})
        self.assertEqual(out["ceiling"], "full")

    def test_level_and_ceiling(self):
        _out, upd = self._apply({"level": "read", "ceiling": "write"})
        self.assertEqual(upd.call_args[0][0], {"tools": {"level": "read", "ceiling": "write"}})

    def test_bad_ceiling_rejected(self):
        with mock.patch.object(ctl, "update_conf"):
            with self.assertRaises(ValueError):
                ctl.apply_tool_config({"ceiling": "root"})

    def test_empty_rejected(self):
        with mock.patch.object(ctl, "update_conf"):
            with self.assertRaises(ValueError):
                ctl.apply_tool_config({})


class ConsolePermissionUiTest(unittest.TestCase):
    def test_global_ceiling_control_exists(self):
        self.assertIn('id="trustGlobalCeiling"', UI)
        self.assertIn("本机上限（全局）", UI)

    def test_custom_draft_survives_poll(self):
        # 点「自定义」后轮询重绘不能把胶囊弹回服务端旧值
        self.assertIn("trustDraft", TRUST)
        self.assertIn("trustDraft.role !== state.selected", TRUST)

    def test_themed_dropdown_loaded(self):
        self.assertIn("dropdown.js", UI)
        self.assertIn("TLSelect.enhance", TRUST)
        self.assertIn("MutationObserver", DROPDOWN)
        self.assertIn("enhanceAll", DROPDOWN)
        self.assertIn("placeMenu", DROPDOWN)
        self.assertIn(".tlsel-menu { display: none; position: fixed", CSS)

    def test_chat_refreshes_tools_on_focus(self):
        # 控制台改了本机上限，切回聊天页要自动重新读 /api/tools，而不是等刷新页面
        init = (ROOT / "web" / "assets" / "chat" / "init.js").read_text(encoding="utf-8")
        # 合并后只保留一个 focus 监听，且面板默认值/工具列表都在 refreshPeripheral 里刷
        self.assertEqual(init.count('addEventListener("focus"'), 1)
        self.assertIn("function refreshPeripheral()", init)
        self.assertIn("loadPanelDefaults();", init)
        self.assertIn("loadTools();", init)

    def test_chat_blames_the_real_ceiling(self):
        self.assertIn("本机上限：{perm}", POLICY)
        i18n = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")
        self.assertIn("本机上限：{perm}", i18n)


if __name__ == "__main__":
    unittest.main()
