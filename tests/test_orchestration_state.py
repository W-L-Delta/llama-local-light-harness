# -*- coding: utf-8 -*-
"""编排状态机：计划步骤、worker 层级/工具子集、持久化与中断恢复。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent.orchestration_state import (AgentNode, ConversationRun, Plan, PlanStep)  # noqa: E402


class OrchestrationStateCase(unittest.TestCase):
    def test_plan_steps_and_status(self):
        plan = Plan.new("整理仓库", [{"title": "扫描"}, {"title": "修改", "acceptance": "测试通过"}])
        self.assertEqual(plan.status, "planning")
        plan.set_ready()
        plan.start()
        step = plan.next_step()
        self.assertEqual(step.title, "扫描")
        step.start()
        with self.assertRaises(ValueError):
            step.start()
        step.finish(evidence=["list_dir"])
        self.assertEqual(plan.next_step().title, "修改")
        self.assertTrue(step.evidence)

    def test_plan_replan_limit_and_revision(self):
        plan = Plan.new("目标", [{"title": "a"}], max_replans=1)
        plan.set_ready()
        plan.start()
        plan.replan(steps=[{"title": "b"}])
        self.assertEqual((plan.revision, plan.replans), (2, 1))
        self.assertEqual(plan.steps[0].title, "b")
        with self.assertRaises(ValueError):
            plan.replan(steps=[{"title": "c"}])

    def test_worker_subset_depth_and_budget_share(self):
        run = ConversationRun.new("t1", "c1", strategy="manager_worker")
        worker = run.spawn_worker("root", task="只读调研", tools=["read_file", "search_text"],
                                  budget={"max_rounds": 3})
        self.assertEqual(worker.depth, 1)
        worker.start()
        worker.finish(result_ref="ctx_1", usage={"total_tokens": 12})
        self.assertEqual(worker.status, "done")
        run.workers[worker.id].depth = 1
        with self.assertRaises(ValueError):
            run.spawn_worker(worker.id, task="递归", tools=["read_file"])

    def test_worker_tools_must_be_parent_subset_with_non_root_parent(self):
        run = ConversationRun.new("t1", "c1", strategy="manager_worker")
        parent = run.spawn_worker("root", task="父", tools=["read_file"])
        # 直接构造一个 depth=1 的父节点，验证子 worker 工具子集约束。
        run.workers[parent.id].depth = 1
        with self.assertRaises(ValueError):
            run.spawn_worker(parent.id, task="子", tools=["write_file"])
        with self.assertRaises(ValueError):
            run.spawn_worker(parent.id, task="孙", tools=["read_file"])

    def test_strategy_switch_only_at_clean_boundary(self):
        run = ConversationRun.new("t1", "c1", strategy="linear")
        run.status = "model_round"
        with self.assertRaises(ValueError):
            run.set_strategy("plan_execute")
        run.status = "done"
        run.set_strategy("plan_execute")
        self.assertEqual(run.strategy, "plan_execute")

    def test_save_load_and_interrupted_recovery(self):
        run = ConversationRun.new("t1", "c1", strategy="manager_worker")
        worker = run.spawn_worker("root", task="调研", tools=["read_file"])
        worker.start()
        run.unclosed_calls = ["call_1"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state" / "t1.json"
            run.save(path)
            loaded = ConversationRun.load(path)
            self.assertEqual(loaded.workers[worker.id].status, "running")
            out = loaded.recover_interrupted()
            self.assertIn("run", out["changed"])
            self.assertEqual(out["unclosed_calls"], ["call_1"])
            self.assertEqual(loaded.status, "interrupted")
            self.assertEqual(loaded.workers[worker.id].status, "interrupted")
            self.assertEqual(loaded.termination, "interrupted")

    def test_plan_and_worker_roundtrip_validation(self):
        step = PlanStep(id="s1", title="x")
        plan = Plan.new("g", [step])
        data = plan.to_dict()
        self.assertEqual(Plan.from_dict(data).steps[0].id, "s1")
        with self.assertRaises(ValueError):
            Plan.from_dict({**data, "status": "bogus"})
        node = AgentNode(id="w1", parent_id="root", role="worker", task="x")
        self.assertEqual(AgentNode.from_dict(node.to_dict()).id, "w1")
        with self.assertRaises(ValueError):
            AgentNode.from_dict({**node.to_dict(), "status": "bogus"})
        run = ConversationRun.new("t1", "c1")
        with self.assertRaises(ValueError):
            ConversationRun.from_dict({**run.to_dict(), "schemaVersion": 99})


if __name__ == "__main__":
    unittest.main()
