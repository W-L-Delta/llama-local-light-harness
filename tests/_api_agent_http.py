# -*- coding: utf-8 -*-
"""`/api/agent/*` 真 HTTP 契约测试的共享夹具（非测试模块：名字不以 test 开头）。

起临时工作区 / 配置 / 数据目录 / 假上游与真面板子进程，供
`test_api_agent_http.py`（刷新/续传/取消/并发）与
`test_api_agent_http_contracts.py`（run/stream/上传/持久化/删除/重新生成/附件/语言/老会话）
两个测试模块复用。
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
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


CONF = """[tools]
level = read
workspace = {ws}

# 真实 HTTP 契约测试只验证接口与回合链路，不测真实沙箱；显式关闭以免依赖平台能力与耗时。
[sandbox]
level = off

[gpu]
tools_level = full
# 契约测试要验证写工具被服务端审批拦住：T1 的 write_file 免询问次数为 0。
trust = t1

[server]
alias = qwen
port = {port}
"""


def _sse(obj):
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def tool_round(name, args, call_id="call_1"):
    return [
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
        }]}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]


def answer_round(text):
    return [
        {"choices": [{"delta": {"content": text}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 9, "completion_tokens": 3}},
    ]


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(size)
        self.server.requests.append(json.loads(raw.decode("utf-8") or "{}"))
        chunks = self.server.scripts.pop(0) if self.server.scripts else answer_round("（无脚本）")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        delay = float(getattr(self.server, "delay", 0.0) or 0.0)
        try:
            for item in chunks:
                self.wfile.write(_sse(item))
                self.wfile.flush()
                if delay:
                    time.sleep(delay)
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # 客户端中途断开：这正是中断用例要的，别往 stderr 刷栈
            return

    def log_message(self, *args):
        pass


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class AgentApiContractCase(unittest.TestCase):
    """每个用例独立的临时工作区 / 配置 / 数据目录 / 假上游 / 面板进程。"""

    scripts: list = []

    @staticmethod
    def _repo_log_snapshot():
        """仓库 panel/panel.log* 的大小+mtime（B-19 守卫：测试不得写仓库日志）。"""
        out = {}
        for p in sorted((ROOT / "panel").glob("panel.log*")):
            try:
                st = p.stat()
            except OSError:
                continue
            out[p.name] = (st.st_size, st.st_mtime_ns)
        return out

    def _assert_repo_logs_unchanged(self):
        self.assertEqual(
            self._repo_log_snapshot(), self._repo_log_before,
            "测试运行改动了仓库 panel/panel.log*（B-19：面板子进程必须设 LLAMA_PANEL_LOG）")

    def setUp(self):
        self._repo_log_before = self._repo_log_snapshot()
        self.addCleanup(self._assert_repo_logs_unchanged)
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-api-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        (self.ws / "README.md").write_text("这是说明文件。", encoding="utf-8")
        self.data = self.tmp / "data"
        self.data.mkdir()
        self._start_upstream()
        self._write_conf()
        self._write_index(perm=None)
        self._start_panel()

    # -- 环境 ----------------------------------------------------------

    def _start_upstream(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        self.upstream.requests = []
        self.upstream.scripts = list(self.scripts)
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.upstream_port = self.upstream.server_address[1]

    def _write_conf(self):
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text(CONF.format(ws=str(self.ws).replace("\\", "/"),
                                         port=self.upstream_port), encoding="utf-8")

    def _write_index(self, perm=None):
        index = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": "c1",
            "workspaces": [{
                "id": "w1", "name": "测试", "folder": str(self.ws).replace("\\", "/"),
                "includeListing": False,
                "convs": [{"id": "c1", "perm": perm, "model": "qwen"}],
            }],
        }
        (self.data / "chat-sessions.json").write_text(
            json.dumps(index, ensure_ascii=False), encoding="utf-8")

    def _start_panel(self):
        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(self.conf),
            "LLAMA_PANEL_DATA": str(self.data),
            # B-19：panel.log 写到临时目录；否则真面板进程会把日志写进仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(self.tmp / "panel-app.log"),
            "PYTHONIOENCODING": "utf-8",
        })
        self.panel_port = _free_port()
        self.base = f"http://127.0.0.1:{self.panel_port}"
        log = open(self.tmp / "panel.log", "wb")
        self.addCleanup(log.close)
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(self.panel_port)],
            env=env, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
        )
        self.addCleanup(self._stop, proc)
        deadline = time.time() + 40
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("面板退出了：" + self._panel_log_tail(4000))
            try:
                with urllib.request.urlopen(self.base + "/api/state", timeout=2) as resp:
                    if resp.status == 200:
                        return
            except Exception:  # noqa: BLE001
                time.sleep(0.3)
        raise RuntimeError("面板 40 秒内没起来")

    def _stop(self, proc):
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    def _panel_log_tail(self, limit=2500):
        """失败信息里带上面板日志尾巴：并发 500 只有那里能看到真实异常。

        stdout/stderr 在 `panel.log`；`panelpaths.log()` 写到 `panel-app.log`
        （B-19：LLAMA_PANEL_LOG 注入临时目录），失败信息两份都带上。
        """
        parts = []
        for name in ("panel-app.log", "panel.log"):
            try:
                text = (self.tmp / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if text:
                parts.append(f"\n--- {name} ---\n" + text[-limit:])
        return "".join(parts) or "\n（没有 panel.log）"

    def _post(self, path, body, timeout=60):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data,
                                     headers={"Content-Type": "application/json"}, method="POST")
        return urllib.request.urlopen(req, timeout=timeout)

    def _post_json(self, path, body):
        try:
            with self._post(path, body) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def _post_sse(self, path, body):
        with self._post(path, body) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
            raw = b""
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                raw += chunk
        frames = []
        for block in raw.decode("utf-8").split("\n\n"):
            if not block.strip():
                continue
            head, _, data = block.partition("\ndata: ")
            frames.append((head.replace("event: ", "").strip(), json.loads(data.strip())))
        return frames
