# -*- coding: utf-8 -*-
"""保活开关不再阻塞请求线程（审计 P2-7）。

旧实现 set_keepalive() 末尾 keepalive_state(force=True) 会再跑一次 PowerShell（约 2s），
/api/keepalive 与 /api/exit 都被拖住；现在只置缓存 + 异步刷新。
"""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import proc_server  # noqa: E402


class _Done:
    returncode = 0
    stdout = b""
    stderr = b""


class KeepaliveAsyncTest(unittest.TestCase):
    def setUp(self):
        self._old_cache = proc_server._KA_CACHE
        proc_server._KA_CACHE = {"data": {"enabled": False, "state": "disabled"},
                                 "at": 0.0, "busy": False}
        self.addCleanup(self._restore)

    def _restore(self):
        proc_server._KA_CACHE = self._old_cache

    def test_set_keepalive_returns_immediately(self):
        refreshed = []
        with mock.patch.object(proc_server, "IS_WIN", True), \
             mock.patch.object(proc_server.subprocess, "run", return_value=_Done()), \
             mock.patch.object(proc_server, "_keepalive_refresh_async",
                               side_effect=lambda: refreshed.append(1)):
            started = time.time()
            result = proc_server.set_keepalive(True)
            elapsed = time.time() - started
        self.assertLess(elapsed, 0.5, "不能在请求线程里同步等 PowerShell")
        self.assertTrue(result["ok"])
        self.assertTrue(result["state"]["enabled"])
        self.assertEqual(refreshed, [1], "要触发后台刷新去确认真实状态")

    def test_set_keepalive_reports_failure(self):
        class _Fail:
            returncode = 1
            stdout = b""
            stderr = b"denied"

        with mock.patch.object(proc_server, "IS_WIN", True), \
             mock.patch.object(proc_server.subprocess, "run", return_value=_Fail()), \
             mock.patch.object(proc_server, "_keepalive_refresh_async", lambda: None):
            result = proc_server.set_keepalive(False)
        self.assertFalse(result["ok"])
        self.assertIn("denied", result["output"])

    def test_cached_state_never_queries(self):
        with mock.patch.object(proc_server, "_keepalive_query",
                               side_effect=AssertionError("不该同步查询")):
            got = proc_server.keepalive_cached()
        self.assertEqual(got, {"enabled": False, "state": "disabled"})

    def test_cached_state_empty_without_data(self):
        proc_server._KA_CACHE = {"data": None, "at": 0.0, "busy": False}
        self.assertEqual(proc_server.keepalive_cached(), {})


if __name__ == "__main__":
    unittest.main()
