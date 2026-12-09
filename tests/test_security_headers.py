# -*- coding: utf-8 -*-
"""浏览器安全头（CSP）守卫（v0.2.5）。

CSP 的 `script-src` 只放同源：页面里一旦出现内联 `<script>` 或 `on*="…"` 处理器，
浏览器会静默拦掉——功能坏了但不报错。所以把这些约定固化成测试，
以后加页面/改模板时会立刻失败，而不是上线后才发现按钮没反应。
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import httpbase  # noqa: E402

PAGES = [ROOT / "web" / "chat.html", ROOT / "panel" / "ui.html"]


class CspPolicyTest(unittest.TestCase):
    def _directives(self):
        out = {}
        for part in httpbase.CSP.split(";"):
            part = part.strip()
            if not part:
                continue
            name, _, rest = part.partition(" ")
            out[name] = rest.split()
        return out

    def test_script_src_is_self_only(self):
        directives = self._directives()
        self.assertEqual(directives.get("script-src"), ["'self'"])
        self.assertNotIn("'unsafe-eval'", httpbase.CSP, "页面不需要 eval；放开它等于给注入开后门")

    def test_connect_src_only_loopback(self):
        # 聊天页直连 llama-server（端口可配/常驻实例），只放行回环 + 自己
        sources = self._directives().get("connect-src", [])
        self.assertIn("'self'", sources)
        allowed = {"'self'", "http://127.0.0.1:*", "http://localhost:*"}
        self.assertEqual(set(sources) - allowed, set(), f"connect-src 出现不该有的来源：{sources}")

    def test_no_wildcard_in_default_or_script(self):
        directives = self._directives()
        for name in ("default-src", "script-src"):
            self.assertNotIn("*", directives.get(name, []), f"{name} 不能有通配符")

    def test_style_src_allows_inline(self):
        # 页面有几十处内联 style 属性 + 登录页一段 <style>，收紧前必须先改页面
        self.assertEqual(self._directives().get("style-src"), ["'self'", "'unsafe-inline'"])

    def test_locked_down_directives(self):
        directives = self._directives()
        self.assertEqual(directives.get("object-src"), ["'none'"])
        self.assertEqual(directives.get("base-uri"), ["'none'"])
        self.assertEqual(directives.get("frame-ancestors"), ["'none'"])

    def test_companion_headers(self):
        names = dict(httpbase.SECURITY_HEADERS)
        self.assertEqual(names.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(names.get("Referrer-Policy"), "no-referrer")
        self.assertIn("Permissions-Policy", names)
        self.assertIn("Content-Security-Policy", names)

    def test_pages_have_no_inline_script(self):
        for page in PAGES:
            text = page.read_text(encoding="utf-8")
            for match in re.finditer(r"(?is)<script\b([^>]*)>", text):
                self.assertIn("src=", match.group(1),
                              f"{page.name} 出现内联 <script>：{match.group(0)[:80]}")
            self.assertIsNone(
                re.search(r"(?i)\son[a-z]+\s*=", text),
                f"{page.name} 出现内联事件处理器（on*=），CSP 会拦掉它",
            )

    def test_no_javascript_urls(self):
        for page in PAGES:
            text = page.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"(?i)javascript:", text), f"{page.name} 里有 javascript: URL")


class LoginPageCspTest(unittest.TestCase):
    """登录页是动态生成的，也必须遵守 script-src 'self'（不能有内联脚本/on* 处理器）。"""

    def test_login_page_has_no_inline_script_or_handlers(self):
        from core import authguard

        page = authguard.login_html()
        self.assertNotIn("<script", page.lower())
        self.assertNotRegex(page, r"\son[a-z]+\s*=")
        # 用普通 GET 表单提交到 /?token=，让浏览器引导流程种 cookie
        self.assertIn('method="get"', page)
        self.assertIn('action="/"', page)
        self.assertIn('name="token"', page)

    def test_login_page_still_explains_both_paths(self):
        from core import authguard

        page = authguard.login_html()
        self.assertIn("/?token=", page)
        self.assertIn("X-Panel-Token", page)


if __name__ == "__main__":
    unittest.main()
