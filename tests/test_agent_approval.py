# -*- coding: utf-8 -*-
"""阶段 3：事件流里的审批交互（后端）。

三块：
1. `approval.wait_decided()` —— 服务端在事件流里等用户点按钮；
2. `Executor` 的 pending / resume 两阶段（`run()` 只签票不执行，`resume()` 等决定再执行）；
3. `loop.run_turn()` 把 pending 变成 `tool.approval` 事件，之后仍然有 `tool.result`。

判定权威始终在执行面的 `consume()`：等到 allow 只是"可以去试"，
票据对不上（参数/工作区/级别/卡）照样会被拒。
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import events as E  # noqa: E402
from agent import loop as lp  # noqa: E402
from agent.executor import Executor, ToolOutcome  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from agent.view import SessionView  # noqa: E402
from core import approval  # noqa: E402


def make_view(**over):
    base = dict(
        conv="c1", perm="write", effective_perm="write", workspace="D:/ws", workspace_note="",
        role="base", alias="qwen", max_tokens=1024,
        tool_names=("read", "write"), all_tools=("read", "write"),
        tool_levels={"read": "read", "write": "write"},
    )
    base.update(over)
    return SessionView(**base)


class WaitDecidedCase(unittest.TestCase):
    """approval.wait_decided 的五种返回值。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="approval-wait-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        patches = [
            mock.patch.object(approval, "STATE_FILE", self.tmp / "state.json"),
            mock.patch.object(approval, "AUDIT_FILE", self.tmp / "audit.log"),
            mock.patch.object(approval, "_ask_mode", lambda role: "always"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        approval._STATE = None
        approval._TICKETS.clear()
        self.addCleanup(approval._TICKETS.clear)

    def _ticket(self):
        req = approval.request("c1", "write", {"path": "a.md"}, "write", "base", "D:/ws")
        self.assertTrue(req.get("ticket"), req)
        return req["ticket"]

    def test_allow(self):
        ticket = self._ticket()
        approval.decide(ticket, True)
        self.assertEqual(approval.wait_decided(ticket, timeout=2), "allow")

    def test_deny(self):
        ticket = self._ticket()
        approval.decide(ticket, False)
        self.assertEqual(approval.wait_decided(ticket, timeout=2), "deny")

    def test_gone(self):
        self.assertEqual(approval.wait_decided("nope", timeout=0.2), "gone")

    def test_timeout_on_expiry(self):
        ticket = self._ticket()
        with mock.patch.object(approval, "TICKET_TTL", 0.05):
            # 票据已按原来的 TTL 签发，这里直接把过期时间改近
            approval._TICKETS[ticket]["expires"] = __import__("time").time() - 1
            self.assertEqual(approval.wait_decided(ticket, timeout=0.5), "timeout")

    def test_aborted(self):
        ticket = self._ticket()
        self.assertEqual(
            approval.wait_decided(ticket, timeout=2, should_stop=lambda: True), "aborted")

    def test_missing_ticket_is_gone(self):
        self.assertEqual(approval.wait_decided("", timeout=0.1), "gone")


def fake_requester(**kw):
    def _req(conv, name, args, level, role, workspace):
        return {"needs_confirm": True, "reason": "写文件",
                "risks": ["高风险"], "ticket": "tk-1", "expires_at": 4102444800}
    return _req


class ExecutorPendingCase(unittest.TestCase):
    def _executor(self, decision, calls=None):
        self.refused = []
        calls = calls if calls is not None else []

        def runner(payload):
            calls.append(dict(payload))
            return {"ok": True, "output": "写好了"}

        return Executor(
            make_view(), headless=False, interactive=True, runner=runner,
            precheck=lambda *a, **k: {"needs_confirm": True, "reason": "写文件",
                                      "risks": ["高风险"]},
            refuser=lambda conv, name, why: self.refused.append((name, why)),
            requester=fake_requester(),
            waiter=lambda ticket, should_stop=None: decision,
        )

    def test_run_returns_pending_without_executing(self):
        calls = []
        e = self._executor("allow", calls)
        out = e.run("write", {"path": "a.md", "content": "x"})
        self.assertFalse(out.ok)
        self.assertEqual(out.output, "")
        self.assertEqual(calls, [], "签票阶段不能执行工具")
        self.assertEqual(out.pending["ticket"], "tk-1")
        self.assertEqual(out.pending["risks"], ["高风险"])
        self.assertGreater(out.pending["expires_in"], 0)

    def test_resume_allow_runs_with_ticket(self):
        calls = []
        e = self._executor("allow", calls)
        pending = e.run("write", {"path": "a.md", "content": "x"}).pending
        out = e.resume(pending)
        self.assertTrue(out.ok)
        self.assertEqual(out.output, "写好了")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["ticket"], "tk-1", "执行时必须带上票据去核销")
        self.assertEqual(calls[0]["level"], "write")

    def test_resume_deny_is_refused_and_audited(self):
        calls = []
        e = self._executor("deny", calls)
        pending = e.run("write", {"path": "a.md", "content": "x"}).pending
        out = e.resume(pending)
        self.assertFalse(out.ok)
        self.assertIn("用户拒绝执行", out.output)
        self.assertEqual(calls, [])
        self.assertEqual(self.refused, [("write", "用户拒绝执行")])

    def test_resume_timeout(self):
        e = self._executor("timeout")
        pending = e.run("write", {}).pending
        out = e.resume(pending)
        self.assertIn("审批超时", out.output)

    def test_aborted_resume_raises(self):
        from agent.executor import ExecutionCancelled

        e = self._executor("aborted")
        pending = e.run("write", {}).pending
        with self.assertRaises(ExecutionCancelled):
            e.resume(pending)

    def test_no_ticket_fails_closed(self):
        e = Executor(
            make_view(), headless=False, interactive=True,
            precheck=lambda *a, **k: {"needs_confirm": True, "reason": "写文件"},
            requester=lambda *a, **k: {"ticket": "", "error": "待审批过多"},
            runner=lambda p: {"ok": True, "output": "不该执行"},
        )
        out = e.run("write", {})
        self.assertFalse(out.ok)
        self.assertIn("待审批过多", out.output)
        self.assertIsNone(out.pending)


class LoopApprovalCase(unittest.TestCase):
    """loop 必须把 pending 变成 tool.approval，之后照常有 tool.result。"""

    class _Executor:
        def __init__(self, allow):
            self.allow = allow
            self.resumed = []

        def run(self, name, args, signal=None, force_confirm=""):
            return ToolOutcome(ok=False, output="", pending={
                "ticket": "tk-1", "name": name, "arguments": dict(args),
                "reason": "写文件", "risks": ["高风险"], "expires_in": 300})

        def resume(self, pending, signal=None):
            self.resumed.append(pending["ticket"])
            if self.allow:
                return ToolOutcome(ok=True, output="写好了")
            return ToolOutcome(ok=False, output="❌ write 失败：用户拒绝执行")

    class _Transport:
        def __init__(self):
            self.rounds = [
                [StreamEnd(finish_reason="tool_calls",
                           tool_calls=[{"id": "c1", "type": "function",
                                        "function": {"name": "write",
                                                     "arguments": '{"path":"a.md"}'}}])],
                [StreamEnd(finish_reason="stop")],
            ]

        def stream(self, payload, signal=None):
            for item in self.rounds.pop(0):
                yield item

    def _run(self, allow):
        executor = self._Executor(allow)
        events = list(lp.run_turn(
            view=make_view(), user_message={"role": "user", "content": "写个文件"},
            transport=self._Transport(), executor=executor, turn_id="t1"))
        E.validate(events)
        return events, executor

    def test_approval_event_then_result(self):
        events, executor = self._run(True)
        kinds = [e.type for e in events]
        self.assertEqual(kinds[1:4], ["tool.call", "tool.approval", "tool.result"])
        approval_event = events[2]
        self.assertEqual(approval_event.ticket, "tk-1")
        self.assertEqual(approval_event.risks, ("高风险",))
        self.assertEqual(executor.resumed, ["tk-1"])
        self.assertTrue(events[3].ok)

    def test_denied_still_has_result(self):
        events, _ = self._run(False)
        self.assertEqual([e.type for e in events][2], "tool.approval")
        self.assertFalse(events[3].ok)
        self.assertIn("用户拒绝执行", events[3].output)


if __name__ == "__main__":
    unittest.main()
