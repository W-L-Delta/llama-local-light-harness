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


class ConcurrencyLimitTest(unittest.TestCase):
    def setUp(self):
        self._old_slots = httpbase._SLOTS
        self._srv = None

    def tearDown(self):
        httpbase._SLOTS = self._old_slots
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()

    def _serve(self, limit):
        httpbase._SLOTS = threading.BoundedSemaphore(limit)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Slow)
        srv.daemon_threads = True
        self._srv = srv
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv.server_address[1]

    def _hit(self, port, out):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/")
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


if __name__ == "__main__":
    unittest.main()
