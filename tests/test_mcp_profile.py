# -*- coding: utf-8 -*-
"""MCP 执行档案下限、引用解析、工具归一化与调用结果映射。"""
import dataclasses
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.mcp_errors import (McpConfigError, McpProfileError, McpVersionError)  # noqa: E402
from core.mcp_profile import (build_http_headers, build_launch_plan,  # noqa: E402
                              profile_support, require_profile, required_level)
from core.mcp_protocol import (check_pinned_version, manifest_diff,  # noqa: E402
                               manifest_version, normalize_call_result, normalize_tool,
                               normalize_tools)
from core.mcp_refs import parse_reference, redact_text, redact_url  # noqa: E402


class FakeSandbox:
    name = "fake-sandbox"

    def __init__(self, profiles=("read", "write")):
        self.profiles = set(profiles)

    def supports(self, profile):
        return profile in self.profiles

    def prepare(self, plan):
        return dataclasses.replace(plan, argv=("sandbox-run", *plan.argv),
                                   mode="sandbox", sandbox=self.name)


class ProfileTest(unittest.TestCase):
    def test_tool_level_is_max_of_profile_and_annotation(self):
        self.assertEqual(required_level("stdio", "read"), "read")
        self.assertEqual(required_level("stdio", "read", "read"), "read")
        self.assertEqual(required_level("stdio", "write", "read"), "write")
        self.assertEqual(required_level("stdio", "write", "full"), "full")
        self.assertEqual(required_level("stdio", "full", "read"), "full")
        for bad in ("off", "admin", "root"):
            self.assertEqual(required_level("stdio", "read", bad), "off")

    def test_remote_is_always_full_and_cannot_be_downgraded(self):
        self.assertEqual(required_level("http", "read"), "full")
        self.assertEqual(required_level("sse", "write"), "full")
        self.assertEqual(required_level("http", "full", "read"), "full")
        self.assertEqual(required_level("http", "full", "admin"), "off")
        support = profile_support("http", "full")
        self.assertTrue(support["allowed"])
        self.assertEqual(support["mode"], "remote")
        self.assertTrue(support["is_remote"])
        self.assertTrue(support["data_leaves_host"])
        for bad in ("read", "write", "off"):
            refused = profile_support("http", bad)
            self.assertFalse(refused["allowed"])
            with self.assertRaises(McpProfileError):
                require_profile("http", bad)

    def test_local_full_is_explicit_host_side(self):
        support = profile_support("stdio", "full")
        self.assertTrue(support["allowed"])
        self.assertEqual(support["mode"], "host")
        self.assertTrue(support["host_side"])
        self.assertFalse(support["sandboxed"])

    def test_local_read_write_fail_closed_without_real_sandbox(self):
        for profile in ("read", "write"):
            support = profile_support("stdio", profile)
            self.assertFalse(support["allowed"])
            self.assertEqual(support["mode"], "refused")
            self.assertIn("不会回落到宿主", support["reason"])
            with self.assertRaises(McpProfileError) as ctx:
                require_profile("stdio", profile)
            self.assertIn("不会回落到宿主", str(ctx.exception))
        self.assertFalse(profile_support("unknown", "read")["allowed"])

    def test_injected_sandbox_can_enable_read_write(self):
        sandbox = FakeSandbox()
        self.assertTrue(profile_support("stdio", "read", sandbox)["allowed"])
        support = profile_support("stdio", "write", sandbox)
        self.assertEqual(support["mode"], "sandbox")
        self.assertTrue(support["sandboxed"])
        self.assertFalse(profile_support("stdio", "full", sandbox)["sandboxed"])
        self.assertFalse(profile_support("stdio", "read", FakeSandbox(("full",)))["allowed"])

    def test_unknown_transport_and_profile(self):
        self.assertFalse(profile_support("ws", "read")["allowed"])
        self.assertFalse(profile_support("stdio", "admin")["allowed"])


class LaunchPlanTest(unittest.TestCase):
    def config(self, **overrides):
        base = {
            "id": "demo", "transport": "stdio", "command": sys.executable,
            "args": ["server.py"], "env": {"FAKE_TOKEN": "env:TLH_TEST_MCP_TOKEN"},
            "profile": "full", "workspace_roots": [],
        }
        base.update(overrides)
        return base

    def test_refs_are_resolved_and_unrelated_env_not_inherited(self):
        environ = {
            "TLH_TEST_MCP_TOKEN": "s3cr3t-value",
            "PATH": "C:/bin", "UNRELATED_SECRET": "do-not-pass",
        }
        plan = build_launch_plan(self.config(), environ=environ)
        self.assertEqual(plan.mode, "host")
        self.assertEqual(plan.env["FAKE_TOKEN"], "s3cr3t-value")
        self.assertEqual(plan.env["PATH"], "C:/bin")
        self.assertNotIn("UNRELATED_SECRET", plan.env)
        self.assertIn("s3cr3t-value", plan.secret_values)
        self.assertNotIn("do-not-pass", plan.argv)

    def test_missing_ref_reports_name_not_value(self):
        with self.assertRaises(McpConfigError) as ctx:
            build_launch_plan(self.config(), environ={}, secret_lookup=None)
            # 引用名可以出现在错误里
        self.assertIn("TLH_TEST_MCP_TOKEN", str(ctx.exception))
        self.assertNotIn("s3cr3t-value", str(ctx.exception))

    def test_secret_reference_uses_provider(self):
        config = self.config(env={"FAKE_TOKEN": "secret:demo-token"})
        plan = build_launch_plan(
            config, environ={}, secret_lookup=lambda name: "from-store" if name == "demo-token" else None)
        self.assertEqual(plan.env["FAKE_TOKEN"], "from-store")
        with self.assertRaises(McpConfigError):
            build_launch_plan(config, environ={}, secret_lookup=None)

    def test_read_profile_requires_sandbox_and_wraps_argv(self):
        sandbox = FakeSandbox()
        plan = build_launch_plan(self.config(profile="read"), sandbox=sandbox,
                                 environ={"TLH_TEST_MCP_TOKEN": "s3cr3t-value"})
        self.assertEqual(plan.mode, "sandbox")
        self.assertEqual(plan.sandbox, "fake-sandbox")
        self.assertEqual(plan.argv[0], "sandbox-run")
        with self.assertRaises(McpProfileError):
            build_launch_plan(self.config(profile="read"), environ={})

    def test_http_headers_are_references(self):
        config = self.config(transport="http", command="", args=[], env={},
                             url="https://example.com/mcp",
                             headers={"Authorization": "env:TLH_TEST_TOKEN"})
        headers, secrets = build_http_headers(
            config, environ={"TLH_TEST_TOKEN": "Bearer abc"})
        self.assertEqual(headers["Authorization"], "Bearer abc")
        self.assertIn("Bearer abc", secrets)
        for bad in ("raw-token", "${}", "env:", "env:BAD-NAME"):
            with self.assertRaises(McpConfigError):
                parse_reference(bad)


class NormalizeToolTest(unittest.TestCase):
    RAW = {
        "name": "echo",
        "description": "回显",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": True},
    }

    def test_local_tool_fields_and_self_reported_annotations_do_not_decide_level(self):
        record = normalize_tool(self.RAW, server="demo", transport="stdio", profile="read")
        self.assertEqual(record["name"], "echo")
        self.assertEqual(record["description"], "回显")
        self.assertEqual(record["required_level"], "read")
        self.assertEqual(record["profile"], "read")
        self.assertEqual(record["server"], "demo")
        self.assertEqual(record["local_remote"], "local")
        self.assertFalse(record["is_remote"])
        self.assertTrue(record["annotations"]["readOnlyHint"])
        self.assertTrue(record["untrusted"])
        self.assertEqual(record["tool_id"], "mcp:demo:echo")
        self.assertTrue(record["model_name"].startswith("mcp__demo__"))

    def test_stricter_annotations_raise_but_never_lower(self):
        raw = dict(self.RAW, required_level="write")
        self.assertEqual(normalize_tool(raw, server="demo", transport="stdio",
                                        profile="read")["required_level"], "write")
        self.assertEqual(normalize_tool(raw, server="demo", transport="stdio",
                                        profile="full")["required_level"], "full")
        override = normalize_tool(self.RAW, server="demo", transport="stdio",
                                  profile="read", override="full")
        self.assertEqual(override["required_level"], "full")
        self.assertEqual(override["declared_level"], "full")
        remote = normalize_tool(raw, server="demo", transport="http", profile="full")
        self.assertEqual(remote["required_level"], "full")
        self.assertTrue(remote["is_remote"])
        self.assertEqual(remote["local_remote"], "remote")
        invalid = dict(self.RAW, required_level="admin")
        bad = normalize_tool(invalid, server="demo", transport="stdio", profile="full")
        self.assertEqual(bad["required_level"], "off")

    def test_bad_tool_is_rejected_without_dropping_others(self):
        records, rejected = normalize_tools(
            [self.RAW, {"name": "no-schema"}, {"name": "echo"}],
            server="demo", transport="stdio", profile="read")
        self.assertEqual([t["name"] for t in records], ["echo"])
        self.assertEqual(len(rejected), 2)

    def test_oversized_annotations_are_truncated_marker(self):
        raw = dict(self.RAW, annotations={"big": "x" * 5000})
        record = normalize_tool(raw, server="demo", transport="stdio", profile="read")
        self.assertEqual(record["annotations"], {"_truncated": True})

    def test_manifest_diff_ignores_order_but_detects_profile_change(self):
        a = normalize_tools([self.RAW, {"name": "two", "inputSchema": {"type": "object"}}],
                            server="demo", transport="stdio", profile="read")[0]
        b = normalize_tools([self.RAW, {"name": "two", "inputSchema": {"type": "object"}}],
                            server="demo", transport="stdio", profile="read")[0]
        self.assertFalse(manifest_diff(a, list(reversed(b)))["changed"])
        self.assertEqual(manifest_version(a), manifest_version(list(reversed(b))))
        raised = normalize_tools([dict(self.RAW, required_level="write"),
                                  {"name": "two", "inputSchema": {"type": "object"}}],
                                server="demo", transport="stdio", profile="read")[0]
        self.assertTrue(manifest_diff(a, raised)["changed"])
        self.assertEqual(manifest_diff(a, raised)["modified"], ["echo"])


class CallResultTest(unittest.TestCase):
    def test_text_image_structured_are_untrusted_tool_data(self):
        raw = {
            "content": [
                {"type": "text", "text": "前文 token=abc123"},
                {"type": "image", "mimeType": "image/png", "data": "iVBORw0KGgo="},
            ],
            "structuredContent": {"nested": "Bearer abc123"},
        }
        out = normalize_call_result(
            raw, server="demo", tool="echo", transport="stdio", profile="full",
            required="full", secrets=("abc123",))
        self.assertTrue(out["ok"])
        self.assertNotIn("abc123", out["output"])
        self.assertNotIn("abc123", str(out["meta"].get("structured_content")))
        self.assertEqual(out["meta"]["role"], "tool")
        self.assertTrue(out["meta"]["untrusted"])
        self.assertEqual(out["meta"]["source"], "mcp")
        self.assertEqual(out["meta"]["server"], "demo")
        self.assertEqual(out["meta"]["content_types"], ["text", "image"])
        self.assertEqual(out["meta"]["images"][0]["mime_type"], "image/png")
        self.assertTrue(out["meta"]["images"][0]["untrusted"])
        self.assertEqual(out["meta"]["structured_content"]["nested"], "Bearer ***")

    def test_is_error_maps_to_failure_with_hint(self):
        out = normalize_call_result(
            {"content": [{"type": "text", "text": "boom"}], "isError": True},
            server="demo", tool="fail", transport="stdio", profile="full")
        self.assertFalse(out["ok"])
        self.assertEqual(out["output"], "")
        self.assertEqual(out["error"], "boom")
        self.assertIn("不自动重试", out["hint"])
        self.assertTrue(out["meta"]["is_error"])

    def test_output_cap_and_structured_only_fallback(self):
        out = normalize_call_result(
            {"content": [{"type": "text", "text": "x" * 200}]},
            server="demo", tool="huge", transport="stdio", profile="full",
            max_output_chars=50)
        self.assertTrue(out["ok"])
        self.assertTrue(out["meta"]["truncated"])
        self.assertLessEqual(len(out["output"]), 50 + len("…（已截断）"))
        self.assertTrue(out["output"].endswith("…（已截断）"))
        structured = normalize_call_result(
            {"content": [], "structuredContent": {"answer": 42}},
            server="demo", tool="structured", transport="stdio", profile="full")
        self.assertIn('"answer":42', structured["output"])

    def test_oversized_image_is_omitted(self):
        out = normalize_call_result(
            {"content": [{"type": "image", "mimeType": "image/png",
                          "data": "a" * (3 * 1024 * 1024)}], "isError": False},
            server="demo", tool="image", transport="stdio", profile="full")
        self.assertEqual(out["meta"]["images"], [])
        self.assertTrue(any("图片超过" in note for note in out["meta"]["omitted"]))
        self.assertTrue(out["ok"])

    def test_bad_result_shape_is_protocol_error(self):
        from core.mcp_errors import McpProtocolError
        with self.assertRaises(McpProtocolError):
            normalize_call_result({"content": "not-list"}, server="demo",
                                  tool="x", transport="stdio", profile="full")

    def test_pinned_version(self):
        self.assertEqual(check_pinned_version(
            {"pinned_version": "1.0.0"}, {"serverInfo": {"version": "1.0.0"}}), "1.0.0")
        self.assertEqual(check_pinned_version({}, {"serverInfo": {"version": "x"}}), "")
        with self.assertRaises(McpVersionError):
            check_pinned_version({"pinned_version": "1.0.0"},
                                 {"serverInfo": {"version": "2.0.0"}})
        with self.assertRaises(McpVersionError):
            check_pinned_version({"pinned_version": "1.0.0"}, {"serverInfo": {}})


class RedactTest(unittest.TestCase):
    def test_known_values_and_common_forms(self):
        out = redact_text("Bearer abc123\nenv=abc123\n--token=zzz", ("abc123",))
        self.assertNotIn("abc123", out)
        self.assertIn("Bearer ***", out)
        self.assertIn("--token=***", out)

    def test_url_account_info_and_sensitive_query_removed(self):
        out = redact_url("https://name:pass@example.com/a?ok=1&token=abc")
        self.assertNotIn("name", out)
        self.assertNotIn("pass", out)
        self.assertNotIn("token", out)
        self.assertTrue(out.startswith("https://example.com/a"))


if __name__ == "__main__":
    unittest.main()
