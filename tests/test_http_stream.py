# -*- coding: utf-8 -*-
"""长连接（SSE）的传输层：无 Content-Length、逐块 flush、额度独立计量。

对应设计文档 §9「并发：长连接单独上限并拒绝超额」与 §3.3「turn.finished 后关闭连接」。

三条要证明的事：

1. 流式响应**没有** Content-Length，头是 `text/event-stream` + `Connection: close`；
2. 数据是**逐块到达**的（不是攒到结束后一次性给）——用裸 socket 在读第二块之前断言第一块已到；
3. 进入流式后短请求槽位被立刻归还：`_SLOTS` 限到 1 时，一边开着流，另一边普通请求仍然 200；
   而长连接自己的额度满时回 503。
"""

import errno
import http.client
import socket
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import httpbase  # noqa: E402


class _Mixed(httpbase.PanelHTTPBase):
    """`/stream` 走流式，其它路径走普通 JSON；用于同一台上对比两种请求。"""

    protocol_version = "HTTP/1.1"
    release = threading.Event()
    started = threading.Event()

    def do_GET(self):  # noqa: N802
        if not self.path.startswith("/stream"):
            self._send(200, b"ok", "text/plain; charset=utf-8")
            return
        if not self._stream_start():
            return
        self.__class__.started.set()
        self._stream_write("event: turn.started\ndata: {}\n\n")
        self.__class__.release.wait(5)
        self._stream_write("event: turn.finished\ndata: {}\n\n")
        self._stream_end()


def serve(case, handler=_Mixed):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    case.addCleanup(srv.server_close)
    case.addCleanup(srv.shutdown)
    return srv.server_address[1]


def read_until(sock, marker, timeout=5.0):
    sock.settimeout(timeout)
    buf = b""
    while marker not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    return buf


class StreamHeaderCase(unittest.TestCase):
    def setUp(self):
        self._old_slots = httpbase._SLOTS
        self._old_stream = httpbase._STREAM_SLOTS
        _Mixed.release = threading.Event()
        _Mixed.started = threading.Event()
        self.addCleanup(self._restore)
        self.port = serve(self)

    def _restore(self):
        _Mixed.release.set()
        httpbase._SLOTS = self._old_slots
        httpbase._STREAM_SLOTS = self._old_stream

    def test_headers_have_no_content_length(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b"GET /stream HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        head = read_until(sock, b"\r\n\r\n")
        self.assertIn(b"200 OK", head)
        self.assertIn(b"Content-Type: text/event-stream", head)
        self.assertIn(b"Connection: close", head)
        self.assertNotIn(b"Content-Length", head)
        self.assertIn(b"Cache-Control: no-store", head)

    def test_first_block_arrives_before_stream_ends(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b"GET /stream HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        data = read_until(sock, b"turn.started")
        self.assertIn(b"event: turn.started", data, "第一块没有逐块到达")
        self.assertNotIn(b"turn.finished", data)      # 此时流还没结束
        _Mixed.release.set()
        rest = read_until(sock, b"turn.finished")
        self.assertIn(b"event: turn.finished", rest)


class SlotHandoffCase(unittest.TestCase):
    def setUp(self):
        self._old_slots = httpbase._SLOTS
        self._old_stream = httpbase._STREAM_SLOTS
        _Mixed.release = threading.Event()
        _Mixed.started = threading.Event()
        self.addCleanup(self._restore)

    def _restore(self):
        _Mixed.release.set()
        httpbase._SLOTS = self._old_slots
        httpbase._STREAM_SLOTS = self._old_stream

    def test_stream_releases_the_short_slot(self):
        """短请求槽位只剩 1 个：流开着的时候普通请求还能进来。"""
        httpbase._SLOTS = threading.BoundedSemaphore(1)
        port = serve(self)
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b"GET /stream HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        self.assertTrue(_Mixed.started.wait(5), "流没有开始")
        # 等第一块真的到客户端，确保 _stream_start 已经归还短槽位
        read_until(sock, b"turn.started")

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/fast", headers={"Connection": "close"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.read(), b"ok")
        finally:
            conn.close()
        _Mixed.release.set()

    def test_stream_limit_rejects_extra_streams(self):
        httpbase._STREAM_SLOTS = threading.BoundedSemaphore(1)
        httpbase._SLOTS = threading.BoundedSemaphore(8)
        port = serve(self)
        first = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(first.close)
        first.sendall(b"GET /stream HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        self.assertTrue(_Mixed.started.wait(5), "第一条流没有开始")
        read_until(first, b"turn.started")

        second = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(second.close)
        # `_stream_start` 失败时已经用 _error 回过 503 并关连接
        second.sendall(b"GET /stream HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        data = read_until(second, b"\r\n\r\n")
        self.assertIn(b"503", data.split(b"\r\n")[0], data[:200])
        _Mixed.release.set()

    def test_stream_end_returns_the_slot(self):
        httpbase._STREAM_SLOTS = threading.BoundedSemaphore(1)
        httpbase._SLOTS = threading.BoundedSemaphore(4)
        port = serve(self)
        for _ in range(2):
            _Mixed.release = threading.Event()
            _Mixed.started = threading.Event()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", "/stream", headers={"Connection": "close"})
                self.assertTrue(_Mixed.started.wait(5))
                _Mixed.release.set()
                resp = conn.getresponse()
                body = resp.read()
                self.assertEqual(resp.status, 200)
                self.assertIn(b"turn.finished", body)
            finally:
                conn.close()
            time.sleep(0.1)   # 让 handler 走完 _stream_end


class _DeadWriter:
    def __init__(self, exc):
        self.exc = exc

    def write(self, data):
        if self.exc is not None:
            raise self.exc
        return len(data)

    def flush(self):
        if self.exc is not None:
            raise self.exc


class _DeadClient:
    """假 handler：在 end_headers / wfile.write / flush 指定位置抛断连异常。"""

    def __init__(self, exc=None, fail="end_headers"):
        self.exc = exc
        self.fail = fail
        self.close_connection = False
        self.closed_slots = []
        self._wfile = _DeadWriter(exc if fail == "write" else None)
        self._slot = None
        self._stream_slot = None

    @property
    def wfile(self):
        return self._wfile

    def send_response(self, status):
        return None

    def send_header(self, name, value):
        return None

    def end_headers(self):
        if self.fail == "end_headers" and self.exc is not None:
            raise self.exc

    # 与 PanelHTTPBase 同名的槽位方法（可重复调用）
    def _release_request_slot(self):
        slot = getattr(self, "_slot", None)
        if slot is None:
            return
        self._slot = None
        slot.release()

    def _stream_end(self):
        slot = getattr(self, "_stream_slot", None)
        if slot is None:
            return
        self._stream_slot = None
        slot.release()


class ClientDisconnectTest(unittest.TestCase):
    """B-19：客户端断连要静默收尾，不能变成 500 / 内部错误 Traceback。"""

    def setUp(self):
        self._old_slots = httpbase._SLOTS
        self._old_stream = httpbase._STREAM_SLOTS
        self.addCleanup(self._restore)

    def _restore(self):
        httpbase._SLOTS = self._old_slots
        httpbase._STREAM_SLOTS = self._old_stream

    def test_classifier(self):
        self.assertTrue(httpbase.is_client_disconnect(BrokenPipeError(errno.EPIPE, "pipe")))
        self.assertTrue(httpbase.is_client_disconnect(ConnectionResetError(errno.ECONNRESET, "reset")))
        self.assertTrue(httpbase.is_client_disconnect(ConnectionAbortedError(errno.ECONNABORTED, "abort")))
        self.assertTrue(httpbase.is_client_disconnect(TimeoutError("timed out")))
        self.assertTrue(httpbase.is_client_disconnect(OSError(errno.EPIPE, "pipe")))
        self.assertFalse(httpbase.is_client_disconnect(OSError(errno.EIO, "io")))
        self.assertFalse(httpbase.is_client_disconnect(ValueError("bug")))

    def test_send_swallows_disconnect_at_end_headers_and_write(self):
        for exc in (ConnectionAbortedError(errno.ECONNABORTED, "aborted"),
                    ConnectionResetError(errno.ECONNRESET, "reset"),
                    BrokenPipeError(errno.EPIPE, "pipe")):
            for fail in ("end_headers", "write"):
                handler = _DeadClient(exc, fail=fail)
                httpbase.PanelHTTPBase._send(handler, 200, b"x", "text/plain")
                self.assertTrue(handler.close_connection, f"{exc!r}@{fail} 应标记关连接")

    def test_send_still_raises_real_errors(self):
        handler = _DeadClient(OSError(errno.EIO, "disk io"), fail="end_headers")
        with self.assertRaises(OSError):
            httpbase.PanelHTTPBase._send(handler, 200, b"x", "text/plain")

    def test_stream_start_swallows_disconnect_and_returns_slots(self):
        httpbase._STREAM_SLOTS = threading.BoundedSemaphore(1)
        httpbase._SLOTS = threading.BoundedSemaphore(1)
        handler = _DeadClient(ConnectionAbortedError(errno.ECONNABORTED, "aborted"))
        self.assertTrue(httpbase._SLOTS.acquire(blocking=False))
        handler._slot = httpbase._SLOTS      # PanelHTTPBase 的 _slot 记的是信号量对象
        self.assertFalse(httpbase.PanelHTTPBase._stream_start(handler, "text/event-stream"))
        self.assertTrue(handler.close_connection)
        # 两个额度都已归还：可再次 acquire
        self.assertTrue(httpbase._STREAM_SLOTS.acquire(blocking=False))
        self.assertTrue(httpbase._SLOTS.acquire(blocking=False))

    def test_stream_start_releases_slots_on_real_error(self):
        httpbase._STREAM_SLOTS = threading.BoundedSemaphore(1)
        httpbase._SLOTS = threading.BoundedSemaphore(1)
        handler = _DeadClient(OSError(errno.EIO, "io"))
        self.assertTrue(httpbase._SLOTS.acquire(blocking=False))
        handler._slot = httpbase._SLOTS
        with self.assertRaises(OSError):
            httpbase.PanelHTTPBase._stream_start(handler, "text/event-stream")
        self.assertTrue(httpbase._STREAM_SLOTS.acquire(blocking=False))
        self.assertTrue(httpbase._SLOTS.acquire(blocking=False))


class StreamWriteUnicodeCase(unittest.TestCase):
    def test_lone_surrogate_is_replaced_instead_of_breaking_sse(self):
        class Writer:
            def __init__(self):
                self.data = bytearray()
            def write(self, raw):
                self.data.extend(raw)
            def flush(self):
                pass
        h = object.__new__(httpbase.PanelHTTPBase)
        h.wfile = Writer()
        h._client_gone = lambda: False
        self.assertTrue(h._stream_write('data: {"text":"x\ud800y"}\n\n'))
        self.assertIn(b"?", bytes(h.wfile.data))
        self.assertTrue(bytes(h.wfile.data).endswith(b"\n\n"))


if __name__ == "__main__":
    unittest.main()
