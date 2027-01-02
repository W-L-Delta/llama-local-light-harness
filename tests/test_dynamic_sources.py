# -*- coding: utf-8 -*-
"""动态来源接入：目录记录进入工具面、OpenAI schema 和用途包过滤。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import runtime as rt  # noqa: E402
import tools as local_tools  # noqa: E402
from core import source_runtime as sr  # noqa: E402
from core import panelsess_cfg  # noqa: E402
from modelcards_fields import _tools_tier_fields  # noqa: E402
from core.tool_surface import resolve_tool_surface  # noqa: E402
from _agent_loop_helpers import make_view  # noqa: E402


class _Store:
    def catalog_entries(self, *, include_disabled=True):
        return [{"name": "custom_a", "enabled": True, "kind": "exec",
                 "desc": "A", "parameters": {"type": "object"},
                 "tags": {"standard": 2}}]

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


class DynamicSourcesCase(unittest.TestCase):
    def setUp(self):
        sr.set_custom_store(_Store())
        sr.set_mcp_runtime(_Registry(), _Runtime())

    def tearDown(self):
        sr.reset()

    def test_tlh_custom_and_mcp_surfaces_are_source_separated(self):
        records = sr.external_records()
        tlh = resolve_tool_surface(
            {"source": "tlh", "mode": "custom", "tier": "custom",
             "custom_tools": ["custom_a"], "permission": "full", "trust": "t2"},
            "full", records)
        self.assertIn("custom_a", tlh.tool_names)
        self.assertNotIn("mcp__fs__read", tlh.tool_names)
        standard = resolve_tool_surface(
            {"source": "tlh", "mode": "standard", "tier": "tier2",
             "permission": "full", "trust": "t2"}, "full", records)
        self.assertNotIn("custom_a", standard.tool_names)
        mcp = resolve_tool_surface(
            {"source": "mcp", "mcp_tools": ["mcp__fs__read"], "permission": "read",
             "trust": "t2"}, "read", records)
        self.assertEqual(mcp.tool_names, ("mcp__fs__read",))

    def test_runtime_schema_includes_dynamic_tools_filtered_by_card(self):
        view = make_view(perm="full", effective_perm="full",
                         tool_names=("custom_a", "mcp__fs__read"),
                         all_tools=("custom_a", "mcp__fs__read"))
        names = [t["function"]["name"] for t in rt.tools_schema(view, "zh") or []]
        self.assertEqual(names, ["custom_a", "mcp__fs__read"])
        only_custom = make_view(perm="full", effective_perm="full",
                                tool_names=("custom_a",),
                                all_tools=("custom_a", "mcp__fs__read"))
        names = [t["function"]["name"] for t in rt.tools_schema(only_custom, "zh") or []]
        self.assertEqual(names, ["custom_a"])

    def test_tools_state_catalog_includes_dynamic_records(self):
        names = [row["name"] for row in panelsess_cfg.tools_state()["tools"]]
        self.assertIn("custom_a", names)
        self.assertIn("mcp__fs__read", names)
        custom = next(row for row in panelsess_cfg.tools_state()["tools"]
                      if row["name"] == "custom_a")
        self.assertEqual(custom["kind"], "exec")
        self.assertEqual(custom["desc"], "A")

    def test_card_tools_allowed_includes_custom_and_mcp_selected(self):
        vals = {"gpu": {"tools_source": "tlh", "tools_mode": "custom",
                        "tools_tier": "custom", "tools_custom": "custom_a",
                        "tools_level": "full", "trust": "t2"}}
        self.assertIn("custom_a", _tools_tier_fields(vals, "gpu", {}, 0, "")["tools_allowed"])
        vals = {"gpu": {"tools_source": "mcp", "tools_mcp": "mcp__fs__read",
                        "tools_level": "read", "trust": "t2"}}
        self.assertIn("mcp__fs__read", _tools_tier_fields(vals, "gpu", {}, 0, "")["tools_allowed"])

    def test_tools_signature_includes_versions(self):
        self.assertRegex(local_tools.CATALOG_VERSION, r"^[0-9a-f]{16}$")
        versions = sr.source_versions()
        self.assertEqual(set(versions), {"catalogCustom", "catalogMcp"})
        sig = rt.tools_signature(make_view(perm="read", effective_perm="read",
                                           tool_names=("read_file",),
                                           all_tools=("read_file",)))
        self.assertIn('"versions"', sig)
        self.assertIn(local_tools.CATALOG_VERSION, sig)


if __name__ == "__main__":
    unittest.main()
