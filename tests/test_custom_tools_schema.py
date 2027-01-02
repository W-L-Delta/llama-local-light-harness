# -*- coding: utf-8 -*-
"""自定义工具契约单测：manifest 校验、命名、表单、参数校验、schema 估算与记录序列化。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.custom_tools_manifest import validate_manifest  # noqa: E402
from core.custom_tools_schema import (  # noqa: E402
    CustomToolError,
    form_to_params_schema,
    normalize_name_input,
    openai_tool,
    params_schema_errors,
    params_schema_to_form_items,
    public_record,
    schema_stats,
    slug_for_name,
    suggested_tags,
    tool_name_for_slug,
    validate_args,
    validate_params_schema,
    validate_slug,
)


def base_manifest(**overrides):
    data = {
        "schema": 1,
        "name": "custom_wordcount",
        "display_name": "字数统计",
        "description": "统计一段文本的字符数。输入文本，输出字数。",
        "params": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "待统计文本"},
                "path": {"type": "string", "description": "可选输出文件"},
            },
            "required": ["text"],
        },
    }
    data.update(overrides)
    return data


class NameTests(unittest.TestCase):
    def test_normalize_adds_prefix_and_keeps_existing(self):
        self.assertEqual(normalize_name_input("wordcount"), "custom_wordcount")
        self.assertEqual(normalize_name_input("custom_wordcount"), "custom_wordcount")
        self.assertEqual(normalize_name_input("  word_2  "), "custom_word_2")

    def test_slug_rules(self):
        self.assertEqual(validate_slug("word_count2"), "word_count2")
        self.assertEqual(slug_for_name("custom_word_count2"), "word_count2")
        self.assertEqual(tool_name_for_slug("word_count2"), "custom_word_count2")
        for bad in ("Wordcount", "2word", "", "a-b", "a b", "a/b", "a.b", "custom_x",
                    "x" * 49):
            with self.subTest(bad=bad):
                with self.assertRaises(CustomToolError) as ctx:
                    validate_slug(bad)
                self.assertEqual(ctx.exception.code, "invalid_name")

    def test_full_name_must_have_prefix(self):
        with self.assertRaises(CustomToolError) as ctx:
            slug_for_name("wordcount")
        self.assertEqual(ctx.exception.field, "name")

    def test_missing_or_wrong_type(self):
        for bad in (None, "", 3):
            with self.assertRaises(CustomToolError):
                normalize_name_input(bad)

    def test_bool_is_not_a_name(self):
        with self.assertRaises(CustomToolError):
            validate_slug(True)


class ManifestTests(unittest.TestCase):
    def test_defaults(self):
        manifest = validate_manifest(base_manifest())
        self.assertEqual(manifest["permission"], "full")
        self.assertEqual(manifest["suggested"], {"modes": [], "min_tier": 1})
        self.assertEqual(manifest["timeout_ms"], 30000)
        self.assertEqual(manifest["output_chars"], 8000)
        self.assertTrue(manifest["enabled"])
        self.assertEqual(manifest["writes"], {"params": [], "snapshot": False})
        self.assertEqual(manifest["version"], 1)
        self.assertEqual(manifest["description_en"], manifest["description"])
        self.assertEqual(manifest["display_name"], "字数统计")
        self.assertEqual(manifest["params"]["required"], ["text"])

    def test_display_name_falls_back_to_name(self):
        data = base_manifest()
        data.pop("display_name")
        self.assertEqual(validate_manifest(data)["display_name"], "custom_wordcount")

    def test_dir_slug_must_match_name(self):
        manifest = validate_manifest(base_manifest(), dir_slug="wordcount")
        self.assertEqual(manifest["name"], "custom_wordcount")
        with self.assertRaises(CustomToolError) as ctx:
            validate_manifest(base_manifest(), dir_slug="other")
        self.assertIn("目录", str(ctx.exception))

    def test_reserved_name_cannot_shadow_builtin(self):
        with self.assertRaises(CustomToolError) as ctx:
            validate_manifest(base_manifest(), reserved=["custom_wordcount"])
        self.assertEqual(ctx.exception.field, "name")
        self.assertIn("内置工具", str(ctx.exception))

    def test_full_custom_fields(self):
        data = base_manifest(
            description_en="Count characters in a text.",
            suggested={"modes": ["standard", "code", "standard"], "min_tier": 2},
            timeout_ms=500, output_chars=300, enabled=False,
            writes={"params": ["path"], "snapshot": True},
            version=7, created_at="2026-01-01T00:00:00Z", updated_at="2026-01-02T00:00:00Z",
        )
        manifest = validate_manifest(data)
        self.assertEqual(manifest["description_en"], "Count characters in a text.")
        self.assertEqual(manifest["suggested"], {"modes": ["standard", "code"], "min_tier": 2})
        self.assertEqual(suggested_tags(manifest), {"standard": 2, "code": 2})
        self.assertEqual(manifest["timeout_ms"], 500)
        self.assertEqual(manifest["output_chars"], 300)
        self.assertFalse(manifest["enabled"])
        self.assertEqual(manifest["writes"], {"params": ["path"], "snapshot": True})
        self.assertEqual(manifest["version"], 7)
        self.assertEqual(manifest["updated_at"], "2026-01-02T00:00:00Z")

    def test_tags_use_existing_vocabulary_only(self):
        manifest = validate_manifest(base_manifest(
            suggested={"modes": ["office"], "min_tier": 3}))
        self.assertEqual(suggested_tags(manifest), {"office": 3})
        self.assertEqual(suggested_tags(base_manifest()), {})

    def test_suggested_without_tier_defaults_to_one(self):
        manifest = validate_manifest(base_manifest(suggested={"modes": ["office"]}))
        self.assertEqual(suggested_tags(manifest), {"office": 1})

    def test_writes_list_shorthand_is_normalized(self):
        manifest = validate_manifest(base_manifest(writes=["path"]))
        self.assertEqual(manifest["writes"], {"params": ["path"], "snapshot": False})

    def test_invalid_fields_are_reported(self):
        cases = [
            ({"schema": 2}, "schema"),
            ({"schema": "1"}, "schema"),
            ({"name": "wordcount"}, "name"),
            ({"name": "custom_Bad"}, "name"),
            ({"permission": "read"}, "permission"),
            ({"permission": "write"}, "permission"),
            ({"permission": "off"}, "permission"),
            ({"permission": 1}, "permission"),
            ({"suggested": {"modes": ["custom"]}}, "suggested.modes"),
            ({"suggested": {"modes": ["standard", "unknown"]}}, "suggested.modes"),
            ({"suggested": {"modes": "standard"}}, "suggested.modes"),
            ({"suggested": {"modes": ["code"], "min_tier": 0}}, "suggested.min_tier"),
            ({"suggested": {"modes": ["code"], "min_tier": 4}}, "suggested.min_tier"),
            ({"suggested": {"modes": ["code"], "min_tier": "2"}}, "suggested.min_tier"),
            ({"suggested": {"modes": ["code"], "min_tier": True}}, "suggested.min_tier"),
            ({"suggested": {"modes": ["code"], "extra": 1}}, "suggested"),
            ({"timeout_ms": 99}, "timeout_ms"),
            ({"timeout_ms": 60001}, "timeout_ms"),
            ({"timeout_ms": True}, "timeout_ms"),
            ({"timeout_ms": "30000"}, "timeout_ms"),
            ({"output_chars": 199}, "output_chars"),
            ({"output_chars": 50001}, "output_chars"),
            ({"output_chars": False}, "output_chars"),
            ({"enabled": "yes"}, "enabled"),
            ({"writes": {"params": ["missing"]}}, "writes.params"),
            ({"writes": {"params": "path"}}, "writes.params"),
            ({"writes": {"snapshot": "yes"}}, "writes.snapshot"),
            ({"writes": {"params": [], "other": 1}}, "writes"),
            ({"description": ""}, "description"),
            ({"description": ["x"]}, "description"),
            ({"display_name": ""}, "display_name"),
            ({"display_name": "a\nb"}, "display_name"),
            ({"display_name": "x" * 61}, "display_name"),
            ({"description": "x" * 4001}, "description"),
            ({"version": 0}, "version"),
            ({"version": True}, "version"),
            ({"updated_at": 5}, "updated_at"),
            ({"notes": "x"}, "notes"),
        ]
        for overrides, field in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(CustomToolError) as ctx:
                    validate_manifest(base_manifest(**overrides))
                self.assertEqual(ctx.exception.code, "invalid_manifest")
                self.assertEqual(ctx.exception.field, field)
                self.assertTrue(any(item["field"] == field for item in ctx.exception.errors))

    def test_non_object_manifest(self):
        with self.assertRaises(CustomToolError) as ctx:
            validate_manifest([1, 2])
        self.assertEqual(ctx.exception.field, "tool.json")


class ParamsSchemaTests(unittest.TestCase):
    def test_valid_nested_schema(self):
        schema = {
            "type": "object",
            "properties": {
                "text": {"type": "string", "minLength": 1, "maxLength": 100},
                "mode": {"type": "string", "enum": ["fast", "slow"]},
                "tags": {"type": "array", "items": {"type": "string"}},
                "options": {
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "minimum": 0}},
                    "required": ["limit"],
                    "additionalProperties": False,
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        }
        self.assertEqual(params_schema_errors(schema), [])
        copied = validate_params_schema(schema)
        self.assertEqual(copied, schema)
        schema["properties"]["text"]["minLength"] = 99
        self.assertEqual(copied["properties"]["text"]["minLength"], 1)

    def test_schema_structure_errors(self):
        cases = [
            ([], "必须是 JSON 对象"),
            ({"type": "string"}, "type 必须是"),
            ({"type": "object", "properties": []}, "properties"),
            ({"type": "object", "properties": {"a": "string"}}, "JSON Schema 对象"),
            ({"type": "object", "properties": {"a": {"type": "weird"}}}, "未知类型"),
            ({"type": "object", "properties": {"a": {"type": "string"}},
              "required": ["b"]}, "不存在"),
            ({"type": "object", "properties": {"a": {"type": "string"}},
              "required": "a"}, "字符串列表"),
            ({"type": "object", "properties": {"a": {"type": "string"}},
              "required": ["a", "a"]}, "重复"),
            ({"type": "object", "properties": {"bad name": {"type": "string"}}}, "属性名"),
            ({"type": "object", "properties": {"a": {"enum": []}}}, "enum"),
            ({"type": "object", "properties": {"a": {"minimum": "1"}}}, "minimum"),
            ({"type": "object", "properties": {"a": {"minLength": -1}}}, "minLength"),
            ({"type": "object", "properties": {"a": {"type": "array", "items": "x"}}}, "items"),
            ({"type": "object", "unknown": 1}, "不支持字段"),
        ]
        for schema, needle in cases:
            with self.subTest(schema=schema):
                errors = params_schema_errors(schema)
                self.assertTrue(any(needle in item for item in errors), (needle, errors))
                with self.assertRaises(CustomToolError):
                    validate_params_schema(schema)

    def test_bool_is_not_integer_or_number(self):
        schema = {"type": "object", "properties": {"a": {"type": "integer"}}}
        self.assertTrue(validate_args(schema, {"a": True}))
        schema = {"type": "object", "properties": {"a": {"type": "number"}}}
        self.assertTrue(validate_args(schema, {"a": False}))


class FormTests(unittest.TestCase):
    def test_form_generates_schema(self):
        schema = form_to_params_schema([
            {"name": "text", "type": "text", "required": True, "description": "文本"},
            {"name": "count", "type": "number", "required": False, "description": "次数",
             "default": 2},
            {"name": "loud", "type": "boolean", "description": "是否大写"},
            {"name": "rows", "type": "integer", "required": True},
        ])
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema["required"], ["text", "rows"])
        self.assertEqual(schema["properties"]["text"], {"type": "string", "description": "文本"})
        self.assertEqual(schema["properties"]["count"], {"type": "number", "description": "次数",
                                                         "default": 2})
        self.assertEqual(schema["properties"]["loud"], {"type": "boolean", "description": "是否大写"})
        self.assertEqual(schema["properties"]["rows"], {"type": "integer"})
        self.assertEqual(params_schema_errors(schema), [])

    def test_form_items_wrapper_and_aliases(self):
        schema = form_to_params_schema({"items": [
            {"name": "a", "type": "string"},
            {"name": "b", "type": "bool"},
            {"name": "c", "type": "float"},
        ]})
        self.assertEqual(schema["properties"]["a"]["type"], "string")
        self.assertEqual(schema["properties"]["b"]["type"], "boolean")
        self.assertEqual(schema["properties"]["c"]["type"], "number")
        self.assertNotIn("required", schema)

    def test_invalid_form_items(self):
        cases = [
            ("not-a-list", "列表"),
            ([{"name": "a", "type": "text"}, {"name": "a", "type": "text"}], "重复"),
            ([{"name": "bad name", "type": "text"}], "名称不合法"),
            ([{"name": "a", "type": "object"}], "类型只能是"),
            ([{"name": "a", "type": "number", "default": "x"}], "默认值"),
            ([{"name": "a", "type": "text", "required": "yes"}], "required"),
            (["x"], "必须是对象"),
        ]
        for items, needle in cases:
            with self.subTest(items=items):
                with self.assertRaises(CustomToolError) as ctx:
                    form_to_params_schema(items)
                self.assertIn(needle, str(ctx.exception))

    def test_form_items_roundtrip(self):
        items = [
            {"name": "text", "type": "text", "required": True, "description": "文本"},
            {"name": "loud", "type": "boolean", "required": False, "description": "是否大写"},
        ]
        schema = form_to_params_schema(items)
        self.assertEqual(params_schema_to_form_items(schema), items)

    def test_generated_schema_fits_manifest(self):
        schema = form_to_params_schema([
            {"name": "text", "type": "text", "required": True, "description": "文本"}])
        manifest = validate_manifest(base_manifest(params=schema))
        self.assertEqual(manifest["params"], schema)


class ArgsValidationTests(unittest.TestCase):
    SCHEMA = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "minLength": 2, "maxLength": 5},
            "count": {"type": "integer", "minimum": 1, "maximum": 10},
            "mode": {"type": "string", "enum": ["a", "b"]},
            "tags": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "options": {
                "type": "object",
                "properties": {"limit": {"type": "integer"}},
                "required": ["limit"],
                "additionalProperties": False,
            },
        },
        "required": ["text"],
        "additionalProperties": False,
    }

    def test_valid_args(self):
        args = {"text": "abc", "count": 3, "mode": "a", "tags": ["x"], "options": {"limit": 1}}
        self.assertEqual(validate_args(self.SCHEMA, args), [])
        self.assertEqual(validate_args(self.SCHEMA, {"text": "abc"}), [])

    def test_invalid_args(self):
        cases = [
            ("not-object", "JSON 对象"),
            ({}, "缺少必填参数"),
            ({"text": 3}, "类型应为 string"),
            ({"text": "a"}, "长度不能小于"),
            ({"text": "abcdef"}, "长度不能大于"),
            ({"text": "abc", "count": 0}, "不能小于"),
            ({"text": "abc", "count": 11}, "不能大于"),
            ({"text": "abc", "count": 1.5}, "类型应为 integer"),
            ({"text": "abc", "mode": "c"}, "枚举"),
            ({"text": "abc", "tags": []}, "不能少于"),
            ({"text": "abc", "tags": [1]}, "类型应为 string"),
            ({"text": "abc", "options": {}}, "缺少必填参数"),
            ({"text": "abc", "options": {"limit": 1, "x": 2}}, "不接受这个参数"),
            ({"text": "abc", "extra": 1}, "不接受这个参数"),
        ]
        for args, needle in cases:
            with self.subTest(args=args):
                errors = validate_args(self.SCHEMA, args)
                self.assertTrue(any(needle in item for item in errors), (needle, errors))

    def test_bad_schema_or_args_type(self):
        self.assertTrue(validate_args("bad", {}))
        self.assertTrue(validate_args(self.SCHEMA, []))


class StatsAndRecordTests(unittest.TestCase):
    def test_schema_stats(self):
        schema = {"type": "object", "properties": {
            "text": {"type": "string", "description": "文本"}}, "required": ["text"]}
        stats = schema_stats(schema)
        compact = json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.assertEqual(stats["chars"], len(compact))
        self.assertEqual(stats["bytes"], len(compact.encode("utf-8")))
        self.assertEqual(stats["estimated_tokens"], (len(compact) + 3) // 4)
        self.assertEqual(stats["properties"], 1)
        self.assertEqual(stats["required"], 1)

    def test_public_record_exposes_full_permission_zero_trust(self):
        manifest = validate_manifest(base_manifest(
            suggested={"modes": ["standard"], "min_tier": 2},
            writes={"params": ["path"], "snapshot": True}))
        record = public_record(manifest, path="/data/custom-tools/wordcount")
        self.assertEqual(record["name"], "custom_wordcount")
        self.assertEqual(record["slug"], "wordcount")
        self.assertEqual(record["level"], "full")
        self.assertEqual(record["permission"], "full")
        self.assertEqual(record["source"], "tlh")
        self.assertEqual(record["origin"], "user")
        self.assertEqual(record["tags"], {"standard": 2})
        self.assertEqual(record["trust_counts"], {"t1": 0, "t2": 0, "t3": 0, "t4": 0})
        self.assertTrue(record["approval"])
        self.assertFalse(record["meta"])
        self.assertFalse(record["parallel"])
        self.assertEqual(record["status"], "ready")
        self.assertEqual(record["writes"], {"params": ["path"], "snapshot": True})
        self.assertTrue(record["wants_snapshot"])
        self.assertEqual(record["desc"], record["description"])
        self.assertEqual(record["parameters"], record["params"])
        self.assertEqual(record["schema_stats"], schema_stats(manifest["params"]))
        self.assertEqual(record["params"]["type"], "object")
        json.dumps(record, ensure_ascii=False)  # 必须可序列化

    def test_public_record_disabled_and_openai_tool(self):
        manifest = validate_manifest(base_manifest(enabled=False, description_en="Count."))
        record = public_record(manifest)
        self.assertFalse(record["enabled"])
        self.assertEqual(record["status"], "disabled")
        self.assertEqual(record["path"], "")
        zh = openai_tool(record, "zh")
        en = openai_tool(record, "en")
        self.assertEqual(zh["type"], "function")
        self.assertEqual(zh["function"]["name"], "custom_wordcount")
        self.assertEqual(zh["function"]["description"], record["description"])
        self.assertEqual(en["function"]["description"], "Count.")
        self.assertEqual(zh["function"]["parameters"], record["params"])


if __name__ == "__main__":
    unittest.main()
