# -*- coding: utf-8 -*-
"""五维工具面解析的行为级单测（系统重构设计 §2–§6）。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tool_surface as ts  # noqa: E402
from core.tool_surface import SurfaceError, resolve_tool_surface  # noqa: E402

TLH_CATALOG = (
    {"name": "list_dir", "level": "read",
     "tags": {"standard": 1, "office": 1, "code": 1}},
    {"name": "write_file", "level": "write",
     "tags": {"standard": 1, "office": 1, "code": 1}},
    {"name": "shared", "level": "read",
     "tags": {"standard": 2, "office": 1, "code": 2}},
    {"name": "create_docx", "level": "write", "tags": {"office": 2}},
    {"name": "create_pptx", "level": "write", "tags": {"office": 3}},
    {"name": "todo_write", "level": "read",
     "tags": {"standard": 2, "code": 2}},
    {"name": "run_command", "level": "full",
     "tags": {"standard": 3, "code": 1}},
    {"name": "untagged_write", "level": "write"},
    {"name": "mcp_a", "source": "mcp", "level": "read"},
    {"name": "mcp_b", "source": "mcp", "level": "write"},
    {"name": "mcp_full", "source": "mcp", "level": "full"},
    {"name": "recall_context", "level": "read", "meta": True},
)


def card(**overrides):
    base = {
        "source": "tlh",
        "mode": "standard",
        "tier": "tier1",
        "trust": "t2",
        "permission": "write",
    }
    base.update(overrides)
    return base


def names(c, session="write", tools=TLH_CATALOG):
    return resolve_tool_surface(c, session, tools).tool_names


class EffectivePermissionTest(unittest.TestCase):
    def test_minimum_of_card_and_session(self):
        cases = [
            ("full", "read", "read"),
            ("read", "full", "read"),
            ("write", "full", "write"),
            ("full", "write", "write"),
            ("full", "full", "full"),
            ("read", "read", "read"),
            ("off", "full", "off"),
            ("full", "off", "off"),
        ]
        for card_perm, session_perm, expected in cases:
            with self.subTest(card=card_perm, session=session_perm):
                self.assertEqual(ts.effective_permission(card_perm, session_perm),
                                 expected)

    def test_invalid_or_missing_permission_is_off(self):
        for bad in (None, "", "bogus", "admin", "read+write"):
            with self.subTest(raw=bad):
                self.assertEqual(ts.normalize_permission(bad), "off")
                self.assertEqual(ts.effective_permission("full", bad), "off")
                self.assertEqual(ts.effective_permission(bad, "full"), "off")

    def test_permission_text_is_case_and_space_insensitive(self):
        self.assertEqual(ts.normalize_permission(" FULL "), "full")
        self.assertEqual(ts.effective_permission(" Read ", "WRITE"), "read")

    def test_missing_card_permission_defaults_off(self):
        c = {"trust": "t2", "tier": "tier3", "mode": "standard"}
        surface = resolve_tool_surface(c, "full", TLH_CATALOG)
        self.assertEqual(surface.card_permission, "off")
        self.assertEqual(surface.effective_perm, "off")
        self.assertEqual(surface.tool_names, ())

    def test_off_hides_every_tool_even_when_selected(self):
        c = card(mode="custom", permission="off",
                 custom_tools=["write_file", "todo_write", "recall_context"])
        surface = resolve_tool_surface(c, "full", TLH_CATALOG)
        self.assertEqual(surface.effective_perm, "off")
        self.assertEqual(surface.tool_names, ())
        self.assertEqual(surface.meta_names, ())


class TlhModeTierTest(unittest.TestCase):
    def test_standard_tier1_write(self):
        surface = resolve_tool_surface(card(tier="tier1"), "write", TLH_CATALOG)
        self.assertEqual(surface.tool_names,
                         ("list_dir", "write_file", "recall_context"))
        self.assertEqual(surface.meta_names, ("recall_context",))

    def test_standard_tier2_read_drops_write_and_full_tools(self):
        surface = resolve_tool_surface(card(tier="tier2"), "read", TLH_CATALOG)
        self.assertEqual(surface.tool_names,
                         ("list_dir", "shared", "todo_write", "recall_context"))

    def test_standard_tier3_full(self):
        surface = resolve_tool_surface(
            card(tier="tier3", permission="full"), "full", TLH_CATALOG)
        self.assertEqual(surface.tool_names,
                         ("list_dir", "write_file", "shared", "todo_write",
                          "run_command", "recall_context"))

    def test_office_mode(self):
        self.assertEqual(
            names(card(mode="office", tier="tier1")),
            ("list_dir", "write_file", "shared", "recall_context"))
        self.assertEqual(
            names(card(mode="office", tier="tier2")),
            ("list_dir", "write_file", "shared", "create_docx",
             "recall_context"))
        office3 = names(card(mode="office", tier="tier3"))
        self.assertEqual(office3, ("list_dir", "write_file", "shared",
                                   "create_docx", "create_pptx",
                                   "recall_context"))
        self.assertNotIn("todo_write", office3)
        self.assertNotIn("run_command", office3)

    def test_code_mode(self):
        self.assertEqual(
            names(card(mode="code", tier="tier1", permission="full"), "full"),
            ("list_dir", "write_file", "run_command", "recall_context"))
        # 卡片上限被会话权限夹住时，full 级工具仍然不可见。
        self.assertEqual(
            names(card(mode="code", tier="tier1", permission="write"), "full"),
            ("list_dir", "write_file", "recall_context"))
        self.assertEqual(
            names(card(mode="code", tier="tier2"), "read"),
            ("list_dir", "shared", "todo_write", "recall_context"))
        self.assertEqual(
            names(card(mode="code", tier="tier3", permission="full"), "full"),
            ("list_dir", "write_file", "shared", "todo_write",
             "run_command", "recall_context"))

    def test_multi_tag_tool_appears_once_in_catalog_order(self):
        listed = names(card(mode="standard", tier="tier2"))
        self.assertEqual(listed.count("shared"), 1)
        self.assertLess(listed.index("shared"), listed.index("todo_write"))

    def test_untagged_tool_never_enters_builtin_modes(self):
        for mode in ts.BUILTIN_MODES:
            with self.subTest(mode=mode):
                listed = names(card(mode=mode, tier="tier3"), "full")
                self.assertNotIn("untagged_write", listed)

    def test_meta_tool_is_tier_independent_and_last(self):
        for mode in ts.BUILTIN_MODES:
            for tier in ts.TIER_IDS:
                with self.subTest(mode=mode, tier=tier):
                    listed = names(card(mode=mode, tier=tier), "read")
                    self.assertEqual(listed[-1], "recall_context")
                    self.assertEqual(listed.count("recall_context"), 1)


class CustomModeTest(unittest.TestCase):
    def test_selection_ignores_tier_and_keeps_catalog_order(self):
        c = card(mode="custom", tier="tier1",
                 custom_tools=["todo_write", "nope", "write_file",
                               "write_file", "todo_write"])
        surface = resolve_tool_surface(c, "write", TLH_CATALOG)
        self.assertEqual(surface.tool_names,
                         ("write_file", "todo_write", "recall_context"))
        self.assertEqual(surface.tier, "tier1")

    def test_missing_or_invalid_tier_is_only_a_missing_reference(self):
        for raw in (None, "", "tier9", "bogus"):
            with self.subTest(tier=raw):
                c = card(mode="custom", tier=raw,
                         custom_tools=["todo_write"])
                surface = resolve_tool_surface(c, "read", TLH_CATALOG)
                self.assertEqual(surface.tier, "")
                self.assertEqual(surface.tool_names,
                                 ("todo_write", "recall_context"))

    def test_selection_accepts_comma_string(self):
        c = card(mode="custom", custom_tools=" write_file , todo_write ")
        self.assertEqual(names(c), ("write_file", "todo_write",
                                    "recall_context"))

    def test_still_enforces_effective_permission(self):
        c = card(mode="custom", permission="write",
                 custom_tools=["write_file", "todo_write", "list_dir"])
        surface = resolve_tool_surface(c, "read", TLH_CATALOG)
        self.assertEqual(surface.effective_perm, "read")
        self.assertEqual(surface.tool_names,
                         ("list_dir", "todo_write", "recall_context"))

    def test_meta_tool_does_not_need_to_be_selected(self):
        c = card(mode="custom", custom_tools=["list_dir"])
        surface = resolve_tool_surface(c, "read", TLH_CATALOG)
        self.assertEqual(surface.tool_names, ("list_dir", "recall_context"))
        self.assertEqual(surface.meta_names, ("recall_context",))


class McpSourceTest(unittest.TestCase):
    def test_default_mcp_selection_is_empty(self):
        c = {"source": "mcp", "trust": "t2", "permission": "full",
             "mode": "standard", "tier": "tier3"}
        surface = resolve_tool_surface(c, "full", TLH_CATALOG)
        self.assertEqual(surface.source, "mcp")
        self.assertEqual(surface.mode, "")
        self.assertEqual(surface.tier, "")
        self.assertEqual(surface.tool_names, ())

    def test_mcp_source_replaces_tlh_surface(self):
        c = {"source": "mcp", "trust": "t2", "permission": "full",
             "mcp_tools": ["mcp_full", "mcp_a"]}
        surface = resolve_tool_surface(c, "full", TLH_CATALOG)
        self.assertEqual(surface.tool_names, ("mcp_a", "mcp_full"))
        self.assertNotIn("list_dir", surface.tool_names)
        self.assertNotIn("recall_context", surface.tool_names)
        self.assertEqual(surface.meta_names, ())

    def test_tlh_source_never_contains_mcp_tools(self):
        listed = names(card(tier="tier3"), "full")
        for name in ("mcp_a", "mcp_b", "mcp_full"):
            self.assertNotIn(name, listed)

    def test_mcp_permission_gate(self):
        c = {"source": "mcp", "trust": "t3", "permission": "write",
             "mcp_tools": ["mcp_full", "mcp_b", "mcp_a"]}
        self.assertEqual(names(c, "full"), ("mcp_a", "mcp_b"))
        self.assertEqual(names(c, "read"), ("mcp_a",))
        c_full = dict(c, permission="full")
        self.assertEqual(names(c_full, "write"), ("mcp_a", "mcp_b"))
        self.assertEqual(names(c_full, "full"),
                         ("mcp_a", "mcp_b", "mcp_full"))

    def test_mcp_level_floor_from_server_profile(self):
        self.assertEqual(ts.mcp_tool_level("read"), "read")
        self.assertEqual(ts.mcp_tool_level("read", "write"), "write")
        self.assertEqual(ts.mcp_tool_level("write", "read"), "write")
        self.assertEqual(ts.mcp_tool_level("write", "write"), "write")
        self.assertEqual(ts.mcp_tool_level("full", "read"), "full")
        self.assertEqual(ts.mcp_tool_level("read", "full"), "full")

    def test_mcp_invalid_profile_or_annotation_fails_closed(self):
        for args in (("off", None), ("off", "read"), ("bogus", None),
                     ("read", "bogus"), ("read", "off"), (None, None),
                     ("full", "off")):
            with self.subTest(args=args):
                self.assertEqual(ts.mcp_tool_level(*args), "off")


class TrustDimensionTest(unittest.TestCase):
    def test_trust_does_not_change_visibility(self):
        seen = []
        for trust in ts.TRUST_IDS:
            with self.subTest(trust=trust):
                surface = resolve_tool_surface(
                    card(tier="tier2", trust=trust), "write", TLH_CATALOG)
                self.assertEqual(surface.trust, trust)
                seen.append(surface.tool_names)
        self.assertTrue(all(item == seen[0] for item in seen))


class ValidationTest(unittest.TestCase):
    def test_unknown_source_rejected(self):
        with self.assertRaises(SurfaceError):
            resolve_tool_surface(
                {"source": "pi", "trust": "t2", "permission": "read"},
                "read", TLH_CATALOG)

    def test_unknown_mode_rejected(self):
        with self.assertRaises(SurfaceError):
            resolve_tool_surface(card(mode="research"), "read", TLH_CATALOG)

    def test_builtin_mode_requires_valid_tier(self):
        for raw in ("", None, "tier4", "custom"):
            with self.subTest(tier=raw):
                with self.assertRaises(SurfaceError):
                    resolve_tool_surface(card(tier=raw), "read", TLH_CATALOG)

    def test_missing_or_invalid_trust_rejected(self):
        for raw in ("", None, "standard", "t5"):
            with self.subTest(trust=raw):
                with self.assertRaises(SurfaceError):
                    resolve_tool_surface(card(trust=raw), "read", TLH_CATALOG)

    def test_non_mapping_card_rejected(self):
        with self.assertRaises(SurfaceError):
            resolve_tool_surface([], "read", TLH_CATALOG)  # type: ignore[arg-type]

    def test_defaults_source_and_mode(self):
        c = {"trust": "t2", "tier": "tier1", "permission": "read"}
        surface = resolve_tool_surface(c, "read", TLH_CATALOG)
        self.assertEqual(surface.source, "tlh")
        self.assertEqual(surface.mode, "standard")
        self.assertEqual(surface.tool_names, ("list_dir", "recall_context"))

    def test_malformed_records_are_ignored(self):
        tools = (
            None,
            {},
            {"name": ""},
            {"name": "bad_level", "level": "off", "tags": {"standard": 1}},
            {"name": "no_level", "tags": {"standard": 1}},
            {"name": "bad_source", "source": "pi", "level": "read",
             "tags": {"standard": 1}},
            {"name": "bad_tag", "level": "read", "tags": {"standard": 9}},
            {"name": "bool_tag", "level": "read", "tags": {"standard": True}},
            {"name": "list_tags", "level": "read", "tags": ["standard@1"]},
            {"name": "ok", "level": "read", "tags": {"standard": 1}},
        )
        surface = resolve_tool_surface(card(tier="tier3"), "full", tools)
        self.assertEqual(surface.tool_names, ("ok",))

    def test_duplicate_names_keep_first_visible_record(self):
        tools = (
            {"name": "dup", "level": "full", "tags": {"standard": 1}},
            {"name": "dup", "level": "read", "tags": {"standard": 1}},
            {"name": "same", "level": "read", "tags": {"standard": 1}},
            {"name": "same", "level": "read", "tags": {"standard": 2}},
        )
        surface = resolve_tool_surface(card(tier="tier1"), "read", tools)
        self.assertEqual(surface.tool_names, ("dup", "same"))


if __name__ == "__main__":
    unittest.main()
