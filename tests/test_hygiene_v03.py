# -*- coding: utf-8 -*-
"""v0.3 卫生项守卫（静态断言）：死代码、加载顺序、焦点、轮询、渲染缓存、无障碍。

这些都是「改回去也没人报错」的地方，用断言钉住（审计 P2-18 / P3-16~P3-24）。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    from _chat_assets import loaded_urls
except ImportError:  # pragma: no cover - 从 repo 根直跑 tests.<module> 时走这里
    from tests._chat_assets import loaded_urls
CHAT = ROOT / "web" / "assets" / "chat"
CSS = (CHAT.parent / "chat.css").read_text(encoding="utf-8")
INIT = (CHAT / "init.js").read_text(encoding="utf-8")
TOOLS_JS = (CHAT / "tools.js").read_text(encoding="utf-8")
QUEUE_JS = (CHAT / "queue.js").read_text(encoding="utf-8")
DIALOGS = (CHAT / "dialogs.js").read_text(encoding="utf-8")
# 消息渲染层已拆成 render-meta.js（先加载：底栏/复制/失败提示）+ render-msg.js；死代码与缓存守卫看两段合并文本。
RENDER_MSG = ((CHAT / "render-meta.js").read_text(encoding="utf-8") + "\n" +
              (CHAT / "render-msg.js").read_text(encoding="utf-8"))
EVENTS = (CHAT / "events.js").read_text(encoding="utf-8")
SETTINGS = (CHAT / "events-settings.js").read_text(encoding="utf-8")
CHAT_HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
CONSOLE_HTML = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
THEME_JS = (ROOT / "panel" / "assets" / "ui" / "theme.js").read_text(encoding="utf-8")


def strip_js_comments(text: str) -> str:
    """死代码断言只看真实代码：注释里会写「旧 XXX 已删除」。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)(?<!:)//[^\n]*", "", text)


class DeadCodeTest(unittest.TestCase):
    def test_stream_conv_is_gone(self):
        self.assertNotIn("streamConv", TOOLS_JS)

    def test_queue_id_param_is_gone(self):
        self.assertNotIn("queueId", QUEUE_JS)

    def test_multi_model_css_is_gone(self):
        for selector in (".sm-opt", ".models-flyout", ".mf-body", ".mf-row"):
            self.assertNotIn(selector, CSS)


class StreamControllerTest(unittest.TestCase):
    """阶段 4：浏览器控制面已删除，只剩"交给服务端"这一条路。"""

    def test_old_loop_is_gone(self):
        for name in ("streamRound", "finalizeInterrupted", "cancelPendingTools",
                     "permissionSignature", "permissionNoticeForTurn"):
            self.assertNotIn(name, TOOLS_JS, f"{name} 还在 tools.js 里")
        # DC-02：工具输出截断已服务端化；前端渲染层也不该再有 clipToolOutput / shortModel
        render_code = strip_js_comments(RENDER_MSG)
        for name in ("clipToolOutput", "shortModel", "toolBudgetLeft"):
            self.assertNotIn(name, render_code, f"{name} 还在 render-msg.js 里")

    def test_send_delegates_to_the_server_plane(self):
        self.assertIn("return window.agentSend(opts);", TOOLS_JS)
        self.assertNotIn("/v1/chat/completions", TOOLS_JS, "浏览器不该再直连推理服务")
        self.assertNotIn("/v1/chat/completions", TOOLS_JS)


class FocusPollingTest(unittest.TestCase):
    def test_single_focus_listener(self):
        self.assertEqual(INIT.count('window.addEventListener("focus"'), 1)
        self.assertEqual(INIT.count("function refreshPeripheral"), 1)

    def test_hidden_tab_does_not_poll(self):
        self.assertIn('document.visibilityState !== "hidden"', INIT)
        self.assertIn("refreshPeripheral(); }, 20000)", INIT)


class RenderCacheTest(unittest.TestCase):
    def test_markdown_result_is_cached(self):
        self.assertIn("function mdCached(", RENDER_MSG)
        self.assertIn("mdCached(text || \"\")", RENDER_MSG)
        self.assertNotIn('bub.innerHTML = md(text || "")', RENDER_MSG)


class SettingsOrderGuardTest(unittest.TestCase):
    def test_settings_owner_loads_before_events(self):
        urls = loaded_urls()
        self.assertLess(urls.index("/assets/chat/events-settings.js"),
                        urls.index("/assets/chat/events.js"))

    def test_events_has_null_guard(self):
        self.assertIn('if ($("sAccent") && $("sAccentColor"))', EVENTS)


class A11yTest(unittest.TestCase):
    def test_toast_is_live_region(self):
        self.assertIn('id="toast" role="status" aria-live="polite"', CHAT_HTML)
        self.assertIn('id="toast" role="status" aria-live="polite"', CONSOLE_HTML)

    def test_dialog_has_role_and_focus_trap(self):
        self.assertIn('role="dialog" aria-modal="true"', DIALOGS)
        self.assertIn('e.key === "Tab"', DIALOGS)
        self.assertIn('setAttribute("aria-modal", "true")', SETTINGS)


class ResponsiveTest(unittest.TestCase):
    def test_responsive_and_reduced_motion(self):
        self.assertIn("@media (max-width: 900px)", CSS)
        self.assertIn("@media (prefers-reduced-motion: reduce)", CSS)


class ThemeAccentTest(unittest.TestCase):
    def test_console_sends_explicit_accent(self):
        self.assertIn("accent: accent || border,", THEME_JS)
        self.assertIn("postTheme(shade(base, light ? 4 : -6), ink, accent, accent);", THEME_JS)


if __name__ == "__main__":
    unittest.main()
