# -*- coding: utf-8 -*-
"""P2：布尔参数显式解析、路由层 ValueError→400、重启 busy→409。"""
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import app  # noqa: E402
import ops  # noqa: E402
from api import post_routes  # noqa: E402


class _FakeHandler:
    def __init__(self):
        self.status = None
        self.payload = None

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status

    def _error(self, message, status=400):
        self.payload = {"error": message}
        self.status = status


class AsBoolTest(unittest.TestCase):
    def test_bool_and_string_values(self):
        # 用 (value, expected) 列表而不是 dict：`True`/`1`、`False`/`0` 作字典键会
        # 哈希碰撞成重复键（ruff F601），且会把 int 用例悄悄吞掉（F-04）。
        cases = [
            (True, True), (False, False),
            ("true", True), ("TRUE", True), ("True", True),
            ("1", True), ("yes", True), ("on", True),
            ("false", False), ("FALSE", False), ("0", False), ("no", False), ("off", False),
            (1, True), (0, False), (2, True),
        ]
        for value, expected in cases:
            self.assertEqual(app.as_bool(value), expected, repr(value))

    def test_none_and_unknown_use_default(self):
        self.assertFalse(app.as_bool(None))
        self.assertTrue(app.as_bool(None, default=True))
        self.assertFalse(app.as_bool("maybe"))
        self.assertTrue(app.as_bool("maybe", default=True))


class KeepaliveBoolRouteTest(unittest.TestCase):
    def setUp(self):
        self.seen = []
        # _keepalive 现在在 ops.OpsMixin 里，patch 目标要指到 ops
        self._old = ops.set_keepalive

        def fake_set_keepalive(enabled):
            self.seen.append(enabled)
            return {"enabled": enabled}

        ops.set_keepalive = fake_set_keepalive
        self.addCleanup(self._restore)

    def _restore(self):
        ops.set_keepalive = self._old

    def _call(self, payload):
        handler = _FakeHandler()
        app.Handler._keepalive(handler, payload)
        return handler

    def test_string_false_is_false(self):
        handler = self._call({"enabled": "false"})
        self.assertEqual(handler.status, 200)
        self.assertIs(handler.payload["enabled"], False)
        self.assertEqual(self.seen, [False])

    def test_string_true_is_true(self):
        handler = self._call({"enabled": "on"})
        self.assertEqual(handler.status, 200)
        self.assertIs(handler.payload["enabled"], True)
        self.assertEqual(self.seen, [True])

    def test_real_bool_still_works(self):
        self._call({"enabled": True})
        self._call({"enabled": False})
        self.assertEqual(self.seen, [True, False])

    def test_missing_enabled_is_400(self):
        handler = self._call({})
        self.assertEqual(handler.status, 400)


class _FakeMutations:
    def __init__(self, start_result):
        self.start_result = start_result
        self.start_calls = []

    def snapshot(self):
        return {"running": False}

    def start(self, kind, args=None, steps=None):
        self.start_calls.append((kind, args, steps))
        return self.start_result


class _RestartApp:
    def __init__(self, start_result):
        self.JOB = _FakeMutations(start_result)

    def parse_conf(self):
        return {"pool": {"enabled": "false"}}

    def pool_cfg(self, values):
        return {"enabled": False, "models": []}

    # 2026-12-13：重启前要先确认激活卡不是空槽（base 被清空时自动落到第一张可用卡）
    def build_models(self, values):
        return {"base": {"exists": True, "empty": False}}

    def cfg_get(self, values, section, key, default=""):
        return "base"

    @staticmethod
    def card_available(info):
        return bool(info) and not info.get("empty") and bool(info.get("exists"))

    @staticmethod
    def first_available_role(values, models=None):
        return "base"

    def conf_set_active(self, role):
        self.active_set = role


class RestartBusyRouteTest(unittest.TestCase):
    def test_busy_returns_409_not_202(self):
        handler = _FakeHandler()
        fake_app = _RestartApp(start_result=False)
        post_routes.post_20_restart(handler, "/api/restart", {}, fake_app)
        self.assertEqual(handler.status, 409)
        self.assertIn("已有操作", handler.payload.get("error", ""))

    def test_started_returns_202(self):
        handler = _FakeHandler()
        fake_app = _RestartApp(start_result=True)
        post_routes.post_20_restart(handler, "/api/restart", {}, fake_app)
        self.assertEqual(handler.status, 202)
        self.assertTrue(handler.payload.get("ok"))


class _WebConfigValueErrorApp:
    def __init__(self):
        self.local_tools = types.SimpleNamespace(
            set_web_config=lambda cfg: None,
            clear_search_cache=lambda: None,
        )

    def update_conf(self, updates):
        raise ValueError("配置值不能包含换行：web.engine")

    def parse_conf(self):
        return {}

    def web_cfg(self, values):
        return {"enabled": False}


class WebConfigValueErrorRouteTest(unittest.TestCase):
    def test_newline_value_is_400(self):
        handler = _FakeHandler()
        post_routes.post_10_web_config(
            handler, "/api/web/config", {"engine": "bing\nevil"}, _WebConfigValueErrorApp())
        self.assertEqual(handler.status, 400)
        self.assertIn("换行", handler.payload.get("error", ""))

    def test_pool_false_string_not_truthy(self):
        # post_5 的 enabled 解析：字符串 "false" 不能写成 true
        handler = _FakeHandler()
        updates_seen = {}

        class _PoolApp:
            def parse_conf(self):
                return {}

            @staticmethod
            def pool_cfg(values):
                return {"enabled": False, "models": [], "port_base": 8081, "ports": {}}

            @staticmethod
            def pool_port_map(values):
                return {}

            @staticmethod
            def as_int(value, default):
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return default

            as_bool = staticmethod(app.as_bool)

            @staticmethod
            def all_roles(values):
                return {"base": {}}

            @staticmethod
            def plan_pool_ports(values, models, port_base, reassign=False):
                return {r: 8081 + i for i, r in enumerate(models)}

            @staticmethod
            def pool_ports_text(ports):
                return ",".join(f"{k}:{v}" for k, v in ports.items())

            @staticmethod
            def pool_instance_info(values):
                return {}

            @staticmethod
            def backup_conf():
                return None

            def update_conf(self, updates):
                updates_seen.update(updates)

            @staticmethod
            def log(message):
                return None

            @staticmethod
            def health(port):
                return False

        post_routes.post_5_pool(handler, "/api/pool", {"enabled": "false"}, _PoolApp())
        self.assertEqual(handler.status, 200)
        self.assertEqual(updates_seen["pool"]["enabled"], "false")
        self.assertIs(handler.payload["enabled"], False)


if __name__ == "__main__":
    unittest.main()
