# -*- coding: utf-8 -*-
"""并发上限（审计 Q6/A-P3-8）：超过 16 个并发请求回 503，而不是无限拉线程。"""
import http.client
import sys
import threading
import time
import unittest

from _retry import retry
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import httpbase  # noqa: E402


class _Slow(httpbase.PanelHTTPBase):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        time.sleep(0.4)
        self._send(200, b"ok", "text/plain; charset=utf-8")


class _SwapOnGet(httpbase.PanelHTTPBase):
    """请求处理到一半时把模块级 _SLOTS 换掉，用来验证释放的是「自己拿到的那个」。"""

    protocol_version = "HTTP/1.1"
    swap = None

    def do_GET(self):
        httpbase._SLOTS = self.swap
        self._send(200, b"ok", "text/plain; charset=utf-8")


class _CountingSlots:
    """只统计 release 次数：旧实现在换全局后会错误地释放到它身上。"""

    def __init__(self, slots):
        self.inner = slots
        self.releases = 0

    def acquire(self, blocking=True):
        return self.inner.acquire(blocking=blocking)

    def release(self):
        self.releases += 1
        self.inner.release()


class ConcurrencyLimitTest(unittest.TestCase):
    def setUp(self):
        self._old_slots = httpbase._SLOTS
        self._srv = None

    def tearDown(self):
        httpbase._SLOTS = self._old_slots
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()

    def _serve(self, limit, handler=_Slow):
        # @retry 会重跑用例本体（不重跑 tearDown），第一次尝试起的服务器要在这里收掉，
        # 否则第二次会同时存在两个服务，旧线程还会把槽位释放到新信号量上。
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None
        httpbase._SLOTS = threading.BoundedSemaphore(limit)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        srv.daemon_threads = True
        self._srv = srv
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv.server_address[1]

    def _hit(self, port, out, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/", headers=headers or {})
            resp = conn.getresponse()
            out.append(resp.status)
            resp.read()
        except Exception:  # noqa: BLE001
            out.append(-1)
        finally:
            conn.close()

    @retry(times=2, delay=1.0)
    def test_over_limit_returns_503_and_recovers(self):
        port = self._serve(limit=2)
        statuses = []
        threads = [threading.Thread(target=self._hit, args=(port, statuses))
                   for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertIn(503, statuses, statuses)
        self.assertIn(200, statuses, statuses)
        # 槽位释放后还能正常服务
        again = []
        self._hit(port, again)
        self.assertEqual(again, [200])

    def test_release_targets_the_semaphore_it_acquired(self):
        """_SLOTS 在处理请求时被换掉，释放的也必须是当初 acquire 的那个。

        旧实现在 finally 里重新读模块全局：换掉之后 release 会打到新对象上，
        `BoundedSemaphore` 直接抛 "Semaphore released too many times"（CI 日志里出现过）。
        """
        counting = _CountingSlots(threading.BoundedSemaphore(4))
        _SwapOnGet.swap = counting
        port = self._serve(limit=1, handler=_SwapOnGet)
        out = []
        # 必须带 Connection: close —— 否则 keep-alive 会让同一个连接再进一次
        # handle_one_request，第二次会 acquire/释放换上去的信号量，断言就失去意义。
        self._hit(port, out, headers={"Connection": "close"})
        self.assertEqual(out, [200])
        # 正常实现下 counting 一次都不该被 release；给处理线程一点时间走完 finally
        time.sleep(0.5)
        self.assertEqual(counting.releases, 0,
                         "release 释放到了处理期间新换上的信号量上")


if __name__ == "__main__":
    unittest.main()
