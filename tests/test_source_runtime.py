# -*- coding: utf-8 -*-
"""动态来源门面：我的工具/MCP 的目录记录、OpenAI schema 与模型名解析。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import source_runtime as sr  # noqa: E402


class _Store:
    def catalog_entries(self, *, include_disabled=True):
        return [{"name": "custom_a", "enabled": True, "kind": "exec",
                 "desc": "A", "parameters": {"type": "object"},
                 "tags": {}}]

    def surface_records(self):
        return [{"name": "custom_a", "source": "tlh", "level": "full", "tags": {},
                 "meta": False, "parallel": False}]

    def openai_tools(self, lang="zh", *, include_disabled=False):
        return [{"type": "function", "function": {
            "name": "custom_a", "description": "A", "parameters": {"type": "object"}}}]


class _Registry:
    def list_servers(self):
        return [{"id": "fs", "tools": [{"name": "read", "model_name": "mcp__fs__read"}]}]


class _Runtime:
    def catalog_records(self, *, include_disabled=False):
        return [{"name": "mcp__fs__read", "source": "mcp", "level": "read",
                 "description": "MCP", "parameters": {"type": "object", "properties": {}}}]

    def close_all(self):
        pass


class SourceRuntimeCase(unittest.TestCase):
    def tearDown(self):
        sr.reset()

    def test_external_records_and_openai_tools(self):
        sr.set_custom_store(_Store())
        sr.set_mcp_runtime(_Registry(), _Runtime())
        records = sr.external_records()
        self.assertEqual([r["name"] for r in records], ["custom_a", "mcp__fs__read"])
        tools = sr.openai_tools()
        self.assertEqual([t["function"]["name"] for t in tools], ["custom_a", "mcp__fs__read"])
        self.assertEqual(tools[0]["function"]["description"], "A")

    def test_find_mcp_tool_uses_cached_list_only(self):
        sr.set_mcp_runtime(_Registry(), _Runtime())
        found = sr.find_mcp_tool("mcp__fs__read")
        self.assertEqual(found[0], "fs")
        self.assertEqual(found[1], "read")
        self.assertEqual(found[2]["model_name"], "mcp__fs__read")
        self.assertIsNone(sr.find_mcp_tool("missing"))


if __name__ == "__main__":
    unittest.main()
