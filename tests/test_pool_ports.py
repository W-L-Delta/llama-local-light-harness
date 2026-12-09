# -*- coding: utf-8 -*-
"""端口分配上界（审计 P2-8）：没有可用端口时给明确错误，不要 500/OverflowError。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import proc_pool  # noqa: E402


class PortBoundTest(unittest.TestCase):
    def test_port_in_use_treats_invalid_port_as_used(self):
        self.assertTrue(proc_pool.port_in_use(70000))
        self.assertTrue(proc_pool.port_in_use(-1))
        self.assertTrue(proc_pool.port_in_use("nope"))

    def test_no_available_port_raises_valueerror(self):
        with mock.patch.object(proc_pool, "server_port", return_value=8080), \
             mock.patch.object(proc_pool, "pool_cfg",
                               return_value={"port_base": 65530, "models": [],
                                             "ports": {}, "enabled": True}), \
             mock.patch.object(proc_pool, "port_in_use", return_value=True):
            with self.assertRaises(ValueError) as ctx:
                proc_pool.plan_pool_ports({}, ["a", "b"], port_base=65530)
        self.assertIn("端口", str(ctx.exception))

    def test_normal_allocation_still_works(self):
        with mock.patch.object(proc_pool, "server_port", return_value=8080), \
             mock.patch.object(proc_pool, "pool_cfg",
                               return_value={"port_base": 8081, "models": [],
                                             "ports": {}, "enabled": True}), \
             mock.patch.object(proc_pool, "port_in_use", return_value=False):
            ports = proc_pool.plan_pool_ports({}, ["a", "b"], port_base=8081)
        self.assertEqual(ports, {"a": 8081, "b": 8082})


if __name__ == "__main__":
    unittest.main()
