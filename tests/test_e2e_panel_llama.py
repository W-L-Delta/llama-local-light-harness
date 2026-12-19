# -*- coding: utf-8 -*-
"""最小 E2E：真面板进程 → 假 llama-server（W4-39 / 二-8）。

为什么值得单独一条：聊天请求是浏览器直连 llama-server 的，面板自己只在
`/api/test` 这类运维入口碰上游。以前这条契约（模型 id、messages、max_tokens、
stream=False）只靠手测，改坏了没人知道。这里用真 HTTP 假上游把契约钉住。
"""
import json
import os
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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _FakeLlama(BaseHTTPRequestHandler):
    """只实现面板会碰的三个只读入口 + chat/completions。"""

    seen = []
    # 按顺序消费的脚本：每项可设 completion_tokens / prompt_tokens / predicted_per_second / content；
    # 为空时使用默认的 1-token "pong" 响应（契约测试用）。
    plan = []

    def log_message(self, *args):   # 静音
        pass

    def _json(self, payload, status=200):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/health"):
            return self._json({"status": "ok"})
        if self.path.startswith("/v1/models"):
            return self._json({"object": "list", "data": [{
                "id": "fake-model", "object": "model", "meta": {"n_ctx": 2048}}]})
        if self.path.startswith("/props"):
            return self._json({"model_path": "fake.gguf", "model_alias": "fake-model"})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path.startswith("/v1/chat/completions"):
            _FakeLlama.seen.append(body)
            item = _FakeLlama.plan.pop(0) if _FakeLlama.plan else None
            if item is None:
                return self._json({
                    "choices": [{"message": {"role": "assistant", "content": "pong"},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 1},
                    "timings": {"predicted_ms": 1.0},
                })
            completion = int(item.get("completion_tokens", 1))
            prompt_tokens = int(item.get("prompt_tokens", 3))
            tps = item.get("predicted_per_second")
            if tps:
                timings = {"predicted_n": completion,
                           "predicted_ms": completion / float(tps) * 1000.0,
                           "predicted_per_second": float(tps)}
            else:
                timings = {"predicted_ms": float(item.get("predicted_ms", 1.0))}
            return self._json({
                "choices": [{"message": {"role": "assistant", "content": item.get("content", "pong")},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion},
                "timings": timings,
            })
        return self._json({"error": "not found"}, 404)


class PanelLlamaContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _FakeLlama.seen = []
        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLlama)
        cls.upstream_port = cls.upstream.server_address[1]
        cls.up_thread = threading.Thread(target=cls.upstream.serve_forever, daemon=True)
        cls.up_thread.start()

        cls.tmp = Path(tempfile.mkdtemp(prefix="panel-e2e-"))
        (cls.tmp / "data").mkdir()
        model = cls.tmp / "fake.gguf"
        model.write_bytes(b"GGUF\x00\x00\x00\x00")
        cls.conf = cls.tmp / "llama.conf.ini"
        cls.conf.write_text(
            "[models]\nactive = base\n\n[model]\nmodel = %s\n\n"
            "[server]\nhost = 127.0.0.1\nport = %d\nthreads = 2\nparallel = 1\n\n"
            "[gpu]\nn_gpu_layers = 0\nctx_size = 2048\n"
            % (model, cls.upstream_port), encoding="utf-8")

        cls.port = _free_port()
        cls.base = "http://127.0.0.1:%d" % cls.port
        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(cls.conf),
            "LLAMA_PANEL_DATA": str(cls.tmp / "data"),
            # B-19：面板日志写临时目录，不污染仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log"),
        })
        cls.log = open(cls.tmp / "panel.log", "wb")
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(cls.port)],
            env=env, cwd=str(ROOT), stdout=cls.log, stderr=subprocess.STDOUT)
        cls._wait_ready()

    @classmethod
    def _wait_ready(cls, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                cls.log.flush()
                raise RuntimeError(cls.log.name + ":\n" +
                                   Path(cls.log.name).read_text(errors="replace")[-2000:])
            try:
                with urllib.request.urlopen(cls.base + "/api/ping", timeout=1):
                    return
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("panel not ready")

    @classmethod
    def tearDownClass(cls):
        if cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        try:
            cls.log.close()
        except Exception:
            pass
        cls.upstream.shutdown()
        cls.upstream.server_close()
        import shutil
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _post(self, path, payload):
        req = urllib.request.Request(
            self.base + path, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            with exc:      # 不关会留 ResourceWarning
                return exc.code, json.loads(exc.read() or b"{}")

    def test_test_endpoint_sends_expected_upstream_request(self):
        status, body = self._post("/api/test", {"prompt": "ping", "max_tokens": 16})
        self.assertEqual(status, 200, body)
        self.assertIn("pong", json.dumps(body))
        self.assertTrue(_FakeLlama.seen, "面板没有打到上游")
        sent = _FakeLlama.seen[-1]
        self.assertEqual(sent.get("model"), "fake-model")      # 用 /v1/models 的 id，不是别名
        self.assertEqual(sent["messages"], [{"role": "user", "content": "ping"}])
        self.assertEqual(sent.get("max_tokens"), 16)
        self.assertIs(sent.get("stream"), False)               # 运维自检不走流式

    def test_test_endpoint_medians_samples_and_records_actual_depth(self):
        _FakeLlama.plan = [
            {"completion_tokens": 8, "predicted_per_second": 100.0, "prompt_tokens": 4},   # warmup
            {"completion_tokens": 16, "predicted_per_second": 30.0, "prompt_tokens": 4, "content": "a"},
            {"completion_tokens": 16, "predicted_per_second": 50.0, "prompt_tokens": 4, "content": "b"},
            {"completion_tokens": 16, "predicted_per_second": 40.0, "prompt_tokens": 4, "content": "c"},
        ]
        try:
            status, body = self._post("/api/test", {"prompt": "ping", "max_tokens": 16})
        finally:
            _FakeLlama.plan = []
        self.assertEqual(status, 200, body)
        self.assertEqual(body["sample_count"], 3)
        self.assertEqual(body["tps"], 40.0)        # median(30, 50, 40) = 40
        self.assertEqual(body["tps_min"], 30.0)
        self.assertEqual(body["tps_max"], 50.0)
        self.assertEqual(body["completion_tokens"], 16)
        self.assertEqual(body["decode_ms"], 400)   # 16 tokens / 40 tok/s
        self.assertEqual(body["tested_depth"], 20)  # 4 prompt + 16 completion
        self.assertEqual(body["max_ctx"], 2048)
        self.assertEqual(body["samples"][0]["tps"], 30.0)
        bench = json.loads((self.tmp / "data" / "bench.json").read_text(encoding="utf-8"))
        entry = bench["base"]
        self.assertEqual(entry["tps"], 40.0)
        self.assertEqual(entry["ctx"], 20)
        self.assertEqual(entry["tested_depth"], 20)
        self.assertEqual(entry["max_ctx"], 2048)
        self.assertEqual(entry["sample_count"], 3)
        self.assertEqual(entry["kind"], "chat_quick")
        self.assertEqual(entry["tps_min"], 30.0)
        self.assertEqual(entry["tps_max"], 50.0)

    def test_upstream_down_is_reported_not_crashed(self):
        # 把 conf 临时指向一个没人监听的端口：面板必须回 409/502，而不是 500 或挂住。
        # 不用关掉假上游，避免测试之间互相影响（unittest 顺序不保证）。
        original = self.conf.read_text(encoding="utf-8")
        dead = _free_port()
        try:
            self.conf.write_text(original.replace("port = %d" % self.upstream_port,
                                                 "port = %d" % dead), encoding="utf-8")
            status, body = self._post("/api/test", {"prompt": "x"})
            self.assertIn(status, (409, 502), body)
        finally:
            self.conf.write_text(original, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
