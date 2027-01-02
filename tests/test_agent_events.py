# -*- coding: utf-8 -*-
"""C 迁移阶段 0 / 协议 v2：事件信封、schema 与顺序/终止保证。

对应设计文档 §3、§7 与 §17.2 的协议层测试策略：
- 每个事件的序列化形状固定（信封在前、键序稳定、布尔归一化）；
- 逐事件断言顺序不变量，反例必须抛 `ProtocolError`；
- 不涉及 IO，也不需要假上游。

事件协议是浏览器事件渲染器与 CLI 之间唯一的契约，所以这里的断言刻意写得
"死板"：形状变了就该红。
"""

import ast
import sys
import unittest
from dataclasses import dataclass, replace
from pathlib import Path
from typing import ClassVar

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import events  # noqa: E402

E = events


def _started(turn_id="t_1", conv="c_1", model="m1"):
    return E.TurnStarted(turn_id=turn_id, conv=conv, model=model)


def _finished(turn_id="t_1", reason="stop", message=None, usage=None):
    return E.TurnFinished(turn_id=turn_id, finish_reason=reason,
                          message={} if message is None else message, usage=usage)


def _pack(*items, turn_id="t_1", start=1):
    """给直接构造的事件补上 v2 信封（proto=2 / 严格递增 seq）。"""
    return [replace(ev, turn_id=turn_id, seq=start + i, proto=E.PROTO, agent_id="root")
            for i, ev in enumerate(items)]


@dataclass(frozen=True)
class _Weird(E.Event):
    TYPE: ClassVar[str] = "weird"

    def payload(self):
        return {}


class EncodeCase(unittest.TestCase):
    """编码：字段名/键序/类型归一化。"""

    def test_turn_started_shape(self):
        ev = E.TurnStarted(turn_id="t_1", conv="c_1", model="m1", seq=1)
        self.assertEqual(
            E.encode(ev),
            {"type": "turn.started", "proto": 2, "seq": 1, "turn_id": "t_1",
             "agent_id": "root", "conv": "c_1", "model": "m1", "source": "",
             "orchestration": "linear"},
        )

    def test_turn_started_carries_source_orchestration_budget(self):
        ev = E.TurnStarted(turn_id="t_1", conv="c_1", model="m1", seq=1,
                           source="local", orchestration="plan_execute",
                           budget={"max_rounds": 12, "max_active_ms": 300000,
                                   "max_total_tokens": 60000})
        enc = E.encode(ev)
        self.assertEqual(enc["source"], "local")
        self.assertEqual(enc["orchestration"], "plan_execute")
        self.assertEqual(enc["budget"]["max_rounds"], 12)

    def test_message_delta_shape(self):
        ev = E.MessageDelta(channel="reasoning", text="想一下", seq=2, turn_id="t_1")
        self.assertEqual(
            E.encode(ev),
            {"type": "message.delta", "proto": 2, "seq": 2, "turn_id": "t_1",
             "agent_id": "root", "channel": "reasoning", "text": "想一下"},
        )

    def test_tool_call_shape(self):
        ev = E.ToolCall(call_id="c1", name="read", arguments={"path": "a.md"}, seq=3,
                        turn_id="t_1")
        self.assertEqual(
            E.encode(ev),
            {"type": "tool.call", "proto": 2, "seq": 3, "turn_id": "t_1",
             "agent_id": "root", "call_id": "c1", "name": "read",
             "arguments": {"path": "a.md"}},
        )

    def test_tool_result_shape(self):
        ev = E.ToolResult(call_id="c1", ok=True, output="内容", truncated=False, seq=4,
                          turn_id="t_1")
        self.assertEqual(
            E.encode(ev),
            {"type": "tool.result", "proto": 2, "seq": 4, "turn_id": "t_1",
             "agent_id": "root", "call_id": "c1", "ok": True, "output": "内容",
             "truncated": False},
        )

    def test_usage_shape(self):
        ev = E.Usage(prompt_tokens=123, completion_tokens=45, reasoning_tokens=30, seq=5,
                     turn_id="t_1")
        self.assertEqual(
            E.encode(ev),
            {"type": "usage", "proto": 2, "seq": 5, "turn_id": "t_1", "agent_id": "root",
             "prompt_tokens": 123, "completion_tokens": 45, "reasoning_tokens": 30},
        )

    def test_turn_finished_shape_without_usage(self):
        ev = replace(_finished(message={"role": "assistant", "content": "好"}), seq=6)
        self.assertEqual(
            E.encode(ev),
            {"type": "turn.finished", "proto": 2, "seq": 6, "turn_id": "t_1",
             "agent_id": "root", "finish_reason": "stop",
             "message": {"role": "assistant", "content": "好"}},
        )

    def test_turn_finished_shape_with_usage(self):
        enc = E.encode(_finished(usage={"prompt_tokens": 1, "completion_tokens": 2}))
        self.assertEqual(enc["usage"], {"prompt_tokens": 1, "completion_tokens": 2})

    def test_turn_finished_carries_usage_total_and_termination(self):
        ev = replace(
            _finished(reason="guard_stop"),
            usage_total={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
                         "cached_tokens": 3, "peak_prompt_tokens": 7, "rounds": 2},
            terminated_by={"kind": "guard_stop", "reason": "连续无进展", "scope": "turn"},
            guard={"action": "stop", "reason": "连续无进展"},
            budget={"used": {"rounds": 2}, "limits": {"max_rounds": 12}},
            seq=7,
        )
        enc = E.encode(ev)
        self.assertEqual(enc["finish_reason"], "guard_stop")
        self.assertEqual(enc["usage_total"]["cached_tokens"], 3)
        self.assertEqual(enc["usage_total"]["peak_prompt_tokens"], 7)
        self.assertEqual(enc["terminated_by"]["kind"], "guard_stop")
        self.assertEqual(enc["guard"]["action"], "stop")
        self.assertEqual(enc["budget"]["limits"]["max_rounds"], 12)

    def test_error_shape(self):
        ev = E.ErrorEvent(code="upstream_timeout", message="上游超时", error_id="e_7f3a",
                          seq=3, turn_id="t_1")
        self.assertEqual(
            E.encode(ev),
            {"type": "error", "proto": 2, "seq": 3, "turn_id": "t_1", "agent_id": "root",
             "code": "upstream_timeout", "message": "上游超时", "error_id": "e_7f3a"},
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

    def test_guard_and_budget_finish_reasons(self):
        for reason in ("guard_stop", "budget_exhausted"):
            self.assertEqual(_finished(reason=reason).finish_reason, reason)

    def test_abort_requires_interrupted_message(self):
        with self.assertRaises(E.ProtocolError):
            _finished(reason="abort", message={"role": "assistant", "content": "半截"})
        # 带 interrupted 才合法
        ev = _finished(reason="abort", message={"role": "assistant", "content": "半截", "interrupted": True})
        self.assertEqual(ev.finish_reason, "abort")


class ValidateCase(unittest.TestCase):
    """整条事件流的顺序与终止保证。"""

    def _ok(self):
        return _pack(
            _started(),
            E.MessageDelta(channel="reasoning", text="想"),
            E.ToolCall(call_id="c1", name="read", arguments={"path": "a.md"}),
            E.ToolResult(call_id="c1", ok=True, output="文件内容"),
            E.MessageDelta(channel="content", text="读完了"),
            E.Usage(prompt_tokens=10, completion_tokens=5),
            _finished(),
        )

    def test_happy_path(self):
        E.validate(self._ok())  # 不抛即通过

    def test_empty_stream(self):
        with self.assertRaises(E.ProtocolError):
            E.validate([])

    def test_started_must_be_first(self):
        seq = _pack(E.MessageDelta(channel="content", text="x"), _started(), _finished())
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_started_only_once(self):
        with self.assertRaises(E.ProtocolError):
            E.validate(_pack(_started(), _started(), _finished()))

    def test_delta_before_started(self):
        with self.assertRaises(E.ProtocolError):
            E.validate(_pack(E.MessageDelta(channel="content", text="x")))

    def test_tool_call_without_result(self):
        seq = _pack(_started(), E.ToolCall(call_id="c1", name="read"), _finished())
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_tool_result_without_call(self):
        seq = _pack(_started(), E.ToolResult(call_id="c9", ok=True, output="x"), _finished())
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_tool_result_twice(self):
        seq = _pack(
            _started(),
            E.ToolCall(call_id="c1", name="read"),
            E.ToolResult(call_id="c1", ok=True, output="x"),
            E.ToolResult(call_id="c1", ok=False, output="y"),
            _finished(),
        )
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_tool_result_before_call(self):
        seq = _pack(
            _started(),
            E.ToolResult(call_id="c1", ok=True, output="x"),
            E.ToolCall(call_id="c1", name="read"),
            _finished(),
        )
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_duplicate_call_id(self):
        seq = _pack(
            _started(),
            E.ToolCall(call_id="c1", name="read"),
            E.ToolResult(call_id="c1", ok=True, output="x"),
            E.ToolCall(call_id="c1", name="read"),
            E.ToolResult(call_id="c1", ok=True, output="x"),
            _finished(),
        )
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_failed_tool_still_needs_result(self):
        """失败也要有 tool.result——否则模型看到的是"没有回执的 tool_calls"。"""
        seq = _pack(_started(), E.ToolCall(call_id="c1", name="write"), _finished())
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)
        ok_seq = _pack(
            _started(),
            E.ToolCall(call_id="c1", name="write"),
            E.ToolResult(call_id="c1", ok=False, output="❌ write 失败：操作者拒绝执行"),
            _finished(),
        )
        E.validate(ok_seq)

    def test_event_after_finished(self):
        with self.assertRaises(E.ProtocolError):
            E.validate(_pack(_started(), _finished(),
                             E.Usage(prompt_tokens=1, completion_tokens=1)))

    def test_no_terminal_event(self):
        with self.assertRaises(E.ProtocolError):
            E.validate(_pack(_started(), E.MessageDelta(channel="content", text="x")))

    def test_usage_at_most_once(self):
        seq = _pack(
            _started(),
            E.Usage(prompt_tokens=1, completion_tokens=1),
            E.Usage(prompt_tokens=2, completion_tokens=2),
            _finished(),
        )
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_unknown_event_same_proto_is_ignored(self):
        E.validate(_pack(_started(), _Weird(), _finished()))

    def test_unknown_event_cross_proto_fails(self):
        seq = _pack(_started(), _Weird(), _finished())
        seq[1] = replace(seq[1], proto=3)
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_unknown_event_after_finished_still_fails(self):
        seq = _pack(_started(), _finished(), _Weird())
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_seq_must_strictly_increase(self):
        seq = self._ok()
        seq[1] = replace(seq[1], seq=1)                # 与第 0 条重复
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)
        seq2 = self._ok()
        seq2[2] = replace(seq2[2], seq=0)              # 回退
        with self.assertRaises(E.ProtocolError):
            E.validate(seq2)

    def test_turn_id_must_match(self):
        seq = self._ok()
        seq[2] = replace(seq[2], turn_id="t_other")
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_agent_id_must_not_be_empty(self):
        seq = self._ok()
        seq[1] = replace(seq[1], agent_id="")
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_mixed_proto_fails(self):
        seq = self._ok()
        seq[1] = replace(seq[1], proto=1)
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_root_started_agent_must_be_root(self):
        seq = self._ok()
        seq[0] = replace(seq[0], agent_id="worker")
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_proto1_legacy_stream_without_sequence_still_validates(self):
        seq = self._ok()
        seq = [replace(ev, proto=1, seq=0, agent_id="root") for ev in seq]
        seq[0] = replace(seq[0], turn_id="t_1")
        E.validate(seq)


class ErrorTerminalCase(unittest.TestCase):
    """error 是终止事件；允许一次 finish_reason=error 的收尾通知。"""

    def test_error_alone_is_valid(self):
        E.validate(_pack(_started(), E.ErrorEvent(code="upstream_timeout", message="超时",
                                                  error_id="e_1")))

    def test_error_then_finished_error_is_valid(self):
        E.validate(_pack(
            _started(),
            E.ErrorEvent(code="upstream_timeout", message="超时", error_id="e_1"),
            _finished(reason="error"),
        ))

    def test_error_then_finished_stop_is_invalid(self):
        with self.assertRaises(E.ProtocolError):
            E.validate(_pack(
                _started(),
                E.ErrorEvent(code="upstream_timeout", message="超时", error_id="e_1"),
                _finished(reason="stop"),
            ))

    def test_event_after_error_is_invalid(self):
        with self.assertRaises(E.ProtocolError):
            E.validate(_pack(
                _started(),
                E.ErrorEvent(code="boom", message="x", error_id="e_1"),
                E.MessageDelta(channel="content", text="x"),
            ))

    def test_error_twice_is_invalid(self):
        with self.assertRaises(E.ProtocolError):
            E.validate(_pack(
                _started(),
                E.ErrorEvent(code="boom", message="x", error_id="e_1"),
                E.ErrorEvent(code="boom", message="y", error_id="e_2"),
            ))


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
        self.assertEqual([ev.seq for ev in seq], [1, 2, 3, 4, 5, 6])
        self.assertTrue(all(ev.proto == 2 for ev in seq))
        self.assertTrue(all(ev.turn_id == "t_1" for ev in seq))
        self.assertTrue(all(ev.agent_id == "root" for ev in seq))

    def test_started_carries_source_orchestration_budget(self):
        b = E.Builder()
        ev = b.started("t_1", "c_1", "m1", source="local", orchestration="plan_execute",
                       budget={"max_rounds": 12})
        enc = E.encode(ev)
        self.assertEqual(enc["source"], "local")
        self.assertEqual(enc["orchestration"], "plan_execute")
        self.assertEqual(enc["budget"], {"max_rounds": 12})

    def test_emit_allocates_sequence_for_v2_events(self):
        from agent import events_v2 as V2

        b = E.Builder()
        seq = [b.started("t_1", "c_1", "m1")]
        seq.append(b.emit(V2.ModelUsage, round=1, prompt_tokens=10, completion_tokens=2,
                          cached_tokens=3))
        seq.append(b.emit(V2.GuardWarning, reason="连续无进展", text="提醒"))
        seq.append(b.finished("t_1", "stop"))
        E.validate(seq)
        self.assertEqual([ev.seq for ev in seq], [1, 2, 3, 4])
        self.assertEqual(seq[1].type, "model.usage")
        self.assertEqual(seq[2].type, "guard.warning")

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
    """events.py 纯模块：只读 schema（v2 辅助模块同样无 IO）。"""

    def test_imports_are_minimal(self):
        def names(rel):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
            return imported

        self.assertLessEqual(names("panel/agent/events.py"),
                             {"json", "dataclasses", "typing", "__future__", "agent"})
        self.assertLessEqual(names("panel/agent/events_v2.py"),
                             {"math", "dataclasses", "typing", "agent", "__future__"})
        self.assertLessEqual(names("panel/agent/loop_v2.py"),
                             {"json", "typing", "agent", "core", "__future__"})

    def test_no_io_calls(self):
        for rel in ("panel/agent/events.py", "panel/agent/events_v2.py",
                    "panel/agent/loop_v2.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            for bad in ("open(", "urlopen", "requests.", "socket.", "Path("):
                self.assertNotIn(bad, src, f"{rel} 不该出现 {bad}")


if __name__ == "__main__":
    unittest.main()
