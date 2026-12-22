# -*- coding: utf-8 -*-
"""重试装饰器本身的行为：成功即返回、瞬时失败重试、用尽后仍抛错。"""
import unittest

try:
    from _retry import retry
except ImportError:  # pragma: no cover - 从 repo 根直跑 tests.<module> 时走这里
    from tests._retry import retry


class RetryTest(unittest.TestCase):
    def test_returns_on_first_success(self):
        calls = []

        class T(unittest.TestCase):
            @retry(times=3, delay=0)
            def boom(self):
                calls.append(1)
                return "ok"
        self.assertEqual(T().boom(), "ok")
        self.assertEqual(len(calls), 1)

    def test_retries_transient_failure(self):
        calls = []

        class T(unittest.TestCase):
            @retry(times=3, delay=0)
            def flaky(self):
                calls.append(1)
                if len(calls) < 3:
                    raise AssertionError("transient")
                return "ok"
        self.assertEqual(T().flaky(), "ok")
        self.assertEqual(len(calls), 3)

    def test_raises_after_exhausting(self):
        calls = []

        class T(unittest.TestCase):
            @retry(times=2, delay=0)
            def always(self):
                calls.append(1)
                raise TimeoutError("slow")
        with self.assertRaises(TimeoutError):
            T().always()
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
