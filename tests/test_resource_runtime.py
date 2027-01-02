# -*- coding: utf-8 -*-
"""进程级 ResourceGovernor 门面：工具池/模型槽位租约与单例重置。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import resource_runtime as rr  # noqa: E402
from core.resource_governor import (AcquireTimeout, PRIORITY_BACKGROUND,  # noqa: E402
                                    ResourceGovernor)


class ResourceRuntimeCase(unittest.TestCase):
    def tearDown(self):
        rr.reset()

    def test_tool_lease_acquire_release_and_snapshot(self):
        gov = ResourceGovernor(capacities={"read": 1, "network": 1, "exec": 1, "heavy": 1})
        rr.set_governor(gov)
        lease = rr.acquire_tool("read_file", call_id="c1", turn_id="t1")
        self.assertEqual(lease.pool, "read")
        self.assertEqual(rr.snapshot()["pools"]["read"]["used"], 1)
        self.assertTrue(rr.release(lease))
        self.assertEqual(rr.snapshot()["pools"]["read"]["used"], 0)

    def test_heavy_and_mcp_pool_classification(self):
        gov = ResourceGovernor(capacities={"read": 1, "network": 1, "exec": 1, "heavy": 1})
        rr.set_governor(gov)
        for name in ("read_file", "web_fetch", "run_command", "write_file"):
            lease = rr.acquire_tool(name, call_id="c-" + name)
            self.assertTrue(lease.lease_id)
            rr.release(lease)
        mcp = rr.acquire_tool("mcp.read", source="mcp", mcp_server="filesystem")
        self.assertEqual(mcp.pool, "mcp:filesystem")
        rr.release(mcp)

    def test_model_slot_and_priority(self):
        gov = ResourceGovernor(capacities={"read": 1, "network": 1, "exec": 1, "heavy": 1},
                               model_capacity=1)
        rr.set_governor(gov)
        lease = rr.acquire_model("base", turn_id="t1")
        self.assertEqual(lease.pool, "model")
        self.assertEqual(lease.priority, rr.priority_for("turn"))
        with self.assertRaises(AcquireTimeout):
            rr.acquire_model("base", turn_id="t2", timeout_ms=20)
        rr.release(lease)
        self.assertEqual(rr.priority_for("background"), PRIORITY_BACKGROUND)


if __name__ == "__main__":
    unittest.main()
