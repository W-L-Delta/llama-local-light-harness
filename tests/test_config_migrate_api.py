# -*- coding: utf-8 -*-
"""/api/config/migrate 路由：默认预览，apply 才备份并写入。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api.post_sys import post_17c_config_migrate  # noqa: E402


class _Handler:
    def __init__(self):
        self.calls = []

    def _json(self, body, status=200):
        self.calls.append(("json", body, status))
        return body, status

    def _error(self, message, status=400):
        self.calls.append(("error", message, status))
        return {"error": message}, status


class _A:
    def __init__(self):
        self.values = {"gpu": {"trust": "standard", "trust_ask": "risk"}}
        self.events = []

    def parse_conf(self):
        return self.values

    def all_roles(self, values):
        return {"base": {"section": "gpu"}}

    def backup_conf(self):
        self.events.append("backup")

    def update_conf(self, updates):
        self.events.append("update")
        for section, items in updates.items():
            self.values.setdefault(section, {}).update(items)


class ConfigMigrateRouteCase(unittest.TestCase):
    def test_preview_does_not_write(self):
        h, a = _Handler(), _A()
        body, status = post_17c_config_migrate(h, "/api/config/migrate", {}, a)
        self.assertEqual(status, 200)
        self.assertFalse(body["changed"])
        self.assertIn("gpu", body["plan"])
        self.assertEqual(a.events, [])

    def test_apply_backs_up_then_writes(self):
        h, a = _Handler(), _A()
        body, status = post_17c_config_migrate(h, "/api/config/migrate", {"apply": True}, a)
        self.assertEqual(status, 200)
        self.assertTrue(body["changed"])
        self.assertEqual(a.events, ["backup", "update"])
        self.assertEqual(a.values["gpu"]["trust"], "t2")
        self.assertEqual(a.values["gpu"]["schema_version"], "2")

    def test_second_apply_is_idempotent(self):
        h, a = _Handler(), _A()
        post_17c_config_migrate(h, "/api/config/migrate", {"apply": True}, a)
        a.events.clear()
        body, _ = post_17c_config_migrate(h, "/api/config/migrate", {"apply": True}, a)
        self.assertFalse(body["changed"])
        self.assertEqual(a.events, [])


if __name__ == "__main__":
    unittest.main()
