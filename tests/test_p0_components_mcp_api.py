# -*- coding: utf-8 -*-
"""P0 组件 API 补充测试：索引摘要新字段与 MCP 配置建议只读接口。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api import post_p0_assets as assets  # noqa: E402
from core.component_errors import ComponentSpecError, UnknownComponent  # noqa: E402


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


class ComponentMcpApiCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="p0-mcp-api-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.root = self.tmp / "components"
        for name, value in (("COMPONENT_ROOT", str(self.root)), ("COMPONENT_INDEX", None),
                            ("DEFAULT_COMPONENT_INDEX", self.tmp / "no-index.json")):
            patcher = mock.patch.object(assets, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.A = SimpleNamespace(DATA_DIR=self.tmp, load_sessions=lambda: None)

    def call(self, fn, payload=None):
        handler = FakeHandler()
        fn(handler, "/api/test", payload if payload is not None else {}, self.A)
        return handler.status, handler.payload

    def test_list_summary_exposes_homepage_and_runtime_without_download_links(self):
        with mock.patch.object(assets, "COMPONENT_INDEX",
                               str(ROOT / "panel" / "components.index.json")):
            status, body = self.call(assets.post_p0_components_list)
        self.assertEqual(status, 200, body)
        self.assertEqual([item["id"] for item in body["index"]],
                         ["llama.cpp", "mcp.episoda", "mcp.filesystem", "tlh"])
        mcp = next(item for item in body["index"] if item["id"] == "mcp.filesystem")
        self.assertTrue(mcp["homepage"].startswith("https://github.com/modelcontextprotocol"))
        variant = mcp["versions"][0]["variants"][0]
        self.assertEqual(variant["name"], "any-any-node24")
        self.assertTrue(variant["homepage"].startswith("https://www.npmjs.com/package/"))
        self.assertEqual(variant["runtime"], {"node": ">=24"})
        self.assertEqual(variant["installType"], "node-package")
        tlh = next(item for item in body["index"] if item["id"] == "tlh")
        self.assertTrue(tlh["homepage"].endswith("/releases"))
        win = next(v for v in tlh["versions"][0]["variants"] if v["name"] == "win-x64")
        self.assertFalse(win["restart"]["entryIsLauncher"])
        self.assertEqual(win["restart"]["launchers"], ["chat-app/tlh.exe"])
        blob = json.dumps(body["index"], ensure_ascii=False)
        self.assertNotIn("url", blob)
        self.assertNotIn("sha256", blob)

    def test_mcp_suggestion_route_is_read_only_and_forwards_roots(self):
        suggestion = {
            "schemaVersion": 1, "component": "mcp.filesystem", "version": "3.0.0",
            "server": {"command": ["node", "entry.js"], "args": ["/work"], "env": {}},
            "allowedRoots": ["/work"], "executionProfile": "read",
            "requiresConfirmation": True, "applied": False, "toolInjection": False,
            "trustChanged": False,
        }
        manager = mock.MagicMock()
        manager.mcp_suggestion.return_value = suggestion
        route = assets.ROUTES["/api/components/mcp-suggestion"]
        with mock.patch.object(assets, "_component_manager", return_value=manager):
            status, body = self.call(route, {"id": "mcp.filesystem", "roots": ["/work"]})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertFalse(body["applied"])
        self.assertEqual(body["suggestion"], suggestion)
        manager.mcp_suggestion.assert_called_once_with("mcp.filesystem", ["/work"])

    def test_mcp_suggestion_defaults_to_empty_roots_and_maps_errors(self):
        manager = mock.MagicMock()
        manager.mcp_suggestion.return_value = {"applied": False}
        route = assets.ROUTES["/api/components/mcp-suggestion"]
        with mock.patch.object(assets, "_component_manager", return_value=manager):
            status, body = self.call(route, {"component": "mcp.filesystem"})
        self.assertEqual(status, 200, body)
        manager.mcp_suggestion.assert_called_once_with("mcp.filesystem", [])
        manager.mcp_suggestion.side_effect = UnknownComponent(
            "未知组件", details={"component": "mcp.missing"})
        with mock.patch.object(assets, "_component_manager", return_value=manager):
            status, body = self.call(route, {"id": "mcp.missing"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "unknown_component")
        manager.mcp_suggestion.side_effect = ComponentSpecError("根目录不合法")
        with mock.patch.object(assets, "_component_manager", return_value=manager):
            status, body = self.call(route, {"id": "mcp.filesystem", "roots": ["bad"]})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "component_spec_error")


if __name__ == "__main__":
    unittest.main()
