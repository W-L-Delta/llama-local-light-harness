# -*- coding: utf-8 -*-
"""MCP 管理 API 单测：CRUD、启停、发现变更摘要、档案展示与错误映射。

全部使用 fake handler + 临时注册表 + 不启动进程的发现运行时：
- 不启动任何真实 MCP server，不联网；
- 只回显 env/headers 引用名，凭据值不进入响应/错误文本；
- 不修改卡片配置（tools_mcp 的保存由前端走 /api/trust）。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from api import post_mcp as mcp_api  # noqa: E402
from core.mcp_errors import (McpDisabled, McpProfileError, McpTimeoutError,  # noqa: E402
                              McpTransportUnavailable)
from core.mcp_profile import require_profile  # noqa: E402
from core.mcp_protocol import normalize_tools  # noqa: E402
from core.mcp_registry import McpRegistry  # noqa: E402
from core.mcp_runtime import McpRuntime  # noqa: E402
from _mcp_helpers import stdio_config  # noqa: E402


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = None

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status
        return status

    def _error(self, message, status=400):
        self.payload = {"ok": False, "error": message}
        self.status = status
        return status


class DiscoverRuntime(McpRuntime):
    """把 discover 换成纯内存归一化，不拉起子进程；其余运行时行为保持真实。"""

    def __init__(self, registry):
        super().__init__(registry, audit_file=Path(registry.data_dir) / "audit.log")
        self.discover_calls = 0
        self.raw_tools = []
        self.fail = None

    def discover(self, server_id, *, timeout=None, cancel=None):
        del timeout, cancel
        self.discover_calls += 1
        config = self.registry.require(server_id)
        if not config.get("enabled"):
            raise McpDisabled(f"MCP server 已停用：{server_id}")
        support = require_profile(config["transport"], config["profile"], self._sandbox)
        if self.fail is not None:
            raise self.fail
        records, rejected = normalize_tools(
            self.raw_tools, server=config["id"], transport=config["transport"],
            profile=config["profile"], overrides=config.get("tool_overrides"))
        change = self.registry.set_tools(server_id, records)
        return {
            "server": config["id"],
            "profile": config["profile"],
            "local_remote": "remote" if config["transport"] in ("http", "sse") else "local",
            "is_remote": config["transport"] in ("http", "sse"),
            "profile_mode": support["mode"],
            "tools": records,
            "rejected": rejected,
            "change": change,
        }

    def rediscover_tools(self, server_id, *, timeout=None, cancel=None):
        return self.discover(server_id, timeout=timeout, cancel=cancel)


def sample_tools(extra=False):
    tools = [
        {"name": "echo", "description": "回显文本",
         "inputSchema": {"type": "object", "properties": {}}},
        {"name": "stricter", "description": "更严格",
         "inputSchema": {"type": "object", "properties": {}}, "required_level": "write"},
    ]
    if extra:
        tools.append({"name": "extra", "description": "后加工具",
                      "inputSchema": {"type": "object", "properties": {}}})
    return tools


class McpApiCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-mcp-api-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.registry = McpRegistry(self.tmp / "data")
        self.runtime = DiscoverRuntime(self.registry)
        self.addCleanup(self.runtime.close)
        patcher = mock.patch.object(mcp_api, "MCP_RUNTIME", self.runtime)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.A = SimpleNamespace(DATA_DIR=self.tmp)

    def call(self, fn, payload=None):
        handler = FakeHandler()
        fn(handler, "/api/test", payload if payload is not None else {}, self.A)
        return handler.status, handler.payload

    def stdio(self, server_id="demo", **overrides):
        config = stdio_config(server_id, self.tmp / "fake_mcp_server.py", **overrides)
        config.pop("tools", None)
        return config

    def add_server(self, server_id="demo", **overrides):
        status, body = self.call(mcp_api.post_mcp_add, self.stdio(server_id, **overrides))
        self.assertEqual(status, 201, body)
        return body["server"]

    # ---- 列表 / CRUD ----
    def test_list_empty(self):
        status, body = self.call(mcp_api.post_mcp_list)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["servers"], [])
        self.assertEqual(body["counts"], {"configured": 0, "enabled": 0, "tools": 0})
        self.assertEqual(self.runtime.discover_calls, 0)

    def test_add_exposes_only_reference_names(self):
        config = self.stdio(env={"FAKE_TOKEN": "secret:github_token", "OTHER": "${OTHER}"})
        with mock.patch.dict(os.environ, {"OTHER": "resolved-value-123",
                                          "TLH_TEST_MCP_TOKEN": "resolved-value-123"}):
            status, body = self.call(mcp_api.post_mcp_add, config)
        self.assertEqual(status, 201, body)
        server = body["server"]
        self.assertEqual(server["id"], "demo")
        self.assertEqual(server["transport"], "stdio")
        self.assertEqual(server["profile"], "full")
        self.assertEqual(server["env_refs"],
                         {"FAKE_TOKEN": "secret:github_token", "OTHER": "${OTHER}"})
        self.assertEqual(server["header_refs"], {})
        self.assertTrue(server["has_credentials"])
        self.assertEqual(server["secret_names"], ["github_token"])
        self.assertEqual(server["env_names"], ["OTHER"])
        self.assertNotIn("env", server)
        self.assertNotIn("headers", server)
        self.assertNotIn("resolved-value-123", json.dumps(body, ensure_ascii=False))
        self.assertTrue(server["profile_status"]["allowed"])
        self.assertEqual(server["profile_status"]["mode"], "host")
        self.assertEqual(server["local_remote"], "local")
        self.assertEqual(server["idle_timeout_s"], 300.0)
        self.assertEqual(server["tool_count"], 0)
        self.assertEqual(server["tools"], [])
        self.assertEqual(self.runtime.discover_calls, 0)

    def test_duplicate_add_is_409_with_mcp_code(self):
        self.add_server()
        status, body = self.call(mcp_api.post_mcp_add, self.stdio())
        self.assertEqual(status, 409)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "mcp_config_error")
        self.assertIn("已存在同 ID", body["error"])
        status, body = self.call(mcp_api.post_mcp_list)
        self.assertEqual(body["counts"]["configured"], 1)

    def test_invalid_mapping_is_400_and_never_echoes_value(self):
        config = self.stdio(env={"FAKE_TOKEN": "plain-secret-value"})
        status, body = self.call(mcp_api.post_mcp_add, config)
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "mcp_config_error")
        self.assertNotIn("plain-secret-value", json.dumps(body, ensure_ascii=False))

        config = self.stdio(env={"FAKE_TOKEN": "Bearer raw-secret"})
        status, body = self.call(mcp_api.post_mcp_add, config)
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "mcp_config_error")
        self.assertNotIn("raw-secret", json.dumps(body, ensure_ascii=False))

    def test_invalid_transport_and_profile_are_400(self):
        status, body = self.call(mcp_api.post_mcp_add, self.stdio(transport="ws"))
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "mcp_config_error")
        remote = {"id": "remote", "transport": "http", "url": "https://example.com/mcp",
                  "profile": "read", "enabled": True}
        status, body = self.call(mcp_api.post_mcp_add, remote)
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "mcp_config_error")

    def test_update_and_get(self):
        self.add_server()
        status, body = self.call(mcp_api.post_mcp_update, {
            "id": "demo", "name": "新名字", "enabled": False,
            "env_refs": {"FAKE_TOKEN": "secret:new_token"}, "idle_timeout_s": 0,
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["server"]["name"], "新名字")
        self.assertFalse(body["server"]["enabled"])
        self.assertEqual(body["server"]["idle_timeout_s"], 0.0)
        self.assertEqual(body["server"]["env_refs"], {"FAKE_TOKEN": "secret:new_token"})
        self.assertEqual(body["server"]["secret_names"], ["new_token"])

        status, body = self.call(mcp_api.post_mcp_get, {"id": "demo"})
        self.assertEqual(status, 200)
        self.assertEqual(body["server"]["name"], "新名字")

        status, body = self.call(mcp_api.post_mcp_get, {"id": "missing"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "mcp_not_found")

        status, body = self.call(mcp_api.post_mcp_update, {"id": "missing", "name": "x"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "mcp_not_found")

        status, body = self.call(mcp_api.post_mcp_update, {
            "id": "demo", "env": {"FAKE_TOKEN": "plain-secret"}})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "mcp_config_error")
        self.assertNotIn("plain-secret", json.dumps(body, ensure_ascii=False))

    def test_idle_timeout_is_editable_and_invalid_values_are_rejected(self):
        self.add_server()
        status, body = self.call(mcp_api.post_mcp_update,
                                 {"id": "demo", "idle_timeout_s": 12.5})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["server"]["idle_timeout_s"], 12.5)
        status, body = self.call(mcp_api.post_mcp_update,
                                 {"id": "demo", "idle_timeout_s": 1})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "mcp_config_error")
        self.assertIn("idle_timeout_s", body["error"])

    def test_set_enabled_and_remove(self):
        self.add_server()
        status, body = self.call(mcp_api.post_mcp_set_enabled, {"id": "demo", "enabled": False})
        self.assertEqual(status, 200)
        self.assertFalse(body["server"]["enabled"])
        status, body = self.call(mcp_api.post_mcp_set_enabled, {"id": "demo"})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "mcp_config_error")
        status, body = self.call(mcp_api.post_mcp_set_enabled, {"id": "demo", "enabled": "no"})
        self.assertEqual(status, 400)
        status, body = self.call(mcp_api.post_mcp_remove, {"id": "demo"})
        self.assertEqual(status, 200)
        self.assertEqual(body["removed"], "demo")
        status, body = self.call(mcp_api.post_mcp_remove, {"id": "demo"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "mcp_not_found")

    # ---- 档案展示 ----
    def test_profile_status_local_read_write_refused_with_reason(self):
        for profile in ("read", "write"):
            status, body = self.call(mcp_api.post_mcp_add,
                                     self.stdio(server_id="ro_" + profile, profile=profile))
            self.assertEqual(status, 201, body)
            ps = body["server"]["profile_status"]
            self.assertFalse(ps["allowed"])
            self.assertEqual(ps["mode"], "refused")
            self.assertIn("不会回落到宿主", ps["reason"])

        status, body = self.call(mcp_api.post_mcp_list)
        by_id = {item["id"]: item for item in body["servers"]}
        self.assertFalse(by_id["ro_read"]["profile_status"]["allowed"])
        self.assertEqual(by_id["ro_read"]["profile_status"]["configured_profile"], "read")
        self.assertIn("reason", by_id["ro_write"]["profile_status"])

    def test_profile_remote_fixed_full_and_data_leaves_host(self):
        remote = {"id": "remote", "name": "远端", "transport": "http",
                  "url": "https://example.com/mcp",
                  "headers": {"Authorization": "secret:remote_token"},
                  "profile": "full", "enabled": True}
        status, body = self.call(mcp_api.post_mcp_add, remote)
        self.assertEqual(status, 201, body)
        server = body["server"]
        self.assertEqual(server["profile"], "full")
        self.assertTrue(server["is_remote"])
        self.assertTrue(server["data_leaves_host"])
        self.assertEqual(server["local_remote"], "remote")
        self.assertTrue(server["profile_status"]["allowed"])
        self.assertEqual(server["profile_status"]["mode"], "remote")
        self.assertTrue(server["profile_status"]["data_leaves_host"])
        self.assertEqual(server["header_refs"], {"Authorization": "secret:remote_token"})
        self.assertEqual(server["secret_names"], ["remote_token"])
        self.assertEqual(server["env_refs"], {})

    def test_profile_support_endpoint_for_unsaved_form(self):
        status, body = self.call(mcp_api.post_mcp_profile_support,
                                 {"transport": "stdio", "profile": "read"})
        self.assertEqual(status, 200)
        self.assertFalse(body["profile_status"]["allowed"])
        self.assertIn("不会回落到宿主", body["profile_status"]["reason"])

        status, body = self.call(mcp_api.post_mcp_profile_support,
                                 {"transport": "stdio", "profile": "full"})
        self.assertTrue(body["profile_status"]["allowed"])
        self.assertEqual(body["profile_status"]["mode"], "host")

        status, body = self.call(mcp_api.post_mcp_profile_support,
                                 {"transport": "http", "profile": "full"})
        self.assertTrue(body["profile_status"]["is_remote"])
        self.assertTrue(body["profile_status"]["data_leaves_host"])

        status, body = self.call(mcp_api.post_mcp_profile_support,
                                 {"transport": "http", "profile": "read"})
        self.assertFalse(body["profile_status"]["allowed"])

    def test_profile_status_endpoint(self):
        self.add_server(profile="read")
        status, body = self.call(mcp_api.post_mcp_profile_status, {"id": "demo"})
        self.assertEqual(status, 200)
        self.assertFalse(body["profile_status"]["allowed"])
        self.assertEqual(body["profile_status"]["mode"], "refused")
        status, body = self.call(mcp_api.post_mcp_profile_status, {"id": "missing"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "mcp_not_found")

    # ---- 发现 ----
    def test_rediscover_returns_change_summary_and_tool_summary(self):
        self.add_server()
        self.runtime.raw_tools = sample_tools()
        status, body = self.call(mcp_api.post_mcp_rediscover, {"id": "demo"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertTrue(body["change"]["changed"])
        self.assertEqual(body["change"]["added"], ["echo", "stricter"])
        self.assertEqual(body["change"]["removed"], [])
        self.assertEqual(body["change"]["modified"], [])
        self.assertEqual(body["profile_mode"], "host")
        self.assertFalse(body["is_remote"])
        tools = {item["raw_name"]: item for item in body["tools"]}
        self.assertEqual(tools["echo"]["name"], "mcp__demo__echo")
        self.assertEqual(tools["echo"]["required_level"], "full")
        self.assertEqual(tools["echo"]["local_remote"], "local")
        self.assertEqual(tools["echo"]["server"], "demo")
        self.assertNotIn("inputSchema", tools["echo"])
        self.assertEqual(self.runtime.discover_calls, 1)

        status, body = self.call(mcp_api.post_mcp_discover, {"id": "demo"})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["change"]["changed"])
        self.assertEqual(body["change"]["added"], [])

        self.runtime.raw_tools = sample_tools(extra=True)
        status, body = self.call(mcp_api.post_mcp_discover, {"id": "demo"})
        self.assertEqual(body["change"]["added"], ["extra"])
        self.assertTrue(body["change"]["changed"])

        status, body = self.call(mcp_api.post_mcp_list)
        server = body["servers"][0]
        self.assertEqual(server["tool_count"], 3)
        self.assertEqual(body["counts"]["tools"], 3)

    def test_discover_errors_map_mcp_codes(self):
        self.add_server(enabled=False)
        status, body = self.call(mcp_api.post_mcp_discover, {"id": "demo"})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "mcp_disabled")

        status, body = self.call(mcp_api.post_mcp_discover, {"id": "missing"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "mcp_not_found")

        self.add_server(server_id="ro", profile="read")
        status, body = self.call(mcp_api.post_mcp_discover, {"id": "ro"})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "mcp_profile_unavailable")
        self.assertIn("不会回落到宿主", body["error"])

        self.add_server(server_id="sse", transport="sse", command="", args=[],
                        env={}, url="https://example.com/sse", profile="full")
        self.runtime.raw_tools = sample_tools()
        status, body = self.call(mcp_api.post_mcp_discover, {"id": "sse"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["is_remote"])
        self.assertEqual(body["local_remote"], "remote")
        self.assertEqual(body["tools"][0]["required_level"], "full")

        self.add_server(server_id="full")
        self.runtime.fail = McpTransportUnavailable("传输不支持")
        status, body = self.call(mcp_api.post_mcp_discover, {"id": "full"})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "mcp_transport_unavailable")
        self.runtime.fail = McpProfileError("沙箱不可用：拒绝启动")
        status, body = self.call(mcp_api.post_mcp_discover, {"id": "full"})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "mcp_profile_unavailable")
        self.assertIn("沙箱不可用", body["error"])

        self.runtime.fail = McpTimeoutError("请求超时")
        status, body = self.call(mcp_api.post_mcp_discover, {"id": "full"})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "mcp_timeout")

    def test_crud_never_triggers_discover(self):
        self.add_server()
        self.call(mcp_api.post_mcp_list)
        self.call(mcp_api.post_mcp_get, {"id": "demo"})
        self.call(mcp_api.post_mcp_update, {"id": "demo", "name": "改名"})
        self.call(mcp_api.post_mcp_profile_status, {"id": "demo"})
        self.call(mcp_api.post_mcp_profile_support, {"transport": "stdio", "profile": "full"})
        self.call(mcp_api.post_mcp_set_enabled, {"id": "demo", "enabled": False})
        self.assertEqual(self.runtime.discover_calls, 0)

    # ---- 路由注册 ----
    def test_routes_registered(self):
        import api
        for route in ("/api/mcp/list", "/api/mcp/get", "/api/mcp/add",
                      "/api/mcp/update", "/api/mcp/set-enabled", "/api/mcp/remove",
                      "/api/mcp/discover", "/api/mcp/rediscover",
                      "/api/mcp/profile-status", "/api/mcp/profile-support"):
            self.assertIn(route, api.POST_ROUTES)


if __name__ == "__main__":
    unittest.main()
