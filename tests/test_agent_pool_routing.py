# -*- coding: utf-8 -*-
"""常驻池会话路由：每个会话按自己的模型走对应实例端口。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import runtime  # noqa: E402


class ServerBaseForTest(unittest.TestCase):
    def _call(self, *, enabled=True, running=True, role="aux", port=8092):
        view = SimpleNamespace(role=role, alias="m")
        with mock.patch("config.parse_conf", return_value={}), \
             mock.patch("core.panelproc.pool_cfg", return_value={"enabled": enabled, "models": ["base", "aux"]}), \
             mock.patch("core.panelproc.pool_port_map", return_value={"base": 8091, "aux": port}), \
             mock.patch("core.panelproc.health", return_value=running), \
             mock.patch.object(runtime, "server_base", return_value="http://127.0.0.1:8080"):
            return runtime.server_base_for(view)

    def test_running_resident_instance_uses_its_port(self):
        self.assertEqual(self._call(), "http://127.0.0.1:8092")

    def test_single_instance_fallback(self):
        self.assertEqual(self._call(enabled=False), "http://127.0.0.1:8080")
        self.assertEqual(self._call(running=False), "http://127.0.0.1:8080")
        self.assertEqual(self._call(role="missing"), "http://127.0.0.1:8080")


if __name__ == "__main__":
    unittest.main()
