# -*- coding: utf-8 -*-
"""loop 保守有限并发批次：只读无审批整批才并发，否则回退串行。"""
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

import tools  # noqa: E402
import tools_catalog  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, FakeTransport, call, make_view, run,
)


class TimedExec:
    def __init__(self, delay=0.05):
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()
        self.calls = []
        self.forced = []

    def run(self, name, args, signal=None, force_confirm=""):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls.append((name, dict(args)))
            self.forced.append(force_confirm)
        try:
            time.sleep(self.delay)
            return ToolOutcome(ok=True, output=name + ":" + str(args.get("path", "")))
        finally:
            with self.lock:
                self.active -= 1


def _two_calls(name1="read_file", name2="read_file"):
    return FakeTransport([
        [StreamEnd(finish_reason="tool_calls", tool_calls=[
            call("c1", name1, '{"path":"a"}'),
            call("c2", name2, '{"path":"b"}')])],
        [StreamEnd(finish_reason="stop")],
    ])


class LoopParallelCase(unittest.TestCase):
    def _view(self, **over):
        base = dict(
            tool_limits={"read_file": 10, "web_search": 10},
            tool_names=("read_file", "web_search"),
            all_tools=("read_file", "web_search"),
            tool_parallel={"read_file": "parallel-read",
                           "web_search": "parallel-read"},
        )
        base.update(over)
        return make_view(**base)

    def test_two_parallel_reads_run_concurrently_and_keep_order(self):
        t = _two_calls()
        ex = TimedExec()
        session = FakeSession()
        events, _, session = run(t, executor=ex, session=session,
                                 view=self._view(), tools=TOOLS)
        self.assertEqual(ex.max_active, 2, "两个只读调用应并发执行")
        self.assertEqual(ex.forced, ["", ""])
        self.assertEqual([e.type for e in events][1:6], [
            "tool.call", "tool.call", "tool.result", "tool.result",
            "turn.finished"])
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual([e.output for e in results],
                         ["read_file:a", "read_file:b"])
        tool_msgs = [m for m in session.messages if m.get("role") == "tool"]
        self.assertEqual([m["content"] for m in tool_msgs],
                         ["read_file:a", "read_file:b"])

    def test_any_serial_tool_falls_back_to_serial(self):
        t = _two_calls("read_file", "web_search")
        ex = TimedExec()
        view = self._view(tool_parallel={"read_file": "parallel-read",
                                         "web_search": "serial"})
        events, _, _ = run(t, executor=ex, session=FakeSession(),
                           view=view, tools=TOOLS)
        self.assertEqual(ex.max_active, 1, "含 serial 工具必须回退串行")
        self.assertEqual([e.type for e in events][1:5], [
            "tool.call", "tool.result", "tool.call", "tool.result"])

    def test_quota_exhaustion_falls_back_to_serial_with_force(self):
        t = _two_calls()
        ex = TimedExec()
        view = self._view(tool_limits={"read_file": 1, "web_search": 10})
        _, _, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(ex.max_active, 1, "额度不足整批预留必须回退串行")
        self.assertEqual(ex.forced[0], "")
        self.assertIn("上限 1", ex.forced[1])

    def test_unknown_or_unavailable_tool_falls_back_to_serial(self):
        t = _two_calls("read_file", "web_search")
        ex = TimedExec()
        view = self._view(tool_names=("read_file",),
                          all_tools=("read_file", "web_search"))
        _, _, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(ex.max_active, 1)
        self.assertEqual(len(ex.calls), 2)

    def test_invalid_args_fall_back_to_serial_without_consuming_quota(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[
                call("c1", "read_file", "{}"),
                call("c2", "read_file", '{"path":"b"}')])],
            [StreamEnd(finish_reason="stop")],
        ])
        ex = TimedExec()
        view = self._view(tool_limits={"read_file": 1, "web_search": 10})
        _, _, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(ex.max_active, 1, "非法参数不得进入并发批次")
        self.assertEqual(ex.forced, ["", ""],
                         "缺失必填参数的调用不扣配额，第二次合法调用仍免询问")

    def test_catalog_and_view_expose_parallel_attrs(self):
        by_name = {t["name"]: t for t in tools.catalog("full")}
        self.assertEqual(by_name["read_file"]["parallel"], "parallel-read")
        self.assertEqual(by_name["write_file"]["parallel"], "serial")
        self.assertEqual(by_name["run_command"]["parallel"], "serial")
        # view 层带出目录的 parallel 映射（会话视图测试见 test_agent_executor）
        self.assertIn("parallel", tools_catalog.surface_records()[0])


if __name__ == "__main__":
    unittest.main()
