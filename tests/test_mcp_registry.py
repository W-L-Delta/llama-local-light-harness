# -*- coding: utf-8 -*-
"""MCP 注册表：配置校验、持久化、启停、引用与工具缓存变化检测。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core import panelpaths  # noqa: E402
from core.mcp_errors import McpConfigError, McpNotFound  # noqa: E402
from core.mcp_protocol import normalize_tools  # noqa: E402
from core.mcp_registry import (McpRegistry, normalize_server_config,  # noqa: E402
                               valid_server_id)
from _mcp_helpers import stdio_config, write_fake_server  # noqa: E402


class RegistryBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-mcp-reg-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.registry = McpRegistry(self.tmp)
        self.script = write_fake_server(self.tmp)

    def base(self, **overrides):
        return stdio_config("demo", self.script, **overrides)

    def records(self, names=("echo",), **overrides):
        raw = [{"name": name, "description": "说明 " + name,
                "inputSchema": {"type": "object", "properties": {}}}
               for name in names]
        records, _rejected = normalize_tools(
            raw, server="demo", transport="stdio",
            profile=overrides.get("profile", "full"),
            overrides=overrides.get("overrides"))
        return records


class ValidationTest(RegistryBase):
    def test_id_rules(self):
        self.assertTrue(valid_server_id("demo"))
        self.assertTrue(valid_server_id("demo-2_x"))
        for bad in ("", "Demo", "1demo", "demo space", "d" * 65, "demo/x"):
            with self.subTest(bad=bad):
                self.assertFalse(valid_server_id(bad))
                with self.assertRaises(McpConfigError):
                    normalize_server_config(self.base(id=bad))

    def test_unknown_field_and_bad_types(self):
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(extra_field="x"))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(enabled="true"))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(timeout=True))
        for bad in (0, -1, 1e9, float("nan"), "5"):
            with self.subTest(bad=bad):
                with self.assertRaises(McpConfigError):
                    normalize_server_config(self.base(timeout=bad))

    def test_stdio_command_and_args(self):
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(command=""))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(command="python\nwhoami"))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(args=[1]))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(url="https://example.com/mcp"))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(headers={"Authorization": "env:TOKEN"}))

    def test_http_url_and_remote_profile(self):
        base = self.base(transport="http", command="", args=[], env={},
                         url="https://example.com/mcp", headers={})
        config = normalize_server_config(base)
        self.assertEqual(config["profile"], "full")
        self.assertEqual(config["url"], "https://example.com/mcp")
        with self.assertRaises(McpConfigError):
            normalize_server_config(dict(base, profile="read"))
        for bad in ("ftp://example.com/mcp", "https://name:pass@example.com/mcp",
                    "https://example.com/mcp?token=abc", "https://example.com/mcp#x",
                    "example.com/mcp", "https://example.com/a b"):
            with self.subTest(url=bad):
                with self.assertRaises(McpConfigError) as ctx:
                    normalize_server_config(dict(base, url=bad))
                self.assertNotIn("pass@", str(ctx.exception))
        with self.assertRaises(McpConfigError):
            normalize_server_config(dict(base, url="https://example.com/mcp?sig=1"))

    def test_references_must_not_store_values(self):
        with self.assertRaises(McpConfigError) as ctx:
            normalize_server_config(self.base(env={"FAKE_TOKEN": "plain-secret-value"}))
        self.assertNotIn("plain-secret-value", str(ctx.exception))
        config = normalize_server_config(self.base(env={"FAKE_TOKEN": "${FAKE_TOKEN}"}))
        self.assertEqual(config["env"]["FAKE_TOKEN"], "${FAKE_TOKEN}")
        http = self.base(transport="http", command="", args=[], env={},
                         url="https://example.com/mcp",
                         headers={"Authorization": "env:TLH_TEST_TOKEN"})
        self.assertEqual(normalize_server_config(http)["headers"]["Authorization"],
                         "env:TLH_TEST_TOKEN")
        with self.assertRaises(McpConfigError) as ctx:
            normalize_server_config(dict(
                http, headers={"Authorization": "Bearer raw-secret"}))
        self.assertNotIn("raw-secret", str(ctx.exception))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(env={"BAD-NAME": "env:X"}))
        with self.assertRaises(McpConfigError):
            normalize_server_config(dict(http, headers={"Content-Type": "env:X"}))

    def test_workspace_roots_exist_and_not_filesystem_root(self):
        config = normalize_server_config(self.base(workspace_roots=[str(self.tmp)]))
        self.assertEqual(config["workspace_roots"], [str(self.tmp)])
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(workspace_roots=["relative/dir"]))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(
                workspace_roots=[str(self.tmp / "missing-dir")]))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(workspace_roots=[str(self.tmp.anchor)]))

    def test_tool_overrides_validate_levels(self):
        config = normalize_server_config(self.base(tool_overrides={"echo": "write"}))
        self.assertEqual(config["tool_overrides"], {"echo": "write"})
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(tool_overrides={"echo": "admin"}))
        with self.assertRaises(McpConfigError):
            normalize_server_config(self.base(tool_overrides={"bad name": "read"}))

    def test_idle_timeout_default_zero_and_bounds(self):
        self.assertEqual(normalize_server_config(self.base())["idle_timeout_s"], 300.0)
        self.assertEqual(
            normalize_server_config(self.base(idle_timeout_s=0))["idle_timeout_s"], 0.0)
        self.assertEqual(
            normalize_server_config(self.base(idle_timeout_s=5))["idle_timeout_s"], 5.0)
        for bad in (-1, 1, 4.99, 86400.1, True, "300", float("nan")):
            with self.subTest(bad=bad):
                with self.assertRaises(McpConfigError):
                    normalize_server_config(self.base(idle_timeout_s=bad))


class PersistenceTest(RegistryBase):
    def test_crud_single_record_and_reload(self):
        added = self.registry.add(self.base())
        self.assertEqual(added["id"], "demo")
        with self.assertRaises(McpConfigError):
            self.registry.add(self.base(name="另一条"))
        self.assertEqual(len(self.registry.list_servers()), 1)
        updated = self.registry.update("demo", {"name": "新名字"})
        self.assertEqual(updated["name"], "新名字")
        with self.assertRaises(McpConfigError):
            self.registry.update("demo", {"id": "other"})
        with self.assertRaises(McpConfigError):
            self.registry.update("demo", {"tools": []})
        self.assertFalse(self.registry.get("missing"))
        with self.assertRaises(McpNotFound):
            self.registry.remove("missing")
        restarted = McpRegistry(self.tmp)
        self.assertEqual(restarted.require("demo")["name"], "新名字")
        erased = restarted.remove("demo")
        self.assertEqual(erased["id"], "demo")
        self.assertEqual(McpRegistry(self.tmp).list_servers(), [])

    def test_config_file_has_refs_not_values(self):
        self.registry.add(self.base())
        raw = self.registry.path.read_text(encoding="utf-8")
        self.assertIn("env:TLH_TEST_MCP_TOKEN", raw)
        self.assertNotIn("plain-secret-value", raw)
        self.assertEqual(json.loads(raw)["schemaVersion"], 1)

    def test_enable_disable_roundtrip(self):
        self.registry.add(self.base())
        self.assertFalse(self.registry.set_enabled("demo", False)["enabled"])
        self.assertFalse(self.registry.require("demo")["enabled"])
        self.assertTrue(self.registry.set_enabled("demo", True)["enabled"])
        with self.assertRaises(McpConfigError):
            self.registry.set_enabled("demo", "false")

    def test_legacy_file_without_idle_timeout_gets_safe_default(self):
        raw = {"schemaVersion": 1, "servers": {"demo": self.base()}}
        self.registry.path.write_text(json.dumps(raw), encoding="utf-8")
        loaded = McpRegistry(self.tmp)
        config = loaded.require("demo")
        self.assertEqual(config["idle_timeout_s"], 300.0)
        self.assertEqual(config["tools"], [])
        loaded.update("demo", {"idle_timeout_s": 0})
        self.assertEqual(McpRegistry(self.tmp).require("demo")["idle_timeout_s"], 0.0)

    def test_corrupt_file_is_not_overwritten(self):
        self.registry.path.write_text("{not-json", encoding="utf-8")
        with self.assertRaises(McpConfigError):
            self.registry.list_servers()
        with self.assertRaises(McpConfigError):
            self.registry.add(self.base())
        self.assertEqual(self.registry.path.read_text(encoding="utf-8"), "{not-json")

    def test_default_data_dir_is_project_data(self):
        default = McpRegistry()
        self.assertEqual(default.path, Path(panelpaths.DATA_DIR) / "mcp-servers.json")

    def test_tool_cache_roundtrip_and_version(self):
        self.registry.add(self.base())
        change = self.registry.set_tools("demo", self.records(("echo",)))
        self.assertTrue(change["changed"])
        self.assertEqual(change["added"], ["echo"])
        config = McpRegistry(self.tmp).require("demo")
        self.assertEqual([t["name"] for t in config["tools"]], ["echo"])
        self.assertTrue(config["tools_version"])
        self.assertEqual(config["tools"][0]["required_level"], "full")

    def test_tool_change_detection_added_removed_modified(self):
        self.registry.add(self.base())
        first = self.registry.set_tools("demo", self.records(("echo", "fail")))
        self.assertEqual(first["added"], ["echo", "fail"])
        same = self.registry.set_tools("demo", self.records(("echo", "fail")))
        self.assertFalse(same["changed"])
        modified = self.records(("echo", "fail"))
        modified[0] = dict(modified[0], description="改过的说明")
        changed = self.registry.set_tools("demo", modified)
        self.assertEqual(changed["modified"], ["echo"])
        added = self.registry.set_tools(
            "demo", self.records(("echo", "fail", "slow")))
        self.assertEqual(added["added"], ["slow"])
        removed = self.registry.set_tools("demo", self.records(("echo",)))
        self.assertEqual(removed["removed"], ["fail", "slow"])
        self.assertEqual(removed["previous_version"], added["version"])

    def test_cache_kept_for_display_only_changes_and_cleared_for_profile(self):
        self.registry.add(self.base())
        self.registry.set_tools("demo", self.records(("echo",)))
        kept = self.registry.update("demo", {"name": "只改名字"})
        self.assertEqual([t["name"] for t in kept["tools"]], ["echo"])
        self.registry.update("demo", {"timeout": 9.0})
        self.assertEqual([t["name"] for t in self.registry.require("demo")["tools"]],
                         ["echo"])
        cleared = self.registry.update("demo", {"profile": "read"})
        self.assertEqual(cleared["tools"], [])
        self.assertEqual(cleared["tools_version"], "")
        self.registry.update("demo", {"profile": "full"})
        self.registry.set_tools("demo", self.records(("echo",)))
        kept_idle = self.registry.update("demo", {"idle_timeout_s": 0})
        self.assertEqual([t["name"] for t in kept_idle["tools"]], ["echo"])
        self.assertEqual(kept_idle["idle_timeout_s"], 0.0)
        cleared = self.registry.update("demo", {"tool_overrides": {"echo": "write"}})
        self.assertEqual(cleared["tools"], [])

    def test_profile_floor_applied_on_cache_write(self):
        self.registry.add(self.base())
        records = self.records(("echo",), profile="full", overrides={"echo": "read"})
        self.assertEqual(records[0]["required_level"], "full")
        self.registry.set_tools("demo", records)
        stored = self.registry.require("demo")["tools"][0]
        self.assertEqual(stored["required_level"], "full")

    def test_cache_clear_endpoint(self):
        self.registry.add(self.base())
        self.registry.set_tools("demo", self.records(("echo",)))
        self.registry.clear_tools("demo")
        config = self.registry.require("demo")
        self.assertEqual(config["tools"], [])
        self.assertEqual(config["tools_version"], "")


if __name__ == "__main__":
    unittest.main()
