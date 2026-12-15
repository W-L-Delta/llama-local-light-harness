# -*- coding: utf-8 -*-
"""端口分配上界（审计 P2-8）：没有可用端口时给明确错误，不要 500/OverflowError。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import proc_pool  # noqa: E402


class PoolCfgPortsTest(unittest.TestCase):
    """B-09：`[pool] ports` 读侧过滤非法端口 / 重复 / 与单实例 server_port 冲突。"""

    def _values(self, ports, server_port="8080"):
        return {"model": {"model": "m.gguf", "aa": "a.gguf", "bb": "b.gguf", "cc": "c.gguf"},
                "pool": {"models": "aa,bb,cc", "ports": ports},
                "server": {"port": str(server_port)}}

    def test_filters_out_of_range_duplicate_and_server_port(self):
        cfg = proc_pool.pool_cfg(
            self._values("aa:abc,aa:99999,bb:8081,bb:8082,cc:8081,aa:8080"))
        # 99999/abc 范围外丢弃；bb 重复只留先出现的；cc 与 bb 撞端口丢弃；8080 是 server_port
        self.assertEqual(cfg["ports"], {"bb": 8081})

    def test_keeps_valid_ports_and_excludes_server_port(self):
        cfg = proc_pool.pool_cfg(self._values("aa:8081,bb:8082,cc:8080"))
        self.assertEqual(cfg["ports"], {"aa": 8081, "bb": 8082})

    def test_boundary_ports(self):
        cfg = proc_pool.pool_cfg(self._values("aa:0,bb:65535"))
        self.assertEqual(cfg["ports"], {"bb": 65535})

    def test_pool_port_map_skips_bad_conf_ports(self):
        # 过滤后 bb:8081 保留；aa/cc 自动补位，避开已用端口与 server_port
        ports = proc_pool.pool_port_map(self._values("aa:99999,bb:8081,cc:8081"))
        self.assertEqual(ports, {"bb": 8081, "aa": 8082, "cc": 8083})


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
