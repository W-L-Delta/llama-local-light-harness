# -*- coding: utf-8 -*-
"""500 脱敏（审计 Q4 / P3-9）：客户端只拿「内部错误 + 错误号」。

以前 do_GET / do_POST 的兜底 except 把 `f"{type(exc).__name__}: {exc}"` 直接回给
客户端——异常类名、绝对路径、内部结构全送出去。现在只回错误号，真话进 panel.log。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import app  # noqa: E402


class _FakeHandler:
    """只实现 _error：internal_error 只用到这一个方法。"""

    def __init__(self):
        self.calls = []

    def _error(self, message, code):
        self.calls.append((message, code))
        return code, message


class InternalErrorTest(unittest.TestCase):
    def test_only_error_id_reaches_client(self):
        handler = _FakeHandler()
        logged = []
        with mock.patch.object(app, "log", lambda *a, **k: logged.append(" ".join(str(x) for x in a))):
            code, message = app.internal_error(handler, ValueError("C:\\secret\\path"))

        self.assertEqual(code, 500)
        self.assertIn("内部错误", message)
        # 客户端拿不到异常类名、路径、内部细节
        self.assertNotIn("ValueError", message)
        self.assertNotIn("secret", message)
        self.assertNotIn("C:\\", message)

        # 日志里必须有真话（类名 + 路径 + 堆栈）
        joined = "\n".join(logged)
        self.assertIn("ValueError", joined)
        self.assertIn("C:\\secret\\path", joined)

        # 错误号是把界面截图和日志对上的钥匙
        err_id = message.split("错误号 ")[1].rstrip("）")
        self.assertIn(err_id, joined)
        self.assertGreaterEqual(len(err_id), 8)

    def test_two_error_ids_differ(self):
        a = app.internal_error(_FakeHandler(), RuntimeError("a"))
        b = app.internal_error(_FakeHandler(), RuntimeError("b"))
        self.assertNotEqual(a[1], b[1])

    def test_client_disconnect_is_not_an_internal_error(self):
        """B-19：客户端断连（WinError 10053/10054、ConnectionReset…）不记「内部错误」Traceback。"""
        for exc in (ConnectionResetError(10054, "reset"),
                    ConnectionAbortedError(10053, "aborted"),
                    BrokenPipeError(32, "pipe")):
            handler = _FakeHandler()
            logged = []
            with mock.patch.object(app, "log",
                                   lambda *a, _logged=logged, **k: _logged.append(
                                       " ".join(str(x) for x in a))):
                out = app.internal_error(handler, exc)
            self.assertIsNone(out, f"{exc!r} 不应再往断开的连接回 500")
            self.assertEqual(handler.calls, [])
            joined = "\n".join(logged)
            self.assertNotIn("内部错误", joined)
            self.assertNotIn("Traceback", joined)
            self.assertIn("客户端已断开", joined)

    def test_real_oserror_still_logs_internal_error(self):
        import errno

        handler = _FakeHandler()
        logged = []
        with mock.patch.object(app, "log", lambda *a, **k: logged.append(" ".join(str(x) for x in a))):
            code, message = app.internal_error(handler, OSError(errno.EIO, "disk failure"))
        self.assertEqual(code, 500)
        self.assertIn("内部错误", message)
        self.assertIn("OSError", "\n".join(logged))


class CallSiteTest(unittest.TestCase):
    """静态守卫：两个兜底 except 都必须走 internal_error，且旧的拼接写法不许回流。"""

    def test_both_500_paths_are_redacted(self):
        src = (ROOT / "panel" / "app.py").read_text(encoding="utf-8")
        self.assertEqual(src.count("return internal_error(self, exc)"), 2)
        # 旧的拼接写法不许回流（docstring 里的举例不算：只盯真正回给客户端的那一行）
        self.assertNotIn('_error(f"{type(exc).__name__}: {exc}", 500)', src)


if __name__ == "__main__":
    unittest.main()
