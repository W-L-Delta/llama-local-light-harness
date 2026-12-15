# -*- coding: utf-8 -*-
"""GTK 外壳代理（L-07）与导航白名单（S-10）。

L-07：现象：外壳窗口报 ``Could not connect to proxy server 127.0.0.1``，同地址浏览器正常。
根因：WebKit 读系统代理、浏览器绕过 localhost，`shell/tlh_shell.py` 没有任何代理处理
（面板自己反而用 ProxyHandler({}) 绕开）。修法：启动时强制本机直连 + `--check` 打印
代理状态。

S-10：主框架导航与 ``window.open`` 的新窗口都只允许面板自身 URL（http(s) +
127.0.0.1/localhost/::1 + 端口 8090）与 about:blank；外站 http(s) 交系统浏览器，
file:/data:/javascript:/blob: 等其它 scheme 一律拒绝，不加载进 WebView。白名单逻辑
抽成模块级纯函数（is_panel_url / uri_action），GTK 不可用时也能在 Windows 单测；
GTK 真机行为由 CI/用户后续验证。
"""
import importlib.util
import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "shell" / "tlh_shell.py"
SRC = SHELL.read_text(encoding="utf-8")


class GtkShellProxyTest(unittest.TestCase):
    def test_no_proxy_env_applied(self):
        self.assertIn("_apply_no_proxy_env()", SRC)
        self.assertIn("NO_PROXY", SRC)
        self.assertIn("_NO_PROXY = \"127.0.0.1,localhost,::1\"", SRC)

    def test_webkit_no_proxy_mode(self):
        self.assertIn("NetworkProxyMode", SRC)
        self.assertIn("NO_PROXY", SRC)
        self.assertIn("set_network_proxy_mode", SRC)
        # 老版本 WebKit2 / 新版本 NetworkSession 都要有兜底
        self.assertIn("set_network_proxy_settings", SRC)
        self.assertIn("set_proxy_settings", SRC)

    def test_check_reports_proxy(self):
        start = SRC.index("def check(")
        body = SRC[start:SRC.index("\ndef main(", start)]
        self.assertIn("NO_PROXY", body)
        self.assertIn("_proxy_probe()", body)
        self.assertIn("本机代理", SRC)
        self.assertIn("ProxyResolver", SRC)


def _load_shell():
    """在 Windows 上也能导入：fcntl 只有函数内部用，给个空模块就够。"""
    sys.modules.setdefault("fcntl", types.ModuleType("fcntl"))
    spec = importlib.util.spec_from_file_location("tlh_shell_under_test", SHELL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GtkShellProxyRuntimeTest(unittest.TestCase):
    def test_env_keeps_user_entries(self):
        with mock.patch.dict(os.environ, {"NO_PROXY": "example.com"}, clear=False):
            _load_shell()          # 导入时就会执行一次 _apply_no_proxy_env()
            hosts = os.environ["NO_PROXY"].split(",")
            self.assertIn("example.com", hosts, "用户自己的 NO_PROXY 不能被覆盖")
            for host in ("127.0.0.1", "localhost", "::1"):
                self.assertIn(host, hosts)

    def test_env_idempotent(self):
        with mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1,localhost"}, clear=False):
            mod = _load_shell()
            before = os.environ["NO_PROXY"]
            mod._apply_no_proxy_env()
            self.assertEqual(os.environ["NO_PROXY"], before, "重复执行不能越长越长")


class PanelUrlWhitelistTest(unittest.TestCase):
    """S-10 纯函数：面板自身 URL 必须 scheme/host/port 精确匹配，拒绝伪造前缀。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_shell()

    def test_accepts_exact_loopback_on_panel_port(self):
        for uri in (
            "http://127.0.0.1:8090/",
            "http://127.0.0.1:8090/chat",
            "http://127.0.0.1:8090/chat?t=1710000000",
            "http://localhost:8090/chat",
            "http://[::1]:8090/",
            "HTTP://LOCALHOST:8090/x",
            "https://127.0.0.1:8090/x",
            "http://127.0.0.1:8090",
            "http://127.0.0.1:8090/#/scope",
        ):
            self.assertTrue(self.mod.is_panel_url(uri), uri)

    def test_rejects_userinfo_and_lookalike_hosts(self):
        for uri in (
            "http://127.0.0.1@evil.com/",
            "http://127.0.0.1:8090@evil.com/",
            "http://evil.com@127.0.0.1:8090/",
            "http://localhost.evil.com:8090/",
            "http://127.0.0.1.evil.com:8090/",
            "http://127.0.0.1:8090.evil.com/",
            "http://evil.com:8090/",
            "http://0x7f000001:8090/",
            "http://127.1:8090/",
        ):
            self.assertFalse(self.mod.is_panel_url(uri), uri)

    def test_rejects_other_ports_and_schemes(self):
        for uri in (
            "http://127.0.0.1:8091/",
            "http://127.0.0.1:80/",
            "http://127.0.0.1/",
            "http://localhost:8080/",
            "https://localhost:443/",
            "ftp://127.0.0.1:8090/",
            "file:///etc/passwd",
            "file://127.0.0.1:8090/x",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "blob:http://127.0.0.1:8090/abc",
            "//127.0.0.1:8090/chat",
            "127.0.0.1:8090/chat",
            "http://127.0.0.1:8090\\@evil.com",
            "http://127.0.0.1:8090/ a",
            "http://127.0.0.1:8090/\n@evil.com",
            "",
            None,
        ):
            self.assertFalse(self.mod.is_panel_url(uri), uri)

    def test_custom_port_is_exact(self):
        self.assertTrue(self.mod.is_panel_url("http://127.0.0.1:9000/", port=9000))
        self.assertFalse(self.mod.is_panel_url("http://127.0.0.1:9000/"))

    def test_uri_action_allow_external_block(self):
        allow = [
            "http://127.0.0.1:8090/chat",
            "http://localhost:8090/",
            "http://[::1]:8090/x",
            "about:blank",
            "ABOUT:BLANK",
        ]
        external = [
            "http://example.com/",
            "https://example.com/search?q=1",
            "HTTP://Example.COM:8080/x",
            "http://127.0.0.1:8091/x",
            "http://localhost.evil.com:8090/",
            "http://127.0.0.1@evil.com/",
        ]
        block = [
            "file:///etc/passwd",
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "blob:http://127.0.0.1:8090/abc",
            "mailto:a@b.example",
            "about:srcdoc",
            "about:blank?x=1",
            "ftp://127.0.0.1:8090/",
            "not a url",
            "",
            None,
        ]
        for uri in allow:
            self.assertEqual(self.mod.uri_action(uri), "allow", uri)
        for uri in external:
            self.assertEqual(self.mod.uri_action(uri), "external", uri)
        for uri in block:
            self.assertEqual(self.mod.uri_action(uri), "block", uri)

    def test_non_http_schemes_never_allowed(self):
        for uri in ("file:///etc/passwd", "file:///C:/Windows/win.ini",
                    "data:text/html,x", "javascript:alert(1)",
                    "blob:http://127.0.0.1:8090/x", "about:srcdoc"):
            self.assertEqual(self.mod.uri_action(uri), "block", uri)
            self.assertFalse(self.mod.is_panel_url(uri), uri)


class GtkShellNavigationGuardTest(unittest.TestCase):
    """S-10 静态守卫：on_decide / on_create 必须走精确白名单，不能把外站/本地文件灌进 WebView。"""

    def _block(self, start_marker, end_marker):
        start = SRC.index(start_marker)
        return SRC[start:SRC.index(end_marker, start)]

    def test_helpers_exist_and_use_urlsplit(self):
        self.assertIn("from urllib.parse import urlsplit", SRC)
        self.assertIn("def is_panel_url(", SRC)
        self.assertIn("def uri_action(", SRC)
        self.assertIn("PANEL_HOSTS = frozenset({\"127.0.0.1\", \"localhost\", \"::1\"})", SRC)

    def test_old_prefix_matching_is_gone(self):
        self.assertNotIn('low.startswith(("http://127.0.0.1"', SRC)
        self.assertNotIn('low.startswith(("file:", "data:", "about:", "blob:"))', SRC)
        self.assertNotIn('startswith("file:")', SRC)

    def test_on_decide_uses_uri_action_and_system_browser(self):
        block = self._block("def on_decide(", "\n            try:\n                v.connect(")
        self.assertIn("verdict = uri_action(uri)", block)
        self.assertIn("decision.ignore()", block)
        self.assertIn("open_external(uri)", block)
        self.assertNotIn("startswith(", block)

    def test_on_create_filters_and_never_loads_external(self):
        block = self._block("def on_create(", "\n            def on_fail(")
        self.assertIn("verdict = uri_action(uri)", block)
        self.assertIn('if verdict == "external":', block)
        self.assertIn("open_external(uri)", block)
        self.assertIn('if verdict != "allow":', block)
        # 只有 allow 分支才 load_uri；新窗口复用 make_view()，继承同一套导航/新窗口过滤。
        self.assertIn("new_view = make_view()", block)
        self.assertEqual(block.count(".load_uri("), 1, block)
        self.assertIsNone(re.search(r"(?<![A-Za-z0-9_])_view\.load_uri", block),
                          "失败时不得回落把原 URL 灌进旧 WebView")
        self.assertNotIn("WebKit.WebView()", block)


if __name__ == "__main__":
    unittest.main()
