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
GTK 真机行为由 CI/后续验证。

自动登录：``read_panel_token`` 读 ``<root>/scripts/llama.conf.ini`` 的 ``[panel] token``，
``login_url`` 生成一次性的 ``/?token=...&next=...`` 地址；初始聊天、控制台首次加载、
新窗口与系统浏览器打开的面板 URL 都走它（``autologin_url`` 放行 about:blank 与已带
token 的地址）。GTK 不可用，测试只导入模块 / 读源码做接线守卫。
"""
import importlib.util
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, parse_qsl, urlsplit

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
            self.assertIn("example.com", hosts, "操作者自己的 NO_PROXY 不能被覆盖")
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


class PanelTokenReadTest(unittest.TestCase):
    """read_panel_token：只认 [panel] 段的 token，规则与面板 config.parse_conf 对齐。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_shell()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "scripts").mkdir()

    def _write(self, text, encoding="utf-8"):
        path = self.root / "scripts" / "llama.conf.ini"
        path.write_bytes(text.encode(encoding))
        return path

    def _read(self):
        return self.mod.read_panel_token(str(self.root))

    def test_reads_panel_token(self):
        self._write("[server]\nport = 8090\n[panel]\ntoken = abc\n")
        self.assertEqual(self._read(), "abc")

    def test_bom_crlf_and_case_insensitive(self):
        self._write("[PANEL]\r\nToken = s3cret\r\n", encoding="utf-8-sig")
        self.assertEqual(self._read(), "s3cret")

    def test_missing_or_unreadable_file_is_empty_string(self):
        self.assertEqual(self._read(), "", "还没有配置文件")
        self.assertEqual(self.mod.read_panel_token(str(self.root / "absent")), "")
        (self.root / "scripts" / "llama.conf.ini").mkdir()
        self.assertEqual(self._read(), "", "配置路径是目录（读失败）")

    def test_no_panel_section_or_empty_token(self):
        for text in (
            "",
            "[server]\ntoken = abc\n",
            "[panel]\nother = 1\n",
            "[panel]\ntoken =\n",
            "[panel]\ntoken =   \n",
            "token = abc\n",
            "[panel]\nport = 8090\n[other]\ntoken = abc\n",
        ):
            self._write(text)
            self.assertEqual(self._read(), "", repr(text))

    def test_comment_lines_are_ignored(self):
        for text in (
            "[panel]\n# token = nope\n",
            "[panel]\n; token = nope\n",
            "# [panel]\n# token = nope\n",
            "[panel]\n#token = nope\n",
        ):
            self._write(text)
            self.assertEqual(self._read(), "", repr(text))
        self._write("[panel]\n# token = nope\n; token = nope\ntoken = real\n")
        self.assertEqual(self._read(), "real")

    def test_inline_comment_needs_whitespace_before_marker(self):
        for text, want in (
            ("[panel]\ntoken = abc  # 说明\n", "abc"),
            ("[panel]\ntoken = abc\t; 说明\n", "abc"),
            ("[panel]\ntoken = abc # 带 ; 的注释\n", "abc"),
            ("[panel]\ntoken = abc#def\n", "abc#def"),
            ("[panel]\ntoken = abc;def\n", "abc;def"),
        ):
            self._write(text)
            self.assertEqual(self._read(), want, repr(text))

    def test_empty_value_with_inline_comment(self):
        for text in (
            "[panel]\ntoken =    # 待填\n",
            "[panel]\ntoken = ; 待填\n",
            "[panel]\ntoken =#待填\n",
            "[panel]\ntoken =;待填\n",
        ):
            self._write(text)
            self.assertEqual(self._read(), "", repr(text))

    def test_token_kept_verbatim_like_panel_config(self):
        # 面板侧 parse_conf 不剥引号：口令按配置原文参与比较，两端必须一致。
        self._write('[panel]\ntoken = "abc def" ; note\n')
        self.assertEqual(self._read(), '"abc def"')
        self._write("[panel]\ntoken = a+b/c=d\n")
        self.assertEqual(self._read(), "a+b/c=d")

    def test_env_root_and_default_root(self):
        self._write("[panel]\ntoken = from-env\n")
        with mock.patch.dict(os.environ, {"LLAMA_CPP_ROOT": str(self.root)}, clear=False):
            self.assertEqual(self.mod.read_panel_token(), "from-env")
            self.assertEqual(self.mod.read_panel_token(str(self.root / "absent")), "",
                             "显式 root 优先于环境变量")
        with mock.patch.dict(os.environ, {"LLAMA_CPP_ROOT": ""}, clear=False), \
                mock.patch.object(self.mod, "HERE", str(self.root / "shell")):
            self.assertEqual(self.mod.read_panel_token(), "from-env", "默认 root 是 shell 的父目录")


class LoginUrlTest(unittest.TestCase):
    """login_url：token 为空/非面板 URL 原样返回；否则只生成回环 8090 的登录地址。"""

    TOKEN = "a+b/c=d&e f%"

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_shell()

    def _params(self, url):
        parts = urlsplit(url)
        return parts, parse_qs(parts.query)

    def test_token_empty_returns_target_unchanged(self):
        for target in ("http://127.0.0.1:8090/chat", "http://127.0.0.1:8090/chat?t=1710000000",
                       "http://127.0.0.1:8090/", "http://localhost:8090/chat", "http://evil/"):
            self.assertEqual(self.mod.login_url(target, ""), target)

    def test_non_panel_targets_untouched_even_with_token(self):
        for target in ("http://evil/", "https://example.com/chat?token=x", "file:///etc/passwd",
                       "http://127.0.0.1:9999/chat", "http://127.0.0.1:8090.evil.com/chat",
                       "http://127.0.0.1@evil.com/", "javascript:alert(1)", "about:blank", "", None):
            self.assertEqual(self.mod.login_url(target, "tok"), target, repr(target))

    def test_chat_and_root_targets(self):
        cases = (
            ("http://127.0.0.1:8090/chat", "http://127.0.0.1:8090", "/chat"),
            ("http://127.0.0.1:8090/", "http://127.0.0.1:8090", "/"),
            ("http://localhost:8090/chat", "http://localhost:8090", "/chat"),
            ("http://[::1]:8090/chat", "http://[::1]:8090", "/chat"),
            ("http://127.0.0.1:8090/chat/", "http://127.0.0.1:8090", "/"),
            ("http://127.0.0.1:8090/chat.html", "http://127.0.0.1:8090", "/"),
            ("http://127.0.0.1:8090/index.html", "http://127.0.0.1:8090", "/"),
            ("http://127.0.0.1:8090/other", "http://127.0.0.1:8090", "/"),
        )
        for target, origin, nxt in cases:
            url = self.mod.login_url(target, self.TOKEN)
            parts, qs = self._params(url)
            self.assertEqual("%s://%s/" % (parts.scheme, parts.netloc), origin + "/", target)
            self.assertEqual(qs.get("token"), [self.TOKEN], target)
            self.assertEqual(qs.get("next"), [nxt], target)
            names = [k for k, _ in parse_qsl(parts.query)]
            self.assertEqual(names.count("token"), 1, target)
            self.assertTrue(self.mod.is_panel_url(url), target)
            self.assertEqual(self.mod.uri_action(url), "allow", target)

    def test_target_query_not_carried_into_next(self):
        target = "http://127.0.0.1:8090/chat?x=1&t=1710000000#frag"
        url = self.mod.login_url(target, "tok")
        parts, qs = self._params(url)
        self.assertEqual(qs.get("next"), ["/chat"])
        self.assertEqual(qs.get("t"), ["1710000000"])
        self.assertIsNone(qs.get("x"))
        self.assertNotIn("frag", url)
        self.assertEqual(self.mod.uri_action(url), "allow")

    def test_cache_buster_is_reencoded(self):
        url = self.mod.login_url("http://127.0.0.1:8090/chat?t=a%20b", "tok")
        _parts, qs = self._params(url)
        self.assertEqual(qs.get("t"), ["a b"])
        self.assertEqual(qs.get("next"), ["/chat"])

    def test_special_token_is_fully_urlencoded(self):
        url = self.mod.login_url("http://127.0.0.1:8090/chat", self.TOKEN)
        raw = urlsplit(url).query
        self.assertIn("token=a%2Bb%2Fc%3Dd%26e%20f%25", raw)
        self.assertEqual(parse_qs(raw).get("token"), [self.TOKEN])
        self.assertTrue(self.mod.is_panel_url(url))

    def test_scheme_and_host_follow_target(self):
        url = self.mod.login_url("https://127.0.0.1:8090/chat", "tok")
        self.assertTrue(url.startswith("https://127.0.0.1:8090/?"))
        self.assertTrue(self.mod.is_panel_url(url))

    def test_read_token_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts" / "llama.conf.ini").write_bytes(
                b"[panel]\ntoken = gen_token-123\n")
            token = self.mod.read_panel_token(str(root))
            url = self.mod.login_url("http://127.0.0.1:8090/chat?t=1710000000", token)
            _parts, qs = self._params(url)
            self.assertEqual(qs.get("token"), ["gen_token-123"])
            self.assertEqual(qs.get("next"), ["/chat"])
            self.assertEqual(qs.get("t"), ["1710000000"])


class AutologinUrlTest(unittest.TestCase):
    """autologin_url：面板 URL 才包登录地址；about:blank、已带 token 的原样。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_shell()

    def test_panel_url_wrapped(self):
        for target, nxt in (("http://127.0.0.1:8090/chat", "/chat"),
                            ("http://127.0.0.1:8090/", "/"),
                            ("http://localhost:8090/chat", "/chat")):
            url = self.mod.autologin_url(target, "tok")
            qs = parse_qs(urlsplit(url).query)
            self.assertEqual(qs.get("token"), ["tok"], target)
            self.assertEqual(qs.get("next"), [nxt], target)
            self.assertTrue(self.mod.is_panel_url(url), target)

    def test_untouched_cases(self):
        for target in ("about:blank", "ABOUT:BLANK", "http://evil/", "file:///etc/passwd",
                       "http://127.0.0.1:9999/chat",
                       "http://127.0.0.1:8090/?token=old&next=%2Fchat",
                       "http://127.0.0.1:8090/chat?t=1&token=abc"):
            self.assertEqual(self.mod.autologin_url(target, "tok"), target, target)

    def test_empty_token_never_rewrites(self):
        target = "http://127.0.0.1:8090/chat?t=123"
        self.assertEqual(self.mod.autologin_url(target, ""), target)


class GtkShellAutologinWiringTest(unittest.TestCase):
    """静态接线守卫：所有把面板 URL 交给 WebView/系统浏览器的位置都走登录地址。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_shell()

    def _block(self, start_marker, end_marker):
        start = SRC.index(start_marker)
        return SRC[start:SRC.index(end_marker, start)]

    def test_token_read_once_at_startup(self):
        main = SRC[SRC.index("def main("):]
        self.assertEqual(main.count("read_panel_token()"), 1)
        self.assertIn("token = read_panel_token()", main)

    def test_initial_chat_uses_login_url(self):
        self.assertIn(
            'chat.load_uri(login_url(CHAT_URL + "?t=" + str(int(time.time())), token))', SRC)

    def test_console_first_load_uses_login_url(self):
        block = self._block("def ensure_console_loaded():", "def on_switch(")
        self.assertIn("console.load_uri(login_url(CONSOLE_URL, token))", block)
        self.assertEqual(SRC.count("console.load_uri("), 1, "控制台仍只允许一个加载点")

    def test_new_window_uses_autologin_url(self):
        block = self._block("def on_create(", "\n            def on_fail(")
        self.assertIn("new_view.load_uri(autologin_url(uri, token))", block)
        self.assertIn("verdict = uri_action(uri)", block)
        self.assertEqual(block.count(".load_uri("), 1)

    def test_system_browser_path_wraps_panel_urls(self):
        block = self._block("def open_external(", "def on_create(")
        self.assertIn("Gtk.show_uri(None, autologin_url(uri, token), Gdk.CURRENT_TIME)", block)
        self.assertIn("return False", block)

    def test_retry_and_reload_unchanged(self):
        fail = self._block("def on_fail(", "def on_decide(")
        self.assertIn("_view.load_uri(uri)", fail)
        reload_block = self._block("def reload_current():", "header = Gtk.HeaderBar()")
        self.assertNotIn("load_uri(", reload_block)
        self.assertIn("console.reload()", reload_block)
        self.assertIn("chat.reload()", reload_block)

    def test_token_never_logged(self):
        reader = self._block("def read_panel_token(", "def login_url(")
        self.assertNotIn("print(", reader)
        self.assertNotIn("log(", reader)
        main = SRC[SRC.index("def main("):]
        self.assertNotIn("log(token", main)
        self.assertNotIn("print(token", main)

    def test_login_url_still_allowed_by_whitelist(self):
        url = self.mod.login_url("http://127.0.0.1:8090/chat", "tok")
        self.assertEqual(self.mod.uri_action(url), "allow")
        self.assertEqual(self.mod.uri_action("http://evil/"), "external")
        self.assertEqual(self.mod.uri_action("file:///etc/passwd"), "block")


class RedactUriTest(unittest.TestCase):
    """redact_uri：日志里的 token 值必须脱敏；其它参数/结构/非 URL 不变。"""

    TOKEN = "s3cr3t+tok/en="

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_shell()

    def test_login_url_token_is_redacted(self):
        url = self.mod.login_url("http://127.0.0.1:8090/chat?t=1710000000", self.TOKEN)
        out = self.mod.redact_uri(url)
        self.assertNotIn(self.TOKEN, out)
        self.assertNotIn("s3cr3t", out)
        self.assertIn("token=***", out)
        qs = parse_qs(urlsplit(out).query)
        self.assertEqual(qs.get("token"), ["***"])
        self.assertEqual(qs.get("next"), ["/chat"])
        self.assertEqual(qs.get("t"), ["1710000000"])
        self.assertTrue(self.mod.is_panel_url(out), "脱敏不能破坏面板 URL 结构")

    def test_other_params_and_structure_kept(self):
        cases = (
            ("http://127.0.0.1:8090/?a=1&token=abc&b=2",
             "http://127.0.0.1:8090/?a=1&token=***&b=2"),
            ("http://127.0.0.1:8090/?token=abc", "http://127.0.0.1:8090/?token=***"),
            ("http://127.0.0.1:8090/?token=a%2Bb%2Fc%3D&x=%E4%B8%AD",
             "http://127.0.0.1:8090/?token=***&x=%E4%B8%AD"),
            ("http://127.0.0.1:8090/?token=abc&token=def",
             "http://127.0.0.1:8090/?token=***&token=***"),
            ("http://127.0.0.1:8090/?token=abc#frag", "http://127.0.0.1:8090/?token=***#frag"),
            ("http://127.0.0.1:8090/?token=", "http://127.0.0.1:8090/?token=***"),
            ("http://127.0.0.1:8090/?mytoken=abc&x=token&tokenish=1",
             "http://127.0.0.1:8090/?mytoken=abc&x=token&tokenish=1"),
            ("http://127.0.0.1:8090/?x=1&token=a=b&y=2",
             "http://127.0.0.1:8090/?x=1&token=***&y=2"),
        )
        for src, want in cases:
            self.assertEqual(self.mod.redact_uri(src), want, src)

    def test_normal_urls_unchanged(self):
        for src in (
            "http://127.0.0.1:8090/chat",
            "http://127.0.0.1:8090/chat?t=1710000000",
            "https://example.com/search?q=token&page=2",
            "https://example.com/search?q=token%3Dabc",
            "http://127.0.0.1:8090/chat#token=abc",
            "about:blank",
            "",
        ):
            self.assertEqual(self.mod.redact_uri(src), src, src)

    def test_non_url_or_bad_input_unchanged(self):
        for src in ("not a url", "not a url?token=abc", "token=abc", "?token=abc",
                    "http://[::1?token=abc"):
            self.assertEqual(self.mod.redact_uri(src), src, repr(src))
        for src in (None, 123, b"http://x/?token=abc"):
            self.assertEqual(self.mod.redact_uri(src), src)


class GtkShellLogRedactionTest(unittest.TestCase):
    """静态守卫：所有带 URI 的 log(...) 都先过 redact_uri，token 不落 shell.log。"""

    def test_every_uri_log_is_redacted(self):
        offenders = []
        for no, line in enumerate(SRC.splitlines(), 1):
            if "log(" in line and ("uri" in line or "URL" in line) and "redact_uri(" not in line:
                offenders.append("%d: %s" % (no, line.strip()))
        self.assertEqual(offenders, [], "这些日志可能写出带 token 的 URI:\n" + "\n".join(offenders))

    def test_on_fail_and_navigation_logs_redact(self):
        self.assertIn(
            'log("加载失败 %s: %s" % (redact_uri(uri), getattr(error, "message", error)))', SRC)
        for kind in ("新窗口外链交给系统浏览器", "拒绝在 WebView 打开非面板 URL",
                     "新窗口打开面板 URL", "外部导航交给系统浏览器", "拦截非白名单导航"):
            self.assertIn(kind, SRC)


if __name__ == "__main__":
    unittest.main()
