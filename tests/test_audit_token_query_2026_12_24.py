# -*- coding: utf-8 -*-
"""外部审计（2026-12-24）P2-3 回归：`?token=` 只允许登录入口（HTTP 级，真起面板）。

审计问题：`authguard.supplied()` 对任意请求都接受 `?token=`，而设计是「访问
`/?token=...&next=...` 换 HttpOnly cookie 后 303」。口令跟着任意 API URL 会进浏览器
历史、代理日志或 Referer，扩大暴露面。

修复后的语义：
- 登录入口只有 `GET /` 与 `GET /index.html`：有效 `?token=` → 303 + Set-Cookie +
  白名单内 Location（口令不再留在地址栏）；无效 next 回落 `/`。
- `/api/*`、`/api/agent/*`、`/chat`、`/chat.html`、静态资源、POST 一律不把 query
  token 当凭据：页面/静态 → 401 登录页，API → 401 JSON；都不下发 cookie。
- `X-Panel-Token` / `Authorization: Bearer` / 登录换来的 HttpOnly cookie 照常可用。
- 未配置 `[panel] token` 的本机模式完全不变（query 既不触发登录也不导致拒绝）。
- `/api/ping` 的 AUTH-01 免 token 存活探测不变。
"""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import authguard  # noqa: E402

TOKEN = "audit-p2-3-token"

BASE_CONF = """[models]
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

[sandbox]
level = off

[panel]
token = {token}
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _raw(port: int, method: str, path: str, body=None, headers=None):
    """一次连接只发一个请求，返回 (status, body, headers)，不跟随 303。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, resp.read(), dict(resp.getheaders())
    finally:
        conn.close()


class _PanelCase(unittest.TestCase):
    """真起面板子进程（临时 conf/data/log），每个子类一份。"""

    token = TOKEN

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="audit-token-query-"))
        ws = cls.tmp / "ws"
        ws.mkdir()
        cls.conf = cls.tmp / "llama.conf.ini"
        cls.conf.write_text(
            BASE_CONF.format(workspace=ws, token=cls.token), encoding="utf-8")
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        data = cls.tmp / "data"
        data.mkdir()
        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(cls.conf),
            "LLAMA_PANEL_DATA": str(data),
            "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log"),
            "LLAMA_PANEL_BACKUPS": str(cls.tmp / "backups"),
        })
        cls.spawn_log = cls.tmp / "panel-spawn.log"
        cls.spawn_fh = open(cls.spawn_log, "wb")
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(cls.port)],
            env=env, cwd=str(ROOT), stdout=cls.spawn_fh, stderr=subprocess.STDOUT)
        try:
            cls._wait_ready()
        except Exception:
            cls._stop()
            raise

    @classmethod
    def _wait_ready(cls, timeout=40):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                cls.spawn_fh.flush()
                raise RuntimeError("panel exited: " + cls.spawn_log.read_text(
                    encoding="utf-8", errors="replace")[-2000:])
            try:
                with urllib.request.urlopen(cls.base + "/api/ping", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.25)
        raise RuntimeError("panel not ready in 40s")

    @classmethod
    def _stop(cls):
        if getattr(cls, "proc", None) and cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
                cls.proc.wait(timeout=5)
        try:
            cls.spawn_fh.close()
        except Exception:
            pass
        shutil.rmtree(str(getattr(cls, "tmp", "")), ignore_errors=True)

    @classmethod
    def tearDownClass(cls):
        cls._stop()

    def _get(self, path, headers=None):
        return _raw(self.port, "GET", path, headers=headers)

    def _post(self, path, body=None, headers=None):
        return _raw(self.port, "POST", path, body=body, headers=headers)


class TokenQueryScopeTest(_PanelCase):
    """配了 token：登录入口照常换 cookie；其余路径的 query token 一律不作凭据。"""

    token = TOKEN

    def _login_cookie(self, path=None):
        status, raw, headers = self._get(path or f"/?token={TOKEN}")
        self.assertEqual(status, 303, raw[:200])
        cookie = headers.get("Set-Cookie", "")
        self.assertIn(authguard.COOKIE_NAME + "=", cookie)
        self.assertIn("HttpOnly", cookie)
        return cookie.split(";")[0]

    def test_root_login_exchanges_token_for_cookie_then_works(self):
        status, raw, headers = self._get(f"/?token={TOKEN}")
        self.assertEqual(status, 303)
        self.assertEqual(raw, b"")
        self.assertEqual(headers.get("Location"), "/")
        self.assertIn("no-store", headers.get("Cache-Control", ""))
        self.assertIn("script-src 'self'", headers.get("Content-Security-Policy", ""))
        cookie = headers.get("Set-Cookie", "")
        self.assertIn(authguard.COOKIE_NAME + "=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn(TOKEN, headers.get("Location", ""))
        name_value = cookie.split(";")[0]

        # 换来的 cookie 对 API 与页面都有效，不用再在 URL 里带 token。
        status2, raw2, _h2 = self._get("/api/state", {"Cookie": name_value})
        self.assertEqual(status2, 200)
        self.assertTrue(json.loads(raw2.decode("utf-8"))["auth"]["enabled"])
        status3, _raw3, _h3 = self._get("/chat", {"Cookie": name_value})
        self.assertEqual(status3, 200)
        status4, _raw4, _h4 = self._get("/", {"Cookie": name_value})
        self.assertEqual(status4, 200)

        # 没有 cookie 时 API 仍是 401（cookie 是唯一来源，不是 query 放行的）。
        status5, _raw5, _h5 = self._get("/api/state")
        self.assertEqual(status5, 401)

    def test_login_entry_next_whitelist(self):
        for page in ("/chat", "/chat.html", "/index.html"):
            status, _raw_b, headers = self._get(
                f"/?token={TOKEN}&next=" + urllib.parse.quote(page, safe=""))
            self.assertEqual(status, 303, page)
            self.assertEqual(headers.get("Location"), page)
            self.assertIn(authguard.COOKIE_NAME + "=", headers.get("Set-Cookie", ""))
        for bad in ("//evil.example", "http://evil.example/", "/api/state", "/chat/"):
            status, _raw_b, headers = self._get(
                "/?token=" + TOKEN + "&next=" + urllib.parse.quote(bad, safe=""))
            self.assertEqual(status, 303, bad)
            self.assertEqual(headers.get("Location"), "/", bad)
            self.assertEqual(headers.get("Set-Cookie", "").count(authguard.COOKIE_NAME), 1)

    def test_index_html_is_login_entry(self):
        status, raw, headers = self._get(f"/index.html?token={TOKEN}")
        self.assertEqual(status, 303)
        self.assertEqual(raw, b"")
        self.assertEqual(headers.get("Location"), "/")
        self.assertIn(authguard.COOKIE_NAME + "=", headers.get("Set-Cookie", ""))
        status2, _raw2, headers2 = self._get(f"/index.html?token={TOKEN}&next=%2Fchat")
        self.assertEqual(status2, 303)
        self.assertEqual(headers2.get("Location"), "/chat")

    def test_api_state_query_token_is_rejected(self):
        status, raw, headers = self._get(f"/api/state?token={TOKEN}")
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("Set-Cookie", ""), "")
        text = raw.decode("utf-8", "replace")
        payload = json.loads(text)
        self.assertIn("口令", payload.get("error", ""))
        self.assertNotIn("auth", payload)
        self.assertNotIn(TOKEN, text, "401 响应不能回显口令")

        # 无/错凭据仍 401；header / Bearer / cookie 仍可用（即使 URL 上带着 query token）。
        self.assertEqual(self._get("/api/state")[0], 401)
        self.assertEqual(self._get("/api/state?token=wrong")[0], 401)
        self.assertEqual(
            self._get(f"/api/state?token={TOKEN}", {"X-Panel-Token": TOKEN})[0], 200)
        self.assertEqual(
            self._get(f"/api/state?token={TOKEN}",
                      {"Authorization": f"Bearer {TOKEN}"})[0], 200)
        # query 是错的但 header 是对的：header 说了算，query 不干扰。
        self.assertEqual(
            self._get("/api/state?token=wrong", {"X-Panel-Token": TOKEN})[0], 200)
        cookie = self._login_cookie()
        self.assertEqual(self._get("/api/state?token=wrong", {"Cookie": cookie})[0], 200)

        # 状态变更类 POST 也不能靠 query token 认证（/api/sandbox 若被放行会真的改级别）。
        status, raw, headers = self._post(f"/api/sandbox?token={TOKEN}", {"level": "L1"})
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("Set-Cookie", ""), "")
        self.assertIn("口令", json.loads(raw.decode("utf-8")).get("error", ""))
        self.assertNotIn(TOKEN, raw.decode("utf-8", "replace"))
        # 级别没有被改动：仍然能用 header 正常读状态，sandbox 仍为 off。
        status2, raw2, _h2 = self._get("/api/sandbox", {"X-Panel-Token": TOKEN})
        self.assertEqual(status2, 200)
        self.assertEqual(json.loads(raw2.decode("utf-8")).get("requested"), "off")

    def test_agent_api_query_token_is_rejected(self):
        for path in (
                f"/api/agent/context?conv=c1&token={TOKEN}",
                f"/api/agent/archive?conv=c1&ref=abc&token={TOKEN}",
                f"/api/agent/attachment?id=0123456789abcdef&token={TOKEN}"):
            status, raw, headers = self._get(path)
            self.assertEqual(status, 401, path)
            self.assertEqual(headers.get("Set-Cookie", ""), "", path)
            payload = json.loads(raw.decode("utf-8"))
            self.assertIn("口令", payload.get("error", ""), path)
            self.assertNotIn(TOKEN, raw.decode("utf-8", "replace"), path)
        for path, body in (
                (f"/api/agent/cancel?token={TOKEN}", {"conv": "c1"}),
                (f"/api/agent/runs?token={TOKEN}", {}),
                (f"/api/agent/run?token={TOKEN}", {})):
            status, raw, headers = self._post(path, body)
            self.assertEqual(status, 401, path)
            self.assertEqual(headers.get("Set-Cookie", ""), "", path)
            payload = json.loads(raw.decode("utf-8"))
            self.assertIn("口令", payload.get("error", ""), path)
            self.assertNotIn("found", payload, path)

        # 同样的 agent 接口，带 header/Bearer 正常进入路由（不是 401）。
        status, raw, _h = self._post("/api/agent/runs?token=" + TOKEN, {},
                                     {"X-Panel-Token": TOKEN})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
        status2, raw2, _h2 = self._post("/api/agent/runs?token=" + TOKEN, {},
                                        {"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status2, 200)
        self.assertTrue(json.loads(raw2.decode("utf-8"))["ok"])
        cookie = self._login_cookie()
        status3, raw3, _h3 = self._post("/api/agent/runs?token=" + TOKEN, {},
                                        {"Cookie": cookie})
        self.assertEqual(status3, 200)
        self.assertTrue(json.loads(raw3.decode("utf-8"))["ok"])
        # GET agent 路由带 header 也能过闸（不存在的会话是 404 而不是 401）。
        status4, _raw4, _h4 = self._get(
            "/api/agent/context?conv=missing", {"X-Panel-Token": TOKEN})
        self.assertNotEqual(status4, 401)

    def test_chat_and_static_query_token_is_rejected(self):
        for path in (f"/chat?token={TOKEN}&next=%2Fchat", f"/chat?token={TOKEN}",
                     f"/chat.html?token={TOKEN}"):
            status, raw, headers = self._get(path)
            self.assertEqual(status, 401, path)
            self.assertEqual(headers.get("Set-Cookie", ""), "", path)
            self.assertIn("访问口令", raw.decode("utf-8", "replace"), path)
        for path in (f"/assets/chat/main.js?token={TOKEN}",
                     f"/ui-assets/ui/actions.js?token={TOKEN}",
                     f"/favicon.ico?token={TOKEN}"):
            status, raw, headers = self._get(path)
            self.assertEqual(status, 401, path)
            self.assertEqual(headers.get("Set-Cookie", ""), "", path)
            self.assertIn("访问口令", raw.decode("utf-8", "replace"), path)
        # POST 不是登录入口：POST /?token= 不换 cookie。
        status, raw, headers = self._post(f"/?token={TOKEN}", {})
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("Set-Cookie", ""), "")
        self.assertIn("访问口令", raw.decode("utf-8", "replace"))

        # cookie 仍可访问页面与静态资源（只有 query 不再算凭据）。
        cookie = self._login_cookie()
        self.assertEqual(self._get("/chat", {"Cookie": cookie})[0], 200)
        status2, raw2, headers2 = self._get(
            "/assets/chat/main.js", {"Cookie": cookie})
        self.assertEqual(status2, 200)
        self.assertIn("javascript", headers2.get("Content-Type", ""))
        self.assertTrue(raw2)

    def test_ping_exemption_unchanged(self):
        for path in ("/api/ping", f"/api/ping?token={TOKEN}", "/api/ping?token=wrong"):
            status, raw, headers = self._get(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"], path)
            self.assertEqual(headers.get("Set-Cookie", ""), "", path)


class NoTokenModeTest(_PanelCase):
    """没配 [panel] token：本机默认模式不变——query 不触发登录，也不导致拒绝。"""

    token = ""

    def test_no_token_mode_allows_query_urls_without_login_flow(self):
        status, raw, headers = self._get(f"/?token={TOKEN}")
        self.assertEqual(status, 200, "无 token 模式不应把 ?token= 当登录入口去 303")
        self.assertEqual(headers.get("Set-Cookie", ""), "")
        self.assertIn(b"<html", raw.lower()[:1000])

        status2, raw2, headers2 = self._get(f"/chat?token={TOKEN}")
        self.assertEqual(status2, 200)
        self.assertEqual(headers2.get("Set-Cookie", ""), "")

        status3, raw3, headers3 = self._get(f"/api/state?token={TOKEN}")
        self.assertEqual(status3, 200)
        self.assertFalse(json.loads(raw3.decode("utf-8"))["auth"]["enabled"])
        self.assertEqual(headers3.get("Set-Cookie", ""), "")

        status4, raw4, headers4 = self._get(f"/api/sessions?token={TOKEN}")
        self.assertEqual(status4, 200)
        self.assertEqual(headers4.get("Set-Cookie", ""), "")

        status5, raw5, _h5 = self._post(f"/api/agent/runs?token={TOKEN}", {})
        self.assertEqual(status5, 200)
        self.assertTrue(json.loads(raw5.decode("utf-8"))["ok"])

        status6, raw6, _h6 = self._get(f"/assets/chat/main.js?token={TOKEN}")
        self.assertEqual(status6, 200)
        self.assertTrue(raw6)

        status7, raw7, headers7 = self._get("/")
        self.assertEqual(status7, 200)
        self.assertEqual(headers7.get("Set-Cookie", ""), "")


if __name__ == "__main__":
    unittest.main()
