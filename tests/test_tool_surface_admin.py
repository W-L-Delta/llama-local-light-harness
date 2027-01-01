# -*- coding: utf-8 -*-
"""五维工具面的保存接口、预览接口与控制台 UI 静态守卫。"""
import sys
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
import models  # noqa: E402
import tool_surface_admin as admin  # noqa: E402
from api import post_models  # noqa: E402


class ApplySurfaceFieldsTest(unittest.TestCase):
    def test_valid_fields_are_written(self):
        update = {}
        ok = admin.apply_surface_fields({
            "tools_source": "TLH", "tools_mode": "code",
            "tools_mcp": "mcp_a, mcp_b, mcp_a",
        }, update)
        self.assertTrue(ok)
        self.assertEqual(update, {
            "tools_source": "tlh",
            "tools_mode": "code",
            "tools_mcp": "mcp_a,mcp_b",
        })

    def test_empty_mcp_clears_list(self):
        update = {}
        self.assertTrue(admin.apply_surface_fields({"tools_mcp": ""}, update))
        self.assertEqual(update["tools_mcp"], "")

    def test_invalid_source_rejected(self):
        update = {}
        with self.assertRaises(ValueError):
            admin.apply_surface_fields({"tools_source": "pi"}, update)
        self.assertEqual(update, {})

    def test_invalid_mode_rejected(self):
        update = {}
        with self.assertRaises(ValueError):
            admin.apply_surface_fields({"tools_mode": "research"}, update)
        self.assertEqual(update, {})

    def test_custom_tier_rejected_for_builtin_mode(self):
        update = {}
        with self.assertRaises(ValueError):
            admin.apply_surface_fields({"tools_mode": "standard",
                                        "tools_tier": "custom"}, update)
        self.assertEqual(update, {})

    def test_mcp_name_limits(self):
        update = {}
        with self.assertRaises(ValueError):
            admin.apply_surface_fields({"tools_mcp": ",".join(
                "t%d" % i for i in range(admin.MAX_MCP_TOOLS + 1))}, update)
        with self.assertRaises(ValueError):
            admin.apply_surface_fields({"tools_mcp": "x" * (admin.MAX_NAME_CHARS + 1)},
                update)

    def test_budget_override_fields(self):
        update = {}
        self.assertTrue(admin.apply_surface_fields(
            {"max_active_ms": 1234, "max_total_tokens": "5000"}, update))
        self.assertEqual(update, {"max_active_ms": "1234",
                                  "max_total_tokens": "5000"})
        for bad in ({"max_active_ms": -1}, {"max_active_ms": True},
                    {"max_total_tokens": "abc"}, {"max_total_tokens": 10**10}):
            with self.subTest(bad=bad):
                u = {}
                with self.assertRaises(ValueError):
                    admin.apply_surface_fields(bad, u)
                self.assertEqual(u, {})


class SetTrustSurfaceTest(unittest.TestCase):
    def _values(self):
        return {"model": {"model": "m.gguf"}, "gpu": {}, "models": {"active": "base"}}

    def _call(self, payload):
        values = self._values()
        with mock.patch.object(ctl, "parse_conf", return_value=values), \
             mock.patch.object(ctl, "all_roles", return_value=["base"]), \
             mock.patch.object(ctl, "backup_conf"), \
             mock.patch.object(ctl, "update_conf") as upd, \
             mock.patch.object(ctl, "trust_policy", return_value={}), \
             mock.patch.object(ctl, "log"):
            res = ctl.set_trust(payload)
        return res, upd

    def test_saves_all_five_dimension_fields(self):
        res, upd = self._call({
            "model": "base", "tools_source": "tlh", "tools_mode": "code",
            "tools_tier": "tier2", "tools_level": "read",
            "tools_custom": ["read_file", "bogus", "read_file"],
            "tools_mcp": "mcp_a, mcp_b",
        })
        self.assertTrue(res["ok"])
        self.assertEqual(upd.call_args[0][0], {"gpu": {
            "tools_source": "tlh",
            "tools_mode": "code",
            "tools_mcp": "mcp_a,mcp_b",
            "tools_tier": "tier2",
            "tools_level": "read",
            "tools_custom": "read_file",
        }})

    def test_surface_only_payload_is_accepted(self):
        res, upd = self._call({"model": "base", "tools_source": "tlh"})
        self.assertTrue(res["ok"])
        self.assertEqual(upd.call_args[0][0], {"gpu": {"tools_source": "tlh"}})

    def test_invalid_surface_values_do_not_write(self):
        for payload in (
            {"tools_source": "pi"},
            {"tools_mode": "research"},
            {"tools_mode": "standard", "tools_tier": "custom"},
            {"tools_mcp": "x" * (admin.MAX_NAME_CHARS + 1)},
        ):
            with self.subTest(payload=payload):
                with mock.patch.object(ctl, "parse_conf", return_value=self._values()), \
                     mock.patch.object(ctl, "all_roles", return_value=["base"]), \
                     mock.patch.object(ctl, "backup_conf"), \
                     mock.patch.object(ctl, "update_conf") as upd:
                    with self.assertRaises(ValueError):
                        ctl.set_trust(dict({"model": "base"}, **payload))
                    upd.assert_not_called()


class PreviewSurfaceTest(unittest.TestCase):
    def _preview(self, models, payload):
        with mock.patch.object(admin, "parse_conf", return_value={}), \
             mock.patch.object(admin, "all_roles", return_value={"base": {}}), \
             mock.patch.object(admin, "build_models", return_value=models):
            return admin.preview_tool_surface(dict({"model": "base"}, **payload))

    def test_new_card_permission_gate(self):
        card = {"tool_dims": {"source": "tlh", "mode": "code", "tier": "tier1",
                              "trust": "t2", "permission": "full",
                              "custom_tools": [], "mcp_tools": []}}
        j = self._preview({"base": card}, {"tools_level": "read"})
        self.assertFalse(j["legacy"])
        self.assertEqual(j["tool_names"], [
            "list_dir", "read_file", "ask_user", "list_checkpoints",
            "recall_context"])
        self.assertEqual(j["tool_dims"]["permission"], "read")

    def test_legacy_card_mirror(self):
        card = {"tools_allowed": ["read_file"], "tools_level": "read",
                "tools_tier": "tier2", "trust": "standard"}
        j = self._preview({"base": card}, {})
        self.assertTrue(j["legacy"])
        self.assertEqual(j["tool_dims"]["mode"], "custom")
        self.assertEqual(j["tool_names"], ["read_file", "recall_context"])

    def test_legacy_card_converted_preview(self):
        card = {"tools_allowed": ["read_file"], "tools_level": "read",
                "tools_tier": "tier2", "trust": "standard"}
        j = self._preview({"base": card}, {
            "tools_source": "tlh", "tools_mode": "standard",
            "tools_tier": "tier1", "tools_level": "write",
            "tools_custom": [], "tools_mcp": "",
        })
        self.assertTrue(j["legacy"])
        self.assertEqual(j["tool_names"], [
            "list_dir", "read_file", "write_file", "web_search", "web_fetch",
            "view_image", "get_time", "ask_user", "recall_context"])

    def test_mcp_preview_is_empty_without_catalog(self):
        card = {"tool_dims": {"source": "mcp", "mode": "standard",
                              "tier": "tier3", "trust": "t2",
                              "permission": "full", "custom_tools": [],
                              "mcp_tools": []}}
        j = self._preview({"base": card}, {"tools_mcp": "mcp_a"})
        self.assertFalse(j["legacy"])
        self.assertEqual(j["tool_dims"]["mcp_tools"], ["mcp_a"])
        self.assertEqual(j["tool_names"], [])

    def test_invalid_dims_and_unknown_model(self):
        card = {"tool_dims": {"source": "pi", "mode": "standard",
                              "tier": "tier1", "trust": "t2",
                              "permission": "read"}}
        with self.assertRaises(ValueError):
            self._preview({"base": card}, {})
        with mock.patch.object(admin, "parse_conf", return_value={}), \
             mock.patch.object(admin, "all_roles", return_value={"base": {}}):
            with self.assertRaises(ValueError):
                admin.preview_tool_surface({"model": "ghost"})


class SurfaceUiStaticTest(unittest.TestCase):
    def setUp(self):
        self.ui = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
        self.js = (ROOT / "panel" / "assets" / "ui" / "tool-surface.js").read_text(encoding="utf-8")
        self.trust = (ROOT / "panel" / "assets" / "ui" / "trust.js").read_text(encoding="utf-8")

    def test_ui_has_surface_panel_and_script_order(self):
        for ident in ("toolSurfaceBox", "legacyTierBox", "tsSource", "tsMode",
                      "tsTier", "tsCustomTools", "tsMcpTools", "tsPreview",
                      "tsSave", "tsLegacyNote", "tsTrustInfo"):
            self.assertIn('id="%s"' % ident, self.ui)
        self.assertIn('/ui-assets/ui/tool-surface.js', self.ui)
        self.assertLess(self.ui.index('/ui-assets/ui/tool-surface.js'),
                        self.ui.index('/ui-assets/ui/trust.js'))
        self.assertIn("renderToolSurface(m)", self.trust)

    def test_js_wires_preview_and_save(self):
        for needle in ("/api/trust/preview", "/api/trust", "tools_source",
                       "tools_mode", "tools_tier", "tools_level",
                       "tools_custom", "tools_mcp", "renderToolSurface"):
            self.assertIn(needle, self.js)
        self.assertIn("旧卡保存后会切换为新五维字段", self.js)

    def test_i18n_entries_exist(self):
        en = (ROOT / "panel" / "assets" / "ui" / "i18n-en-console.js").read_text(encoding="utf-8")
        for key in ("五维工具面", "保存五维设置", "将解析为 {n} 个工具：{names}",
                    "五维工具设置已保存", "T1 谨慎", "T4 充裕"):
            self.assertIn('"%s"' % key, en)
        self.assertIn("tsMaxActiveMs", self.ui)
        self.assertIn("tsMaxTotalTokens", self.ui)
        self.assertIn("max_active_ms: d.max_active_ms", self.js)
        self.assertIn("max_total_tokens: d.max_total_tokens", self.js)

    def test_preview_route_registered(self):
        from api import post_sys
        self.assertIn("/api/trust/preview", post_sys.ROUTES)


class _H:
    def _error(self, msg, code=400):
        return "error", msg, code

    def _json(self, body, code=200):
        return "json", body, code


class NewCardSurfaceApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="new-card-surface-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "Qwen-10B-Q4_K_M.gguf"
        self.model.write_bytes(b"x")
        self.updates = []
        self.logs = []
        self.h = _H()

    def _A(self):
        updates, logs, tmp = self.updates, self.logs, self.tmp

        class A:
            ROLE_KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
            RESERVED_SECTIONS = set()
            TRUST_LEVELS = ("conservative", "standard", "lenient", "custom")
            TRUST_ASK_MODES = ("always", "kind", "risk", "never")
            os = os
            ROOT = tmp
            as_int = staticmethod(models.as_int)
            parse_conf = staticmethod(lambda: {})
            all_roles = staticmethod(lambda values: {"base": {}})
            resolve_path = staticmethod(lambda rel: Path(rel))
            split_of = staticmethod(models.split_of)
            trust_from_file = staticmethod(
                lambda rel: {"level": "standard", "tools_tier": "tier2"})
            backup_conf = staticmethod(lambda: None)
            update_conf = staticmethod(lambda upd: updates.append(upd))
            log = staticmethod(lambda msg: logs.append(msg))
            gguf_meta = staticmethod(lambda path: {})

        return A

    def _post(self, payload):
        return post_models.post_7_models_new(self.h, "/api/models/new", payload, self._A())

    def test_new_card_saves_five_dimension_fields(self):
        out = self._post({
            "key": "qwen4", "label": "Qwen4", "file": str(self.model),
            "tools_source": "tlh", "tools_mode": "code", "tools_tier": "tier2",
            "tools_level": "read", "tools_custom": ["read_file", "bogus"],
            "tools_mcp": "mcp_a, mcp_b",
        })
        self.assertEqual(out[0], "json", out)
        card = self.updates[-1]["qwen4"]
        self.assertEqual(card["tools_source"], "tlh")
        self.assertEqual(card["tools_mode"], "code")
        self.assertEqual(card["tools_tier"], "tier2")
        self.assertEqual(card["tools_level"], "read")
        self.assertEqual(card["tools_custom"], "read_file")
        self.assertEqual(card["tools_mcp"], "mcp_a,mcp_b")

    def test_new_card_defaults_source_tlh_permission_off(self):
        out = self._post({
            "key": "qwen4", "file": str(self.model),
            "tools_mode": "standard", "tools_tier": "tier1",
        })
        self.assertEqual(out[0], "json", out)
        card = self.updates[-1]["qwen4"]
        self.assertEqual(card["tools_source"], "tlh")
        self.assertEqual(card["tools_mode"], "standard")
        self.assertEqual(card["tools_tier"], "tier1")
        self.assertEqual(card["tools_level"], "off")

    def test_new_card_custom_mode_keeps_known_tools(self):
        out = self._post({
            "key": "qwen4", "file": str(self.model),
            "tools_source": "tlh", "tools_mode": "custom", "tools_tier": "tier1",
            "tools_level": "write", "tools_custom": ["todo_write", "bogus", "read_file"],
        })
        self.assertEqual(out[0], "json", out)
        card = self.updates[-1]["qwen4"]
        self.assertEqual(card["tools_mode"], "custom")
        self.assertEqual(card["tools_custom"], "read_file,todo_write")
        self.assertEqual(card["tools_level"], "write")

    def test_new_card_rejects_invalid_surface_fields(self):
        bad_payloads = (
            {"tools_source": "pi"},
            {"tools_mode": "research"},
            {"tools_mode": "standard", "tools_tier": "custom"},
            {"tools_mode": "standard", "tools_level": "root"},
            {"tools_mode": "standard", "tools_mcp": "x" * 200},
        )
        for extra in bad_payloads:
            with self.subTest(extra=extra):
                out = self._post(dict({
                    "key": "qwen4", "file": str(self.model),
                }, **extra))
                self.assertEqual(out[0], "error", out)
                self.assertEqual(self.updates, [])

    def test_old_payload_stays_legacy(self):
        out = self._post({
            "key": "qwen4", "file": str(self.model),
            "tools_tier": "custom", "tools_custom": ["read_file"],
        })
        self.assertEqual(out[0], "json", out)
        card = self.updates[-1]["qwen4"]
        self.assertEqual(card["tools_tier"], "custom")
        self.assertEqual(card["tools_custom"], "read_file")
        self.assertNotIn("tools_source", card)
        self.assertNotIn("tools_mode", card)
        self.assertNotIn("tools_level", card)

    def test_new_card_modal_ui_wiring(self):
        render = (ROOT / "panel" / "assets" / "ui" / "render-card.js").read_text(encoding="utf-8")
        trust_new = (ROOT / "panel" / "assets" / "ui" / "render-card-trust.js").read_text(encoding="utf-8")
        js = (ROOT / "panel" / "assets" / "ui" / "tool-surface.js").read_text(encoding="utf-8")
        for needle in ("initNewCardSurface(mask, trustCtl)", "surfaceCtl.source()",
                       "surfaceCtl.mode()", "surfaceCtl.tier()",
                       "surfaceCtl.permission()", "surfaceCtl.customTools()",
                       "surfaceCtl.mcpTools()"):
            self.assertIn(needle, render)
        self.assertIn('id="nmSurfaceBox"', render)
        self.assertIn("applyNewCardTierSuggestion(autoTier)", trust_new)
        for ident in ("nmSurfaceBox", "nmTsSource", "nmTsMode", "nmTsTier",
                      "nmTsLevel", "nmTsCustomTools", "nmTsMcpTools"):
            self.assertIn(ident, js)


if __name__ == "__main__":
    unittest.main()
