# -*- coding: utf-8 -*-
"""浏览器冒烟测试夹具：临时面板、可编排的假上游与无头浏览器脚本调用。

`test_browser_sse_smoke.py` 的全部场景共用这里的 `BrowserSmokeBase`：
- 临时面板使用独立的临时配置/数据目录（`LLAMA_PANEL_CONF` / `LLAMA_PANEL_DATA`），
  面板日志也写临时目录，不污染仓库 `panel/panel.log`；
- 假上游按用例脚本回放 SSE 帧（`answer_round` / `tool_round`），可设每帧延迟；
- `_run_smoke()` 调 `scripts/dev/browser_sse_smoke.mjs`，解析最后一行 JSON。

没有浏览器或没有 node 时自动 skip；CDP 起不来（退出码 3）也 skip ——
不能因为环境缺件让整套测试红掉。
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
workspace = {ws}

# 浏览器 smoke 只验证聊天/面板链路，不测真实沙箱；显式关闭以免依赖平台能力与耗时。
[sandbox]
level = off

[gpu]
tools_level = full
# 浏览器冒烟要覆盖写工具的审批弹窗与硬刷新恢复：T1 的 write_file 免询问次数为 0。
trust = t1

[server]
alias = qwen
port = {port}
"""


def _sse(obj):
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def answer_round(text):
    return [
        {"choices": [{"delta": {"content": text}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
    ]


def tool_round(name, args, call_id="call_1"):
    return [
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
        }]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(size)
        scripts = getattr(self.server, "scripts", None) or []
        script = scripts.pop(0) if scripts else answer_round("浏览器收到")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        delay = float(getattr(self.server, "delay", 0.0) or 0.0)
        try:
            before_first = float(getattr(self.server, "delay_before", 0.0) or 0.0)
            if before_first:
                time.sleep(before_first)
            for obj in script:
                self.wfile.write(_sse(obj))
                self.wfile.flush()
                if delay:
                    time.sleep(delay)
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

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


class BrowserSmokeBase(unittest.TestCase):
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
        cls._write_index()

        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        cls.upstream.scripts = []
        cls.upstream.delay = 0.0
        cls.upstream.delay_before = 0.0
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        upstream_port = cls.upstream.server_address[1]

        conf = cls.tmp / "llama.conf.ini"
        conf.write_text(CONF.format(ws=str(cls.ws).replace("\\", "/"), port=upstream_port),
                        encoding="utf-8")

        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(conf),
            "LLAMA_PANEL_DATA": str(cls.data),
            # B-19：面板日志写临时目录，不污染仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log"),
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
    def _write_index(cls, perm=None, conv="c1"):
        index = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": conv,
            "workspaces": [{"id": "w1", "name": "冒烟", "folder": str(cls.ws).replace("\\", "/"),
                            "includeListing": False,
                            "convs": [{"id": conv, "perm": perm, "model": "qwen"}]}],
        }
        (cls.data / "chat-sessions.json").write_text(json.dumps(index, ensure_ascii=False),
                                                     encoding="utf-8")
        for name in ("c1.json", "c2.json", "c3.json", "c4.json", "c5.json"):
            (cls.data / "session-messages" / name).unlink(missing_ok=True)
        # 审批状态也要清：kind 模式下批准过一类工具，后续同类调用就不问了
        (cls.data / "approval-state.json").unlink(missing_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.panel.terminate()
        try:
            cls.panel.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.panel.kill()
        cls.panel_log.close()
        cls.upstream.shutdown()
        cls.upstream.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _reset(self, *, perm=None, scripts=None, delay=0.0, delay_before=0.0, conv="c1"):
        self._write_index(perm=perm, conv=conv)
        self.upstream.scripts = list(scripts or [])
        self.upstream.delay = delay
        self.upstream.delay_before = delay_before

    def _run_smoke(self, mode, path, extra=(), conv="c1"):
        proc = subprocess.run(
            [self.node, str(SCRIPT),
             "--url", f"http://127.0.0.1:{self.panel_port}{path}",
             "--browser", self.browser,
             "--mode", mode,
             "--cdp-port", str(_free_port()),
             "--conv", conv,
             "--prompt", "浏览器冒烟：你好",
             "--timeout", "45000",
             *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
        )
        if proc.returncode == 3:
            self.skipTest("浏览器环境不可用（CDP 起不来）：" + (proc.stderr or "").strip()[:300])
        self.assertEqual(proc.returncode, 0, f"浏览器冒烟失败：\n{proc.stdout}\n{proc.stderr}")
        return json.loads(proc.stdout.strip().splitlines()[-1])
