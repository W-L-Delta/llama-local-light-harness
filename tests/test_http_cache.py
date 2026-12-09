# -*- coding: utf-8 -*-
"""缓存头（审计 P2-3）：一条响应只能有一个 Cache-Control。

以前 `_send()` 硬发 `no-store`，背景图路由又用 extra 追加
`public, max-age=31536000, immutable` —— 双头之下 `no-store` 生效，长缓存形同虚设。
"""
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from httpbase import PanelHTTPBase  # noqa: E402


class _FakeHandler:
    def __init__(self):
        self.headers = []
        self.wfile = io.BytesIO()
        self.status = None

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.headers.append((name.lower(), value))

    def end_headers(self):
        pass


def _send(extra=None):
    handler = _FakeHandler()
    PanelHTTPBase._send(handler, 200, b"x", "text/plain", extra)
    return handler, [v for k, v in handler.headers if k == "cache-control"]


class CacheHeaderTest(unittest.TestCase):
    def test_default_is_single_no_store(self):
        _, values = _send()
        self.assertEqual(values, ["no-store"])

    def test_explicit_cache_control_wins(self):
        _, values = _send([("Cache-Control", "public, max-age=31536000, immutable")])
        self.assertEqual(values, ["public, max-age=31536000, immutable"],
                         "显式给了 Cache-Control 就不能再追加 no-store")

    def test_other_extra_headers_still_passed(self):
        handler, _ = _send([("Set-Cookie", "a=b")])
        self.assertIn(("set-cookie", "a=b"), handler.headers)


if __name__ == "__main__":
    unittest.main()
