# -*- coding: utf-8 -*-
"""动态来源执行门面：非动态、权限不足、custom 与 MCP 结果映射。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import dynamic_exec as de  # noqa: E402
from core import source_runtime as sr  # noqa: E402


class DynamicExecCase(unittest.TestCase):
    def tearDown(self):
        sr.reset()

    def test_non_dynamic_is_none_and_custom_needs_full(self):
        self.assertIsNone(de.run("read_file", {}, "ws", "read"))
        out = de.run("custom_a", {}, "ws", "write")
        self.assertFalse(out["ok"])
        self.assertIn("full", out["error"])

    def test_custom_result_maps_stdout_stderr_and_meta(self):
        fake = {"ok": True, "tool": "custom_a", "stdout": "你好", "stderr": "警告",
                "exit_code": 0, "elapsed_ms": 12, "truncated": False, "audit": {"x": 1}}
        with mock.patch.object(sr, "custom_store", return_value=object()), \
                mock.patch("core.custom_tools_exec.run_custom_tool", return_value=fake):
            out = de.run("custom_a", {"x": 1}, "ws", "full")
        self.assertTrue(out["ok"])
        self.assertIn("你好", out["output"])
        self.assertIn("[stderr]", out["output"])
        self.assertEqual(out["meta"]["source"], "custom")
        self.assertEqual(out["meta"]["audit"], {"x": 1})

        fake_fail = {"ok": False, "tool": "custom_a", "error": "退出 2",
                     "stderr": "报错", "exit_code": 2, "error_code": "nonzero_exit"}
        with mock.patch.object(sr, "custom_store", return_value=object()), \
                mock.patch("core.custom_tools_exec.run_custom_tool", return_value=fake_fail):
            out = de.run("custom_a", {}, "ws", "full")
        self.assertFalse(out["ok"])
        self.assertIn("报错", out["error"])
        self.assertIn("每次调用都要确认", out["hint"])

    def test_mcp_tool_is_dispatched_by_cached_mapping(self):
        class R:
            def call_tool(self, server, tool, args, *, permission, approval):
                self.seen = (server, tool, args, permission, approval)
                return {"ok": True, "tool": "mcp__fs__read", "output": "ok",
                        "meta": {"source": "mcp"}}

        rt = R()
        sr.set_mcp_runtime(registry=object(), runtime=rt)
        with mock.patch.object(sr, "find_mcp_tool",
                               return_value=("fs", "read", {"name": "read"})):
            out = de.run("mcp__fs__read", {"p": "a"}, "ws", "read", approval="ticket")
        self.assertTrue(out["ok"])
        self.assertEqual(rt.seen, ("fs", "read", {"p": "a"}, "read", "ticket"))

    def test_unknown_mcp_tool_fails_clearly(self):
        sr.set_mcp_runtime(registry=object(), runtime=object())
        with mock.patch.object(sr, "find_mcp_tool", return_value=None):
            out = de.run("mcp__fs__missing", {}, "ws", "read")
        self.assertFalse(out["ok"])
        self.assertIn("已发现缓存", out["error"])


if __name__ == "__main__":
    unittest.main()
