# -*- coding: utf-8 -*-
"""工具权限：自定义草稿 + 主题化下拉；本机上限（[tools] ceiling）已删除。

2026-12-15 约定删除「本机上限（全局）」：现在会话只受所在模型卡的 tools_level 约束，
卡没写 tools_level 时回落默认工具权限 [tools] level。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_css
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_css

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
from _gguf import build  # noqa: E402
import models  # noqa: E402

UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
TRUST = (ROOT / "panel" / "assets" / "ui" / "trust.js").read_text(encoding="utf-8")
DROPDOWN = (ROOT / "panel" / "assets" / "ui" / "dropdown.js").read_text(encoding="utf-8")
CSS = console_css()
POLICY = (ROOT / "web" / "assets" / "chat" / "tools-policy.js").read_text(encoding="utf-8")
SESS = (ROOT / "panel" / "core" / "panelsess.py").read_text(encoding="utf-8")
CHAT_I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")


class ToolConfigTest(unittest.TestCase):
    def _apply(self, payload):
        with mock.patch.object(ctl, "update_conf") as upd, \
             mock.patch.object(ctl, "tools_state", return_value={"level": "read"}):
            out = ctl.apply_tool_config(payload)
        return out, upd

    def test_level_only(self):
        out, upd = self._apply({"level": "read"})
        self.assertEqual(upd.call_args[0][0], {"tools": {"level": "read"}})
        self.assertEqual(out["level"], "read")

    def test_ceiling_is_gone(self):
        with mock.patch.object(ctl, "update_conf") as upd:
            with self.assertRaises(ValueError) as ctx:
                ctl.apply_tool_config({"ceiling": "full"})
        self.assertIn("缺少要修改的项", str(ctx.exception))
        upd.assert_not_called()
        self.assertNotIn('"ceiling"', SESS)

    def test_empty_rejected(self):
        with mock.patch.object(ctl, "update_conf"):
            with self.assertRaises(ValueError):
                ctl.apply_tool_config({})

    def test_max_rounds_only(self):
        out, upd = self._apply({"max_rounds": 12})
        self.assertEqual(upd.call_args[0][0], {"tools": {"max_rounds": "12"}})
        self.assertEqual(out["level"], "read")

    def test_max_rounds_validation(self):
        for bad in (0, -1, 1000, "abc", 1.5):
            with self.subTest(bad=bad):
                with mock.patch.object(ctl, "update_conf") as upd:
                    with self.assertRaises(ValueError):
                        ctl.apply_tool_config({"max_rounds": bad})
                upd.assert_not_called()
        _, upd = self._apply({"max_rounds": "999"})
        self.assertEqual(upd.call_args[0][0], {"tools": {"max_rounds": "999"}})


class CardPermissionFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="perm-card-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))

    def _info(self, **sections):
        values = {"model": {"model": str(self.model)}}
        values.update(sections)
        return models.build_models(values)["base"]

    def test_legacy_ceiling_is_ignored(self):
        info = self._info(gpu={}, tools={"level": "read", "ceiling": "full"})
        self.assertEqual(info["tools_level"], "read",
                         "旧 [tools] ceiling 不能再把卡上限抬到 full")

    def test_card_level_still_wins(self):
        info = self._info(gpu={"tools_level": "write"},
                          tools={"level": "read", "ceiling": "full"})
        self.assertEqual(info["tools_level"], "write")


class ConsolePermissionUiTest(unittest.TestCase):
    def test_global_ceiling_control_is_gone(self):
        self.assertNotIn('id="trustGlobalCeiling"', UI)
        self.assertNotIn("本机上限（全局）", UI)
        self.assertNotIn("trustGlobalCeiling", TRUST)
        self.assertNotIn("loadToolsConfig", TRUST)

    def test_global_max_rounds_control_exists(self):
        self.assertIn('id="maxRounds"', UI)
        self.assertIn('id="maxRoundsSave"', UI)
        self.assertIn('id="maxRoundsRow"', UI)
        self.assertIn("总回合上限（全局）", UI)
        self.assertIn("所有模型卡/会话共用", UI)
        self.assertIn('api("/api/tools/config"', TRUST)
        self.assertIn("max_rounds: raw", TRUST)
        self.assertIn("state.data.maxRounds", TRUST)

    def test_download_max_mb_control_exists(self):
        self.assertIn('id="downloadMaxMb"', UI)
        self.assertIn('id="downloadMaxMbSave"', UI)
        self.assertIn('id="downloadMaxRow"', UI)
        self.assertIn("下载大小上限（全局）", UI)
        self.assertIn("download_max_mb: raw", TRUST)
        self.assertIn("state.data.downloadMaxMb", TRUST)
        self.assertIn('"downloadMaxMb": max(1, min(4096', (ROOT / "panel" / "ctl.py").read_text(encoding="utf-8"))
        self.assertIn("下载大小上限（全局）", (ROOT / "panel" / "assets" / "ui" / "i18n-en-console.js").read_text(encoding="utf-8"))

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
        # 卡权限/信任改完，切回聊天页要自动重新读 /api/tools，而不是等刷新页面
        init = (ROOT / "web" / "assets" / "chat" / "init.js").read_text(encoding="utf-8")
        # 合并后只保留一个 focus 监听，且面板默认值/工具列表都在 refreshPeripheral 里刷
        self.assertEqual(init.count('addEventListener("focus"'), 1)
        self.assertIn("function refreshPeripheral()", init)
        self.assertIn("loadPanelDefaults();", init)
        self.assertIn("loadTools();", init)

    def test_chat_uses_card_ceiling_only(self):
        self.assertIn("function cardCeiling", POLICY)
        self.assertIn("toolCfg.level", POLICY)
        self.assertNotIn("toolCfg.ceiling", POLICY)
        self.assertIn("这张卡上限：{perm}", POLICY)
        self.assertNotIn("本机上限", POLICY)
        self.assertNotIn("本机上限", CHAT_I18N)


if __name__ == "__main__":
    unittest.main()
