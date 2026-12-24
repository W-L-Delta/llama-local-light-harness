# -*- coding: utf-8 -*-
"""L1 自动口令 + 自动登录：真起面板的 HTTP 集成测试。

L1 启动自动写入 43 字符 token（保留其它配置）；无凭据 401 / ping 200；
登录入口（GET / 或 /index.html）的 ?token= → 303 + Set-Cookie + 白名单 Location；
无效 next 回落 /；错误 token 401；P2-3：其它路径（/api/*、/chat、静态）带 ?token=
不再认证（API 401 JSON / 页面 401 登录页），只认 X-Panel-Token / Bearer / cookie；
off → 切 L1 同响应种 cookie 并写 token，L1 → L2/off 保留 token。
"""
import http.client
import json
import os
import re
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

from config import parse_conf  # noqa: E402
from core import authguard  # noqa: E402

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")


# ---------------------------------------------------------------------------
# HTTP 集成：真起面板
# ---------------------------------------------------------------------------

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
level = {level}

[panel]
token = {token}
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _read_token(conf: Path) -> str:
    return str(parse_conf(conf).get("panel", {}).get("token", "") or "")


def _raw_http(port: int, method: str, path: str, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, raw, dict(resp.getheaders())
    finally:
        conn.close()


class _SpawnCase(unittest.TestCase):
    @classmethod
    def _start(cls, level: str, token: str):
        cls.tmp = Path(tempfile.mkdtemp(prefix="l1-auto-auth-"))
        ws = cls.tmp / "ws"
        ws.mkdir()
        cls.conf = cls.tmp / "llama.conf.ini"
        cls.conf.write_text(BASE_CONF.format(workspace=ws, level=level, token=token),
                            encoding="utf-8")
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
        cls.token = _read_token(cls.conf)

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


class StartupL1PanelTest(_SpawnCase):
    @classmethod
    def setUpClass(cls):
        cls._start("L1", "")

    @classmethod
    def tearDownClass(cls):
        cls._stop()

    def test_startup_auto_generates_token_and_preserves_conf(self):
        self.assertRegex(self.token, TOKEN_RE)
        raw = self.conf.read_text(encoding="utf-8")
        self.assertIn("token = " + self.token, raw)
        self.assertIn("level = L1", raw)
        self.assertIn("[tools]", raw)
        self.assertIn("[sandbox]", raw)

    def test_api_state_without_credentials_is_401(self):
        status, raw, _h = _raw_http(self.port, "GET", "/api/state")
        self.assertEqual(status, 401)
        self.assertIn("访问口令", raw.decode("utf-8", "replace"))

    def test_ping_without_credentials_is_200(self):
        status, raw, _h = _raw_http(self.port, "GET", "/api/ping")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])

    def test_pages_without_token_are_401_login_html(self):
        for path in ("/", "/chat"):
            status, raw, headers = _raw_http(self.port, "GET", path)
            self.assertEqual(status, 401, path)
            text = raw.decode("utf-8", "replace")
            self.assertIn("访问口令", text)
            self.assertIn("text/html", headers.get("Content-Type", ""))

    def test_valid_token_303_sets_cookie_then_api_works(self):
        status, raw, headers = _raw_http(self.port, "GET", "/?token=" + self.token)
        self.assertEqual(status, 303)
        self.assertEqual(raw, b"")
        self.assertEqual(headers.get("Location"), "/")
        self.assertIn("no-store", headers.get("Cache-Control", ""))
        self.assertIn("script-src 'self'", headers.get("Content-Security-Policy", ""))
        cookie = headers.get("Set-Cookie", "")
        self.assertIn(authguard.COOKIE_NAME + "=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        name_value = cookie.split(";")[0]
        status2, _b2, _h2 = _raw_http(self.port, "GET", "/api/state",
                                      headers={"Cookie": name_value})
        self.assertEqual(status2, 200)
        status3, _b3, _h3 = _raw_http(self.port, "GET", "/api/state")
        self.assertEqual(status3, 401)

    def test_chat_and_index_next_are_allowed(self):
        for page in ("/chat", "/chat.html", "/index.html"):
            status, _raw, headers = _raw_http(
                self.port, "GET",
                f"/?token={self.token}&next=" + urllib.parse.quote(page, safe=""))
            self.assertEqual(status, 303, page)
            self.assertEqual(headers.get("Location"), page)
            self.assertIn(authguard.COOKIE_NAME + "=", headers.get("Set-Cookie", ""))
        # GET /index.html 本身也是登录入口。
        status, _raw, headers = _raw_http(
            self.port, "GET", f"/index.html?token={self.token}")
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        self.assertIn(authguard.COOKIE_NAME + "=", headers.get("Set-Cookie", ""))
        # P2-3：/chat 不是登录入口；?token= 不能再换 cookie 或渲染页面。
        for path in (f"/chat?token={self.token}&next=%2Fchat",
                     f"/chat?token={self.token}", f"/chat.html?token={self.token}"):
            status, raw, headers = _raw_http(self.port, "GET", path)
            self.assertEqual(status, 401, path)
            self.assertEqual(headers.get("Set-Cookie", ""), "", path)
            self.assertIn("访问口令", raw.decode("utf-8", "replace"), path)

    def test_invalid_next_falls_back_to_root(self):
        for bad in ("//evil.example", "http://evil.example/", "/api/state", "/chat/",
                    "/chat?x=1", "javascript:alert(1)", "/\\evil"):
            status, _raw, headers = _raw_http(
                self.port, "GET", f"/?token={self.token}&next="
                + urllib.parse.quote(bad, safe=""))
            self.assertEqual(status, 303, bad)
            self.assertEqual(headers.get("Location"), "/", bad)
            self.assertEqual(headers.get("Set-Cookie", "").count(authguard.COOKIE_NAME), 1)

    def test_wrong_token_is_401_and_sets_no_cookie(self):
        for path in ("/?token=wrong", "/index.html?token=wrong", "/chat?token=wrong"):
            status, raw, headers = _raw_http(self.port, "GET", path)
            self.assertEqual(status, 401, path)
            self.assertEqual(headers.get("Set-Cookie", ""), "")
            self.assertIn("访问口令", raw.decode("utf-8", "replace"))

    def test_api_query_token_is_rejected(self):
        # P2-3：API 只认 X-Panel-Token / Authorization Bearer / cookie；?token= → 401 JSON。
        status, raw, headers = _raw_http(self.port, "GET", f"/api/state?token={self.token}")
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("Set-Cookie", ""), "")
        payload = json.loads(raw.decode("utf-8"))
        self.assertIn("访问口令", payload.get("error", ""))
        self.assertNotIn("auth", payload)
        # /api/ping 仍是免 token 的存活探测（不由 query token 认证）。
        status2, raw2, _h2 = _raw_http(self.port, "GET", f"/api/ping?token={self.token}")
        self.assertEqual(status2, 200)
        self.assertTrue(json.loads(raw2.decode("utf-8"))["ok"])
        # header 认证仍正常（即便 URL 里还带着 ?token=）。
        status3, raw3, _h3 = _raw_http(
            self.port, "GET", f"/api/state?token={self.token}",
            headers={"X-Panel-Token": self.token})
        self.assertEqual(status3, 200)
        self.assertIn("auth", json.loads(raw3.decode("utf-8")))

    def test_token_never_appears_in_panel_log(self):
        app_log = self.tmp / "panel-app.log"
        text = app_log.read_text(encoding="utf-8", errors="replace") if app_log.exists() else ""
        self.assertNotIn(self.token, text)
        self.assertIn("鉴权", text)


class SwitchToL1Test(_SpawnCase):
    @classmethod
    def setUpClass(cls):
        cls._start("off", "")

    @classmethod
    def tearDownClass(cls):
        cls._stop()

    def test_off_to_l1_to_l2_flow(self):
        # 1) off + 无 token：启动不生成 token，接口免凭据。
        self.assertEqual(self.token, "")
        status, _raw, _h = _raw_http(self.port, "GET", "/api/state")
        self.assertEqual(status, 200)

        # 2) 无凭据切 L1：同一响应种 cookie，配置写入 43 字符 token。
        status, raw, headers = _raw_http(self.port, "POST", "/api/sandbox",
                                         body={"level": "L1"})
        self.assertEqual(status, 200)
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["requested"], "L1")
        cookie = headers.get("Set-Cookie", "")
        self.assertIn(authguard.COOKIE_NAME + "=", cookie)
        self.assertIn("HttpOnly", cookie)
        token = _read_token(self.conf)
        self.assertRegex(token, TOKEN_RE)
        self.assertEqual(
            urllib.parse.unquote(cookie.split(";")[0].split("=", 1)[1]), token)

        # 3) cookie 生效：带 cookie 200，不带 401；ping 仍免 token。
        name_value = cookie.split(";")[0]
        status, _raw, _h = _raw_http(self.port, "GET", "/api/state",
                                     headers={"Cookie": name_value})
        self.assertEqual(status, 200)
        status, _raw, _h = _raw_http(self.port, "GET", "/api/state")
        self.assertEqual(status, 401)
        status, _raw, _h = _raw_http(self.port, "GET", "/api/ping")
        self.assertEqual(status, 200)

        # 4) 带 cookie 切回 L2：token 保留（不清除），旧 cookie 继续有效。
        status, raw, _h = _raw_http(self.port, "POST", "/api/sandbox",
                                    body={"level": "L2"}, headers={"Cookie": name_value})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["requested"], "L2")
        self.assertEqual(_read_token(self.conf), token)
        status, _raw, _h = _raw_http(self.port, "GET", "/api/state",
                                     headers={"Cookie": name_value})
        self.assertEqual(status, 200)
        status, _raw, _h = _raw_http(self.port, "GET", "/api/state")
        self.assertEqual(status, 401, "token 保留后无凭据仍应 401")

        # 5) 再切回 L1：同一 token 复用，响应再次带 cookie。
        status, raw, headers = _raw_http(self.port, "POST", "/api/sandbox",
                                         body={"level": "L1"},
                                         headers={"Cookie": name_value})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["requested"], "L1")
        self.assertIn(authguard.COOKIE_NAME + "=", headers.get("Set-Cookie", ""))
        self.assertEqual(_read_token(self.conf), token)

        # 6) 切 off 也不清 token（显式/自动 token 保留）。
        status, _raw, _h = _raw_http(self.port, "POST", "/api/sandbox",
                                     body={"level": "off"}, headers={"Cookie": name_value})
        self.assertEqual(status, 200)
        self.assertEqual(_read_token(self.conf), token)

if __name__ == "__main__":
    unittest.main()
