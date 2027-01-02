# -*- coding: utf-8 -*-
"""配置迁移 P1：预检差异、旧工具引用、稳定来源 ID、密钥引用与失败路径。"""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import config  # noqa: E402
from api.post_sys import post_17c_config_migrate  # noqa: E402
from core import config_migration as cm  # noqa: E402
from core import config_schema as cs  # noqa: E402
from core.secrets_store import SecretStore  # noqa: E402
from tools_catalog import surface_records  # noqa: E402


class _Handler:
    def __init__(self):
        self.calls = []

    def _json(self, body, status=200):
        self.calls.append(("json", body, status))
        return body, status

    def _error(self, message, status=400):
        self.calls.append(("error", message, status))
        return {"error": message}, status


def _records(*extra):
    return list(surface_records()) + [dict(item) for item in extra]


class _A:
    def __init__(self, values, *, backup=None, update=None):
        self.values = values
        self.events = []
        self._backup = backup
        self._update = update

    def parse_conf(self):
        return self.values

    def all_roles(self, values):
        return {role: {"section": ("gpu" if role == "base" else role)}
                for role in values if isinstance(values.get(role), dict)}

    def backup_conf(self):
        self.events.append("backup")
        if self._backup is not None:
            return self._backup(self)
        return None

    def update_conf(self, updates):
        self.events.append("update")
        if self._update is not None:
            return self._update(self, updates)
        for section, items in updates.items():
            self.values.setdefault(section, {}).update(items)


def _preflight(values, roles=None, *, records=None, suggested=None):
    roles = roles or [role for role in values if isinstance(values.get(role), dict)]
    return cm.preflight(
        values, roles, suggested_tiers=suggested or {},
        records=_records() if records is None else records,
        external_known=True)


class PreflightCase(unittest.TestCase):
    def test_cards_diff_schema_edges_and_dry_run_does_not_mutate(self):
        values = {
            "gpu": {"schema_version": "0", "trust": "standard", "trust_ask": "risk"},
            "qwen": {"schema_version": "9", "trust": "standard"},
            "bad": "not-a-mapping",
            "future": {"schema_version": "future"},
        }
        before = copy.deepcopy(values)
        pre = _preflight(values, ["base", "qwen", "bad", "future"])
        self.assertEqual(values, before)
        self.assertIn("gpu", pre["plan"])
        self.assertNotIn("qwen", pre["plan"])
        self.assertNotIn("bad", pre["plan"])
        self.assertIn("future", pre["plan"])
        cards = {card["role"]: card for card in pre["cards"]}
        base = cards["base"]
        self.assertEqual((base["oldSchemaVersion"], base["newSchemaVersion"]), (1, 2))
        self.assertTrue(base["schemaChanged"])
        self.assertEqual(base["schemaVersionRaw"], "0")
        self.assertFalse(base["schemaVersionValid"])
        fields = {item["key"]: item for item in base["fields"]}
        self.assertEqual(fields["schema_version"], {"key": "schema_version",
                                                    "old": "0", "new": "2"})
        self.assertEqual(fields["trust"], {"key": "trust", "old": "standard",
                                           "new": "t2"})
        self.assertEqual(fields["trust_ask"], {"key": "trust_ask", "old": "risk",
                                               "new": ""})
        for item in base["fields"]:
            self.assertIsInstance(item["old"], str)
            self.assertIsInstance(item["new"], str)
        qwen = cards["qwen"]
        self.assertEqual((qwen["oldSchemaVersion"], qwen["newSchemaVersion"]), (9, 9))
        self.assertFalse(qwen["schemaCompatible"])
        self.assertEqual(qwen["fields"], [])
        self.assertTrue(any("高于支持" in text for text in qwen["warnings"]))
        self.assertTrue(any("不是映射" in text for text in cards["bad"]["warnings"]))
        self.assertEqual(cards["bad"]["fields"], [])
        self.assertTrue(all(isinstance(text, str) for text in pre["warnings"]))
        self.assertTrue(any("schema_version" in text for text in pre["warnings"]))
        # 未来版本不因旧 trust 被半迁移
        self.assertEqual(pre["plan"]["gpu"]["trust"], "t2")
        self.assertNotIn("qwen", pre["plan"])

    def test_bad_types_do_not_raise_or_crash_read_probe(self):
        for raw in ({"a": 1}, ["2"], True, "0", "-1", "0x2"):
            values = {"gpu": {"schema_version": raw, "trust": "standard"}}
            self.assertEqual(cs.card_schema_version(values, "base"), 1)
            plan = cs.plan_card_migrations(values, ["base"])
            self.assertEqual(plan["gpu"]["schema_version"], "2")
            pre = _preflight(values, ["base"])
            self.assertTrue(any("schema_version" in w for w in pre["warnings"]))
        self.assertEqual(cs.card_schema_version({"gpu": "oops"}, "base"), 1)
        self.assertEqual(cs.card_schema_record({"gpu": "oops"}, "base")["needsMigration"],
                         True)
        self.assertEqual(config.cfg_get({"gpu": "oops"}, "gpu", "trust", "fallback"),
                         "fallback")

    def test_legacy_tool_refs_alias_surface_and_stable_ids(self):
        values = {
            "gpu": {
                "trust": "custom", "trust_base": "lenient",
                "trust_overrides": '{"grep": 5, "search_text": 20, "search_codebase": 9}',
                "limit_grep": "3",
                "tools_tier": "custom", "tools_level": "full",
                "tools_custom": "grep,search_codebase,read_file,custom_keep,deleted_tool",
                "tools_mcp": "mcp__srv__t",
            },
        }
        records = _records({"name": "custom_keep", "source": "tlh", "level": "full",
                            "origin": "user"},
                           {"name": "mcp__srv__t", "source": "mcp", "level": "read"})
        pre = _preflight(values, ["base"], records=records)
        plan = pre["plan"]["gpu"]
        self.assertNotIn("grep", plan["tools_custom"])
        self.assertNotIn("search_codebase", plan["tools_custom"])
        self.assertIn("search_text", plan["tools_custom"])
        self.assertEqual(plan["tools_source"], "tlh")
        self.assertEqual(plan["tools_mode"], "custom")
        overrides = json.loads(plan["trust_overrides"])
        # 显式的新名 search_text=20 优先于旧别名值（冲突有 warning）
        self.assertEqual(overrides["search_text"], 20)
        self.assertNotIn("grep", overrides)
        tools = pre["cards"][0]["tools"]
        self.assertTrue(tools["surface"]["known"])
        self.assertTrue(tools["surface"]["changed"])
        self.assertIn("search_text", tools["surface"]["added"])
        self.assertNotIn("search_text", tools["surface"]["before"])
        self.assertIn("search_text", tools["surface"]["after"])
        self.assertEqual(tools["custom"]["preserved"], ["custom_keep"])
        self.assertEqual(tools["custom"]["removed"], [])
        self.assertEqual(tools["mcp"]["preserved"], ["mcp__srv__t"])
        self.assertEqual(tools["mcp"]["removed"], [])
        self.assertIn("deleted_tool", tools["custom"]["ids"] +
                      [ref["old"] for ref in tools["unresolved"]])
        self.assertTrue(any("deleted_tool" in w for w in tools["warnings"]))
        self.assertTrue(any("冲突" in w for w in tools["warnings"]))
        self.assertTrue(any("limit_grep" in w for w in tools["warnings"]))
        self.assertEqual(tools["injectedExternal"], [])
        self.assertEqual(pre["tools"]["byRole"]["base"]["references"],
                         tools["references"])
        self.assertFalse(any(ref["old"] == "grep" and ref["new"] != "search_text"
                             for ref in tools["references"]))

    def test_custom_and_mcp_never_injected_into_standard_face(self):
        values = {
            "gpu": {
                "schema_version": "2", "trust": "t2", "tools_source": "tlh",
                "tools_mode": "standard", "tools_tier": "tier2",
                "tools_level": "full", "tools_custom": "custom_keep",
                "tools_mcp": "mcp__srv__t",
            },
            "qwen": {
                "trust": "standard", "tools_tier": "custom", "tools_level": "full",
                "tools_custom": "custom_keep,grep,mcp__srv__t",
            },
        }
        records = _records({"name": "custom_keep", "source": "tlh", "level": "full",
                            "origin": "user"},
                           {"name": "mcp__srv__t", "source": "mcp", "level": "read"})
        pre = _preflight(values, ["base", "qwen"], records=records)
        cards = {card["role"]: card for card in pre["cards"]}
        standard = cards["base"]["tools"]
        self.assertNotIn("custom_keep", standard["surface"]["after"])
        self.assertNotIn("mcp__srv__t", standard["surface"]["after"])
        self.assertEqual(standard["injectedExternal"], [])
        self.assertEqual(standard["custom"]["preserved"], ["custom_keep"])
        self.assertEqual(standard["mcp"]["preserved"], ["mcp__srv__t"])
        converted = cards["qwen"]["tools"]
        self.assertTrue(converted["converted"])
        self.assertEqual(converted["custom"]["preserved"], ["custom_keep"])
        self.assertEqual(converted["mcp"]["preserved"], ["mcp__srv__t"])
        self.assertNotIn("mcp__srv__t", pre["plan"]["qwen"]["tools_custom"])
        self.assertEqual(pre["plan"]["qwen"]["tools_mode"], "custom")
        self.assertEqual(converted["injectedExternal"], [])
        agg = pre["tools"]
        self.assertEqual(agg["custom"]["preserved"], ["custom_keep"])
        self.assertEqual(agg["mcp"]["preserved"], ["mcp__srv__t"])
        self.assertEqual(agg["injectedExternal"], [])
        self.assertFalse(any("custom_keep" in name or "mcp__" in name
                             for name in standard["surface"]["after"]))

    def test_legacy_tier_conversion_keeps_visible_surface(self):
        values = {"gpu": {"trust": "standard", "tools_tier": "tier2",
                          "tools_level": "full"}}
        pre = _preflight(values, ["base"], suggested={"base": "tier2"})
        plan = pre["plan"]["gpu"]
        self.assertEqual(plan["tools_source"], "tlh")
        self.assertEqual(plan["tools_mode"], "custom")
        # 旧 tools_level 已经有效时无需改写（读侧新卡同样读 full）
        self.assertNotIn("tools_level", plan)
        tools = pre["cards"][0]["tools"]
        self.assertFalse(tools["surface"]["changed"])
        self.assertEqual(tools["surface"]["before"], tools["surface"]["after"])
        self.assertIn("search_text", plan["tools_custom"])
        self.assertTrue(pre["cards"][0]["tools"]["converted"])
        self.assertEqual(pre["tools"]["references"], [])

    def test_inactive_custom_ref_blocks_five_dim_conversion(self):
        values = {"gpu": {"trust": "standard", "tools_tier": "tier1",
                          "tools_level": "full", "tools_custom": "custom_keep"}}
        records = _records({"name": "custom_keep", "source": "tlh", "level": "full",
                            "origin": "user"})
        pre = _preflight(values, ["base"], records=records)
        plan = pre["plan"]["gpu"]
        self.assertNotIn("tools_mode", plan)
        self.assertNotIn("tools_source", plan)
        self.assertNotIn("tools_custom", plan)
        tools = pre["cards"][0]["tools"]
        self.assertFalse(tools["converted"])
        self.assertTrue(any("保留旧字段" in w for w in tools["warnings"]))
        self.assertEqual(tools["custom"]["preserved"], ["custom_keep"])
        self.assertFalse(tools["surface"]["changed"])

    def test_existing_five_dim_card_without_alias_is_untouched(self):
        values = {"gpu": {"schema_version": "2", "trust": "t2",
                          "tools_source": "tlh", "tools_mode": "standard",
                          "tools_tier": "tier2", "tools_level": "read"}}
        pre = _preflight(values, ["base"])
        self.assertEqual(pre["plan"], {})
        self.assertEqual(pre["cards"][0]["fields"], [])
        self.assertEqual(pre["cards"][0]["tools"]["references"], [])

    def test_missing_external_ids_are_preserved_but_warn(self):
        values = {"gpu": {"trust": "t2", "tools_tier": "custom", "tools_level": "full",
                          "tools_custom": "custom_missing,mcp__srv__gone",
                          "tools_source": "tlh", "tools_mode": "custom",
                          "schema_version": "2"}}
        pre = _preflight(values, ["base"], records=_records())
        tools = pre["cards"][0]["tools"]
        self.assertEqual(tools["custom"]["ids"], ["custom_missing"])
        self.assertEqual(tools["custom"]["missing"], ["custom_missing"])
        self.assertEqual(tools["custom"]["preserved"], ["custom_missing"])
        self.assertEqual(tools["mcp"]["ids"], ["mcp__srv__gone"])
        self.assertEqual(tools["mcp"]["missing"], ["mcp__srv__gone"])
        self.assertTrue(any("不在可用来源目录" in w for w in tools["warnings"]))
        self.assertEqual(tools["injectedExternal"], [])


class MigrateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_apply_with_real_config_backs_up_verifies_and_keeps_secret_refs(self):
        conf = self.dir / "llama.conf.ini"
        backup_dir = self.dir / "backups"
        original = (
            "[tools]\nlevel = read\n\n"
            "[gpu]\ntrust = standard\ntools_tier = custom\n"
            "tools_custom = grep, read_file\nextra_args = --api-key secret://tok\n\n"
            "[web]\ncustom_api_headers = Authorization: secret:token\n"
        )
        conf.write_text(original, encoding="utf-8")
        original_bytes = conf.read_bytes()
        store = SecretStore(self.dir / "secrets.json")
        store.set("tok", "very-secret-value")
        with mock.patch.object(config, "CONF", conf), \
                mock.patch.object(config, "BACKUP_DIR", backup_dir):
            class RealA:
                CONF = conf
                BACKUP_DIR = backup_dir

                def parse_conf(self):
                    return config.parse_conf()

                def all_roles(self, values):
                    return {"base": {"section": "gpu"}}

                def backup_conf(self):
                    return config.backup_conf()

                def update_conf(self, updates):
                    return config.update_conf(updates)

            a = RealA()
            with mock.patch.object(cm, "default_records",
                                   return_value=(_records(), True, "")):
                body, status = post_17c_config_migrate(
                    _Handler(), "/api/config/migrate", {"apply": True}, a)
            self.assertEqual(status, 200)
            self.assertTrue(body["changed"])
            self.assertTrue(body["ok"])
            self.assertTrue(body["backup"]["required"])
            self.assertTrue(body["backup"]["performed"])
            self.assertTrue(body["backup"]["verified"])
            self.assertTrue(Path(body["backup"]["path"]).is_file())
            self.assertEqual(body["backup"]["directory"], str(backup_dir))
            self.assertTrue(body["verification"]["ok"])
            self.assertTrue(body["verification"]["performed"])
            self.assertEqual(body["verification"]["errors"], [])
            self.assertTrue(body["verification"]["checks"]["secretReferencesPreserved"])
            self.assertIn("cards", body)
            self.assertIn("tools", body)
            self.assertTrue(body["warnings"] is not None)
            self.assertNotIn("very-secret-value", json.dumps(body, ensure_ascii=False))
            text = conf.read_text(encoding="utf-8")
            self.assertIn("schema_version = 2", text)
            self.assertIn("trust = t2", text)
            self.assertIn("tools_source = tlh", text)
            self.assertIn("tools_mode = custom", text)
            self.assertIn("search_text", text)
            self.assertNotIn("grep", text)
            self.assertIn("secret://tok", text)
            self.assertIn("secret:token", text)
            self.assertNotIn("very-secret-value", text)
            backups = list(backup_dir.glob("llama.conf.*.ini"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original_bytes)
            body2, status2 = post_17c_config_migrate(
                _Handler(), "/api/config/migrate", {"apply": True}, a)
            self.assertEqual(status2, 200)
            self.assertFalse(body2["changed"])
            self.assertFalse(body2["backup"]["required"])
            self.assertFalse(body2["backup"]["performed"])
            self.assertEqual(len(body2["verification"]["errors"]), 0)
            self.assertFalse(body2["verification"]["performed"])

    def test_backup_failure_does_not_write(self):
        values = {"gpu": {"trust": "standard"}}
        a = _A(values, backup=lambda _a: (_ for _ in ()).throw(OSError("disk full")))
        with mock.patch.object(cm, "default_records",
                               return_value=(_records(), True, "")):
            body, status = post_17c_config_migrate(
                _Handler(), "/api/config/migrate", {"apply": True}, a)
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "backup_failed")
        self.assertIn("备份失败", body["error"])
        self.assertFalse(body["backup"]["performed"])
        self.assertNotIn("update", a.events)
        self.assertNotIn("schema_version", values["gpu"])
        self.assertEqual(values["gpu"]["trust"], "standard")

    def test_write_failure_returns_error_and_no_changed(self):
        values = {"gpu": {"trust": "standard"}}
        a = _A(values, update=lambda _a, _u: (_ for _ in ()).throw(ValueError("boom")))
        with mock.patch.object(cm, "default_records",
                               return_value=(_records(), True, "")):
            body, status = post_17c_config_migrate(
                _Handler(), "/api/config/migrate", {"apply": True}, a)
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertFalse(body["changed"])
        self.assertEqual(body["code"], "migration_failed")
        self.assertEqual(a.events, ["backup", "update"])
        self.assertTrue(body["backup"]["performed"])
        self.assertNotIn("schema_version", values["gpu"])

    def test_backup_content_mismatch_aborts_before_write(self):
        conf = self.dir / "llama.conf.ini"
        conf.write_text("[gpu]\ntrust = standard\n", encoding="utf-8")
        wrong = self.dir / "wrong.bak"
        wrong.write_text("[gpu]\ntrust = conservative\n", encoding="utf-8")
        values = {"gpu": {"trust": "standard"}}

        class MismatchA(_A):
            CONF = conf
            BACKUP_DIR = self.dir / "backups"

            def backup_conf(self):
                self.events.append("backup")
                return str(wrong)

        a = MismatchA(values)
        with mock.patch.object(cm, "default_records",
                               return_value=(_records(), True, "")):
            body, status = post_17c_config_migrate(
                _Handler(), "/api/config/migrate", {"apply": True}, a)
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "backup_failed")
        self.assertIn("备份核验失败", body["error"])
        self.assertFalse(body["backup"]["verified"])
        self.assertNotIn("update", a.events)
        self.assertEqual(values["gpu"]["trust"], "standard")

    def test_verification_failure_still_reports_changed(self):
        values = {"gpu": {"trust": "standard"}}
        a = _A(values, update=lambda _a, _updates: None)
        with mock.patch.object(cm, "default_records",
                               return_value=(_records(), True, "")):
            body, status = post_17c_config_migrate(
                _Handler(), "/api/config/migrate", {"apply": True}, a)
        self.assertEqual(status, 200)
        self.assertTrue(body["changed"])
        self.assertTrue(body["verification"]["performed"])
        self.assertFalse(body["verification"]["ok"])
        self.assertTrue(any("未按计划写入" in e for e in body["verification"]["errors"]))
        self.assertIn("cards", body)

    def test_dry_run_returns_new_fields_without_writes(self):
        values = {"gpu": {"trust": "standard", "tools_tier": "tier2"}}
        a = _A(values)
        with mock.patch.object(cm, "default_records",
                               return_value=(_records(), True, "")):
            body, status = post_17c_config_migrate(
                _Handler(), "/api/config/migrate", {}, a)
        self.assertEqual(status, 200)
        self.assertFalse(body["changed"])
        self.assertEqual(a.events, [])
        self.assertTrue(body["backup"]["required"])
        self.assertFalse(body["backup"]["performed"])
        self.assertIn("cards", body)
        self.assertIn("tools", body)
        self.assertTrue(all(isinstance(w, str) for w in body["warnings"]))
        self.assertNotIn("verification", body)
        self.assertFalse(any("verification" in key for key in body))

    def test_verify_after_detects_secret_reference_change_without_echoing_value(self):
        before = {
            "gpu": {"schema_version": "2", "trust": "standard",
                    "extra_args": "--api-key secret://tok"},
            "web": {"custom_api_headers": "Authorization: secret:token"},
        }
        after = copy.deepcopy(before)
        after["gpu"]["trust"] = "t2"
        result = cm.verify_after(before, after, {"gpu": {"trust": "t2"}},
                                 ["base"])
        self.assertTrue(result["ok"])
        self.assertTrue(result["checks"]["secretReferencesPreserved"])
        self.assertEqual(result["secretRefFields"], 2)
        bad = copy.deepcopy(after)
        bad["gpu"]["extra_args"] = "--api-key secret://other"
        result = cm.verify_after(before, bad, {"gpu": {"trust": "t2"}}, ["base"])
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"]["secretReferencesPreserved"])
        self.assertTrue(any("密钥引用" in item for item in result["errors"]))
        self.assertNotIn("secret://tok", json.dumps(result, ensure_ascii=False))
        self.assertNotIn("secret:token", json.dumps(result, ensure_ascii=False))

    def test_update_conf_failure_keeps_original_bytes(self):
        conf = self.dir / "llama.conf.ini"
        original = b"[gpu]\ntrust = standard\n"
        conf.write_bytes(original)
        with mock.patch.object(config, "CONF", conf):
            with self.assertRaises(ValueError):
                config.update_conf({"gpu": {"trust": "t2\nbad"}})
            self.assertEqual(conf.read_bytes(), original)
            with mock.patch("core.atomicfile.replace_with_retry",
                            side_effect=OSError("replace failed")):
                with self.assertRaises(OSError):
                    config.update_conf({"gpu": {"trust": "t2"}})
            self.assertEqual(conf.read_bytes(), original)
            self.assertEqual(list(self.dir.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
