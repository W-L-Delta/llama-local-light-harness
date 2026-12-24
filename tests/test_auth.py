# -*- coding: utf-8 -*-
"""面板鉴权：可选 token + 共享主机提示。

分两层：
1. 纯函数单测（快，覆盖各种凭证来源与优先级）
2. 一个真起面板的集成测试（证明 _guard 真的拦住了，而不只是函数写对了）
"""
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import authguard  # noqa: E402
from core import proc_panel  # noqa: E402
from httpbase import PanelHTTPBase  # noqa: E402

TOKEN = "s3cret-token"


class _FakeGuardHandler:
    """只实现 _guard() 用到的属性/方法，用来单测统一入口。"""

    panel_port = 8090
    bind_host = "127.0.0.1"
    command = "GET"

    def __init__(self, path, headers=None):
        self.path = path
        # 真实客户端（urllib / http.client / 浏览器）都会带 Host；这里默认补一个合法
        # Host，让 token / ping 用例只测自己关心的东西。缺 Host 的场景显式传 {}。
        self.headers = ({"Host": f"127.0.0.1:{self.panel_port}"} if headers is None
                        else dict(headers))
        self.replies = []

    def _error(self, message, status=400):
        self.replies.append((status, message))

    def _send(self, status, body, content_type, extra=None):
        self.replies.append((status, body))


class PingExemptionTest(unittest.TestCase):
    """AUTH-01：/api/ping 免 token（Host/Origin 校验保留），其它接口不受影响。"""

    def _guard(self, path, headers=None, token=TOKEN):
        handler = _FakeGuardHandler(path, headers)
        with mock.patch.object(authguard, "panel_token", return_value=token):
            ok = PanelHTTPBase._guard(handler)
        return ok, handler

    def test_ping_without_token_is_allowed(self):
        ok, handler = self._guard("/api/ping")
        self.assertTrue(ok)
        self.assertEqual(handler.replies, [])

    def test_ping_with_query_is_allowed(self):
        ok, _handler = self._guard("/api/ping?ts=1")
        self.assertTrue(ok)

    def test_other_api_still_requires_token(self):
        ok, handler = self._guard("/api/state")
        self.assertFalse(ok)
        self.assertEqual(handler.replies[0][0], 401)

    def test_page_still_needs_token(self):
        ok, handler = self._guard("/")
        self.assertFalse(ok)
        self.assertEqual(handler.replies[0][0], 401)
        self.assertIn("访问口令", handler.replies[0][1].decode("utf-8"))

    def test_ping_still_checks_host(self):
        ok, handler = self._guard("/api/ping", {"Host": "evil.example:8090"})
        self.assertFalse(ok, "ping 免 token 不等于放开反 DNS rebinding 的 Host 校验")
        self.assertEqual(handler.replies[0][0], 403)

    def test_ping_still_checks_origin(self):
        ok, handler = self._guard("/api/ping",
                                  {"Host": "127.0.0.1:8090", "Origin": "http://evil.example"})
        self.assertFalse(ok)
        self.assertEqual(handler.replies[0][0], 403)

    def test_no_token_configured_allows_everything(self):
        ok, _handler = self._guard("/api/state", token="")
        self.assertTrue(ok)

    def test_query_token_only_allowed_at_login_entry(self):
        # P2-3：?token= 只在 GET / 或 GET /index.html（登录入口）参与鉴权；
        # API、页面（/chat 等）、静态资源上的 query token 一律不算凭据。
        for path in (f"/api/state?token={TOKEN}", f"/api/agent/context?token={TOKEN}",
                     f"/chat?token={TOKEN}", f"/assets/chat/main.js?token={TOKEN}",
                     f"/favicon.ico?token={TOKEN}"):
            ok, handler = self._guard(path)
            self.assertFalse(ok, path)
            self.assertEqual(handler.replies[0][0], 401, path)
        for path in (f"/?token={TOKEN}", f"/index.html?token={TOKEN}"):
            ok, handler = self._guard(path)
            self.assertTrue(ok, (path, handler.replies))
        # POST 不是登录入口（登录交换只走 GET）。
        handler = _FakeGuardHandler(f"/?token={TOKEN}")
        handler.command = "POST"
        with mock.patch.object(authguard, "panel_token", return_value=TOKEN):
            ok = PanelHTTPBase._guard(handler)
        self.assertFalse(ok)
        self.assertEqual(handler.replies[0][0], 401)

    def test_query_token_works_with_header_or_cookie_on_api(self):
        # query token 被忽略，但 header / cookie 仍然照常认证 API。
        ok, _handler = self._guard(f"/api/state?token={TOKEN}",
                                   {"Host": "127.0.0.1:8090", "X-Panel-Token": TOKEN})
        self.assertTrue(ok)
        ok, _handler = self._guard(
            f"/api/state?token={TOKEN}",
            {"Host": "127.0.0.1:8090", "Cookie": f"llama_panel_token={TOKEN}"})
        self.assertTrue(ok)


class PanelRunningProbeTest(unittest.TestCase):
    """AUTH-01：探测 /api/ping 得到 401/403 也算面板存活（能回 HTTP 就说明在监听）。"""

    def _probe(self, **kwargs):
        with mock.patch.object(proc_panel, "http_json", **kwargs):
            return proc_panel.panel_running("127.0.0.1", 8090)

    def _http_error(self, code):
        return urllib.error.HTTPError("http://127.0.0.1:8090/api/ping", code,
                                      "err", None, None)

    def test_ok_body_is_alive(self):
        self.assertTrue(self._probe(return_value={"ok": True}))

    def test_not_ok_body_is_dead(self):
        self.assertFalse(self._probe(return_value={"ok": False}))
        self.assertFalse(self._probe(return_value=[]))

    def test_401_means_alive(self):
        self.assertTrue(self._probe(side_effect=self._http_error(401)))

    def test_403_means_alive(self):
        self.assertTrue(self._probe(side_effect=self._http_error(403)))

    def test_other_http_error_means_dead(self):
        self.assertFalse(self._probe(side_effect=self._http_error(500)))
        self.assertFalse(self._probe(side_effect=urllib.error.URLError("refused")))
        self.assertFalse(self._probe(side_effect=OSError("down")))


class SuppliedTest(unittest.TestCase):
    def test_bearer_wins(self):
        self.assertEqual(
            authguard.supplied({"Authorization": "Bearer abc"}, {}), "abc")

    def test_x_panel_token(self):
        self.assertEqual(authguard.supplied({"X-Panel-Token": "abc"}, {}), "abc")

    def test_cookie(self):
        self.assertEqual(
            authguard.supplied({"Cookie": "a=1; llama_panel_token=cookieval; b=2"}, {}), "cookieval")

    def test_query(self):
        self.assertEqual(authguard.supplied({}, {"token": ["qval"]}), "qval")

    def test_priority_bearer_over_cookie(self):
        headers = {"Authorization": "Bearer winner",
                   "Cookie": "llama_panel_token=loser"}
        self.assertEqual(authguard.supplied(headers, {}), "winner")

    def test_empty(self):
        self.assertEqual(authguard.supplied({}, {}), "")


class CheckTest(unittest.TestCase):
    def test_no_token_always_allows(self):
        self.assertTrue(authguard.check("", {}, {}))
        self.assertTrue(authguard.check("", {"X-Panel-Token": "whatever"}, {}))

    def test_correct_token(self):
        self.assertTrue(authguard.check(TOKEN, {"X-Panel-Token": TOKEN}, {}))
        self.assertTrue(authguard.check(TOKEN, {"Authorization": f"Bearer {TOKEN}"}, {}))
        self.assertTrue(authguard.check(TOKEN, {}, {"token": [TOKEN]}))

    def test_wrong_or_missing_token(self):
        self.assertFalse(authguard.check(TOKEN, {}, {}))
        self.assertFalse(authguard.check(TOKEN, {"X-Panel-Token": "nope"}, {}))
        self.assertFalse(authguard.check(TOKEN, {"Authorization": "Bearer nope"}, {}))

    def test_cookie_header_roundtrip(self):
        header = authguard.cookie_header(TOKEN)
        self.assertIn(authguard.COOKIE_NAME + "=", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Lax", header)
        name_value = header.split(";")[0]
        self.assertTrue(authguard.check(TOKEN, {"Cookie": name_value}, {}))


class LoginEntryTest(unittest.TestCase):
    """P2-3：只有 GET / 与 GET /index.html 是登录入口。"""

    def test_login_entries(self):
        for method, path in (("GET", "/"), ("get", "/index.html")):
            self.assertTrue(authguard.is_login_entry(method, path), (method, path))

    def test_other_methods_and_paths_are_not_login_entries(self):
        for method, path in (
                ("POST", "/"), ("POST", "/index.html"), ("GET", "/chat"),
                ("GET", "/chat.html"), ("GET", "/api/state"), ("GET", "/api/ping"),
                ("GET", "/assets/chat/main.js"), ("GET", "/ui-assets/ui/actions.js"),
                ("GET", "//"), ("GET", "/index.html/"), ("GET", "/?x=1"),
                ("GET", ""), ("HEAD", "/")):
            self.assertFalse(authguard.is_login_entry(method, path), (method, path))


class WarningTest(unittest.TestCase):
    def _with_homes(self, homes):
        return mock.patch.object(authguard, "_home_roots", return_value=homes)

    def test_single_user_is_quiet(self):
        with self._with_homes(["alice"]):
            self.assertEqual(authguard.warning({"panel": {"token": ""}}), "")

    def test_multi_user_warns_when_no_token(self):
        with self._with_homes(["alice", "bob"]):
            msg = authguard.warning({"panel": {"token": ""}})
        self.assertIn("2", msg)
        self.assertIn("token", msg)

    def test_multi_user_quiet_when_token_set(self):
        with self._with_homes(["alice", "bob"]):
            self.assertEqual(authguard.warning({"panel": {"token": "x"}}), "")

    def test_state_info(self):
        with self._with_homes(["alice", "bob"]):
            info = authguard.state_info({"panel": {"token": "x"}})
        self.assertEqual(info, {"enabled": True, "warning": ""})
        with self._with_homes(["alice", "bob"]):
            info = authguard.state_info({"panel": {"token": ""}})
        self.assertFalse(info["enabled"])
        self.assertTrue(info["warning"])


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


CONF_TEXT = """[models]
active = base

[model]
model = models/none.gguf

[server]
port = 8080
threads = 4

[gpu]
n_gpu_layers = 0
ctx_size = 4096

[tools]
level = read
workspace = {workspace}

[web]
enabled = false

[panel]
token = {token}
"""


class PanelAuthIntegrationTest(unittest.TestCase):
    """真的起一个带 token 的面板，验证 401/200 与 cookie 引导。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="panel-auth-"))
        data = cls.tmp / "data"
        data.mkdir()
        workspace = cls.tmp / "ws"
        workspace.mkdir()
        conf = cls.tmp / "llama.conf.ini"
        conf.write_text(CONF_TEXT.format(workspace=workspace, token=TOKEN), encoding="utf-8")
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"

        env = dict(os.environ)
        env.update({"LLAMA_CPP_ROOT": str(ROOT),
                    "LLAMA_PANEL_CONF": str(conf),
                    "LLAMA_PANEL_DATA": str(data),
                    # B-19：面板日志写临时目录，不污染仓库 panel/panel.log
                    "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log")})
        cls.spawn_log = cls.tmp / "panel-spawn.log"
        cls.spawn_fh = open(cls.spawn_log, "wb")
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(cls.port)],
            env=env, cwd=str(ROOT), stdout=cls.spawn_fh, stderr=subprocess.STDOUT)
        cls._wait_ready()

    @classmethod
    def _wait_ready(cls, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                # 审计 P2-14：PIPE 不排空会挂住子进程，这里改成写文件后读回来
                cls.spawn_fh.flush()
                raise RuntimeError("panel exited: " + cls.spawn_log.read_text(
                    encoding="utf-8", errors="replace")[-2000:])
            try:
                with urllib.request.urlopen(f"{cls.base}/", timeout=1):
                    return
            except urllib.error.HTTPError as exc:
                exc.close()     # 401 也说明服务起来了
                return
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("panel not ready")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        try:
            cls.spawn_fh.close()
        except Exception:
            pass
        import shutil
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _get(self, path, headers=None):
        req = urllib.request.Request(self.base + path,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read(), dict(exc.headers)
            finally:
                exc.close()

    def _raw_get(self, path, headers=None):
        """不跟随 303 的原始 GET：验证登录引导的响应本身。"""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read(), dict(resp.getheaders())
        finally:
            conn.close()

    def test_api_without_token_is_401(self):
        status, body, _ = self._get("/api/state")
        self.assertEqual(status, 401)
        self.assertIn("token", body.decode("utf-8", "replace"))

    def test_ping_without_token_is_200(self):
        """AUTH-01：配了口令后启动脚本不带 token 也能探测到面板在跑。"""
        status, body, _ = self._get("/api/ping")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body.decode("utf-8"))["ok"])

    def test_panel_running_true_for_token_panel(self):
        self.assertTrue(proc_panel.panel_running("127.0.0.1", self.port))

    def test_page_without_token_is_401_html(self):
        status, body, headers = self._get("/")
        self.assertEqual(status, 401)
        text = body.decode("utf-8", "replace")
        self.assertIn("访问口令", text)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        # 登录页也要带安全头（它和正常页面走同一个 _send）
        self.assertIn("script-src 'self'", headers.get("Content-Security-Policy", ""))

    def test_api_with_header_token(self):
        status, _body, _h = self._get("/api/state", {"X-Panel-Token": TOKEN})
        self.assertEqual(status, 200)

    def test_api_with_bearer_token(self):
        status, _body, _h = self._get("/api/state", {"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)

    def test_wrong_token_is_401(self):
        status, _body, _h = self._get("/api/state", {"X-Panel-Token": "wrong"})
        self.assertEqual(status, 401)

    def test_bootstrap_cookie_redirects_then_api(self):
        # 有效 ?token= 不再渲染页面：303 + cookie + Location，口令不留在地址栏里。
        status, body, headers = self._raw_get(f"/?token={TOKEN}")
        self.assertEqual(status, 303)
        self.assertEqual(body, b"")
        self.assertEqual(headers.get("Location"), "/")
        self.assertIn("no-store", headers.get("Cache-Control", ""))
        cookie = headers.get("Set-Cookie", "")
        self.assertIn(authguard.COOKIE_NAME, cookie)
        self.assertIn("HttpOnly", cookie)
        name_value = cookie.split(";")[0]
        status2, _b2, _h2 = self._get("/api/state", {"Cookie": name_value})
        self.assertEqual(status2, 200, "cookie 引导之后应该不用再带 token")
        status3, _b3, _h3 = self._get("/chat", {"Cookie": name_value})
        self.assertEqual(status3, 200, "cookie 对页面同样有效（不需要在 URL 带 token）")

    def test_bootstrap_next_whitelist(self):
        status, _body, headers = self._raw_get(f"/?token={TOKEN}&next=%2Fchat")
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/chat")
        self.assertIn("Set-Cookie", headers)
        for bad in ("//evil.example", "http://evil.example/", "/api/state", "/chat/"):
            status, _body, headers = self._raw_get(
                "/?token=" + TOKEN + "&next=" + urllib.parse.quote(bad, safe=""))
            self.assertEqual(status, 303, bad)
            self.assertEqual(headers.get("Location"), "/", bad)
            self.assertEqual(headers.get("Set-Cookie", "").count(authguard.COOKIE_NAME), 1)

    def test_index_html_is_also_a_login_entry(self):
        status, body, headers = self._raw_get(f"/index.html?token={TOKEN}")
        self.assertEqual(status, 303)
        self.assertEqual(body, b"")
        self.assertEqual(headers.get("Location"), "/")
        self.assertIn(authguard.COOKIE_NAME + "=", headers.get("Set-Cookie", ""))

    def test_chat_query_token_is_not_a_login_entry(self):
        # P2-3：/chat 只认 header / cookie；?token= 不再换 cookie，也不渲染页面。
        for path in (f"/chat?token={TOKEN}", f"/chat?token={TOKEN}&next=%2Fchat",
                     f"/chat.html?token={TOKEN}"):
            status, body, headers = self._raw_get(path)
            self.assertEqual(status, 401, path)
            self.assertEqual(headers.get("Set-Cookie", ""), "", path)
            self.assertIn("访问口令", body.decode("utf-8", "replace"), path)

    def test_static_query_token_is_rejected(self):
        for path in (f"/assets/chat/main.js?token={TOKEN}",
                     f"/ui-assets/ui/actions.js?token={TOKEN}",
                     f"/favicon.ico?token={TOKEN}"):
            status, body, headers = self._raw_get(path)
            self.assertEqual(status, 401, path)
            self.assertEqual(headers.get("Set-Cookie", ""), "", path)
            self.assertIn("访问口令", body.decode("utf-8", "replace"), path)

    def test_api_query_token_is_rejected(self):
        # P2-3：API 只认 X-Panel-Token / Authorization Bearer / cookie；query token 401。
        status, body, headers = self._get(f"/api/state?token={TOKEN}")
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("Set-Cookie", ""), "")
        payload = json.loads(body.decode("utf-8"))
        self.assertIn("token", payload.get("error", ""))
        self.assertNotIn("auth", payload)
        # header / cookie 仍可用（即使 URL 里还带着 query token）。
        status2, _b2, _h2 = self._get(f"/api/state?token={TOKEN}",
                                      {"X-Panel-Token": TOKEN})
        self.assertEqual(status2, 200)
        status3, _b3, _h3 = self._get(f"/api/state?token={TOKEN}",
                                      {"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status3, 200)

    def test_wrong_query_token_does_not_set_cookie(self):
        status, _body, headers = self._get("/?token=wrong")
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("Set-Cookie", ""), "")

    def test_state_reports_auth_enabled(self):
        status, body, _h = self._get("/api/state", {"X-Panel-Token": TOKEN})
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(data["auth"]["enabled"])


class NonAsciiTokenTest(unittest.TestCase):
    """口令含中文/emoji 时不能抛异常（以前 hmac.compare_digest 会 TypeError → 面板整个连不上）。"""

    def test_chinese_token_matches(self):
        from core import authguard
        headers = {"X-Panel-Token": "口令一"}
        self.assertTrue(authguard.check("口令一", headers))

    def test_chinese_token_mismatch(self):
        from core import authguard
        self.assertFalse(authguard.check("口令一", {"X-Panel-Token": "口令二"}))

    def test_mixed_and_emoji(self):
        from core import authguard
        token = "café-🔐-密码"
        self.assertTrue(authguard.check(token, {"X-Panel-Token": token}))

    def test_ascii_still_works(self):
        from core import authguard
        self.assertTrue(authguard.check("s3cret", {"X-Panel-Token": "s3cret"}))
        self.assertFalse(authguard.check("s3cret", {"X-Panel-Token": "other"}))


if __name__ == "__main__":
    unittest.main()
