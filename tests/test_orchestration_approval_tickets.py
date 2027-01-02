# -*- coding: utf-8 -*-
"""编排边界：审批票据跨重启、票据归属/撤销与 pending 审批状态持久化。"""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import orchestration_resume as resume_mod  # noqa: E402
from agent.orchestration_state import ConversationRun, Plan  # noqa: E402
from agent.orchestration_store import OrchestrationStore  # noqa: E402
from core import approval  # noqa: E402


class TicketRestartCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ticket-restart-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        patches = [
            mock.patch.object(approval, "STATE_FILE", self.tmp / "approval-state.json"),
            mock.patch.object(approval, "AUDIT_FILE", self.tmp / "approval.log"),
            mock.patch.object(approval, "TICKETS_FILE", self.tmp / "approval-tickets.json"),
            mock.patch.object(approval, "_ask_mode", lambda role: "always"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        approval._STATE = None
        approval._TICKETS.clear()
        self.addCleanup(approval._TICKETS.clear)
        self.addCleanup(setattr, approval, "_STATE", None)

    def _request(self, name="write_file", args=None, conv="c1", **kw):
        args = args if args is not None else {"path": "a.txt", "content": "x"}
        req = approval.request(conv, name, args, "write", "", str(self.ws), **kw)
        self.assertTrue(req.get("ticket"), req)
        return req

    def _restart(self):
        approval._TICKETS.clear()
        approval._STATE = None

    def _consume(self, ticket, conv="c1", name="write_file", args=None, level="write"):
        args = args if args is not None else {"path": "a.txt", "content": "x"}
        return approval.consume(ticket, conv, name, args, level, "", str(self.ws))

    def test_ticket_survives_restart_and_consumes_exactly_once(self):
        ticket = self._request()["ticket"]
        self._restart()
        self.assertTrue(approval.decide(ticket, True, False)["ok"])
        self._restart()
        self.assertEqual(self._consume(ticket), "")
        self.assertIn("没有有效", self._consume(ticket))
        # 已核销墓碑同样跨重启：再次清空内存后也不能复用
        self._restart()
        self.assertIn("没有有效", self._consume(ticket))
        self.assertEqual(approval.wait_decided(ticket, timeout=0.2), "gone")
        audit = [__import__("json").loads(line)["event"]
                 for line in (self.tmp / "approval.log").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(audit, ["asked", "decided", "consumed"])

    def test_persisted_deny_and_decided_state_survive_restart(self):
        ticket = self._request()["ticket"]
        self._restart()
        self.assertTrue(approval.decide(ticket, False, False)["ok"])
        self._restart()
        second = approval.decide(ticket, True, False)
        self.assertFalse(second["ok"])
        self.assertIn("已经决定", second["error"])
        self.assertIn("没有批准", self._consume(ticket))
        self.assertEqual(approval.wait_decided(ticket, timeout=0.2), "deny")

    def test_expired_ticket_after_restart_stays_expired(self):
        with mock.patch.object(approval, "TICKET_TTL", 0.05):
            ticket = self._request()["ticket"]
            wait_ticket = self._request()["ticket"]
        time.sleep(0.08)
        self._restart()
        self.assertIn("过期", self._consume(ticket))
        self.assertFalse(approval.decide(ticket, True, False)["ok"])
        self.assertEqual(approval.wait_decided(wait_ticket, timeout=0.2), "timeout")

    def test_bound_ticket_is_invalidated_on_abandon_and_other_turn_survives(self):
        with tempfile.TemporaryDirectory() as root:
            store = OrchestrationStore(root)
            run_state = ConversationRun.new("t_parent", "c1", strategy="manager_worker")
            worker = run_state.spawn_worker("root", task="调研", tools=["read_file"])
            worker.start()
            run_state.status = "interrupted"
            store.save(run_state)
            ticket = self._request(turn_id="t_parent", call_id="w1", agent_id=worker.id)["ticket"]
            other = self._request(turn_id="t_other", call_id="w2")["ticket"]
            self.assertTrue(approval.decide(ticket, True, False)["ok"])
            self.assertTrue(approval.decide(other, True, False)["ok"])
            out = resume_mod.abandon("c1", "t_parent", store=store)
            self.assertTrue(out["ok"])
        self._restart()
        self.assertIn("没有有效", self._consume(ticket))
        self.assertFalse(approval.decide(ticket, True, False)["ok"])
        self.assertEqual(self._consume(other), "", "别的回合票据不应被父取消误伤")

    def test_apply_resume_invalidates_parent_ticket(self):
        with tempfile.TemporaryDirectory() as root:
            store = OrchestrationStore(root)
            run_state = ConversationRun.new("t_parent", "c1", strategy="plan_execute")
            plan = Plan.new("目标", [{"title": "步骤一"}])
            plan.set_ready()
            run_state.attach_plan(plan)
            plan.start()
            run_state.status = "interrupted"
            plan.status = "interrupted"
            request = self._request(turn_id="t_parent", call_id="c1")
            ticket = request["ticket"]
            run_state.note_approval("c1", "root", "write_file", "越界", ticket=ticket,
                                    expires_at=request["expires_at"])
            store.save(run_state)
            approval.decide(ticket, True, False)
            with mock.patch("agent.sessions.load_messages", return_value=[]), \
                    mock.patch("agent.sessions.append_many") as append_many:
                resume_mod.apply("c1", "t_parent", store=store)
            append_many.assert_not_called()
            self.assertEqual(store.load("c1", "t_parent").approvals[0]["decision"],
                             "cancelled", "续跑接替父回合时 pending 审批必须取消")
        self._restart()
        self.assertIn("没有有效", self._consume(ticket))

    def test_pending_approval_metadata_roundtrips(self):
        with tempfile.TemporaryDirectory() as root:
            store = OrchestrationStore(root)
            run_state = ConversationRun.new("t_ap", "c_ap", strategy="manager_worker")
            run_state.note_approval("w:r1:c1", "worker_1", "write_file", "越界",
                                    ticket="tk-1", expires_at=123.0)
            store.save(run_state)
            loaded = store.load("c_ap", "t_ap")
            item = loaded.approvals[0]
            self.assertEqual(item["decision"], "pending")
            self.assertEqual(item["ticket"], "tk-1")
            self.assertEqual(item["expires_at"], 123.0)
            self.assertTrue(loaded.resolve_approval("w:r1:c1", "approved"))
            self.assertEqual(loaded.approvals[0]["decision"], "approved")

    def test_pending_approval_reconciles_with_persisted_ticket_after_restart(self):
        with tempfile.TemporaryDirectory() as root:
            store = OrchestrationStore(root)

            def _pending_run(turn, conv, call_id):
                run_state = ConversationRun.new(turn, conv, strategy="manager_worker")
                worker = run_state.spawn_worker("root", task="调研", tools=["read_file"])
                worker.start()
                request = self._request(conv=conv, turn_id=turn, call_id=call_id,
                                        agent_id=worker.id)
                run_state.note_approval(call_id, worker.id, "write_file", "越界",
                                        ticket=request["ticket"],
                                        expires_at=request["expires_at"])
                run_state.status = "running"
                store.save(run_state)
                return request["ticket"]

            allow_ticket = _pending_run("t_allow", "c_allow", "w:r1:c1")
            deny_ticket = _pending_run("t_deny", "c_deny", "w:r1:c2")
            self._restart()
            recovered = store.recover_pending()
            self.assertEqual(len(recovered), 2)
            loaded = store.load("c_allow", "t_allow")
            self.assertEqual(loaded.status, "interrupted")
            self.assertEqual(loaded.approvals[0]["decision"], "pending",
                             "未过期的 pending 审批跨重启保留，等待操作者决定")
            self.assertTrue(approval.decide(allow_ticket, True, False)["ok"])
            self.assertTrue(approval.decide(deny_ticket, False, False)["ok"])
            self._restart()
            store.state_summary()
            self.assertEqual(
                store.load("c_allow", "t_allow").approvals[0]["decision"], "approved")
            self.assertEqual(
                store.load("c_deny", "t_deny").approvals[0]["decision"], "denied")


if __name__ == "__main__":
    unittest.main()
