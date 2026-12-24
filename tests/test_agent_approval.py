# -*- coding: utf-8 -*-
"""阶段 3：事件流里的审批交互（后端）。

三块：
1. `approval.wait_decided()` —— 服务端在事件流里等点按钮；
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
        tool_names=("read_file", "write_file"), all_tools=("read_file", "write_file"),
        tool_levels={"read_file": "read", "write_file": "write"},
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
        req = approval.request("c1", "write_file", {"path": "a.md"}, "write", "base", "D:/ws")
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
        out = e.run("write_file", {"path": "a.md", "content": "x"})
        self.assertFalse(out.ok)
        self.assertEqual(out.output, "")
        self.assertEqual(calls, [], "签票阶段不能执行工具")
        self.assertEqual(out.pending["ticket"], "tk-1")
        self.assertEqual(out.pending["risks"], ["高风险"])
        self.assertGreater(out.pending["expires_in"], 0)

    def test_resume_allow_runs_with_ticket(self):
        calls = []
        e = self._executor("allow", calls)
        pending = e.run("write_file", {"path": "a.md", "content": "x"}).pending
        out = e.resume(pending)
        self.assertTrue(out.ok)
        self.assertEqual(out.output, "写好了")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["ticket"], "tk-1", "执行时必须带上票据去核销")
        self.assertEqual(calls[0]["level"], "write")

    def test_resume_deny_is_refused_and_audited(self):
        calls = []
        e = self._executor("deny", calls)
        pending = e.run("write_file", {"path": "a.md", "content": "x"}).pending
        out = e.resume(pending)
        self.assertFalse(out.ok)
        self.assertIn("操作者拒绝执行", out.output)
        self.assertEqual(calls, [])
        self.assertEqual(self.refused, [("write_file", "操作者拒绝执行")])

    def test_resume_timeout(self):
        e = self._executor("timeout")
        pending = e.run("write_file", {}).pending
        out = e.resume(pending)
        self.assertIn("审批超时", out.output)

    def test_aborted_resume_raises(self):
        from agent.executor import ExecutionCancelled

        e = self._executor("aborted")
        pending = e.run("write_file", {}).pending
        with self.assertRaises(ExecutionCancelled):
            e.resume(pending)

    def test_no_ticket_fails_closed(self):
        e = Executor(
            make_view(), headless=False, interactive=True,
            precheck=lambda *a, **k: {"needs_confirm": True, "reason": "写文件"},
            requester=lambda *a, **k: {"ticket": "", "error": "待审批过多"},
            runner=lambda p: {"ok": True, "output": "不该执行"},
        )
        out = e.run("write_file", {})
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
            return ToolOutcome(ok=False, output="❌ write 失败：操作者拒绝执行")

    class _Transport:
        def __init__(self):
            self.rounds = [
                [StreamEnd(finish_reason="tool_calls",
                           tool_calls=[{"id": "c1", "type": "function",
                                        "function": {"name": "write_file",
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
        self.assertIn("操作者拒绝执行", events[3].output)


class _ForcedApprovalBase(unittest.TestCase):
    """超限强制审批（executor.force_confirm）的真实 approval 集成夹具。

    旧 bug：force_confirm 调 approval.request() → request 重跑 check() → 在 never /
    read 类 / kind 已 asked 时说"不用问" → 不签票 → executor fail-closed 成
    `❌ write 失败：无法申请审批票据`，弹窗永远不出现。
    """

    ask = "never"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="approval-force-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        patches = [
            mock.patch.object(approval, "STATE_FILE", self.tmp / "state.json"),
            mock.patch.object(approval, "AUDIT_FILE", self.tmp / "audit.log"),
            mock.patch.object(approval, "_ask_mode", lambda role: self.ask),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        approval._STATE = None
        approval._TICKETS.clear()
        self.addCleanup(approval._TICKETS.clear)
        self.calls = []
        self.refused = []

    def _runner(self, payload):
        """模拟 ctl.exec_tool：带票必须能核销；无票且不需要问时直接执行。"""
        self.calls.append(dict(payload))
        ticket = str(payload.get("ticket") or "")
        if ticket:
            rejected = approval.consume(
                ticket, payload["conv"], payload["name"], payload["args"],
                payload["level"], payload["role"], payload["workspace"])
            if rejected:
                return {"ok": False, "error": rejected}
        return {"ok": True, "output": "执行成功"}

    def _waiter(self, ticket, should_stop=None):
        self.assertTrue(approval.decide(ticket, True, False)["ok"])
        return approval.wait_decided(ticket, timeout=2)

    def _view(self, limits=None, **over):
        base = dict(perm="write", effective_perm="write", workspace=str(self.ws),
                    tool_levels={"read_file": "read", "write_file": "write"},
                    tool_names=("read_file", "write_file"), all_tools=("read_file", "write_file"),
                    tool_limits=dict(limits or {}))
        base.update(over)
        return make_view(**base)

    def _executor(self, limits=None, **kw):
        view = self._view(limits)
        return Executor(
            view, headless=False, interactive=True, precheck=approval.check,
            runner=self._runner, refuser=lambda conv, name, why: self.refused.append((name, why)),
            waiter=self._waiter,
        )

    def audit_events(self):
        path = self.tmp / "audit.log"
        if not path.exists():
            return []
        import json
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class ForcedApprovalCase(_ForcedApprovalBase):
    def test_never_in_workspace_write_over_limit_pops_approval(self):
        """never 档 + 工作区内 write 超限：第二次必须签票等审批，不能变「无法申请审批票据」。"""
        self.ask = "never"
        e = self._executor(limits={"write_file": 1})
        first = e.run("write_file", {"path": "a.md", "content": "x"})
        self.assertIsNone(first.pending, first.output)
        self.assertTrue(first.ok, first.output)
        self.assertEqual(len(self.calls), 1)

        second = e.run("write_file", {"path": "b.md", "content": "y"},
                       force_confirm="本轮 write 已调用 2 次（上限 1），继续执行需要你确认")
        self.assertIsNotNone(second.pending, "超限必须返回 pending 弹窗：" + second.output)
        pending = second.pending
        self.assertTrue(pending["ticket"])
        self.assertIn("上限 1", pending["reason"])
        self.assertEqual(len(self.calls), 1, "等待审批阶段不能执行工具")
        self.assertEqual(approval.snapshot("c1")["asked"], [])

        resumed = e.resume(pending)
        self.assertTrue(resumed.ok, resumed.output)
        self.assertEqual(resumed.output, "执行成功")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1]["ticket"], pending["ticket"], "执行时必须带 force 票去核销")
        self.assertEqual(approval.snapshot("c1")["asked"], [], "force 票不得写 asked")
        events = [e["event"] for e in self.audit_events()]
        self.assertEqual(events, ["asked", "decided", "consumed"])

    def test_never_read_over_limit_pops_approval(self):
        """read 类工具 check 永远不需要问；超限 force 仍要能签票弹窗。"""
        self.ask = "never"
        e = self._executor(limits={"read_file": 0})
        out = e.run("read_file", {"path": "a.md"},
                    force_confirm="本轮 read 每调用一次都需要确认（上限 0）")
        self.assertIsNotNone(out.pending, out.output)
        self.assertTrue(out.pending["ticket"])
        self.assertIn("上限 0", out.pending["reason"])
        self.assertEqual(self.calls, [])
        resumed = e.resume(out.pending)
        self.assertTrue(resumed.ok, resumed.output)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(approval.snapshot("c1")["asked"], [])

    def test_kind_mode_after_asked_over_limit_still_pops_approval(self):
        """kind 档第一次批准后已记 asked；之后再超限仍必须弹窗（旧 bug 会失败）。"""
        self.ask = "kind"
        e = self._executor(limits={"write_file": 1})
        first = e.run("write_file", {"path": "a.md", "content": "x"})
        self.assertIsNotNone(first.pending, "kind 首问应弹窗：" + first.output)
        self.assertTrue(e.resume(first.pending).ok)
        self.assertEqual(approval.snapshot("c1")["asked"], ["write"])

        second = e.run("write_file", {"path": "b.md", "content": "y"},
                       force_confirm="本轮 write 已调用 2 次（上限 1），继续执行需要你确认")
        self.assertIsNotNone(second.pending, "asked 后超限仍必须弹窗：" + second.output)
        self.assertIn("上限 1", second.pending["reason"])
        self.assertTrue(e.resume(second.pending).ok)
        self.assertEqual(approval.snapshot("c1")["asked"], ["write"])
        self.assertEqual(len(self.calls), 2)

    def test_force_ticket_does_not_write_asked_before_normal_ask(self):
        """kind 首问同时也是超限（上限 0）：force 票批准后不能把 kind 记成已问过。"""
        self.ask = "kind"
        e = self._executor(limits={"write_file": 0})
        out = e.run("write_file", {"path": "a.md", "content": "x"},
                    force_confirm="本轮 write 每调用一次都需要确认（上限 0）")
        self.assertIsNotNone(out.pending, out.output)
        self.assertTrue(e.resume(out.pending).ok)
        self.assertEqual(approval.snapshot("c1")["asked"], [], "force 票不写 asked")
        # 非超限的下一次（不 force）仍按 kind 首问规则要问
        self.assertTrue(approval.check("c1", "write_file", {"path": "c.md", "content": "z"},
                                       "write", "base", str(self.ws))["needs_confirm"])

    def test_non_force_never_semantics_unchanged(self):
        """非 force：never 档工作区内 write 直接执行、无 pending、无票、不写 asked。"""
        self.ask = "never"
        e = self._executor(limits={"write_file": 4})
        out = e.run("write_file", {"path": "a.md", "content": "x"})
        self.assertIsNone(out.pending, out.output)
        self.assertTrue(out.ok, out.output)
        self.assertEqual(self.calls[0]["ticket"], "")
        self.assertEqual(approval.snapshot("c1")["asked"], [])

    def test_headless_force_still_refuses(self):
        """无头模式仍然 fail-closed：force 超限也只是拒绝，不会自动同意/弹窗。"""
        self.ask = "never"
        view = self._view(limits={"write_file": 0})
        e = Executor(view, headless=True, allow_write=True, interactive=False,
                     precheck=approval.check, runner=self._runner,
                     refuser=lambda conv, name, why: self.refused.append((name, why)))
        out = e.run("write_file", {"path": "a.md", "content": "x"},
                    force_confirm="本轮 write 每调用一次都需要确认（上限 0）")
        self.assertFalse(out.ok)
        self.assertIsNone(out.pending)
        self.assertIn("无头模式不会自动同意", out.output)
        self.assertIn("上限 0", out.output)
        self.assertEqual(self.calls, [])


class ForcedApprovalLoopCase(_ForcedApprovalBase):
    """loop 端到端：超限 force 必须产出 `tool.approval` 事件（前端据此弹窗），
    允许后带票执行并产出 `tool.result`。"""

    class _Transport:
        def __init__(self, name="write_file", args='{"path":"a.md","content":"x"}'):
            self.rounds = [
                [StreamEnd(finish_reason="tool_calls",
                           tool_calls=[{"id": "c1", "type": "function",
                                        "function": {"name": name, "arguments": args}}])],
                [StreamEnd(finish_reason="stop")],
            ]

        def stream(self, payload, signal=None):
            for item in self.rounds.pop(0):
                yield item

    def _run_loop(self, limits, name="write_file", args='{"path":"a.md","content":"x"}'):
        view = self._view(limits=limits, tool_names=(name,), all_tools=("read_file", "write_file"),
                          tool_levels={"read_file": "read", "write_file": "write"})
        ex = Executor(view, headless=False, interactive=True, precheck=approval.check,
                      runner=self._runner, waiter=self._waiter,
                      refuser=lambda conv, nm, why: self.refused.append((nm, why)))
        events = list(lp.run_turn(
            view=view, user_message={"role": "user", "content": "做事"},
            transport=self._Transport(name=name, args=args), executor=ex, turn_id="t1"))
        E.validate(events)
        return events

    def test_never_write_over_limit_emits_tool_approval_event(self):
        self.ask = "never"
        events = self._run_loop({"write_file": 0})
        kinds = [e.type for e in events]
        self.assertIn("tool.approval", kinds, kinds)
        approval_event = next(e for e in events if e.type == "tool.approval")
        self.assertTrue(approval_event.ticket)
        self.assertIn("上限 0", approval_event.reason)
        result = next(e for e in events if e.type == "tool.result")
        self.assertTrue(result.ok, result.output)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["ticket"], approval_event.ticket)
        self.assertEqual(approval.snapshot("c1")["asked"], [])

    def test_read_over_limit_emits_tool_approval_event(self):
        self.ask = "never"
        events = self._run_loop({"read_file": 0}, name="read_file", args='{"path":"a.md"}')
        kinds = [e.type for e in events]
        self.assertIn("tool.approval", kinds, kinds)
        approval_event = next(e for e in events if e.type == "tool.approval")
        self.assertIn("上限 0", approval_event.reason)
        result = next(e for e in events if e.type == "tool.result")
        self.assertTrue(result.ok, result.output)
        self.assertEqual(self.calls[0]["ticket"], approval_event.ticket)
        self.assertEqual(approval.snapshot("c1")["asked"], [])


if __name__ == "__main__":
    unittest.main()
