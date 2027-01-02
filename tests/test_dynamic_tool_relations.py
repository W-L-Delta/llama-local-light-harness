# -*- coding: utf-8 -*-
"""动态来源关系元数据：自定义 manifest、MCP overrides、合并过滤与目录透传。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core import source_runtime as sr  # noqa: E402
from core import tool_relations as tr  # noqa: E402
from core.custom_tools import CustomToolStore  # noqa: E402
from core.custom_tools_schema import (  # noqa: E402
    CustomToolError,
    public_record,
    validate_manifest,
)
from core.mcp_errors import McpConfigError  # noqa: E402
from core.mcp_protocol import normalize_tools, tool_digest  # noqa: E402
from core.mcp_registry import McpRegistry, normalize_server_config  # noqa: E402
from core.mcp_runtime import McpRuntime  # noqa: E402
from _mcp_helpers import stdio_config, write_fake_server  # noqa: E402

CODE = "import sys\nsys.stdout.write('ok')\n"


def manifest(**overrides):
    data = {
        "schema": 1,
        "name": "custom_wordcount",
        "description": "测试关系元数据的工具",
        "params": {"type": "object", "properties": {}},
    }
    data.update(overrides)
    return data


def raw_mcp(name):
    return {"name": name, "description": "MCP 工具 " + name,
            "inputSchema": {"type": "object", "properties": {}}}


class RelationValidationTests(unittest.TestCase):
    def test_mutual_group_and_builtin_overlap_validate(self):
        records = [
            {"name": "a", "exclusive_group": "g", "overlaps": ["edit_file"]},
            {"name": "b", "exclusive_group": "g"},
        ]
        self.assertEqual(tr.validate_relations(records), [])
        self.assertEqual(tr.validate_relations(records), [])
        self.assertEqual(tr.validate_relations([{"name": "a",
                                                 "overlaps": ["edit_file"]}]), [])
        self.assertTrue(tr.validate_relations([records[0]]))
        self.assertTrue(tr.validate_relations([{"name": "a",
                                                "exclusive_group": ["g"]}]))

    def test_self_duplicate_reason_and_unknown_are_reported(self):
        cases = [
            ([{"name": "a", "overlaps": ["a"]}], "自身"),
            ([{"name": "a", "overlaps": ["edit_file", "edit_file"]}], "重复"),
            ([{"name": "a", "overlaps": [{"with": "edit_file", "reason": ""}]}],
             "reason 不能为空"),
            ([{"name": "a", "overlaps": [{"with": "edit_file"}]}], "reason"),
            ([{"name": "a", "overlaps": ["ghost_tool"]}], "不存在的工具"),
            ([{"name": "a", "overlaps": "edit_file"}], "overlaps 必须是列表"),
            ([{"name": "a", "exclusive_group": ["g"]}], "每工具最多一个互斥组"),
        ]
        for records, needle in cases:
            with self.subTest(needle=needle):
                errors = tr.validate_relations(records)
                self.assertTrue(any(needle in item for item in errors), errors)

    def test_string_shorthand_gets_nonempty_reason_and_builtin_table_is_unchanged(self):
        rows, errors = tr.normalize_overlaps(["edit_file"])
        self.assertEqual(errors, [])
        self.assertEqual(rows[0]["with"], "edit_file")
        self.assertTrue(rows[0]["reason"])
        self.assertEqual(tr.exclusive_group_of("edit_file"), "")
        self.assertTrue(tr.overlaps_for("edit_file"))
        names = {row["with"] for row in tr.overlaps_for("edit_file")}
        self.assertIn("apply_patch", names)


class CustomManifestRelationTests(unittest.TestCase):
    def test_valid_manifest_formats_are_normalized(self):
        data = manifest(
            exclusive_group="doc_write",
            overlaps=["edit_file", {"with": "apply_patch", "reason": "都在改文件"}],
        )
        normalized = validate_manifest(data)
        self.assertEqual(normalized["exclusive_group"], "doc_write")
        self.assertEqual(normalized["overlaps"][0]["with"], "edit_file")
        self.assertTrue(normalized["overlaps"][0]["reason"])
        self.assertEqual(normalized["overlaps"][1],
                         {"with": "apply_patch", "reason": "都在改文件"})
        record = public_record(normalized)
        self.assertEqual(record["exclusive_group"], "doc_write")
        self.assertEqual(record["overlaps"], normalized["overlaps"])

    def test_custom_reference_requires_loaded_name_context(self):
        data = manifest(overlaps=["custom_other"])
        with self.assertRaises(CustomToolError) as ctx:
            validate_manifest(data)
        self.assertIn("不存在的工具", str(ctx.exception))
        self.assertEqual(
            validate_manifest(data, known_names=["custom_other"])["overlaps"][0]["with"],
            "custom_other")

    def test_invalid_relation_fields_are_rejected(self):
        cases = [
            ({"overlaps": "edit_file"}, "overlaps", "列表"),
            ({"overlaps": ["bad name"]}, "overlaps", "工具名不合法"),
            ({"overlaps": ["custom_wordcount"]}, "overlaps", "自身"),
            ({"overlaps": ["edit_file", "edit_file"]}, "overlaps", "重复"),
            ({"overlaps": [{"with": "edit_file", "reason": ""}]}, "overlaps", "reason"),
            ({"overlaps": [{"with": "edit_file", "reason": "x", "extra": 1}]},
             "overlaps", "不支持字段"),
            ({"overlaps": ["ghost_tool"]}, "overlaps", "不存在的工具"),
            ({"exclusive_group": ["g"]}, "exclusive_group", "字符串"),
            ({"exclusive_group": "x" * 65}, "exclusive_group", "过长"),
        ]
        for overrides, field, needle in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(CustomToolError) as ctx:
                    validate_manifest(manifest(**overrides))
                self.assertEqual(ctx.exception.code, "invalid_manifest")
                self.assertTrue(any(item["field"] == field and needle in item["message"]
                                    for item in ctx.exception.errors),
                                ctx.exception.errors)

    def test_builtin_relations_do_not_conflict(self):
        normalized = validate_manifest(manifest(overlaps=["read_file", "edit_file"]))
        record = public_record(normalized)
        self.assertEqual(tr.validate_relations([record]), [])
        self.assertTrue(any(row["with"] == "edit_file" for row in record["overlaps"]))


class CustomStoreRelationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="dyn-relations-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.store = CustomToolStore(root=self.tmp / "custom-tools")

    def create(self, name, **overrides):
        payload = {"name": name, "description": "测试工具 " + name,
                   "params": {"type": "object", "properties": {}}}
        payload.update(overrides)
        return self.store.create(payload, CODE)

    def write_manifest(self, slug, **overrides):
        target = self.store._root_path() / slug
        target.mkdir(parents=True, exist_ok=True)
        data = {"schema": 1, "name": f"custom_{slug}", "description": "坏关系工具",
                "params": {"type": "object", "properties": {}}}
        data.update(overrides)
        (target / "tool.json").write_text(
            __import__("json").dumps(data, ensure_ascii=False), encoding="utf-8")
        (target / "tool.py").write_text(CODE, encoding="utf-8")

    def test_scan_catalog_entries_and_surface_records_pass_relations(self):
        self.create("one", exclusive_group="g", overlaps=["edit_file"])
        self.create("two", exclusive_group="g")
        scan = self.store.scan()
        self.assertEqual(scan["relation_errors"], [])
        rows = {row["name"]: row for row in scan["tools"]}
        self.assertEqual(rows["custom_one"]["exclusive_group"], "g")
        self.assertEqual(rows["custom_one"]["overlaps"][0]["with"], "edit_file")
        self.assertEqual(rows["custom_two"]["exclusive_group"], "g")
        entries = {row["name"]: row for row in self.store.catalog_entries()}
        self.assertEqual(entries["custom_one"]["overlaps"][0]["with"], "edit_file")
        surface = {row["name"]: row for row in self.store.surface_records()}
        self.assertEqual(surface["custom_one"]["exclusive_group"], "g")
        self.assertEqual(surface["custom_one"]["overlaps"][0]["with"], "edit_file")

    def test_pair_creation_keeps_pending_group_until_peer_exists(self):
        first = self.create("one", exclusive_group="g")
        self.assertEqual(first["exclusive_group"], "")
        self.assertTrue(first["relation_errors"])
        self.create("two", exclusive_group="g")
        scan = self.store.scan()
        rows = {row["name"]: row for row in scan["tools"]}
        self.assertEqual(rows["custom_one"]["exclusive_group"], "g")
        self.assertEqual(rows["custom_two"]["exclusive_group"], "g")
        self.assertNotIn("relation_errors", rows["custom_one"])

    def test_create_and_update_reject_unknown_or_self_reference(self):
        with self.assertRaises(CustomToolError) as ctx:
            self.create("one", overlaps=["ghost_tool"])
        self.assertEqual(ctx.exception.field, "overlaps")
        self.create("one")
        with self.assertRaises(CustomToolError):
            self.create("two", overlaps=["custom_missing"])
        with self.assertRaises(CustomToolError) as ctx:
            self.store.update("one", {"overlaps": ["custom_one"]})
        self.assertEqual(ctx.exception.code, "invalid_manifest")
        self.assertEqual(self.store.load("one")["overlaps"], [])

    def test_scan_keeps_tool_but_filters_single_group_and_warns(self):
        (self.tmp / "custom-tools").mkdir(parents=True, exist_ok=True)
        self.write_manifest("solo", exclusive_group="solo_group")
        scan = self.store.scan()
        self.assertEqual(scan["counts"]["valid"], 1)
        self.assertEqual(scan["counts"]["error"], 0)
        row = scan["tools"][0]
        self.assertEqual(row["exclusive_group"], "")
        self.assertTrue(row["relation_errors"])
        self.assertTrue(scan["relation_errors"])
        self.assertTrue(scan["warnings"])

    def test_bad_manifest_relation_only_skips_that_tool(self):
        self.create("good")
        self.write_manifest("bad", overlaps=["ghost_tool"])
        scan = self.store.scan()
        self.assertEqual([row["name"] for row in scan["tools"]], ["custom_good"])
        self.assertEqual(scan["counts"]["error"], 1)
        bad = next(item for item in scan["errors"] if item["slug"] == "bad")
        self.assertTrue(any(item["field"] == "overlaps" for item in bad["errors"]))


class McpRelationTests(unittest.TestCase):
    def config(self, **overrides):
        return stdio_config("srv", "server.py", **overrides)

    def test_config_accepts_string_and_relation_override_forms(self):
        config = normalize_server_config(self.config(
            tool_overrides={"echo": "write",
                            "slow": {"required_level": "read",
                                     "exclusive_group": "g",
                                     "overlaps": ["mcp__srv__echo"]}}))
        self.assertEqual(config["tool_overrides"]["echo"], "write")
        relation = config["tool_overrides"]["slow"]
        self.assertEqual(relation["required_level"], "read")
        self.assertEqual(relation["exclusive_group"], "g")
        self.assertEqual(relation["overlaps"][0]["with"], "mcp__srv__echo")
        self.assertTrue(relation["overlaps"][0]["reason"])

    def test_config_rejects_unknown_and_bad_relation_fields(self):
        cases = [
            {"echo": {"level": "admin"}},
            {"echo": {"level": "read", "required_level": "write"}},
            {"echo": {"extra": 1}},
            {"echo": {"exclusive_group": ["g"]}},
            {"echo": {"overlaps": "echo"}},
            {"echo": {"overlaps": ["mcp__srv__echo"]}},
            {"echo": {"overlaps": ["edit_file", "edit_file"]}},
            {"echo": {"overlaps": [{"with": "edit_file", "reason": ""}]}},
            {"echo": {}},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(McpConfigError):
                    normalize_server_config(self.config(tool_overrides=overrides))

    def test_normalize_tools_merges_relations_and_filters_invalid_ones(self):
        overrides = {
            "echo": {"exclusive_group": "g",
                     "overlaps": ["mcp__srv__slow", "edit_file"]},
            "slow": {"exclusive_group": "g"},
        }
        records, rejected = normalize_tools(
            [raw_mcp("echo"), raw_mcp("slow")], server="srv",
            transport="stdio", profile="full", overrides=overrides)
        self.assertEqual(rejected, [])
        rows = {row["model_name"]: row for row in records}
        self.assertEqual(rows["mcp__srv__echo"]["exclusive_group"], "g")
        self.assertEqual({row["with"] for row in rows["mcp__srv__echo"]["overlaps"]},
                         {"mcp__srv__slow", "edit_file"})
        self.assertEqual(rows["mcp__srv__slow"]["exclusive_group"], "g")
        self.assertNotIn("relation_errors", rows["mcp__srv__echo"])
        self.assertNotEqual(
            tool_digest(rows["mcp__srv__echo"]),
            tool_digest(dict(rows["mcp__srv__echo"], exclusive_group="")))

        broken, rejected = normalize_tools(
            [raw_mcp("echo"), raw_mcp("slow")], server="srv",
            transport="stdio", profile="full",
            overrides={"echo": {"exclusive_group": "solo",
                                "overlaps": ["mcp__srv__ghost"]}})
        self.assertEqual(rejected, [])
        self.assertEqual(len(broken), 2)
        row = next(item for item in broken if item["name"] == "echo")
        self.assertEqual(row["exclusive_group"], "")
        self.assertEqual(row["overlaps"], [])
        self.assertTrue(row["relation_errors"])

    def test_catalog_and_surface_record_pass_relations(self):
        with tempfile.TemporaryDirectory(prefix="dyn-mcp-") as td:
            registry = McpRegistry(Path(td))
            registry.add(self.config(tool_overrides={
                "echo": {"exclusive_group": "g", "overlaps": ["edit_file"]},
                "slow": {"exclusive_group": "g"},
            }))
            records, _rejected = normalize_tools(
                [raw_mcp("echo"), raw_mcp("slow")], server="srv",
                transport="stdio", profile="full",
                overrides=registry.require("srv")["tool_overrides"])
            registry.set_tools("srv", records)
            runtime = McpRuntime(registry, audit_file=Path(td) / "audit.log")
            try:
                rows = {row["name"]: row for row in runtime.catalog_records()}
                echo = rows["mcp__srv__echo"]
                self.assertEqual(echo["exclusive_group"], "g")
                self.assertEqual(echo["overlaps"][0]["with"], "edit_file")
                self.assertEqual(rows["mcp__srv__slow"]["exclusive_group"], "g")
                direct = McpRuntime.surface_record(records[0])
                self.assertEqual(direct["exclusive_group"], "g")
            finally:
                runtime.close_all()

    def test_discover_exposes_bad_relation_but_keeps_tools_visible(self):
        with tempfile.TemporaryDirectory(prefix="dyn-mcp-discover-") as td:
            tmp = Path(td)
            script = write_fake_server(tmp)
            registry = McpRegistry(tmp / "data")
            env = dict(os.environ)
            env["TLH_TEST_MCP_TOKEN"] = "test-token"
            runtime = McpRuntime(registry, environ=env,
                                 audit_file=tmp / "audit.log")
            try:
                runtime.add(stdio_config(
                    "srv", script,
                    tool_overrides={"echo": {
                        "exclusive_group": "solo",
                        "overlaps": ["mcp__srv__ghost"],
                    }}))
                found = runtime.discover("srv")
                names = {row["model_name"] for row in found["tools"]}
                self.assertIn("mcp__srv__echo", names)
                self.assertIn("mcp__srv__slow", names)
                echo = next(row for row in found["tools"] if row["name"] == "echo")
                self.assertEqual(echo["exclusive_group"], "")
                self.assertEqual(echo["overlaps"], [])
                self.assertTrue(echo["relation_errors"])
                self.assertTrue(found["relation_errors"])
            finally:
                runtime.close_all()


class _Store:
    def catalog_entries(self, *, include_disabled=True):
        return [
            {"name": "custom_one", "enabled": True, "source": "tlh",
             "exclusive_group": "g", "overlaps": ["edit_file", "ghost_tool"]},
            {"name": "custom_two", "enabled": True, "source": "tlh",
             "exclusive_group": "g", "overlaps": []},
            {"name": "custom_self", "enabled": True, "source": "tlh",
             "exclusive_group": "", "overlaps": ["custom_self"]},
        ]


class _Registry:
    def list_servers(self):
        return []


class _Runtime:
    def catalog_records(self, *, include_disabled=False):
        return [
            {"name": "mcp__fs__read", "source": "mcp", "server": "fs",
             "exclusive_group": "m", "overlaps": ["mcp__fs__write", "ghost_mcp"]},
            {"name": "mcp__fs__write", "source": "mcp", "server": "fs",
             "exclusive_group": "m", "overlaps": []},
        ]

    def close_all(self):
        pass


class SourceRuntimeRelationTests(unittest.TestCase):
    def setUp(self):
        sr.set_custom_store(_Store())
        sr.set_mcp_runtime(_Registry(), _Runtime())

    def tearDown(self):
        sr.reset()

    def test_external_records_filter_bad_relations_without_hiding_tools(self):
        errors = sr.validate_external_relations(
            list(sr.custom_records()) + list(sr.mcp_records()))
        self.assertTrue(any("ghost_tool" in item for item in errors))
        rows = {row["name"]: row for row in sr.external_records()}
        self.assertEqual(set(rows), {
            "custom_one", "custom_two", "custom_self",
            "mcp__fs__read", "mcp__fs__write",
        })
        one = rows["custom_one"]
        self.assertEqual(one["exclusive_group"], "g")
        self.assertEqual(one["overlaps"][0]["with"], "edit_file")
        self.assertTrue(any("ghost_tool" in item for item in one["relation_errors"]))
        self.assertEqual(rows["custom_self"]["overlaps"], [])
        self.assertTrue(rows["custom_self"]["relation_errors"])
        self.assertEqual(rows["mcp__fs__read"]["exclusive_group"], "m")
        self.assertEqual(rows["mcp__fs__read"]["overlaps"][0]["with"], "mcp__fs__write")
        self.assertTrue(rows["mcp__fs__read"]["relation_errors"])


if __name__ == "__main__":
    unittest.main()
