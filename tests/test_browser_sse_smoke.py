# -*- coding: utf-8 -*-
"""用真无头浏览器验证「浏览器能消费服务端事件流」（`scripts/dev/browser_sse_smoke.mjs`）。

前面所有测试都只能证明服务端产出的 SSE 帧符合契约；**浏览器侧的解码**（fetch 流、
TextDecoder、跨 chunk 分帧）只有真浏览器能证明。这个测试起真面板 + 假上游，
再用 CDP 驱动无头 Edge 注入 `agent-client.js` 跑一轮。

没有浏览器或没有 node 时自动 skip —— 不能因为环境缺件让整套测试红掉。
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "dev" / "browser_sse_smoke.mjs"
BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

CONF = """[tools]
level = read
ceiling = full
workspace = {ws}

[server]
alias = qwen
port = {port}
"""


def _sse(obj):
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(size)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for obj in (
            {"choices": [{"delta": {"content": "浏览器"}}]},
            {"choices": [{"delta": {"content": "收到"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
        ):
            self.wfile.write(_sse(obj))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):
        pass


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _browser():
    for path in BROWSERS:
        if Path(path).is_file():
            return path
    return ""


class BrowserSseSmokeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        cls.browser = _browser()
        if not cls.node or not cls.browser:
            raise unittest.SkipTest("没有 node 或无头浏览器，跳过浏览器冒烟")
        if not SCRIPT.is_file():
            raise unittest.SkipTest("browser_sse_smoke.mjs 不见了")

        cls.tmp = Path(tempfile.mkdtemp(prefix="browser-smoke-"))
        cls.ws = cls.tmp / "ws"
        cls.ws.mkdir()
        cls.data = cls.tmp / "data"
        cls.data.mkdir()

        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        upstream_port = cls.upstream.server_address[1]

        conf = cls.tmp / "llama.conf.ini"
        conf.write_text(CONF.format(ws=str(cls.ws).replace("\\", "/"), port=upstream_port),
                        encoding="utf-8")
        index = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": "c1",
            "workspaces": [{"id": "w1", "name": "冒烟", "folder": str(cls.ws).replace("\\", "/"),
                            "includeListing": False,
                            "convs": [{"id": "c1", "perm": None, "model": "qwen"}]}],
        }
        (cls.data / "chat-sessions.json").write_text(json.dumps(index, ensure_ascii=False),
                                                     encoding="utf-8")

        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(conf),
            "LLAMA_PANEL_DATA": str(cls.data),
            "PYTHONIOENCODING": "utf-8",
        })
        cls.panel_port = _free_port()
        cls.panel_log = open(cls.tmp / "panel.log", "wb")
        cls.panel = subprocess.Popen(
            [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(cls.panel_port)],
            env=env, cwd=str(ROOT), stdout=cls.panel_log, stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                import urllib.request

                with urllib.request.urlopen(
                        f"http://127.0.0.1:{cls.panel_port}/api/state", timeout=2) as resp:
                    if resp.status == 200:
                        return
            except Exception:  # noqa: BLE001
                time.sleep(0.3)
        raise RuntimeError("面板没起来")

    @classmethod
    def tearDownClass(cls):
        cls.panel.terminate()
        try:
            cls.panel.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.panel.kill()
        cls.panel_log.close()
        for closer in (getattr(cls, "upstream", None),):
            if closer is not None:
                closer.shutdown()
                closer.server_close()
        if getattr(cls, "tmp", None):
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run_smoke(self, mode, url, timeout="60"):
        proc = subprocess.run(
            [self.node, str(SCRIPT),
             "--url", url,
             "--browser", self.browser,
             "--mode", mode,
             "--cdp-port", str(_free_port()),
             "--conv", "c1",
             "--prompt", "浏览器冒烟：你好",
             "--timeout", "45000"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        if proc.returncode == 3:
            self.skipTest("浏览器环境不可用（CDP 起不来）：" + (proc.stderr or "").strip()[:300])
        self.assertEqual(proc.returncode, 0, f"浏览器冒烟失败：\n{proc.stdout}\n{proc.stderr}")
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_browser_consumes_the_event_stream(self):
        payload = self._run_smoke("module", f"http://127.0.0.1:{self.panel_port}/api/ping")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["types"][0], "turn.started")
        self.assertEqual(payload["types"][-1], "turn.finished")
        self.assertIn("message.delta", payload["types"])
        self.assertEqual(payload["finish_reason"], "stop")
        self.assertEqual(payload["content"], "浏览器收到")

    def test_chat_page_end_to_end(self):
        """真聊天页：开开关 → 发一句 → 服务端写回 → 页面重新加载后能看到问答。"""
        payload = self._run_smoke("chat", f"http://127.0.0.1:{self.panel_port}/chat")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["user"], "浏览器冒烟：你好")
        self.assertEqual(payload["content"], "浏览器收到")
        self.assertEqual(payload["roles"], ["user", "assistant"])


if __name__ == "__main__":
    unittest.main()
