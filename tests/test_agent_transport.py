# -*- coding: utf-8 -*-
"""C 迁移阶段 1：上游流式传输（SSE 解析 + HTTP）的测试。

设计文档 §7「上游解析」层的要求：把录制流按 **1/3/7/13/64 字节**切块，结果必须一致——
多字节字符跨 chunk、`tool_calls` 参数被拆成很多片，都是真实上游会发生的事。

这里同时覆盖 HTTP 部分：真起一个 stdlib 假上游（`ThreadingHTTPServer`），
验证非 2xx、取消、断流三种异常映射，以及 `tool_calls` 的最终合并结果。
"""

import http.client
import json
import socket
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import transport  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402
from agent.events import MessageDelta  # noqa: E402


# ---------------------------------------------------------------- 假上游


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"   # 无 Content-Length 时读完到 EOF，正好模拟 SSE

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler 的命名
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        server = self.server
        self.send_response(server.status)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if server.status != 200:
            self.wfile.write(server.parts[0] if server.parts else b"")
            return
        for part in server.parts:
            try:
                self.wfile.write(part)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
            if server.delay:
                time.sleep(server.delay)

    def log_message(self, *args):  # 静音
        pass


def start_server(parts, status=200, delay=0.0):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.parts = [p.encode("utf-8") if isinstance(p, str) else p for p in parts]
    httpd.status = status
    httpd.delay = delay
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def serve(case, parts, **kw):
    """起假上游并注册清理（shutdown + server_close，避免 ResourceWarning）。"""
    httpd, base = start_server(parts, **kw)
    case.addCleanup(httpd.server_close)
    case.addCleanup(httpd.shutdown)
    return base


def sse_line(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def delta_line(**delta):
    return sse_line({"choices": [{"delta": delta}]})


def finish_line(reason, usage=None):
    obj = {"choices": [{"delta": {}, "finish_reason": reason}]}
    if usage is not None:
        obj["usage"] = usage
    return sse_line(obj)


# 一段覆盖全部分支的录制流：思考 + 中文/emoji 正文 + 拆片的 tool_calls + usage + finish
FULL_STREAM = "".join([
    delta_line(reasoning_content="先想一下"),
    delta_line(reasoning_content="，再读文件。"),
    delta_line(content="好，"),
    delta_line(content="我看看 🚀"),
    delta_line(content="。"),
    delta_line(tool_calls=[{"index": 0, "id": "call_1", "type": "function",
                            "function": {"name": "read", "arguments": ""}}]),
    delta_line(tool_calls=[{"index": 0, "function": {"arguments": '{"path":'}}]),
    delta_line(tool_calls=[{"index": 0, "function": {"arguments": '"README.md"}'}}]),
    ": keep-alive\n\n",                                  # 注释行：必须被忽略
    sse_line({"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 22,
                                       "reasoning_tokens": 3}}),
    finish_line("tool_calls"),
    "data: [DONE]\n\n",
])


def collect(chunks, size=None):
    """喂字节流，返回 (事件列表, 末尾状态)。size=None 表示整块喂。"""
    parser = transport.SseParser()
    events = []
    calls = []
    usage = None
    finish = None
    pieces = list(chunks)
    if size:
        blob = "".join(pieces).encode("utf-8")
        pieces = [blob[i:i + size] for i in range(0, len(blob), size)]
    else:
        pieces = [p.encode("utf-8") if isinstance(p, str) else p for p in pieces]
    for piece in pieces:
        for parsed in parser.feed(piece):
            usage, finish = transport._absorb(parsed, calls, usage, finish)
            events.extend(transport._deltas(parsed))
    for parsed in parser.close():
        usage, finish = transport._absorb(parsed, calls, usage, finish)
        events.extend(transport._deltas(parsed))
    return events, {"calls": [c for c in calls if c], "usage": usage, "finish": finish}


class ParseLineCase(unittest.TestCase):
    def test_data_line(self):
        parsed = transport.parse_line('data: {"choices":[{"delta":{"content":"嗨"},"finish_reason":null}]}')
        self.assertEqual(parsed["delta"], {"content": "嗨"})
        self.assertIsNone(parsed["finish"])
        self.assertIsNone(parsed["usage"])

    def test_done_and_blank_and_comment(self):
        for raw in ("data: [DONE]", "", "   ", ": ping", "event: message"):
            self.assertIsNone(transport.parse_line(raw), raw)

    def test_bad_json_is_silent(self):
        self.assertIsNone(transport.parse_line("data: {oops"))
        self.assertIsNone(transport.parse_line("data: 5"))
        self.assertIsNone(transport.parse_line("data: [1,2]"))

    def test_usage_and_finish(self):
        parsed = transport.parse_line(sse_line({
            "choices": [{"delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2},
        }))
        self.assertEqual(parsed["finish"], "stop")
        self.assertEqual(parsed["usage"], {"prompt_tokens": 1, "completion_tokens": 2})

    def test_crlf_tolerated(self):
        self.assertEqual(
            transport.parse_line('data: {"choices":[{"delta":{"content":"x"}}]}\r\n')["delta"],
            {"content": "x"},
        )

    def test_timings_are_kept_for_the_usage_chunk(self):
        """llama.cpp 把 timings 和 usage 放在同一个末尾 chunk；解析层不能丢掉。"""
        raw = sse_line({
            "choices": [{"delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
            "timings": {"prompt_ms": 177.1, "predicted_ms": 1459.9,
                        "predicted_per_second": 54.1, "predicted_n": 3},
        })
        parsed = transport.parse_line(raw)
        self.assertEqual(parsed["timings"]["predicted_per_second"], 54.1)
        self.assertEqual(parsed["timings"]["prompt_ms"], 177.1)
        self.assertEqual(parsed["usage"]["completion_tokens"], 3)
        self.assertIsNone(transport.parse_line(sse_line(
            {"choices": [], "timings": "not-a-map"}))["timings"])


class MergeToolCallsCase(unittest.TestCase):
    def test_fragments_are_concatenated(self):
        calls = []
        transport.merge_tool_calls(calls, [{"index": 0, "id": "c1",
                                            "function": {"name": "re", "arguments": '{"a"'}}])
        transport.merge_tool_calls(calls, [{"index": 0, "function": {"name": "ad",
                                                                    "arguments": ":1}"}}])
        self.assertEqual(calls[0]["id"], "c1")
        self.assertEqual(calls[0]["function"]["name"], "read")
        self.assertEqual(calls[0]["function"]["arguments"], '{"a":1}')

    def test_id_overwrites_but_arguments_append(self):
        calls = []
        transport.merge_tool_calls(calls, [{"index": 0, "id": "first", "function": {"arguments": "A"}}])
        transport.merge_tool_calls(calls, [{"index": 0, "id": "second", "function": {"arguments": "B"}}])
        self.assertEqual(calls[0]["id"], "second")
        self.assertEqual(calls[0]["function"]["arguments"], "AB")

    def test_parallel_calls_by_index(self):
        calls = []
        transport.merge_tool_calls(calls, [
            {"index": 0, "id": "a", "function": {"name": "read", "arguments": "{}"}},
            {"index": 1, "id": "b", "function": {"name": "list", "arguments": "{}"}},
        ])
        self.assertEqual([c["id"] for c in calls], ["a", "b"])

    def test_missing_index_opens_new_slot(self):
        calls = []
        transport.merge_tool_calls(calls, [{"id": "a", "function": {"name": "read"}}])
        transport.merge_tool_calls(calls, [{"id": "b", "function": {"name": "list"}}])
        self.assertEqual([c["id"] for c in calls], ["a", "b"])


class ChunkBoundaryCase(unittest.TestCase):
    """1/3/7/13/64 字节切块与整块喂必须完全一致（设计文档 §7）。"""

    def _expected(self):
        return collect([FULL_STREAM])

    def test_all_sizes_agree(self):
        expected_events, expected_state = self._expected()
        for size in (1, 3, 7, 13, 64, 4096):
            with self.subTest(size=size):
                events, state = collect([FULL_STREAM], size=size)
                self.assertEqual(events, expected_events)
                self.assertEqual(state, expected_state)

    def test_expected_content(self):
        events, state = self._expected()
        self.assertEqual(
            [(e.channel, e.text) for e in events],
            [("reasoning", "先想一下"), ("reasoning", "，再读文件。"),
             ("content", "好，"), ("content", "我看看 🚀"), ("content", "。")],
        )
        self.assertEqual(state["finish"], "tool_calls")
        self.assertEqual(state["usage"]["prompt_tokens"], 11)
        self.assertEqual(len(state["calls"]), 1)
        self.assertEqual(state["calls"][0]["function"]["name"], "read")
        # 参数跨三片拼回来必须是合法 JSON
        self.assertEqual(json.loads(state["calls"][0]["function"]["arguments"]), {"path": "README.md"})

    def test_events_are_protocol_deltas(self):
        events, _ = self._expected()
        self.assertTrue(all(isinstance(e, MessageDelta) for e in events))

    def test_last_line_without_newline(self):
        """上游最后一行常常没有换行：close() 必须把它解析掉。"""
        events, state = collect(['data: {"choices":[{"delta":{"content":"tail"}}]}'])
        self.assertEqual([e.text for e in events], ["tail"])
        self.assertIsNone(state["finish"])


class HttpTransportCase(unittest.TestCase):
    def _transport(self, parts, **kw):
        return transport.HttpTransport(serve(self, parts, **kw))

    def test_stream_end_to_end(self):
        client = self._transport([FULL_STREAM])
        out = list(client.stream({"model": "m", "messages": [], "stream": True}))
        self.assertIsInstance(out[-1], transport.StreamEnd)
        end = out[-1]
        self.assertEqual(end.finish_reason, "tool_calls")
        self.assertEqual(end.usage["completion_tokens"], 22)
        self.assertEqual(end.tool_calls[0]["function"]["arguments"], '{"path":"README.md"}')
        self.assertEqual([e.text for e in out[:-1]], ["先想一下", "，再读文件。", "好，", "我看看 🚀", "。"])

    def test_stream_end_carries_upstream_timings(self):
        """真实 HTTP 流：末尾 chunk 的 timings 必须变成 StreamEnd.timings。"""
        parts = [
            delta_line(content="好"),
            sse_line({
                "choices": [{"delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                "timings": {"prompt_ms": 177.1, "predicted_ms": 1459.9,
                            "predicted_per_second": 54.1, "predicted_n": 3},
            }),
        ]
        out = list(self._transport(parts).stream({"model": "m"}))
        end = out[-1]
        self.assertIsInstance(end, transport.StreamEnd)
        self.assertEqual(end.usage["completion_tokens"], 3)
        self.assertIsNotNone(end.timings)
        self.assertAlmostEqual(end.timings["predicted_per_second"], 54.1, places=1)
        self.assertEqual(end.timings["prompt_ms"], 177.1)
        self.assertEqual(end.timings["predicted_n"], 3.0)

    def test_http_error_carries_status_and_message(self):
        body = json.dumps({"error": {"message": "context is full"}})
        client = self._transport([body], status=500)
        with self.assertRaises(transport.TransportError) as ctx:
            list(client.stream({"model": "m"}))
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(str(ctx.exception), "context is full")

    def test_connection_refused(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        client = transport.HttpTransport(f"http://127.0.0.1:{port}", timeout=2)
        with self.assertRaises(transport.TransportError) as ctx:
            list(client.stream({"model": "m"}))
        self.assertEqual(ctx.exception.status, 0)

    def test_abort_before_start(self):
        base = serve(self, [FULL_STREAM])
        signal = CancelSignal()
        signal.abort("操作者点停止")
        with self.assertRaises(transport.StreamAborted):
            list(transport.HttpTransport(base).stream({"model": "m"}, signal))

    def test_abort_mid_stream_keeps_what_was_yielded(self):
        """点停止：已经产出的增量要保留（上层按中断落库），异常要能区分出"取消"。"""
        parts = [delta_line(content="第一段"), delta_line(content="第二段")]
        base = serve(self, parts, delay=0.4)
        signal = CancelSignal()
        client = transport.HttpTransport(base)
        seen = []
        with self.assertRaises(transport.StreamAborted):
            for event in client.stream({"model": "m"}, signal):
                if isinstance(event, MessageDelta):
                    seen.append(event.text)
                    signal.abort("操作者点停止")
        self.assertEqual(seen, ["第一段"])

    def test_read_error_becomes_stream_interrupted(self):
        """读到一半抛 OSError：保留已产出内容，异常类型是 StreamInterrupted（不是普通失败）。"""

        class _Broken:
            def __init__(self):
                self.calls = 0

            def read(self, _n):
                self.calls += 1
                if self.calls == 1:
                    return delta_line(content="半截").encode("utf-8")
                raise ConnectionResetError("peer reset")

            def close(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(transport.urllib.request, "urlopen", return_value=_Broken()):
            client = transport.HttpTransport("http://127.0.0.1:1")
            seen = []
            with self.assertRaises(transport.StreamInterrupted):
                for event in client.stream({"model": "m"}):
                    if isinstance(event, MessageDelta):
                        seen.append(event.text)
        self.assertEqual(seen, ["半截"])

    def test_incomplete_read_becomes_stream_interrupted(self):
        """IncompleteRead（HTTPException，不是 OSError）也必须按断流契约收尾。"""
        class _Incomplete:
            def __init__(self):
                self.calls = 0

            def read(self, _n):
                self.calls += 1
                if self.calls == 1:
                    return delta_line(content="半截").encode("utf-8")
                raise http.client.IncompleteRead(b"", 64)

            def close(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(transport.urllib.request, "urlopen", return_value=_Incomplete()):
            client = transport.HttpTransport("http://127.0.0.1:1")
            seen = []
            with self.assertRaises(transport.StreamInterrupted):
                for event in client.stream({"model": "m"}):
                    if isinstance(event, MessageDelta):
                        seen.append(event.text)
        self.assertEqual(seen, ["半截"], "已经收到的增量不能因为 IncompleteRead 丢失")

    def test_real_http_fin_mid_body_becomes_stream_interrupted(self):
        """真实 socket：Content-Length 没发满就 FIN，走同一 StreamInterrupted 契约。"""
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _TruncatedHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        seen = []
        with self.assertRaises(transport.StreamInterrupted):
            for event in transport.HttpTransport(base, timeout=5).stream({"model": "m"}):
                if isinstance(event, MessageDelta):
                    seen.append(event.text)
        self.assertEqual(seen, ["半截"], "真实 FIN 断流也要保留已产出的增量")

    def test_real_chunked_truncated_fin_becomes_stream_interrupted(self):
        """真实 HTTP/1.1 chunked：声明 64 字节 chunk 后 FIN，IncompleteRead 必须被收口。"""
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _ChunkedTruncatedHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        seen = []
        with self.assertRaises(transport.StreamInterrupted):
            for event in transport.HttpTransport(base, timeout=5).stream({"model": "m"}):
                if isinstance(event, MessageDelta):
                    seen.append(event.text)
        self.assertEqual(seen, ["半截"], "chunked 断流已产出的增量也不能丢")


class _TruncatedHandler(BaseHTTPRequestHandler):
    """真实 HTTP 故障注入：Content-Length 声明比实际发送多 64 字节，然后 FIN。"""

    protocol_version = "HTTP/1.1"

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler 的命名
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        body = delta_line(content="半截").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body) + 64))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, *args):
        pass


class _ChunkedTruncatedHandler(BaseHTTPRequestHandler):
    """真实 HTTP/1.1 chunked 故障：发完一条 SSE 后声明 64 字节 chunk 却不发数据就 FIN。"""

    protocol_version = "HTTP/1.1"

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        body = delta_line(content="半截").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.write(("%x\r\n" % len(body)).encode("ascii") + body + b"\r\n")
        self.wfile.write(b"40\r\n")      # 声明 64 字节 chunk，实际不再发数据
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, *args):
        pass


class _ChunkedHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler 的命名
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        server = self.server
        self.send_response(server.status)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for index, part in enumerate(server.parts):
            data = part.encode("utf-8") if isinstance(part, str) else part
            try:
                self.wfile.write(("%x\r\n" % len(data)).encode("ascii") + data + b"\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
            # 只在块与块之间停：最后一块后不用再等，测试耗时只取决于真实间隔。
            if server.delay and index < len(server.parts) - 1:
                time.sleep(server.delay)
        try:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass


class ChunkedStreamingCase(unittest.TestCase):
    """llama.cpp 的 SSE 是 chunked 响应：第一块增量必须在下一块到达前就产出。

    回归点：``HTTPResponse.read(4096)`` 在 chunked 路径会凑够 4096 字节才返回，
    所有 token 会被攒成一大块；``read1()`` 才能一次读多少就产出多少。
    """

    def test_chunked_events_arrive_before_next_chunk(self):
        parts = [delta_line(content="甲"), delta_line(content="乙")]
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _ChunkedHandler)
        httpd.status = 200
        httpd.parts = [p.encode("utf-8") for p in parts]
        # 第二块 2 秒后才到：首块若在 1.2 秒内出现，只可能是 read1 逐块产出；
        # 若退回 read(4096) 攒块，首块要等第二块/EOF 才到（≥2 秒），仍能区分。
        httpd.delay = 2.0
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        start = time.time()
        seen = []
        for event in transport.HttpTransport(base, timeout=10).stream({"model": "m"}):
            if isinstance(event, MessageDelta):
                seen.append((event.text, time.time() - start))
        self.assertEqual([x[0] for x in seen], ["甲", "乙"])
        self.assertLess(seen[0][1], 1.2,
                        "chunked 流的第一块增量必须立即产出，不能等凑满 READ_SIZE")


class CompleteCase(unittest.TestCase):
    """非流式请求（历史摘要用）：一次 JSON 往返，不是流。"""

    def test_complete_returns_first_choice(self):
        body = json.dumps({"choices": [{"message": {"content": "  摘要内容  "}}]},
                          ensure_ascii=False)
        httpd, base = start_server([body])
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        client = transport.HttpTransport(base)
        self.assertEqual(client.complete({"model": "m", "stream": False}), "摘要内容")

    def test_complete_http_error(self):
        httpd, base = start_server([json.dumps({"error": {"message": "context full"}})], status=500)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        with self.assertRaises(transport.TransportError) as ctx:
            transport.HttpTransport(base).complete({"model": "m"})
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(str(ctx.exception), "context full")

    def test_complete_rejects_non_json(self):
        httpd, base = start_server(["<html>nope</html>"])
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        with self.assertRaises(transport.TransportError):
            transport.HttpTransport(base).complete({"model": "m"})

    def test_complete_empty_message_is_empty_string(self):
        httpd, base = start_server([json.dumps({"choices": []})])
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.assertEqual(transport.HttpTransport(base).complete({"model": "m"}), "")


class ImportCase(unittest.TestCase):
    """transport 只依赖标准库 + agent 内部（不 import 面板执行面，避免方向倒挂）。"""

    def test_dependency_direction(self):
        src = (ROOT / "panel" / "agent" / "transport.py").read_text(encoding="utf-8")
        for bad in ("from tools import", "import tools", "from ctl import", "from core", "from api"):
            self.assertNotIn(bad, src, f"transport.py 不该 {bad}")


if __name__ == "__main__":
    unittest.main()
