# -*- coding: utf-8 -*-
"""`panel/agent/loop.py` 的每工具限额、强制收尾轮与权限提醒（只在 system，不伪装成 user）。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent.executor import ToolOutcome  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS,
    FakeExecutor,
    FakeSession,
    FakeTransport,
    call,
    delta,
    make_view,
    run,
)


class PermissionTailReminderCase(unittest.TestCase):
    """工具变更说明只在 system；绝不伪装成 user 消息，也不每轮重复成操作者指令。"""

    def test_reminder_lives_in_system_and_never_as_user_on_each_round(self):
        note = "【系统提醒】工具设置通知：\n（系统提示：本轮可用工具已变更。已移除工具：write_file。请以本轮 tools 定义为准。）"
        session = FakeSession()
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()])],
            [delta("好"), StreamEnd(finish_reason="stop")],
        ])
        run(t, executor=FakeExecutor([ToolOutcome(ok=True, output="读到了")]),
            session=session, tools=TOOLS, perm_note=note)
        self.assertEqual(len(t.payloads), 2)
        for payload in t.payloads:
            msgs = payload["messages"]
            self.assertEqual(msgs[0]["role"], "system")
            self.assertIn("已移除工具", msgs[0]["content"])
            # 唯一一条 user 是真实提问：没有尾部伪 user 提醒，也没有“收到确认”。
            users = [m for m in msgs if m["role"] == "user"]
            self.assertEqual(len(users), 1)
            self.assertEqual(users[0]["content"], "问题")
            self.assertNotIn("本轮工具提醒", json.dumps(msgs, ensure_ascii=False))
            self.assertNotIn("本轮可用工具已变更", json.dumps(msgs[1:], ensure_ascii=False))
        self.assertEqual(t.payloads[1]["messages"][-1]["role"], "tool")

    def test_no_permission_note_adds_no_trailing_reminder(self):
        t = FakeTransport([[delta("好"), StreamEnd(finish_reason="stop")]])
        run(t)
        msgs = t.payloads[0]["messages"]
        self.assertEqual([m["role"] for m in msgs], ["user"])
        self.assertNotIn("本轮工具提醒", msgs[-1]["content"])


class ToolLimitCase(unittest.TestCase):
    """每工具限额：超过上限后不熔断，而是每一次调用都强制审批。"""

    def _limited_view(self, **limits):
        return make_view(tool_limits=dict(limits), max_rounds=10)

    def test_over_limit_asks_instead_of_failing(self):
        """read 上限 1：第二次调用不执行，但结果原因是"需要确认"，不是"步数用尽"。"""
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[call("c1"), call("c2", args='{"path":"b.md"}')])],
            [delta("好的"), StreamEnd(finish_reason="stop")],
        ])
        view = self._limited_view(read_file=1)
        ex = FakeExecutor([ToolOutcome(ok=True, output="第一个"),
                           ToolOutcome(ok=False, output="需要人工审批，但无头模式不会自动同意")])
        _, ex, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(len(ex.calls), 2, "第二次仍然交给执行面，由它去要审批")
        self.assertEqual(ex.forced[0], "", "第一次没超限，不该强制审批")
        self.assertIn("上限 1", ex.forced[1], "超限那次必须带上强制审批原因")

    def test_zero_limit_asks_every_time(self):
        t = FakeTransport([[StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")])],
                           [StreamEnd(finish_reason="stop")]])
        ex = FakeExecutor([ToolOutcome(ok=False, output="需要人工审批")])
        _, ex, _ = run(t, executor=ex, session=FakeSession(),
                       view=self._limited_view(read_file=0), tools=TOOLS)
        self.assertIn("上限 0", ex.forced[0], "0 = 每次调用都要问")

    def test_unlimited_never_asks(self):
        t = FakeTransport([[StreamEnd(finish_reason="tool_calls",
                                      tool_calls=[call(f"c{i}") for i in range(4)])],
                           [StreamEnd(finish_reason="stop")]])
        ex = FakeExecutor([ToolOutcome(ok=True, output="ok")] * 4)
        _, ex, _ = run(t, executor=ex, session=FakeSession(),
                       view=self._limited_view(read_file=-1), tools=TOOLS)
        self.assertEqual(len(ex.calls), 4)
        self.assertEqual(ex.forced, ["", "", "", ""], "-1 = 不限，永远不强制审批")

    def test_counter_is_per_tool(self):
        """read 用满不影响 write：两个工具各自计数。"""
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[call("c1", "read_file"), call("c2", "write_file", '{"path":"a"}')])],
            [StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="r"), ToolOutcome(ok=True, output="w")])
        _, ex, _ = run(t, executor=ex, session=FakeSession(),
                       view=self._limited_view(read_file=1, write_file=1), tools=TOOLS)
        self.assertEqual(ex.forced, ["", ""], "两个工具各自计数，各用一次都没超限")

    def test_forced_final_round_has_no_tools(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")])],
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c2")])],
            [delta("最后答案"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="a"), ToolOutcome(ok=True, output="b")])
        events, _, _ = run(t, executor=ex, tools=TOOLS,
                           view=make_view(max_rounds=2),
                           limits={"max_rounds": 2})
        self.assertEqual(len(t.payloads), 3)
        self.assertNotIn("tools", t.payloads[2])
        final_msgs = t.payloads[2]["messages"]
        self.assertEqual(final_msgs[0]["role"], "system")
        self.assertIn("【系统提醒】本轮工具回合已达上限", final_msgs[0]["content"])
        self.assertNotIn("本轮工具回合已达上限",
                         json.dumps(final_msgs[1:], ensure_ascii=False),
                         "上限提示不能伪装成 user 消息")
        self.assertEqual([m["role"] for m in final_msgs if m["role"] == "user"], ["user"])
        self.assertEqual(events[-1].message["content"], "最后答案")

if __name__ == "__main__":
    unittest.main()
