# -*- coding: utf-8 -*-
"""只读工具有限并发策略（设计 §13.6/§13.7）的行为级测试。"""
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tool_parallel as tp  # noqa: E402


class AttributeTest(unittest.TestCase):
    def test_tool_parallel_attr_defaults_serial(self):
        self.assertEqual(tp.tool_parallel_attr(
            {"source": "tlh", "parallel": "parallel-read"}), "parallel-read")
        self.assertEqual(tp.tool_parallel_attr(
            {"source": "tlh", "parallel": "parallel-safe"}), "parallel-safe")
        self.assertEqual(tp.tool_parallel_attr(
            {"source": "mcp", "parallel": "parallel-safe"}), "serial")
        self.assertEqual(tp.tool_parallel_attr(
            {"source": "user", "parallel": "parallel-read"}), "serial")
        self.assertEqual(tp.tool_parallel_attr(
            {"source": "tlh", "parallel": "wrong"}), "serial")
        self.assertEqual(tp.tool_parallel_attr({}), "serial")
        self.assertEqual(tp.tool_parallel_attr("parallel-read"), "parallel-read")
        self.assertEqual(tp.tool_parallel_attr(None), "serial")

    def test_worker_limit(self):
        self.assertEqual(tp.worker_limit(1), 0)
        self.assertEqual(tp.worker_limit(0), 0)
        self.assertEqual(tp.worker_limit(2), 2)
        self.assertEqual(tp.worker_limit(4), 4)
        self.assertEqual(tp.worker_limit(9), 4)
        self.assertEqual(tp.worker_limit("bad"), 2)

    def test_existing_catalog_metadata(self):
        for name in ("list_dir", "read_file", "glob", "search_text",
                     "list_checkpoints", "diff_view", "git_inspect",
                     "system_info", "get_time", "env_info", "view_image",
                     "web_search", "list_jobs", "read_output"):
            self.assertEqual(tp.catalog_parallel_attr(name), "parallel-read", name)
        for name in ("write_file", "edit_file", "run_command", "ask_user",
                     "todo_write", "web_fetch", "stop_background",
                     "copy_file", "archive", "http_local", "screenshot",
                     "capture_window", "capture_desktop", "clipboard",
                     "git_commit", "git_branch", "git_clone", "search_codebase",
                     "mcp_tool", ""):
            self.assertEqual(tp.catalog_parallel_attr(name), "serial", name)


class PlanTest(unittest.TestCase):
    attrs = {"a": "parallel-read", "b": "parallel-safe", "c": "serial"}

    def test_single_or_one_worker_stays_serial(self):
        self.assertFalse(tp.should_parallelize(["a"], self.attrs))
        self.assertFalse(tp.should_parallelize(["a", "b"], self.attrs,
                                               max_workers=1))
        self.assertEqual(tp.plan_parallel(["a"], self.attrs).reason, "single")

    def test_all_must_be_parallel_and_not_need_approval(self):
        self.assertTrue(tp.should_parallelize(["a", "b"], self.attrs,
                                              max_workers=2))
        self.assertFalse(tp.should_parallelize(["a", "c"], self.attrs))
        self.assertFalse(tp.should_parallelize(["a", "unknown"], self.attrs))
        self.assertFalse(tp.should_parallelize(
            ["a", "b"], self.attrs, approvals=[False, True]))
        self.assertFalse(tp.should_parallelize(
            ["a", "b"], self.attrs, approvals=[False]))
        self.assertEqual(tp.plan_parallel(["a", "c"], self.attrs).reason,
                         "serial:c")

    def test_worker_cap_is_four(self):
        plan = tp.plan_parallel(["a", "b"], self.attrs, max_workers=10)
        self.assertTrue(plan.use_parallel)
        self.assertEqual(plan.workers, 4)

    def test_empty_name_rejected(self):
        self.assertFalse(tp.should_parallelize(["a", ""], self.attrs))


class RunParallelTest(unittest.TestCase):
    attrs = {"a": "parallel-read", "b": "parallel-safe", "c": "serial"}

    def test_serial_fallback_does_not_call_worker(self):
        called = []
        out = tp.run_parallel(
            [{"name": "a"}, {"name": "c"}],
            lambda call: called.append(call) or call,
            attributes=self.attrs, max_workers=2)
        self.assertIsNone(out)
        self.assertEqual(called, [])

    def test_approval_fallback_does_not_call_worker(self):
        called = []
        out = tp.run_parallel(
            [{"name": "a"}, {"name": "b"}],
            lambda call: called.append(call) or call,
            attributes=self.attrs, approvals=[False, True], max_workers=2)
        self.assertIsNone(out)
        self.assertEqual(called, [])

    def test_parallel_results_keep_call_order_and_bound_workers(self):
        calls = [{"name": "a", "id": i} for i in range(6)]
        state = {"active": 0, "max": 0}
        lock = threading.Lock()

        def worker(call):
            with lock:
                state["active"] += 1
                state["max"] = max(state["max"], state["active"])
            try:
                # 打乱完成顺序，但结果必须仍按调用顺序返回
                time.sleep(0.01 * (6 - call["id"]))
                return call["id"]
            finally:
                with lock:
                    state["active"] -= 1

        out = tp.run_parallel(calls, worker, attributes=self.attrs, max_workers=2)
        self.assertEqual(out, [0, 1, 2, 3, 4, 5])
        self.assertLessEqual(state["max"], 2)
        self.assertEqual(state["max"], 2)

    def test_parallel_accepts_string_calls(self):
        out = tp.run_parallel(["a", "b"], lambda call: call.upper(),
                              attributes=self.attrs, max_workers=2)
        self.assertEqual(out, ["A", "B"])


if __name__ == "__main__":
    unittest.main()
