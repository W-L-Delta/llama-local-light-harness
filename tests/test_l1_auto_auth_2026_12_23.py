# -*- coding: utf-8 -*-
"""L1 自动口令 + 自动登录：authguard 生成/引导与 l1auth 策略单测。

覆盖 ensure_token（真实临时 CONF）、safe_next/login_url 白名单与编码、
l1auth.requires_token / ensure_* 策略、open_browser 日志脱敏。
HTTP 集成见 test_l1_auto_auth_http_2026_12_23；接口/守卫/启动见 test_l1_auto_auth_guard_2026_12_23。
"""
import re
import shutil
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from config import parse_conf  # noqa: E402
from core import authguard, l1auth, proc_panel, sandbox  # noqa: E402

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")


# ---------------------------------------------------------------------------
# authguard.ensure_token / safe_next / login_url
# ---------------------------------------------------------------------------

CONF_TMP_TEXT = """[models]
active = base

[panel]
token =
note = keep me

[tools]
workspace = C:/tmp/ws
"""


class EnsureTokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="l1-token-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text(CONF_TMP_TEXT, encoding="utf-8")
        saved = dict(authguard._TOKEN_CACHE)
        authguard._TOKEN_CACHE.update({"key": None, "token": ""})
        self.addCleanup(lambda: authguard._TOKEN_CACHE.update(saved))
        for target in ("core.authguard.CONF", "config.CONF"):
            patcher = mock.patch(target, self.conf)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_generates_writes_and_reuses_token(self):
        token = authguard.ensure_token()
        self.assertRegex(token, TOKEN_RE)
        raw = self.conf.read_text(encoding="utf-8")
        self.assertRegex(raw, rf"(?m)^token\s*=\s*{re.escape(token)}\s*$")
        self.assertIn("note = keep me", raw)
        self.assertIn("workspace = C:/tmp/ws", raw)
        self.assertEqual(parse_conf(self.conf)["panel"]["token"], token)
        # 第二次：已有 token，原样返回、不重写。
        before = self.conf.read_bytes()
        self.assertEqual(authguard.ensure_token(), token)
        self.assertEqual(self.conf.read_bytes(), before)

    def test_default_factory_is_token_urlsafe_32(self):
        with mock.patch.object(authguard.secrets, "token_urlsafe",
                               return_value="z" * 43) as gen:
            self.assertEqual(authguard.ensure_token(), "z" * 43)
        gen.assert_called_once_with(32)

    def test_explicit_token_is_never_overwritten(self):
        self.conf.write_text(
            CONF_TMP_TEXT.replace("token =", "token =  explicit-token "), encoding="utf-8")
        authguard._TOKEN_CACHE.update({"key": None, "token": ""})
        with mock.patch("config.update_conf") as upd:
            self.assertEqual(authguard.ensure_token(), "explicit-token")
            upd.assert_not_called()
        self.assertIn("token =  explicit-token ", self.conf.read_text(encoding="utf-8"))

    def test_token_factory_injection(self):
        self.assertEqual(authguard.ensure_token(token_factory=lambda: "fixed-token"),
                         "fixed-token")
        self.assertEqual(parse_conf(self.conf)["panel"]["token"], "fixed-token")

    def test_update_conf_failure_raises_without_leaking_candidate(self):
        candidate = "TOK-LEAK-9f2"
        with mock.patch("config.update_conf",
                        side_effect=OSError("disk full for " + candidate)):
            with self.assertRaises(authguard.TokenError) as ctx:
                authguard.ensure_token(token_factory=lambda: candidate)
        msg = str(ctx.exception)
        self.assertIn("无法自动生成访问口令（[panel] token）", msg)
        self.assertNotIn(candidate, msg)
        self.assertEqual(parse_conf(self.conf)["panel"]["token"], "")
        self.assertEqual(authguard.panel_token(), "")

    def test_unreadable_after_write_raises(self):
        with mock.patch("config.update_conf") as _noop:
            with self.assertRaises(authguard.TokenError) as ctx:
                authguard.ensure_token(token_factory=lambda: "TOK-NOT-WRITTEN")
        msg = str(ctx.exception)
        self.assertIn("写入后读回不一致", msg)
        self.assertNotIn("TOK-NOT-WRITTEN", msg)

    def test_factory_exception_wrapped(self):
        def boom():
            raise RuntimeError("rand failed")
        with self.assertRaises(authguard.TokenError) as ctx:
            authguard.ensure_token(token_factory=boom)
        self.assertIn("无法自动生成访问口令", str(ctx.exception))


class SafeNextLoginUrlTest(unittest.TestCase):
    def test_safe_next_exact_whitelist(self):
        for good in ("/", "/chat", "/chat.html", "/index.html"):
            self.assertEqual(authguard.safe_next(good), good)
        self.assertEqual(authguard.safe_next(["/chat"]), "/chat")
        self.assertEqual(authguard.safe_next(["/chat", "//evil"]), "/chat")
        for bad in (None, "", 123, [], ["//evil"], "//evil.example", "http://evil",
                    "https://evil/chat", "/api/state", "/api/x", "/chat/", "/chat?x=1",
                    " /chat", "/chat ", "/chat\\evil", "/\\evil", "%2Fchat", "/CHAT"):
            self.assertEqual(authguard.safe_next(bad), "/", repr(bad))

    def test_login_url_without_token_is_plain_site_path(self):
        with mock.patch.object(authguard, "panel_token", return_value=""):
            self.assertEqual(authguard.login_url("http://127.0.0.1:8090"),
                             "http://127.0.0.1:8090/")
            self.assertEqual(authguard.login_url("http://127.0.0.1:8090/"),
                             "http://127.0.0.1:8090/")
            self.assertEqual(authguard.login_url("http://127.0.0.1:8090", "/chat"),
                             "http://127.0.0.1:8090/chat")
            self.assertEqual(authguard.login_url("http://127.0.0.1:8090", "//evil"),
                             "http://127.0.0.1:8090/")

    def test_login_url_with_token_encodes_and_whitelists_next(self):
        token = "a+b&c=d/中文"
        with mock.patch.object(authguard, "panel_token", return_value=token):
            url = authguard.login_url("http://127.0.0.1:8090/", "/chat")
        parsed = urllib.parse.urlparse(url)
        self.assertEqual((parsed.scheme, parsed.netloc, parsed.path),
                         ("http", "127.0.0.1:8090", "/"))
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(qs["token"], [token])
        self.assertEqual(qs["next"], ["/chat"])
        self.assertNotIn(" ", url)
        self.assertNotIn("中文", url)

    def test_login_url_bad_or_missing_next_falls_back_to_root(self):
        with mock.patch.object(authguard, "panel_token", return_value="tok"):
            for raw in (None, "//evil", "http://evil/", "/api/state", "/chat/"):
                url = authguard.login_url("http://127.0.0.1:8090", raw)
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                self.assertEqual(qs["next"], ["/"], repr(raw))
            url = authguard.login_url("http://127.0.0.1:8090")
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            self.assertEqual(qs["next"], ["/"])
            self.assertEqual(qs["token"], ["tok"])


class OpenBrowserRedactionTest(unittest.TestCase):
    def test_redact_url(self):
        self.assertEqual(
            proc_panel.redact_url(
                "http://127.0.0.1:8090/?token=SECRET&next=%2Fchat"),
            "http://127.0.0.1:8090/?token=***&next=%2Fchat")
        self.assertEqual(
            proc_panel.redact_url("http://127.0.0.1:8090/chat?x=1&token=SECRET#frag"),
            "http://127.0.0.1:8090/chat?x=1&token=***#frag")
        self.assertEqual(proc_panel.redact_url("http://127.0.0.1:8090/chat"),
                         "http://127.0.0.1:8090/chat")

    def test_open_browser_opens_real_url_but_logs_redacted(self):
        url = "http://127.0.0.1:8090/?token=SECRET-TOKEN&next=%2Fchat"
        logs = []
        with mock.patch("webbrowser.open") as opened, \
                mock.patch.object(proc_panel, "log", side_effect=logs.append):
            proc_panel.open_browser(url)
        opened.assert_called_once_with(url)
        joined = "\n".join(logs)
        self.assertNotIn("SECRET-TOKEN", joined)
        self.assertIn("token=***", joined)
        self.assertIn("next=%2Fchat", joined)

    def test_open_browser_error_log_is_redacted(self):
        logs = []
        with mock.patch("webbrowser.open",
                        side_effect=RuntimeError("boom ?token=SECRET-TOKEN")), \
                mock.patch.object(proc_panel, "log", side_effect=logs.append):
            proc_panel.open_browser("http://127.0.0.1:8090/?token=SECRET-TOKEN")
        self.assertNotIn("SECRET-TOKEN", "\n".join(logs))


# ---------------------------------------------------------------------------
# l1auth 策略
# ---------------------------------------------------------------------------

class L1AuthPolicyTest(unittest.TestCase):
    def test_normalize_requested_public_wrapper(self):
        self.assertEqual(l1auth.normalize_requested("L1"), "L1")
        self.assertEqual(l1auth.normalize_requested("l2"), "L2")
        self.assertEqual(l1auth.normalize_requested(""), "off")
        self.assertIsNone(l1auth.normalize_requested("bogus"))
        self.assertEqual(sandbox.normalize_requested("file"), "L1")
        self.assertEqual(sandbox.normalize_requested("off"), "off")

    def test_requires_token_requested_l1_is_true_without_probe(self):
        with mock.patch.object(l1auth.sandbox.engine, "status",
                               side_effect=AssertionError("L1 不应探测")):
            self.assertTrue(l1auth.requires_token({"sandbox": {"level": "L1"}}))
            self.assertTrue(l1auth.requires_token({"sandbox": {"level": "l1"}}))
            self.assertTrue(l1auth.requires_token({"sandbox": {"level": "file"}}))

    def test_requires_token_off_does_not_probe(self):
        for level in ("off", "0", "false", "L0", "none"):
            with mock.patch.object(l1auth.sandbox.engine, "status",
                                   side_effect=AssertionError("off 不应探测")):
                self.assertFalse(l1auth.requires_token({"sandbox": {"level": level}}))

    def test_requires_token_requested_l2_effective_l2(self):
        with mock.patch.object(l1auth.sandbox.engine, "status",
                               return_value={"effective": "L2"}) as st:
            self.assertFalse(l1auth.requires_token({"sandbox": {"level": "L2"}}))
        st.assert_called_once()

    def test_requires_token_l2_or_l3_effective_l1(self):
        for level in ("L2", "L3"):
            with mock.patch.object(l1auth.sandbox.engine, "status",
                                   return_value={"effective": "L1"}):
                self.assertTrue(l1auth.requires_token({"sandbox": {"level": level}}), level)

    def test_requires_token_probe_error_is_conservative_for_requested_l1(self):
        with mock.patch.object(l1auth.sandbox.engine, "status",
                               side_effect=RuntimeError("probe boom")):
            self.assertFalse(l1auth.requires_token({"sandbox": {"level": "L2"}}))
            self.assertFalse(l1auth.requires_token({"sandbox": {"level": "L3"}}))
            self.assertTrue(l1auth.requires_token({"sandbox": {"level": "L1"}}))

    def test_requires_token_unknown_default_is_l2(self):
        with mock.patch.object(l1auth.sandbox.engine, "status",
                               return_value={"effective": "L2"}):
            self.assertFalse(l1auth.requires_token({}))
        with mock.patch.object(l1auth.sandbox.engine, "status",
                               return_value={"effective": "L1"}):
            self.assertTrue(l1auth.requires_token({}))

    def test_ensure_for_level_only_generates_for_l1(self):
        with mock.patch.object(authguard, "ensure_token", return_value="GEN") as gen, \
                mock.patch.object(authguard, "panel_token", return_value="EXIST"):
            for raw in ("L1", "l1", "1", "file", "文件"):
                self.assertEqual(l1auth.ensure_for_level(raw), "GEN", raw)
            self.assertEqual(gen.call_count, 5)
            gen.reset_mock()
            for raw in ("off", "L2", "L3", "", None, "bogus"):
                self.assertEqual(l1auth.ensure_for_level(raw), "EXIST", raw)
            gen.assert_not_called()

    def test_ensure_for_current_gates_on_requires_token(self):
        with mock.patch.object(l1auth, "requires_token", return_value=True), \
                mock.patch.object(authguard, "ensure_token", return_value="GEN") as gen, \
                mock.patch.object(authguard, "panel_token", return_value="EXIST"):
            self.assertEqual(l1auth.ensure_for_current({"sandbox": {"level": "L1"}}), "GEN")
            gen.assert_called_once()
        with mock.patch.object(l1auth, "requires_token", return_value=False), \
                mock.patch.object(authguard, "ensure_token", return_value="GEN") as gen, \
                mock.patch.object(authguard, "panel_token", return_value="EXIST"):
            self.assertEqual(l1auth.ensure_for_current({"sandbox": {"level": "L2"}}), "EXIST")
            gen.assert_not_called()

    def test_l1_auth_error_is_token_error(self):
        self.assertTrue(issubclass(l1auth.L1AuthError, authguard.TokenError))

    def test_real_temp_conf_generate_only_for_l1(self):
        tmp = Path(tempfile.mkdtemp(prefix="l1-policy-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        conf = tmp / "llama.conf.ini"
        conf.write_text("[panel]\ntoken =\n", encoding="utf-8")
        saved = dict(authguard._TOKEN_CACHE)
        authguard._TOKEN_CACHE.update({"key": None, "token": ""})
        self.addCleanup(lambda: authguard._TOKEN_CACHE.update(saved))
        with mock.patch.object(authguard, "CONF", conf), \
                mock.patch("config.CONF", conf):
            self.assertEqual(l1auth.ensure_for_level("L2"), "")
            self.assertEqual(authguard.panel_token(), "")
            self.assertEqual(conf.read_text(encoding="utf-8"), "[panel]\ntoken =\n")
            generated = l1auth.ensure_for_level("L1")
            self.assertRegex(generated, TOKEN_RE)
            self.assertEqual(l1auth.ensure_for_level("L1"), generated)
            self.assertEqual(l1auth.ensure_for_level("L3"), generated)

if __name__ == "__main__":
    unittest.main()
