# -*- coding: utf-8 -*-
"""只读幂等工具的瞬时失败内部重试（设计 §15.1）：一次、300ms、不耗配额/模型轮次。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent.executor import ToolOutcome  # noqa: E402
from agent.loop_retry import RETRY_DELAY_S, is_transient_failure, should_retry  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, FakeTransport, call, delta, make_view, run,
)


def _view(**over):
    base = dict(
        tool_parallel={"read_file": "parallel-read", "web_search": "parallel-read",
                       "write_file": "serial"},
        tool_limits={"read_file": 5, "web_search": 5, "write_file": 5},
        max_rounds=10,
    )
    base.update(over)
    return make_view(**base)


class RetryPolicyCase(unittest.TestCase):
    def test_transient_versus_permanent_markers(self):
        self.assertTrue(is_transient_failure(ToolOutcome(ok=False, output="❌ read_file 失败：读取超时")))
        self.assertTrue(is_transient_failure(ToolOutcome(ok=False, output="Connection reset by peer")))
        self.assertFalse(is_transient_failure(ToolOutcome(ok=False, output="❌ read_file 失败：文件不存在")))
        self.assertFalse(is_transient_failure(ToolOutcome(ok=False, output="需要人工审批")))
        self.assertFalse(is_transient_failure(ToolOutcome(ok=False, output="", pending={"kind": "approval"})))
        self.assertFalse(is_transient_failure(ToolOutcome(ok=True, output="超时提示只是正文")))

    def test_only_read_only_idempotent_tools_retry(self):
        view = _view()
        timeout = ToolOutcome(ok=False, output="读取超时")
        self.assertTrue(should_retry(view, "read_file", timeout))
        self.assertTrue(should_retry(view, "web_search", timeout))
        self.assertFalse(should_retry(view, "write_file", timeout), "写类工具不自动重试")
        self.assertFalse(should_retry(view, "run_command", timeout), "执行类工具不自动重试")
        self.assertFalse(should_retry(view, "unknown_tool", timeout))
        self.assertFalse(should_retry(view, "read_file", timeout, force="上限 1"),
                         "强制确认的调用不重试")


class LoopRetryCase(unittest.TestCase):
    def test_transient_read_failure_retries_once_with_backoff(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")])],
            [delta("好了"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([
            ToolOutcome(ok=False, output="❌ read_file 失败：读取超时"),
            ToolOutcome(ok=True, output="ok"),
        ])
        with mock.patch("agent.loop_retry.time.sleep") as sleep:
            events, ex, _ = run(t, executor=ex, session=FakeSession(), view=_view(), tools=TOOLS)
        self.assertEqual(len(ex.calls), 2)
        self.assertEqual(ex.calls, [("read_file", {"path": "a.md"})] * 2)
        self.assertEqual(ex.forced, ["", ""], "重试不新增审批")
        sleep.assert_called_once_with(RETRY_DELAY_S)
        self.assertEqual(RETRY_DELAY_S, 0.3)
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual(len(results), 1, "重试不新增 tool.result 事件")
        self.assertTrue(results[0].ok)
        self.assertEqual(results[0].output, "ok")
        self.assertEqual(len(t.payloads), 2, "重试不新增模型轮次")
        self.assertFalse([e.type for e in events if e.type == "model.usage"])

    def test_permanent_read_failure_is_not_retried(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")])],
            [delta("没读到"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=False, output="❌ read_file 失败：文件不存在")])
        with mock.patch("agent.loop_retry.time.sleep") as sleep:
            events, ex, _ = run(t, executor=ex, session=FakeSession(), view=_view(), tools=TOOLS)
        self.assertEqual(len(ex.calls), 1)
        sleep.assert_not_called()
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].ok)

    def test_write_tool_transient_text_is_not_retried(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[call("c1", "write_file",
                                        '{"path":"a.md","content":"x"}')])],
            [delta("没写成"), StreamEnd(finish_reason="stop")],
        ])
        view = _view(tool_names=("write_file",), all_tools=("write_file",),
                     tool_parallel={"write_file": "serial"})
        ex = FakeExecutor([ToolOutcome(ok=False, output="❌ write_file 失败：写入超时")])
        with mock.patch("agent.loop_retry.time.sleep") as sleep:
            run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(len(ex.calls), 1, "写类工具不重试（避免重复副作用）")
        sleep.assert_not_called()

    def test_retry_once_only(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")])],
            [delta("还是失败"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([
            ToolOutcome(ok=False, output="❌ read_file 失败：读取超时"),
            ToolOutcome(ok=False, output="❌ read_file 失败：读取超时"),
        ])
        with mock.patch("agent.loop_retry.time.sleep") as sleep:
            events, ex, _ = run(t, executor=ex, session=FakeSession(), view=_view(), tools=TOOLS)
        self.assertEqual(len(ex.calls), 2)
        sleep.assert_called_once_with(RETRY_DELAY_S)
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].ok)

    def test_retry_does_not_consume_a_second_quota(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1", "read_file", '{"path":"a"}')])],
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c2", "read_file", '{"path":"b"}')])],
            [delta("完成"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([
            ToolOutcome(ok=False, output="❌ read_file 失败：读取超时"),
            ToolOutcome(ok=True, output="a"),
            ToolOutcome(ok=True, output="b"),
        ])
        view = _view(tool_limits={"read_file": 2, "web_search": 5, "write_file": 5})
        with mock.patch("agent.loop_retry.time.sleep") as sleep:
            events, ex, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(len(ex.calls), 3)
        self.assertEqual(ex.forced, ["", "", ""],
                         "重试复用同一配额预留；第二次调用仍免询问")
        sleep.assert_called_once_with(RETRY_DELAY_S)
        self.assertEqual(len(t.payloads), 3, "重试不增加模型轮次")
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual([r.output for r in results], ["a", "b"])

    def test_parallel_read_retry_stays_one_call_and_result_per_call(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[
                call("c1", "read_file", '{"path":"a"}'),
                call("c2", "read_file", '{"path":"b"}')])],
            [delta("完成"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([
            ToolOutcome(ok=False, output="❌ read_file 失败：读取超时"),
            ToolOutcome(ok=True, output="ok-1"),
            ToolOutcome(ok=True, output="ok-2"),
        ])
        with mock.patch("agent.loop_retry.time.sleep") as sleep:
            events, ex, _ = run(t, executor=ex, session=FakeSession(), view=_view(), tools=TOOLS)
        self.assertEqual(len(ex.calls), 3, "整批 2 个调用 + 1 次重试")
        self.assertEqual(len([e for e in events if e.type == "tool.call"]), 2)
        self.assertEqual(len([e for e in events if e.type == "tool.result"]), 2)
        sleep.assert_called_once_with(RETRY_DELAY_S)
        self.assertEqual(len(t.payloads), 2)


if __name__ == "__main__":
    unittest.main()
