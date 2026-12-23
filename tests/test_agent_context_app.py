# -*- coding: utf-8 -*-
"""`app.main` 启动时 best-effort 调用 `context_archive.cleanup()` 的接线测试。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))


def _free_port() -> int:
    import socket
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class AppCleanupTest(unittest.TestCase):
    """`app.main` 启动时调用 context_archive.cleanup()（best-effort）。"""

    def setUp(self):
        import app as panel_app
        self.panel_app = panel_app
        self.tmp = Path(tempfile.mkdtemp(prefix="ctx-app-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text("[panel]\ntoken = explicit\n", encoding="utf-8")
        self.launcher = self.tmp / "launcher.ps1"
        self.launcher.write_text("", encoding="utf-8")
        self.port = _free_port()
        saved = (panel_app.PANEL_PORT, panel_app.SERVER,
                 panel_app.Handler.panel_port, panel_app.Handler.bind_host)

        def restore():
            (panel_app.PANEL_PORT, panel_app.SERVER,
             panel_app.Handler.panel_port, panel_app.Handler.bind_host) = saved
        self.addCleanup(restore)

    def _run_main(self, cleanup):
        panel_app = self.panel_app

        class DummyTimer:
            def __init__(self, delay, fn):
                self.delay, self.fn = delay, fn

            def start(self):
                pass

        class DummyServer:
            daemon_threads = False

            def __init__(self, addr, handler):
                self.addr = addr

            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                pass

        logs = []
        patches = [
            mock.patch.object(panel_app, "CONF", self.conf),
            mock.patch.object(panel_app, "LAUNCHER", self.launcher),
            mock.patch.object(panel_app, "log", logs.append),
            mock.patch.object(panel_app, "IS_WIN", True),
            mock.patch.object(panel_app.l1auth, "ensure_for_current", return_value="explicit"),
            mock.patch.object(panel_app.authguard, "panel_token", return_value="explicit"),
            mock.patch.object(panel_app.authguard, "warning", return_value=""),
            mock.patch.object(panel_app, "panel_running", return_value=False),
            mock.patch.object(panel_app, "ThreadingHTTPServer", DummyServer),
            mock.patch.object(panel_app.threading, "Timer", DummyTimer),
            mock.patch.object(panel_app.sandbox, "cleanup_on_startup",
                              return_value={"supported": False}),
            mock.patch.object(panel_app.sandbox, "cleanup_on_exit",
                              return_value={"supported": False}),
            mock.patch.object(panel_app, "_keepalive_refresh_async", lambda: None),
            mock.patch.object(panel_app, "restore_keepalive_async", lambda: None),
            mock.patch.object(panel_app.context_archive, "cleanup", cleanup),
            mock.patch.object(sys, "argv", ["app.py", "--port", str(self.port)]),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        return panel_app.main(), logs

    def test_startup_calls_archive_cleanup(self):
        calls = []
        code, _logs = self._run_main(lambda: calls.append(True) or {"removed": 2, "bytes": 99})
        self.assertEqual(code, 0)
        self.assertEqual(calls, [True])

    def test_startup_cleanup_failure_is_logged_not_fatal(self):
        def boom():
            raise RuntimeError("archive cleanup boom")

        code, logs = self._run_main(boom)
        self.assertEqual(code, 0)
        self.assertTrue(any("上下文归档启动清理失败" in str(x) for x in logs), logs)


if __name__ == "__main__":
    unittest.main()
