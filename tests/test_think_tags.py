# -*- coding: utf-8 -*-
"""开头 <think> 块 → reasoning 通道的流式拆分（Nanbeige 实测格式）。

llama.cpp b13721 对 Nanbeige4.2-3B-Q8_0 的 /v1/chat/completions 流：
`delta.content` 从 `<think>` 开始、带 `</think>` 结束，`reasoning_content` 为空。
传输层必须把它拆成 reasoning + content，否则前端只能把整段思考渲染进正文。
"""
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent.events import MessageDelta  # noqa: E402
from agent.thinktags import LeadThinkSplitter  # noqa: E402
from agent.transport import HttpTransport, StreamEnd  # noqa: E402


def run_splitter(pieces):
    sp = LeadThinkSplitter()
    out = list(sp.feed_text(pieces) if isinstance(pieces, str) else
               (e for piece in pieces for e in sp.feed_text(piece)))
    out.extend(sp.flush())
    return out


def pairs(events):
    return [(e.channel, e.text) for e in events if isinstance(e, MessageDelta)]


def merged(events):
    """相邻同通道合并（分片边界不同只会改变 delta 切法，不应改变内容/通道顺序）。"""
    out = []
    for e in events:
        if not isinstance(e, MessageDelta) or not e.text:
            continue
        if out and out[-1][0] == e.channel:
            out[-1] = (e.channel, out[-1][1] + e.text)
        else:
            out.append((e.channel, e.text))
    return out


NANBEIGE_FULL = "<think>\n先想一下 2+3\n</think>\n\n答案是 5"


class LeadThinkSplitterCase(unittest.TestCase):
    def test_leading_think_becomes_reasoning_and_answer_stays_content(self):
        ev = run_splitter(NANBEIGE_FULL)
        self.assertEqual(pairs(ev), [("reasoning", "\n先想一下 2+3\n"),
                                     ("content", "\n\n答案是 5")])

    def test_every_split_boundary_gives_the_same_result(self):
        want = merged(run_splitter(NANBEIGE_FULL))
        for i in range(1, len(NANBEIGE_FULL)):
            got = merged(run_splitter([NANBEIGE_FULL[:i], NANBEIGE_FULL[i:]]))
            self.assertEqual(got, want, "切在 %d: %r" % (i, NANBEIGE_FULL[:i]))
        one_char = merged(run_splitter(list(NANBEIGE_FULL)))
        self.assertEqual(one_char, want, "逐字分片也必须一致")

    def test_tag_is_case_insensitive(self):
        ev = run_splitter("<THINK>Up</THINK>正文")
        self.assertEqual(pairs(ev), [("reasoning", "Up"), ("content", "正文")])

    def test_plain_content_is_untouched(self):
        self.assertEqual(pairs(run_splitter("你好，世界")), [("content", "你好，世界")])

    def test_think_later_in_the_answer_is_not_reclassified(self):
        text = "正文里的 <think>x</think> 是举例"
        self.assertEqual(pairs(run_splitter(text)), [("content", text)])

    def test_leading_closing_tag_without_open_stays_content(self):
        # Qwen 等已由上游拆好时，content 可能残留一个 </think>；交给 sanitize_answer 处理。
        self.assertEqual(pairs(run_splitter("</think> 答案")), [("content", "</think> 答案")])

    def test_upstream_reasoning_channel_disables_inline_detection(self):
        sp = LeadThinkSplitter()
        ev = list(sp.feed(MessageDelta(channel="reasoning", text="先想")))
        ev += list(sp.feed(MessageDelta(channel="content", text="<think>原样</think>")))
        ev += list(sp.flush())
        self.assertEqual(pairs(ev), [("reasoning", "先想"),
                                     ("content", "<think>原样</think>")])

    def test_empty_think_block_yields_only_answer(self):
        self.assertEqual(pairs(run_splitter("<think></think>正文")), [("content", "正文")])

    def test_unclosed_think_is_flushed_as_reasoning(self):
        ev = run_splitter("<think>abc</thi")
        self.assertEqual("".join(t for c, t in pairs(ev) if c == "reasoning"), "abc</thi")
        self.assertFalse([t for c, t in pairs(ev) if c == "content"])

    def test_partial_open_at_eof_is_content(self):
        self.assertEqual(pairs(run_splitter("<thi")), [("content", "<thi")])


def _sse(obj):
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def delta_line(**delta):
    return _sse({"choices": [{"delta": delta}]})


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for part in self.server.parts:
            try:
                self.wfile.write(part)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

    def log_message(self, *args):
        pass


class HttpTransportThinkCase(unittest.TestCase):
    def connect(self, parts):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        httpd.parts = parts
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return HttpTransport(f"http://127.0.0.1:{httpd.server_address[1]}", timeout=5)

    def test_streamed_inline_think_is_split_into_channels(self):
        pieces = ["<thi", "nk>\n先", "想一下 2+3", "\n</thi", "nk>\n\n答", "案是 5"]
        parts = [delta_line(content=p) for p in pieces]
        parts += [_sse({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
                  b"data: [DONE]\n\n"]
        events = list(self.connect(parts).stream({"model": "m"}))
        self.assertIsInstance(events[-1], StreamEnd)
        self.assertEqual(events[-1].finish_reason, "stop")
        deltas = [e for e in events if isinstance(e, MessageDelta)]
        self.assertEqual("".join(e.text for e in deltas if e.channel == "reasoning"),
                         "\n先想一下 2+3\n")
        self.assertEqual("".join(e.text for e in deltas if e.channel == "content"),
                         "\n\n答案是 5")
        # 思考必须排在正文之前，前端才会先建折叠块再追加正文
        self.assertEqual(deltas[0].channel, "reasoning")
        self.assertEqual(deltas[-1].channel, "content")

    def test_upstream_reasoning_content_is_left_alone(self):
        parts = [delta_line(reasoning_content="已拆好的思考"),
                 delta_line(content="正文"),
                 delta_line(content="结束"),
                 b"data: [DONE]\n\n"]
        events = list(self.connect(parts).stream({"model": "m"}))
        deltas = [e for e in events if isinstance(e, MessageDelta)]
        self.assertEqual([(e.channel, e.text) for e in deltas],
                         [("reasoning", "已拆好的思考"), ("content", "正文"),
                          ("content", "结束")])


if __name__ == "__main__":
    unittest.main()
