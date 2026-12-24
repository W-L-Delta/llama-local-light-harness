# -*- coding: utf-8 -*-
"""C 迁移阶段 0：事件协议（协议版本 1）的 schema 与顺序/终止保证。

对应设计文档 §3 与 §7「协议」层测试策略：
- 每个事件的序列化形状固定（键序、字段名、布尔归一化）；
- 逐事件断言顺序不变量，反例必须抛 `ProtocolError`；
- 不涉及 IO，也不需要假上游。

事件协议是浏览器事件渲染器（阶段 2）与 CLI（阶段 1）之间唯一的契约，
所以这里的断言刻意写得"死板"：形状变了就该红。
"""

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import events  # noqa: E402

E = events


def _started(turn_id="t_1", conv="c_1", model="m1"):
    return E.TurnStarted(turn_id=turn_id, conv=conv, model=model)


def _finished(turn_id="t_1", reason="stop", message=None, usage=None):
    return E.TurnFinished(turn_id=turn_id, finish_reason=reason,
                          message={} if message is None else message, usage=usage)


class EncodeCase(unittest.TestCase):
    """编码：字段名/键序/类型归一化。"""

    def test_turn_started_shape(self):
        self.assertEqual(
            E.encode(_started()),
            {"type": "turn.started", "turn_id": "t_1", "conv": "c_1", "model": "m1", "proto": 1},
        )

    def test_message_delta_shape(self):
        self.assertEqual(
            E.encode(E.MessageDelta(channel="reasoning", text="想一下")),
            {"type": "message.delta", "channel": "reasoning", "text": "想一下"},
        )

    def test_tool_call_shape(self):
        self.assertEqual(
            E.encode(E.ToolCall(call_id="c1", name="read", arguments={"path": "a.md"})),
            {"type": "tool.call", "call_id": "c1", "name": "read", "arguments": {"path": "a.md"}},
        )

    def test_tool_result_shape(self):
        self.assertEqual(
            E.encode(E.ToolResult(call_id="c1", ok=True, output="内容", truncated=False)),
            {"type": "tool.result", "call_id": "c1", "ok": True, "output": "内容", "truncated": False},
        )

    def test_usage_shape(self):
        self.assertEqual(
            E.encode(E.Usage(prompt_tokens=123, completion_tokens=45, reasoning_tokens=30)),
            {"type": "usage", "prompt_tokens": 123, "completion_tokens": 45, "reasoning_tokens": 30},
        )

    def test_turn_finished_shape_without_usage(self):
        self.assertEqual(
            E.encode(_finished(message={"role": "assistant", "content": "好"})),
            {"type": "turn.finished", "turn_id": "t_1", "finish_reason": "stop",
             "message": {"role": "assistant", "content": "好"}},
        )

    def test_turn_finished_shape_with_usage(self):
        enc = E.encode(_finished(usage={"prompt_tokens": 1, "completion_tokens": 2}))
        self.assertEqual(enc["usage"], {"prompt_tokens": 1, "completion_tokens": 2})

    def test_error_shape(self):
        self.assertEqual(
            E.encode(E.ErrorEvent(code="upstream_timeout", message="上游超时", error_id="e_7f3a")),
            {"type": "error", "code": "upstream_timeout", "message": "上游超时", "error_id": "e_7f3a"},
        )

    def test_dumps_is_compact_and_keeps_chinese(self):
        line = E.dumps(E.ToolResult(call_id="c1", ok=False, output="失败：路径越界"))
        self.assertNotIn(" ", line)                     # 紧凑分隔符：没有多余空格
        self.assertIn("路径越界", line)                  # 中文不转义
        self.assertEqual(line.count("\n"), 0)           # 一行（NDJSON 的前提）

    def test_encode_rejects_plain_object(self):
        with self.assertRaises(E.ProtocolError):
            E.encode({"type": "turn.started"})


class FieldValidationCase(unittest.TestCase):
    """字段级约束在构造时就该拦，不要等到消费端。"""

    def test_channel_must_be_known(self):
        with self.assertRaises(E.ProtocolError):
            E.MessageDelta(channel="audio", text="x")

    def test_finish_reason_must_be_known(self):
        with self.assertRaises(E.ProtocolError):
            _finished(reason="done")

    def test_abort_requires_interrupted_message(self):
        with self.assertRaises(E.ProtocolError):
            _finished(reason="abort", message={"role": "assistant", "content": "半截"})
        # 带 interrupted 才合法
        ev = _finished(reason="abort", message={"role": "assistant", "content": "半截", "interrupted": True})
        self.assertEqual(ev.finish_reason, "abort")


class ValidateCase(unittest.TestCase):
    """整条事件流的顺序与终止保证。"""

    def _ok(self):
        return [
            _started(),
            E.MessageDelta(channel="reasoning", text="想"),
            E.ToolCall(call_id="c1", name="read", arguments={"path": "a.md"}),
            E.ToolResult(call_id="c1", ok=True, output="文件内容"),
            E.MessageDelta(channel="content", text="读完了"),
            E.Usage(prompt_tokens=10, completion_tokens=5),
            _finished(),
        ]

    def test_happy_path(self):
        E.validate(self._ok())  # 不抛即通过

    def test_empty_stream(self):
        with self.assertRaises(E.ProtocolError):
            E.validate([])

    def test_started_must_be_first(self):
        seq = [E.MessageDelta(channel="content", text="x"), _started(), _finished()]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_started_only_once(self):
        with self.assertRaises(E.ProtocolError):
            E.validate([_started(), _started(), _finished()])

    def test_delta_before_started(self):
        with self.assertRaises(E.ProtocolError):
            E.validate([E.MessageDelta(channel="content", text="x")])

    def test_tool_call_without_result(self):
        seq = [_started(), E.ToolCall(call_id="c1", name="read"), _finished()]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_tool_result_without_call(self):
        seq = [_started(), E.ToolResult(call_id="c9", ok=True, output="x"), _finished()]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_tool_result_twice(self):
        seq = [
            _started(),
            E.ToolCall(call_id="c1", name="read"),
            E.ToolResult(call_id="c1", ok=True, output="x"),
            E.ToolResult(call_id="c1", ok=False, output="y"),
            _finished(),
        ]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_tool_result_before_call(self):
        seq = [
            _started(),
            E.ToolResult(call_id="c1", ok=True, output="x"),
            E.ToolCall(call_id="c1", name="read"),
            _finished(),
        ]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_duplicate_call_id(self):
        seq = [
            _started(),
            E.ToolCall(call_id="c1", name="read"),
            E.ToolResult(call_id="c1", ok=True, output="x"),
            E.ToolCall(call_id="c1", name="read"),
            E.ToolResult(call_id="c1", ok=True, output="x"),
            _finished(),
        ]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_failed_tool_still_needs_result(self):
        """失败也要有 tool.result——否则模型看到的是"没有回执的 tool_calls"。"""
        seq = [_started(), E.ToolCall(call_id="c1", name="write"), _finished()]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)
        ok_seq = [
            _started(),
            E.ToolCall(call_id="c1", name="write"),
            E.ToolResult(call_id="c1", ok=False, output="❌ write 失败：操作者拒绝执行"),
            _finished(),
        ]
        E.validate(ok_seq)

    def test_event_after_finished(self):
        with self.assertRaises(E.ProtocolError):
            E.validate([_started(), _finished(), E.Usage(prompt_tokens=1, completion_tokens=1)])

    def test_no_terminal_event(self):
        with self.assertRaises(E.ProtocolError):
            E.validate([_started(), E.MessageDelta(channel="content", text="x")])

    def test_usage_at_most_once(self):
        seq = [
            _started(),
            E.Usage(prompt_tokens=1, completion_tokens=1),
            E.Usage(prompt_tokens=2, completion_tokens=2),
            _finished(),
        ]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_unknown_event_type(self):
        class Weird(E.Event):
            TYPE = "weird"

            def encode(self):
                return {"type": self.TYPE}

        with self.assertRaises(E.ProtocolError):
            E.validate([_started(), Weird(), _finished()])


class ErrorTerminalCase(unittest.TestCase):
    """error 是终止事件；允许一次 finish_reason=error 的收尾通知。"""

    def test_error_alone_is_valid(self):
        E.validate([_started(), E.ErrorEvent(code="upstream_timeout", message="超时", error_id="e_1")])

    def test_error_then_finished_error_is_valid(self):
        E.validate([
            _started(),
            E.ErrorEvent(code="upstream_timeout", message="超时", error_id="e_1"),
            _finished(reason="error"),
        ])

    def test_error_then_finished_stop_is_invalid(self):
        with self.assertRaises(E.ProtocolError):
            E.validate([
                _started(),
                E.ErrorEvent(code="upstream_timeout", message="超时", error_id="e_1"),
                _finished(reason="stop"),
            ])

    def test_event_after_error_is_invalid(self):
        with self.assertRaises(E.ProtocolError):
            E.validate([
                _started(),
                E.ErrorEvent(code="boom", message="x", error_id="e_1"),
                E.MessageDelta(channel="content", text="x"),
            ])

    def test_error_twice_is_invalid(self):
        with self.assertRaises(E.ProtocolError):
            E.validate([
                _started(),
                E.ErrorEvent(code="boom", message="x", error_id="e_1"),
                E.ErrorEvent(code="boom", message="y", error_id="e_2"),
            ])


class BuilderCase(unittest.TestCase):
    """构造器：用错立刻抛，而不是产出一条坏流。"""

    def test_happy_path_matches_validate(self):
        b = E.Builder()
        seq = [
            b.started("t_1", "c_1", "m1"),
            b.delta("content", "你好"),
            b.tool_call("c1", "read", {"path": "a.md"}),
            b.tool_result("c1", True, "内容"),
            b.usage(10, 5),
            b.finished("t_1", "stop", {"role": "assistant", "content": "好"}),
        ]
        E.validate(seq)

    def test_delta_before_started(self):
        b = E.Builder()
        with self.assertRaises(E.ProtocolError):
            b.delta("content", "x")

    def test_started_twice(self):
        b = E.Builder()
        b.started("t", "c", "m")
        with self.assertRaises(E.ProtocolError):
            b.started("t", "c", "m")

    def test_anything_after_finished(self):
        b = E.Builder()
        b.started("t", "c", "m")
        b.finished("t", "stop")
        with self.assertRaises(E.ProtocolError):
            b.delta("content", "x")
        with self.assertRaises(E.ProtocolError):
            b.finished("t", "stop")

    def test_tool_result_needs_open_call(self):
        b = E.Builder()
        b.started("t", "c", "m")
        with self.assertRaises(E.ProtocolError):
            b.tool_result("ghost", True, "x")
        b.tool_call("c1", "read")
        b.tool_result("c1", True, "x")
        with self.assertRaises(E.ProtocolError):
            b.tool_result("c1", True, "y")

    def test_finished_rejects_pending_tool_calls(self):
        b = E.Builder()
        b.started("t", "c", "m")
        b.tool_call("c1", "read")
        with self.assertRaises(E.ProtocolError):
            b.finished("t", "stop")

    def test_usage_twice(self):
        b = E.Builder()
        b.started("t", "c", "m")
        b.usage(1, 1)
        with self.assertRaises(E.ProtocolError):
            b.usage(2, 2)

    def test_error_then_only_error_finish(self):
        b = E.Builder()
        b.started("t", "c", "m")
        b.error("boom", "炸了", "e_1")
        with self.assertRaises(E.ProtocolError):
            b.delta("content", "x")
        with self.assertRaises(E.ProtocolError):
            b.finished("t", "stop")
        b.finished("t", "error")

    def test_duplicate_call_id(self):
        b = E.Builder()
        b.started("t", "c", "m")
        b.tool_call("c1", "read")
        b.tool_result("c1", True, "x")
        with self.assertRaises(E.ProtocolError):
            b.tool_call("c1", "read")


class PurityCase(unittest.TestCase):
    """events.py 是纯模块：只 import 标准库里这三个，且不做 IO。"""

    def test_imports_are_minimal(self):
        tree = ast.parse((ROOT / "panel" / "agent" / "events.py").read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertLessEqual(imported, {"json", "dataclasses", "typing", "__future__"})

    def test_no_io_calls(self):
        src = (ROOT / "panel" / "agent" / "events.py").read_text(encoding="utf-8")
        for bad in ("open(", "urlopen", "requests.", "socket.", "Path("):
            self.assertNotIn(bad, src, f"events.py 不该出现 {bad}")


if __name__ == "__main__":
    unittest.main()
