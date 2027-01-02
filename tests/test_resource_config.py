# -*- coding: utf-8 -*-
"""ResourceGovernor 容量/预留配置读取与 /api/state.resources 可观察字段。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api import get_routes  # noqa: E402
from core import resource_runtime as rr  # noqa: E402
from core.resource_governor import AcquireUnavailable, ResourceGovernor  # noqa: E402

GIB = 1024 ** 3


def _probe():
    return {"ram_total": 16 * GIB, "ram_available": 8 * GIB,
            "vram_total": 4 * GIB, "vram_available": 4 * GIB,
            "disk_total": 100 * GIB, "disk_available": 90 * GIB}


class _FakeHandler:
    def __init__(self):
        self.status = None
        self.payload = None

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status


class ResourceConfigCase(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)

    def test_valid_capacity_and_reserve_config_is_applied_and_visible(self):
        values = {"tools": {
            "resource_read_pool": "3", "resource_network_pool": "5",
            "resource_exec_pool": "1", "resource_heavy_pool": "2",
            "resource_background_pool": "2", "resource_storage_pool": "4",
            "resource_model_pool": "2", "resource_mcp_pool": "3",
            "resource_ram_reserve_mb": "2048", "resource_vram_reserve_mb": "1024",
            "resource_disk_reserve_mb": "4096",
        }}
        with mock.patch("config.parse_conf", return_value=values), \
                mock.patch("core.resource_governor.default_probe", return_value=_probe()):
            rr.reset()
            snap = rr.snapshot()
        capacities = {name: snap["pools"][name]["capacity"]
                      for name in ("read", "network", "exec", "heavy", "background", "storage")}
        self.assertEqual(capacities, {"read": 3, "network": 5, "exec": 1,
                                      "heavy": 2, "background": 2, "storage": 4})
        self.assertEqual(snap["capacity_defaults"], {"model": 2, "mcp": 3})
        self.assertEqual(snap["resources"]["ram"]["reserve"], 2048 * 1024 * 1024)
        self.assertEqual(snap["resources"]["vram"]["reserve"], 1024 * 1024 * 1024)
        self.assertEqual(snap["resources"]["disk"]["reserve"], 4096 * 1024 * 1024)
        config = snap["config"]
        self.assertEqual(config["source"], "config")
        self.assertEqual(config["errors"], [])
        self.assertEqual(config["keys"]["resource_read_pool"]["effective"], 3)
        self.assertEqual(config["keys"]["resource_model_pool"]["effective"], 2)
        self.assertEqual(config["keys"]["resource_disk_reserve_mb"]["effective_bytes"],
                         4096 * 1024 * 1024)
        self.assertEqual(config["effective"]["pool_capacities"]["read"], 3)

    def test_invalid_values_fall_back_with_visible_errors_and_zero_is_fail_closed(self):
        values = {"tools": {
            "resource_read_pool": "abc", "resource_exec_pool": "-2",
            "resource_background_pool": "0", "resource_storage_pool": "999",
            "resource_disk_reserve_mb": "not-a-number",
        }}
        with mock.patch("config.parse_conf", return_value=values), \
                mock.patch("core.resource_governor.default_probe", return_value=_probe()):
            rr.reset()
            snap = rr.snapshot()
            self.assertEqual(snap["pools"]["read"]["capacity"], 4)
            self.assertEqual(snap["pools"]["exec"]["capacity"], 2)
            self.assertEqual(snap["pools"]["background"]["capacity"], 0)
            self.assertEqual(snap["pools"]["storage"]["capacity"], 64)
            self.assertEqual(snap["resources"]["disk"]["reserve"], 2 * GIB)
            errors = "\n".join(snap["config"]["errors"])
            for key in ("resource_read_pool", "resource_exec_pool",
                        "resource_storage_pool", "resource_disk_reserve_mb"):
                self.assertIn(key, errors)
                self.assertTrue(snap["config"]["keys"][key]["error"])
            with self.assertRaises(AcquireUnavailable):
                rr.governor().try_acquire("background")

    def test_unreadable_config_uses_defaults_and_keeps_error(self):
        with mock.patch("config.parse_conf", side_effect=RuntimeError("conf broken")), \
                mock.patch("core.resource_governor.default_probe", return_value=_probe()):
            rr.reset()
            snap = rr.snapshot()
        self.assertIn("conf broken", snap["config"]["parse_error"])
        self.assertEqual(snap["config"]["source"], "defaults")
        self.assertEqual(snap["pools"]["read"]["capacity"], 4)
        self.assertEqual(snap["pools"]["background"]["capacity"], 2)

    def test_new_pools_are_in_snapshot_and_conservative_fallback(self):
        gov = ResourceGovernor(probe=_probe)
        try:
            snap = gov.snapshot()
            self.assertEqual(snap["pools"]["background"]["capacity"], 2)
            self.assertEqual(snap["pools"]["storage"]["capacity"], 2)
            self.assertEqual(snap["pools"]["background"]["used"], 0)
        finally:
            gov.close()
        conservative = ResourceGovernor(probe=lambda: None)
        try:
            snap = conservative.snapshot()
            self.assertTrue(snap["conservative"])
            self.assertEqual(snap["pools"]["background"]["capacity"], 1)
            self.assertEqual(snap["pools"]["storage"]["capacity"], 1)
        finally:
            conservative.close()

    def test_state_route_exposes_effective_config_and_queue(self):
        values = {"tools": {"resource_read_pool": "3", "resource_storage_pool": "2",
                            "resource_disk_reserve_mb": "3072"}}
        handler = _FakeHandler()
        app_like = SimpleNamespace(build_state=lambda: {"models": {}})
        with mock.patch("config.parse_conf", return_value=values), \
                mock.patch("core.resource_governor.default_probe", return_value=_probe()), \
                mock.patch("agent.runs.list_active", return_value=[]), \
                mock.patch("agent.orchestration_store.state_summary",
                           return_value={"schemaVersion": 1, "runs": []}):
            rr.reset()
            get_routes.get_0_state(handler, "/api/state", {}, app_like)
        self.assertEqual(handler.status, 200)
        resources = handler.payload["resources"]
        self.assertEqual(resources["pools"]["read"]["capacity"], 3)
        self.assertEqual(resources["pools"]["storage"]["capacity"], 2)
        self.assertEqual(resources["config"]["keys"]["resource_read_pool"]["effective"], 3)
        self.assertEqual(resources["config"]["effective"]["reserves"]["disk"], 3072 * 1024 * 1024)
        self.assertEqual(resources["waiting"], [])
        self.assertEqual(resources["pools"]["read"]["queue"], [])


if __name__ == "__main__":
    unittest.main()
