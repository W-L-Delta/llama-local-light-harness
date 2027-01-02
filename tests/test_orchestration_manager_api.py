# -*- coding: utf-8 -*-
"""编排续跑 API：manager_worker 父运行的预览/调度与策略一致性。"""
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
from agent.orchestration_state import ConversationRun  # noqa: E402
from agent.orchestration_store import OrchestrationStore  # noqa: E402
from api import agent as agent_api  # noqa: E402
from api import orchestration as orch_api  # noqa: E402


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = None

    def _json(self, payload, status=200, extra=None):
        self.payload = payload
        self.status = status
        return status

    def _error(self, message, status=400):
        self.payload = {"ok": False, "error": message}
        self.status = status
        return status


class FakeJob:
    def __init__(self, turn_id="t_new"):
        self.turn_id = turn_id
        self.events = []

    def publish(self, event):
        self.events.append(event)

    def count(self):
        return len(self.events)


def _parent(tmp):
    store = OrchestrationStore(tmp)
    run_state = ConversationRun.new("t_parent", "c1", strategy="manager_worker")
    done = run_state.spawn_worker("root", task="已完成任务", tools=["read_file"])
    done.start()
    done.finish(result_ref="tool_result", summary="已完成结果")
    interrupted = run_state.spawn_worker("root", task="未完成任务", tools=["read_file"])
    interrupted.start()
    interrupted.status = "interrupted"
    run_state.status = "interrupted"
    store.save(run_state)
    return done.id, interrupted.id


class ManagerResumeEndpointCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="orch-api-worker-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"LLAMA_ORCHESTRATION_DIR": str(self.tmp)})
        env.start()
        self.addCleanup(env.stop)
        self.view = SimpleNamespace(conv="c1", orchestration="manager_worker", alias="m")
        patcher = mock.patch.object(orch_api.runtime, "resolve_view",
                                    return_value=self.view)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, payload):
        handler = FakeHandler()
        orch_api.post_orchestration_resume(
            handler, "/api/orchestration/resume", payload, None)
        return handler

    def test_resume_schedules_manager_turn_with_remaining_workers(self):
        done_id, interrupted_id = _parent(self.tmp)
        job = FakeJob()
        ctx = {"view": self.view}
        started, launched = [], []
        with mock.patch.object(agent_api, "_prepare", return_value=ctx) as prepare, \
                mock.patch.object(agent_api, "_commit_start"), \
                mock.patch.object(agent_api, "_run_background_turn",
                                  side_effect=lambda j, c: started.append((j, c))), \
                mock.patch.object(agent_runs, "create", return_value=job), \
                mock.patch.object(agent_runs, "launch",
                                  side_effect=lambda j, worker: (launched.append(j), worker(j))), \
                mock.patch.object(agent_runs, "finish"), \
                mock.patch.object(resume_mod, "repair_history", return_value=[]):
            handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 202, handler.payload)
        self.assertEqual(handler.payload["strategy"], "manager_worker")
        self.assertEqual(handler.payload["plan_id"], "")
        self.assertEqual(handler.payload["remaining"], [interrupted_id])
        self.assertEqual(handler.payload["budget_policy"], "shared_parent_budget")
        prompt = prepare.call_args[0][0]["prompt"]
        self.assertIn("未完成任务", prompt)
        self.assertIn("只重试", prompt)
        self.assertEqual(ctx["limits"]["resume"]["parent_turn_id"], "t_parent")
        self.assertEqual(ctx["limits"]["resume"]["budget_policy"],
                         "shared_parent_budget")
        self.assertEqual(len(launched), 1)
        self.assertEqual(started[0][0], job)
        loaded = OrchestrationStore(self.tmp).load("c1", "t_parent")
        self.assertEqual(loaded.resumed_by, "",
                         "resumed_by 由新回合控制器真正开始时登记")
        self.assertEqual(loaded.workers[done_id].status, "done")

    def test_view_strategy_must_match_parent_strategy(self):
        _parent(self.tmp)
        self.view.orchestration = "plan_execute"
        handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 409)
        self.assertEqual(handler.payload["code"], "strategy_mismatch")
        self.view.orchestration = "linear"
        handler = self.call({"conv": "c1", "turn_id": "t_parent"})
        self.assertEqual(handler.status, 409)
        self.assertEqual(handler.payload["code"], "strategy_mismatch")


if __name__ == "__main__":
    unittest.main()
