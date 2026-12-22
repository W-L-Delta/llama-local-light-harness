# -*- coding: utf-8 -*-
"""API 冒烟测试的共享夹具：起临时面板子进程、等待就绪、发 HTTP 请求。"""
import json
import shutil
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _spawn_panel(env, port, tmp):
    """起一个面板子进程，stdout/stderr 落到临时文件。

    以前用 PIPE 但整场不读，子进程输出超过管道缓冲（Windows 64KB）
    就会把面板阻塞在 write 上，测试 30 秒后报 "panel not ready"。写文件既不会
    阻塞，又保留了失败时的诊断输出。
    """
    log_path = Path(tmp) / "panel-spawn.log"
    handle = open(log_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(port)],
        env=env, cwd=str(ROOT), stdout=handle, stderr=subprocess.STDOUT,
    )
    return proc, handle, log_path


class PanelSmokeBase(unittest.TestCase):
    """临时面板子进程的生命周期与 JSON 请求辅助。"""

    REQUEST_TIMEOUT = 10

    @classmethod
    def _wait_ready(cls, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                cls.spawn_fh.flush()
                raise RuntimeError("panel exited: " + cls.spawn_log.read_text(
                    encoding="utf-8", errors="replace")[-2000:])
            try:
                with urllib.request.urlopen(cls.base + "/api/state", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.3)
        raise RuntimeError("panel not ready in 30s")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "proc", None) and cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        try:
            cls.spawn_fh.close()
        except Exception:
            pass
        shutil.rmtree(getattr(cls, "tmp", ""), ignore_errors=True)

    def _request(self, path, method="GET", body=None, raw_body=None):
        headers = {}
        data = None
        if raw_body is not None:
            data = raw_body.encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.REQUEST_TIMEOUT) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read()
            finally:
                exc.close()

    def _json(self, path, method="GET", body=None, raw_body=None):
        status, raw = self._request(path, method, body, raw_body)
        return status, json.loads(raw.decode("utf-8") or "{}")
