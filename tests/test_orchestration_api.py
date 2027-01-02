# -*- coding: utf-8 -*-
"""P0 遗留：编排续跑/放弃 API 路由（fake handler + mock 后台回合管线）。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import orchestration_resume as resume_mod  # noqa: E402
from agent import runs as agent_runs  # noqa: E402
from agent import runtime  # noqa: E402
from agent.orchestration_state import ConversationRun, Plan  # noqa: E402
from agent.orchestration_store import OrchestrationStore  # noqa: E402
from api import agent as agent_api  # noqa: E402
from api import orchestration as orch_api  # noqa: E402


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = None
        self.kind = ""

    def _json(self, payload, status=200, extra=None):
        self.kind = "json"
        self.payload = payload
        self.status = status
        return status

    def _error(self, message, status=400):
        self.kind = "error"
        self.payload = {"ok": False, "error": message}
        self.status = status
        return status


def _parent(tmp, turn="t_parent", statuses=("done", "interrupted", "pending"),
            run_status="interrupted", plan_status="interrupted", budget=None):
    store = OrchestrationStore(tmp)
    run_state = ConversationRun.new(turn, "c1", strategy="plan_execute")
    plan = Plan.new("核对 README", [{"title": "步骤%s" % (i + 1)}
                                   for i in range(len(statuses))])
    plan.set_ready()
    run_state.attach_plan(plan)
    plan.start()
    plan.status = plan_status
    for step, status in zip(plan.steps, statuses, strict=True):
        step.status = status
    run_state.status = run_status
    if budget is not None:
        run_state.budget = dict(budget)
    store.save(run_state)
    return run_state


class FakeJob:
    def __init__(self, turn_id="t_new"):
        self.turn_id = turn_id
        self.events = []

    def publish(self, event):
        self.events.append(event)

    def count(self):
        return len(self.events)


class ResumeEndpointCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="orch-api-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {"LLAMA_ORCHESTRATION_DIR": str(self.tmp)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.view = SimpleNamespace(conv="c1", orchestration="plan_execute", alias="m")
        self.prepare = mock.patch.object(orch_api.runtime, "resolve_view",
                                         return_value=self.view)
        self.view_patch = self.prepare.start()
        self.addCleanup(self.prepare.stop)

    def call(self, payload):
        handler = FakeHandler()
        orch_api.post_orchestration_resume(handler, "/api/orchestration/resume", payload, None)
        return handler

    def test_rejects_bad_requests_before_any_turn(self):
        handler = self.call({"conv": "c1"})
        self.assertEqual(handler.status, 400)
        handler = self.call({"conv": "c1", "turn_id": "missing"})
        self.assertEqual(handler.status, 404)
        self.assertEqual(handler.payload["code"], "not_found")
        _parent(self.tmp, run_status="done", plan_status="done", statuses=("done", "done"))
        handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 409)
        self.assertEqual(handler.payload["code"], "not_interrupted")

    def test_rejects_strategy_mismatch_and_busy_session(self):
        _parent(self.tmp)
        self.view.orchestration = "linear"
        handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 409)
        self.assertEqual(handler.payload["code"], "strategy_mismatch")
        self.view.orchestration = "plan_execute"
        with mock.patch.object(agent_runs, "active_for", return_value=object()):
            handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 409)
        self.assertEqual(handler.payload["code"], "turn_busy")

    def test_resume_starts_background_turn_with_resume_marker(self):
        _parent(self.tmp, budget={
            "used": {"rounds": 5, "active_ms": 0, "total_tokens": 500},
            "limits": {"max_rounds": 24, "max_active_ms": 60000,
                       "max_total_tokens": 10000}})
        job = FakeJob()
        ctx = {"view": self.view, "session": SimpleNamespace(appended=[])}
        started = []
        committed = []
        launched = []
        with mock.patch.object(agent_api, "_prepare", return_value=ctx) as prepare, \
                mock.patch.object(agent_api, "_commit_start",
                                  side_effect=lambda c: committed.append(c)), \
                mock.patch.object(agent_api, "_run_background_turn",
                                  side_effect=lambda j, c: started.append((j, c))), \
                mock.patch.object(agent_runs, "create", return_value=job), \
                mock.patch.object(agent_runs, "launch",
                                  side_effect=lambda j, worker: (launched.append(j), worker(j))), \
                mock.patch.object(agent_runs, "finish"), \
                mock.patch.object(resume_mod, "repair_history", return_value=["c2"]), \
                mock.patch("agent.sessions.load_messages",
                           return_value=[{"role": "tool", "tool_call_id": "c2",
                                          "content": "中断回执"}]) as load_messages:
            handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 202, handler.payload)
        self.assertTrue(handler.payload["ok"])
        self.assertEqual(handler.payload["turn_id"], "t_new")
        self.assertEqual(handler.payload["parent_turn_id"], "t_parent")
        self.assertEqual(handler.payload["remaining"], ["s2", "s3"])
        self.assertEqual(handler.payload["repaired_calls"], ["c2"])
        self.assertEqual(handler.payload["budget_policy"], "shared_parent_budget")
        self.assertEqual(handler.payload["budget_remaining"]["rounds"], 19)
        self.assertEqual(handler.payload["budget_remaining"]["total_tokens"], 9500)
        prepare.assert_called_once()
        prompt = prepare.call_args[0][0]["prompt"]
        self.assertIn("核对 README", prompt)
        self.assertIn("s2", prompt)
        self.assertEqual(committed, [ctx])
        self.assertEqual(len(launched), 1)
        self.assertEqual(started[0][0], job)
        limits = ctx["limits"]["resume"]
        self.assertEqual(limits["parent_turn_id"], "t_parent")
        self.assertEqual(limits["repaired_calls"], ["c2"])
        self.assertEqual(limits["budget_policy"], "shared_parent_budget")
        load_messages.assert_any_call("c1")
        self.assertEqual(ctx["history"][0]["tool_call_id"], "c2")
        # API 层只做预览/回执修复；resumed_by 由新回合控制器真正开始时登记
        parent = OrchestrationStore(self.tmp).load("c1", "t_parent")
        self.assertEqual(parent.resumed_by, "")
        self.assertEqual(parent.interrupted_calls, ["c2"])
        # 预填的计划只重试剩余步骤
        loaded = OrchestrationStore(self.tmp).load("c1", "t_parent")
        plan, retry = resume_mod.plan_for_resume(loaded.plan)
        self.assertEqual(retry, ["s2", "s3"])
        self.assertEqual(plan.steps[0].status, "done")

    def test_resume_rejects_exhausted_parent_budget_with_409(self):
        _parent(self.tmp, budget={
            "used": {"rounds": 24, "active_ms": 0, "total_tokens": 0},
            "limits": {"max_rounds": 24, "max_active_ms": 60000,
                       "max_total_tokens": 10000}})
        ctx = {"view": self.view}
        with mock.patch.object(agent_api, "_prepare", return_value=ctx) as prepare, \
                mock.patch.object(agent_api, "_commit_start") as commit, \
                mock.patch.object(agent_runs, "create") as create:
            handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 409)
        self.assertEqual(handler.payload["code"], "budget_exhausted")
        prepare.assert_not_called()
        commit.assert_not_called()
        create.assert_not_called()
        self.assertEqual(
            OrchestrationStore(self.tmp).load("c1", "t_parent").resumed_by, "")

    def test_prepare_failure_returns_400_and_creates_nothing(self):
        _parent(self.tmp)
        with mock.patch.object(agent_api, "_prepare",
                               side_effect=runtime.RuntimeError_("缺少模型")), \
                mock.patch.object(agent_runs, "create") as create:
            handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 400)
        create.assert_not_called()

    def test_turn_create_failure_returns_409_without_side_effects(self):
        _parent(self.tmp)
        ctx = {"view": self.view}
        with mock.patch.object(agent_api, "_prepare", return_value=ctx), \
                mock.patch.object(agent_runs, "create",
                                  side_effect=agent_runs.TurnRejected("busy", status=409)), \
                mock.patch.object(agent_api, "_commit_start") as commit:
            handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 409)
        commit.assert_not_called()

    def test_commit_failure_publishes_terminal_and_keeps_parent_resumable(self):
        _parent(self.tmp)
        job = FakeJob("t_fail")
        ctx = {"view": self.view}
        with mock.patch.object(agent_api, "_prepare", return_value=ctx), \
                mock.patch.object(agent_api, "_commit_start", side_effect=OSError("disk full")), \
                mock.patch.object(agent_api, "_run_background_turn") as background, \
                mock.patch.object(agent_api, "_terminal_events",
                                  side_effect=lambda c, code, msg, turn, seq_start=0: [
                                      {"type": "error", "code": code, "message": msg},
                                      {"type": "turn.finished", "finish_reason": "error"}]), \
                mock.patch.object(agent_runs, "create", return_value=job), \
                mock.patch.object(agent_runs, "finish") as finish, \
                mock.patch.object(resume_mod, "repair_history", return_value=[]):
            handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 409)
        self.assertEqual(handler.payload["code"], "session_write_failed")
        background.assert_not_called()
        finish.assert_called_once_with(job)
        self.assertEqual([item["type"] for item in job.events],
                         ["error", "turn.finished"])
        parent = OrchestrationStore(self.tmp).load("c1", "t_parent")
        self.assertEqual(parent.resumed_by, "")
        self.assertFalse(parent.abandoned)

    def test_orphan_parent_is_recovered_before_resume(self):
        _parent(self.tmp, run_status="executing", plan_status="executing",
                statuses=("done", "running", "pending"))
        job = FakeJob()
        ctx = {"view": self.view}
        with mock.patch.object(agent_api, "_prepare", return_value=ctx), \
                mock.patch.object(agent_api, "_commit_start"), \
                mock.patch.object(agent_api, "_run_background_turn"), \
                mock.patch.object(agent_runs, "create", return_value=job), \
                mock.patch.object(agent_runs, "launch",
                                  side_effect=lambda j, worker: worker(j)), \
                mock.patch.object(resume_mod, "repair_history", return_value=[]):
            handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 202, handler.payload)
        parent = OrchestrationStore(self.tmp).load("c1", "t_parent")
        self.assertEqual(parent.status, "interrupted")
        self.assertEqual(parent.plan.steps[1].status, "interrupted")
        self.assertEqual(handler.payload["remaining"], ["s2", "s3"])


class AbandonEndpointCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="orch-api-abandon-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {"LLAMA_ORCHESTRATION_DIR": str(self.tmp)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_abandon_route_marks_run_cancelled(self):
        _parent(self.tmp)
        handler = FakeHandler()
        orch_api.post_orchestration_abandon(
            handler, "/api/orchestration/abandon", {"conv": "c1", "turn_id": "t_parent"}, None)
        self.assertEqual(handler.status, 200, handler.payload)
        self.assertTrue(handler.payload["ok"])
        self.assertEqual(handler.payload["plan_status"], "cancelled")
        loaded = OrchestrationStore(self.tmp).load("c1", "t_parent")
        self.assertTrue(loaded.abandoned)
        second = FakeHandler()
        orch_api.post_orchestration_abandon(
            second, "/api/orchestration/abandon", {"conv": "c1", "turn_id": "t_parent"}, None)
        self.assertTrue(second.payload["already"])
        with self.assertRaises(resume_mod.ResumeError):
            resume_mod.preview("c1", "t_parent", store=OrchestrationStore(self.tmp))

    def test_abandon_route_validates_input(self):
        handler = FakeHandler()
        orch_api.post_orchestration_abandon(handler, "/x", {"conv": "c1"}, None)
        self.assertEqual(handler.status, 400)
        handler = FakeHandler()
        orch_api.post_orchestration_abandon(
            handler, "/x", {"conv": "c1", "turn_id": "missing"}, None)
        self.assertEqual(handler.status, 404)

    def test_routes_are_registered(self):
        from api import POST_ROUTES

        self.assertIn("/api/orchestration/resume", POST_ROUTES)
        self.assertIn("/api/orchestration/abandon", POST_ROUTES)
        self.assertIs(POST_ROUTES["/api/orchestration/resume"],
                      orch_api.post_orchestration_resume)
        self.assertIs(POST_ROUTES["/api/orchestration/abandon"],
                      orch_api.post_orchestration_abandon)


if __name__ == "__main__":
    unittest.main()
