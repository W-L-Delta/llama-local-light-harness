# -*- coding: utf-8 -*-
"""沙箱 UI / API 线：入口在「harness 功能（全局）」、降级/风险确认文案与路由都在。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_en

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
I18N_EN = console_en()
SANDBOX_JS = (ROOT / "panel" / "assets" / "ui" / "sandbox.js").read_text(encoding="utf-8")
CHAT_EVENTS = (ROOT / "web" / "assets" / "chat" / "events.js").read_text(encoding="utf-8")
CHAT_I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")


class SandboxUiTest(unittest.TestCase):
    def test_card_is_inside_harness_group(self):
        # 沙箱是全局 harness 功能，随全局折叠区放在左栏底部。
        start = UI.index('id="harnessGroup"')
        end = UI.index('id="diagGroup"', start)
        block = UI[start:end]
        self.assertIn('id="sandboxCard"', block)
        self.assertIn('id="sandboxLevel"', block)
        self.assertIn('data-i18n="沙箱"', block)
        for level in ("off", "L1", "L2", "L3"):
            self.assertIn(f'value="{level}"', block)
        model_group = UI[UI.index('id="modelHarnessGroup"'):UI.index('id="harnessGroup"')]
        self.assertNotIn('id="sandboxCard"', model_group)

    def test_console_script_is_loaded_and_wired(self):
        self.assertIn('/ui-assets/ui/sandbox.js', UI)
        self.assertIn("/api/sandbox", SANDBOX_JS)
        self.assertIn("/api/sandbox/accept", SANDBOX_JS)
        self.assertIn("TLSelect.sync", SANDBOX_JS)
        self.assertIn("sandboxAccept", SANDBOX_JS)
        self.assertIn("details.shell_note", SANDBOX_JS)

    def test_i18n_has_sandbox_strings(self):
        for key in ("沙箱", "隔离级别", "不启用", "文件隔离", "文件 + 网络隔离",
                    "严格隔离", "允许按实际级别继续（承担风险）",
                    "harness 功能（全局）", "harness 功能（模型卡）", "工具与信任",
                    "每回合、每个工具前 N 次调用免询问；超限后每次确认。"):
            self.assertIn('"%s"' % key, I18N_EN, key)

    def test_chat_hint_reads_sandbox_status(self):
        self.assertIn("toolCfg.sandbox", CHAT_EVENTS)
        self.assertIn("沙箱降级：请求", CHAT_EVENTS)
        self.assertIn("在控制台「harness 功能（全局）」的沙箱里确认风险前", CHAT_EVENTS)
        self.assertIn("details.shell_note", CHAT_EVENTS)
        self.assertIn("沙箱降级：请求", CHAT_I18N)


class SandboxApiTest(unittest.TestCase):
    def test_tools_route_attaches_sandbox_status(self):
        from api import get_routes
        class H:
            def _json(self, obj, status=200):
                self.out = obj
                self.status = status
                return obj
        fake = SimpleNamespace(
            tools_state=lambda: {"level": "read"},
            sandbox=SimpleNamespace(status=lambda: {"enabled": True, "effective": "L2"}),
        )
        h = H()
        out = get_routes.get_10_tools(h, "/api/tools", {}, fake)
        self.assertEqual(out["sandbox"]["effective"], "L2")

    def test_sandbox_routes_registered(self):
        from api import get_routes, post_sys
        self.assertIn("/api/sandbox", get_routes.ROUTES)
        self.assertIn("/api/sandbox", post_sys.ROUTES)
        self.assertIn("/api/sandbox/accept", post_sys.ROUTES)

    def test_sandbox_set_accept_calls_core(self):
        from api import post_sys
        calls = []
        class H:
            def __init__(self):
                self.extras = []
            def _json(self, obj, status=200, extra=None):
                self.extras.append(extra)
                return obj
            def _error(self, msg, status=400):
                self.err = (msg, status)
                return msg
        fake = SimpleNamespace(sandbox=SimpleNamespace(
            set_requested_level=lambda level: calls.append(("set", level)) or {"requested": level},
            accept_downgrade=lambda: calls.append(("accept", None)) or {"effective": "L2"},
        ))
        # 路由只测转发：口令准备走真实配置/能力探测会随环境变化，这里固定为空。
        with mock.patch.object(post_sys.l1auth, "ensure_for_level", return_value=""), \
                mock.patch.object(post_sys.l1auth, "ensure_for_current", return_value=""):
            self.assertEqual(
                post_sys.post_14b_sandbox_config(H(), "/api/sandbox", {"level": "L2"}, fake),
                {"requested": "L2"})
            self.assertEqual(
                post_sys.post_14c_sandbox_accept(H(), "/api/sandbox/accept", {}, fake),
                {"effective": "L2"})
        self.assertEqual(calls, [("set", "L2"), ("accept", None)])


if __name__ == "__main__":
    unittest.main()
