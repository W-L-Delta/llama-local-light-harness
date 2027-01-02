# -*- coding: utf-8 -*-
"""五维工具面的卡片适配与目录元数据测试（第二批接线）。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import modelcards_build  # noqa: E402
import tools  # noqa: E402
import tools_catalog  # noqa: E402
from agent import view as vw  # noqa: E402
from core import tool_card, tool_surface  # noqa: E402


def _old_allowed(catalog, effective_perm, card):
    """旧视图 _allowed_tools 的逐行等价参考实现，只用于兼容性对照。"""
    limit = tool_surface.PERM_RANK.get(effective_perm, 0)
    has_filter = "tools_allowed" in card
    allowed = set(card.get("tools_allowed") or [])
    out, meta = [], []
    for tool in catalog:
        name = str(tool.get("name") or "")
        if not name or tool_surface.PERM_RANK.get(str(tool.get("level") or ""), 0) > limit:
            continue
        if tool.get("meta"):
            if name not in meta:
                meta.append(name)
            continue
        if has_filter and name not in allowed:
            continue
        out.append(name)
    out.extend(name for name in meta if name not in out)
    return out


class LegacyAdapterTest(unittest.TestCase):
    def setUp(self):
        self.catalog = tools_catalog.surface_records()

    def test_legacy_card_maps_to_tlh_custom(self):
        dims = tool_card.card_dimensions(
            {"tools_tier": "custom", "tools_allowed": ["read_file"],
             "trust": "lenient"}, self.catalog, permission="write")
        self.assertEqual(dims["source"], "tlh")
        self.assertEqual(dims["mode"], "custom")
        self.assertEqual(dims["trust"], "t3")
        self.assertEqual(dims["permission"], "write")
        self.assertEqual(dims["custom_tools"], ["read_file"])

    def test_legacy_trust_mapping(self):
        for old, want in (("conservative", "t1"), ("standard", "t2"),
                          ("lenient", "t3"), ("custom", "custom"),
                          ("", "t2"), ("bogus", "t2")):
            with self.subTest(old=old):
                self.assertEqual(tool_card.legacy_trust_id(old), want)

    def test_legacy_surface_matches_old_algorithm(self):
        cards = [
            {"tools_allowed": ["read_file", "write_file", "run_command"]},
            {"tools_allowed": []},
            {"tools_allowed": ["list_dir", "todo_write", "grep"]},
            {},
        ]
        for card in cards:
            for card_perm in ("off", "read", "write", "full"):
                for session_perm in ("off", "read", "write", "full"):
                    effective = min(card_perm, session_perm,
                                    key=lambda p: tool_surface.PERM_RANK[p])
                    with self.subTest(card=card, card_perm=card_perm,
                                      session_perm=session_perm):
                        surface = tool_card.resolve_card_surface(
                            card, self.catalog, session_perm, permission=card_perm)
                        self.assertEqual(list(surface.tool_names),
                                         _old_allowed(self.catalog, effective, card))

    def test_legacy_grep_only_via_custom_selection(self):
        surface = tool_card.resolve_card_surface(
            {"tools_allowed": ["grep"]}, self.catalog, "read", permission="read")
        # 旧 grep 已从目录移除：旧卡里残留的 grep 勾选不再形成工具面（也不会下发给模型）；
        # 需要搜索时用新的 search_text（旧名调用仍由 tools.run / ctl 的兼容别名兜底）。
        self.assertEqual(surface.tool_names, ("recall_context",))
        self.assertNotIn("grep", {t["name"] for t in self.catalog})
        self.assertEqual(
            tool_card.resolve_card_surface(
                {"tools_allowed": ["search_text"]}, self.catalog, "read",
                permission="read").tool_names,
            ("search_text", "recall_context"))

    def test_legacy_view_wrapper_still_matches(self):
        cat = tools.catalog("read")
        card = {"tools_allowed": ["read_file", "write_file"]}
        self.assertEqual(vw._allowed_tools(cat, "write", card),
                         ["read_file", "write_file", "recall_context"])


class CatalogTagsTest(unittest.TestCase):
    def test_tags_cover_current_catalog_except_known_legacy_only(self):
        names = {t["name"] for t in tools.TOOLS}
        meta = set(tools_catalog.META_TOOLS)
        tagged = set(tools_catalog.TOOL_TAGS)
        self.assertTrue(tagged <= names)
        self.assertEqual(names - meta - tagged, set())
        for name, tags in tools_catalog.TOOL_TAGS.items():
            for mode, tier in tags.items():
                self.assertIn(mode, tool_surface.BUILTIN_MODES, name)
                self.assertIn(tier, (1, 2, 3), name)

    def test_catalog_exposes_source_and_tags(self):
        by_name = {t["name"]: t for t in tools.catalog("full")}
        self.assertEqual(by_name["list_dir"]["source"], "tlh")
        self.assertEqual(by_name["list_dir"]["tags"]["standard"], 1)
        self.assertEqual(by_name["recall_context"]["tags"], {})

    def test_expected_mode_surfaces_from_existing_tools(self):
        records = tools_catalog.surface_records()
        expected_standard = (
            "list_dir", "read_file", "glob", "write_file", "apply_patch",
            "todo_write", "edit_file", "delete_file", "web_search",
            "web_fetch", "run_command", "view_image", "move_file",
            "run_python", "system_info", "get_time", "ask_user",
            "http_request", "download_file", "list_checkpoints", "undo",
            "diff_view", "notify", "schedule", "copy_file", "archive",
            "http_local", "screenshot", "capture_window", "capture_desktop",
            "clipboard", "search_text", "read_document", "recall_context",
        )
        expected_code = (
            "list_dir", "read_file", "glob", "write_file", "apply_patch",
            "todo_write", "edit_file", "delete_file", "web_search",
            "web_fetch", "run_command", "run_in_background", "read_output",
            "stop_background", "list_jobs", "view_image", "move_file",
            "run_python", "ask_user", "http_request", "list_checkpoints",
            "undo", "run_tests", "diff_view", "env_info", "watch",
            "template", "copy_file", "archive", "http_local", "screenshot",
            "capture_window", "git_inspect", "git_commit", "git_branch",
            "git_clone", "search_text", "recall_context",
        )
        expected_office = (
            "list_dir", "read_file", "glob", "write_file", "edit_file",
            "delete_file", "web_search", "web_fetch", "view_image",
            "move_file", "ask_user", "list_checkpoints", "undo",
            "diff_view", "copy_file", "archive", "http_local", "screenshot",
            "search_text", "read_document", "create_docx", "create_xlsx",
            "create_pptx", "edit_docx", "edit_xlsx", "edit_pptx",
            "export_pdf", "pdf_pages", "diff_document", "recall_context",
        )
        for mode, want in (("standard", expected_standard),
                           ("code", expected_code),
                           ("office", expected_office)):
            with self.subTest(mode=mode):
                surface = tool_surface.resolve_tool_surface(
                    {"source": "tlh", "mode": mode, "tier": "tier3",
                     "trust": "t2", "permission": "full"},
                    "full", records)
                self.assertEqual(surface.tool_names, want)


class NewCardBootstrapTest(unittest.TestCase):
    def test_card_rounds_and_trust_recommended_from_e(self):
        weights = int(30 * 0.58e9)
        f = modelcards_build._tools_tier_fields(
            {"gpu": {}}, "gpu", {"has_tools": True}, weights, "M-Q4_K_M.gguf")
        self.assertEqual(f["trust"], "t3")
        self.assertEqual(f["max_rounds"], 50)
        self.assertEqual(f["trust_suggested"], "t3")
        f = modelcards_build._tools_tier_fields(
            {"gpu": {"trust": "t4", "max_rounds": "77"}}, "gpu",
            {"has_tools": True}, weights, "M-Q4_K_M.gguf")
        self.assertEqual(f["trust"], "t4")
        self.assertEqual(f["max_rounds"], 77)
        self.assertEqual(f["max_rounds_suggested"], 50, "手动信任档不改变轮次推荐")

    def test_new_code_card_fields(self):
        values = {"gpu": {"tools_source": "tlh", "tools_mode": "code",
                          "tools_tier": "tier1", "tools_level": "full",
                          "trust": "standard"}}
        f = modelcards_build._tools_tier_fields(
            values, "gpu", {"experts": 0}, 5800000000, "Qwen-10B-Q4_K_M.gguf")
        self.assertEqual(f["tool_dims"]["source"], "tlh")
        self.assertEqual(f["tool_dims"]["mode"], "code")
        self.assertEqual(f["tool_dims"]["tier"], "tier1")
        self.assertEqual(f["tool_dims"]["trust"], "t2")
        self.assertEqual(f["tool_dims"]["permission"], "full")
        self.assertEqual(f["tools_allowed"], [
            "list_dir", "read_file", "write_file", "edit_file", "run_command",
            "ask_user", "list_checkpoints", "undo"])

    def test_new_card_permission_defaults_off_not_global_level(self):
        values = {"tools": {"level": "full"},
                  "gpu": {"tools_mode": "standard", "tools_tier": "tier1"}}
        f = modelcards_build._tools_tier_fields(
            values, "gpu", {"experts": 0}, 5800000000, "Qwen-10B-Q4_K_M.gguf")
        self.assertEqual(f["tool_dims"]["permission"], "off")
        self.assertEqual(f["tools_allowed"], [])
        policy = modelcards_build._policy_fields(values, "base", "gpu", False)
        self.assertEqual(policy["tools_level"], "off")

    def test_new_custom_card_ignores_tier_and_filters_unknown(self):
        values = {"gpu": {"tools_mode": "custom", "tools_tier": "tier1",
                          "tools_level": "read",
                          "tools_custom": "write_file, todo_write, bogus, recall_context"}}
        f = modelcards_build._tools_tier_fields(
            values, "gpu", {"experts": 0}, 5800000000, "Qwen-10B-Q4_K_M.gguf")
        self.assertEqual(f["tool_dims"]["mode"], "custom")
        self.assertEqual(f["tool_dims"]["custom_tools"],
                         ["write_file", "todo_write"])
        self.assertEqual(f["tools_allowed"], ["todo_write"])

    def test_new_mcp_card_keeps_selection_and_is_empty_without_mcp_catalog(self):
        values = {"gpu": {"tools_source": "mcp", "tools_level": "full",
                          "tools_mcp": "mcp_a, mcp_b, mcp_a"}}
        f = modelcards_build._tools_tier_fields(
            values, "gpu", {"experts": 0}, 5800000000, "Qwen-10B-Q4_K_M.gguf")
        self.assertEqual(f["tool_dims"]["source"], "mcp")
        self.assertEqual(f["tool_dims"]["mcp_tools"], ["mcp_a", "mcp_b"])
        self.assertEqual(f["tools_allowed"], [])

    def test_legacy_fields_do_not_gain_tool_dims(self):
        values = {"gpu": {"tools_tier": "tier2"}}
        f = modelcards_build._tools_tier_fields(
            values, "gpu", {"experts": 0}, 5800000000, "Qwen-10B-Q4_K_M.gguf")
        self.assertNotIn("tool_dims", f)
        self.assertEqual(f["tools_tier"], "tier2")


class ViewNewCardTest(unittest.TestCase):
    def _resolve(self, card, session_perm="full", tools_level="read"):
        index = {"workspaces": [{"folder": "D:/ws", "convs": [
            {"id": "c1", "perm": session_perm, "model": "qwen"}]}]}
        tool_state = {"level": tools_level, "workspace": "D:/ws",
                      "workspace_note": "", "max_rounds": 8,
                      "tools": tools.catalog("full")}
        models = {"base": dict({"alias": "qwen", "max_tokens": 4096}, **card)}
        return vw.resolve("c1", index=index, tools=tool_state, models=models,
                          active="base")

    def test_view_uses_new_dims(self):
        card = {"tools_level": "read", "tool_dims": {
            "source": "tlh", "mode": "standard", "tier": "tier1",
            "trust": "t2", "permission": "read"}}
        view = self._resolve(card)
        self.assertEqual(view.tool_names, (
            "list_dir", "read_file", "web_search", "web_fetch", "view_image",
            "get_time", "ask_user", "recall_context"))
        self.assertEqual(view.effective_perm, "read")

    def test_view_permission_override_blocks_dim_drift(self):
        card = {"tools_level": "read", "tool_dims": {
            "source": "tlh", "mode": "code", "tier": "tier1",
            "trust": "t2", "permission": "full"}}
        view = self._resolve(card)
        self.assertEqual(view.effective_perm, "read")
        self.assertNotIn("run_command", view.tool_names)
        self.assertNotIn("write_file", view.tool_names)

    def test_view_rejects_invalid_dims(self):
        card = {"tools_level": "read", "tool_dims": {
            "source": "pi", "mode": "standard", "tier": "tier1",
            "trust": "t2", "permission": "read"}}
        with self.assertRaises(vw.ViewError):
            self._resolve(card)

    def test_view_legacy_still_works(self):
        card = {"tools_level": "read", "tools_allowed": ["read_file"]}
        view = self._resolve(card)
        self.assertEqual(view.tool_names, ("read_file", "recall_context"))


if __name__ == "__main__":
    unittest.main()
