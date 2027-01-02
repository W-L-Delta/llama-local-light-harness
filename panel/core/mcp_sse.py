# -*- coding: utf-8 -*-
"""MCP SSE 增量解析与响应体读取泵。

SSE 帧按规范处理 CR/LF/CRLF、注释、`event`/`data`/`id`/`retry` 字段以及
多行 data；单条事件和单行都有字节上限。解析结果只是外部数据，不执行其中
任何方法或指令。读取泵把阻塞的 socket 读取放到守护线程，调用线程据此实现
超时、取消和断线清理。
"""
from __future__ import annotations

import queue
import socket
import threading
import os
from typing import Any

from core import net
from core.mcp_errors import McpProtocolError


def stream_socket(conn: Any, resp: Any) -> Any:
    """返回响应实际持有的 socket（HTTP/1.0 Close 响应下 conn.sock 可能已为 None）。"""
    sock = getattr(conn, "sock", None)
    if sock is not None:
        return sock
    raw = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    return raw


def shutdown_stream(conn: Any, resp: Any) -> None:
    sock = stream_socket(conn, resp)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except Exception:  # noqa: BLE001 - 已关闭或未连接
            pass
        # HTTP/1.0 Close 响应下 conn.sock 已被关闭且 Python socket 对象可能只剩
        # makefile 引用；Windows 需要 closesocket 一个重复句柄，POSIX 用
        # shutdown 重复句柄，才能真正唤醒另一个线程里的阻塞读取。
        if bool(getattr(sock, "_closed", False)):
            try:
                dup = socket.fromfd(sock.fileno(), sock.family, sock.type, sock.proto)
            except OSError:
                dup = None
            if dup is not None:
                try:
                    if os.name == "nt":
                        import ctypes
                        ctypes.windll.ws2_32.closesocket(dup.fileno())
                        try:
                            dup.detach()
                        except OSError:
                            pass
                    else:
                        try:
                            dup.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                finally:
                    try:
                        dup.close()
                    except OSError:
                        pass
    net._cut_connection(conn)


def set_stream_timeout(conn: Any, resp: Any, timeout: float | None) -> None:
    sock = stream_socket(conn, resp)
    if sock is not None:
        try:
            sock.settimeout(timeout)
        except OSError:
            pass


class SseParser:
    """字节分片 → SSE 事件字典；不完整帧留待下一次 ``feed``。"""

    def __init__(self, *, max_event_bytes: int = 1_000_000):
        self._max = max(1024, int(max_event_bytes))
        self._buf = bytearray()
        self._data: list[str] = []
        self._data_bytes = 0
        self._event = ""
        self._last_id = ""
        self._retry: int | None = None
        self._bom_checked = False

    def feed(self, chunk: bytes) -> list[dict[str, Any]]:
        if not isinstance(chunk, (bytes, bytearray)):
            raise McpProtocolError("SSE 输入不是字节")
        if chunk:
            self._buf.extend(chunk)
        events: list[dict[str, Any]] = []
        while True:
            lf = self._buf.find(b"\n")
            cr = self._buf.find(b"\r")
            if lf < 0 and cr < 0:
                break
            if cr >= 0 and (lf < 0 or cr < lf):
                # 缓冲区末尾的 CR 可能是跨分片的 CRLF，等下一片再判定。
                if cr == len(self._buf) - 1:
                    break
                size = 2 if self._buf[cr + 1:cr + 2] == b"\n" else 1
                raw = bytes(self._buf[:cr])
                del self._buf[:cr + size]
            else:
                raw = bytes(self._buf[:lf])
                del self._buf[:lf + 1]
            event = self._line(raw)
            if event is not None:
                events.append(event)
        if len(self._buf) > self._max:
            raise McpProtocolError(f"SSE 单行超过上限 {self._max} 字节")
        return events

    def _line(self, raw: bytes) -> dict[str, Any] | None:
        if not self._bom_checked:
            self._bom_checked = True
            if raw.startswith(b"\xef\xbb\xbf"):
                raw = raw[3:]
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise McpProtocolError("SSE 事件不是合法 UTF-8") from exc
        if not line:
            return self._dispatch()
        if line.startswith(":"):
            return None
        field, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "data":
            self._data.append(value)
            self._data_bytes += len(value.encode("utf-8")) + 1
            if self._data_bytes > self._max:
                raise McpProtocolError(f"SSE 单条事件超过上限 {self._max} 字节")
        elif field == "event":
            self._event = value
        elif field == "id":
            if "\x00" not in value:
                self._last_id = value
        elif field == "retry" and value.isdigit():
            self._retry = int(value)
        return None

    def _dispatch(self) -> dict[str, Any] | None:
        event = self._event or "message"
        data = "\n".join(self._data)
        has_data = bool(self._data)
        self._event = ""
        self._data = []
        self._data_bytes = 0
        if not has_data:
            return None
        out: dict[str, Any] = {"event": event, "data": data}
        if self._last_id:
            out["id"] = self._last_id
        if self._retry is not None:
            out["retry"] = self._retry
        return out


class StreamPump:
    """后台读取响应体；调用线程通过队列读取并可随时关闭连接。"""

    def __init__(self, conn: Any, resp: Any, *, chunk_size: int = 8192):
        self._conn = conn
        self._resp = resp
        self._chunk_size = max(1, int(chunk_size))
        self._queue: queue.Queue = queue.Queue(maxsize=16)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name="mcp-sse-pump", daemon=True)

    def start(self) -> "StreamPump":
        set_stream_timeout(self._conn, self._resp, None)
        self._thread.start()
        return self

    def _put(self, item: Any) -> None:
        while not self._stop.is_set():
            try:
                self._queue.put(item, timeout=0.05)
                return
            except queue.Full:
                continue
        if item is None:
            return

    def _loop(self) -> None:
        read = getattr(self._resp, "read1", None) or self._resp.read
        while not self._stop.is_set():
            try:
                chunk = read(self._chunk_size)
            except TimeoutError:
                continue
            except Exception as exc:  # noqa: BLE001 - 交给调用方映射为网络错误
                self._put(exc)
                return
            if not chunk:
                self._put(None)
                return
            self._put(bytes(chunk))

    def get(self, timeout: float) -> Any:
        return self._queue.get(timeout=max(0.0, float(timeout)))

    def close(self) -> None:
        self._stop.set()
        shutdown_stream(self._conn, self._resp)
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        if self._thread.is_alive():
            return
        for item in (self._resp, self._conn):
            try:
                item.close()
            except Exception:  # noqa: BLE001 - 关闭路径尽力清理
                pass
