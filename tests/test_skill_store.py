# -*- coding: utf-8 -*-
"""`core.skill_store` 行为测试：清单/解析/导入/去重/冲突/删除/引用清理/注入块。

全部使用临时数据根与临时配置，不写仓库 panel/data、不联网。
"""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import config  # noqa: E402
from core import skill_store  # noqa: E402

CONF_TEXT = """[model]
model = models/qwen3.gguf
qa = models/qa.gguf

[server]
alias_qa = QA Card

[gpu]
ctx_size = 8192

[qa]
ctx_size = 8192
"""


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.skills_dir = self.root / "data" / "skills"
        self.builtin_dir = self.root / "builtins"
        self.builtin_dir.mkdir()
        self.uploads = self.root / "uploads"
        self.uploads.mkdir()
        self.conf = self.root / "llama.conf.ini"
        self.conf.write_text(CONF_TEXT, encoding="utf-8")
        for patcher in (
            mock.patch.multiple(skill_store, SKILLS_DIR=self.skills_dir,
                                BUILTIN_DIR=self.builtin_dir),
            mock.patch.object(config, "CONF", self.conf),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def upload(self, name: str, text: str, subdir: str = "") -> Path:
        folder = self.uploads / subdir if subdir else self.uploads
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(text, encoding="utf-8")
        return path

    def import_ok(self, name: str, text: str, subdir: str = "") -> dict:
        result = skill_store.import_paths([str(self.upload(name, text, subdir))])[0]
        self.assertTrue(result["ok"], result)
        return result

    def set_conf(self, text: str) -> None:
        self.conf.write_text(text, encoding="utf-8")


class ListAndParseCase(StoreCase):
    def test_plain_markdown_uses_filename_and_full_body(self):
        text = "# 标题\n\n第一行\n第二行\n"
        result = self.import_ok("my-notes.md", text)
        item = skill_store.get_item(result["id"])
        self.assertEqual(item["name"], "my-notes")
        self.assertEqual(item["description"], "")
        self.assertEqual(item["source"], "user")
        self.assertEqual(item["body"], text.strip())
        self.assertEqual(item["body_chars"], len(text.strip()))
        self.assertEqual(item["parse_error"], "")
        self.assertTrue(item["file_exists"])
        self.assertFalse(item["readonly"])
        self.assertEqual(item["body_preview"], text.strip()[:skill_store.PREVIEW_CHARS])

    def test_frontmatter_name_description_and_body_only(self):
        text = ("---\nname: 文档整理\ndescription: 只用于界面展示的用途说明\n"
                "tags: [docs, writing]\n---\n只把这段作为指令。\n第二行。\n")
        result = self.import_ok("organize.md", text)
        self.assertEqual(result["name"], "文档整理")
        item = skill_store.get_item(result["id"])
        self.assertEqual(item["name"], "文档整理")
        self.assertEqual(item["description"], "只用于界面展示的用途说明")
        self.assertEqual(item["body"], "只把这段作为指令。\n第二行。")
        self.assertNotIn("frontmatter", item["body"])
        self.assertNotIn("description:", item["body"])
        block = skill_store.build_skill_block([result["id"]])
        self.assertIn("只把这段作为指令。\n第二行。", block)
        self.assertIn("文档整理", block)
        self.assertNotIn("只用于界面展示的用途说明", block)
        self.assertNotIn("description:", block)
        self.assertNotIn("name:", block)

    def test_quoted_frontmatter_values(self):
        text = "---\nname: \"带 \\\"引号\\\" 的名字\"\ndescription: '单引号说明'\n---\n正文\n"
        result = self.import_ok("quoted.md", text)
        item = skill_store.get_item(result["id"])
        self.assertEqual(item["name"], '带 "引号" 的名字')
        self.assertEqual(item["description"], "单引号说明")
        self.assertEqual(item["body"], "正文")

    def test_frontmatter_parse_error_keeps_file_with_full_text_fallback(self):
        text = '---\nname: "没有闭合\n---\n正文仍然可用\n'
        result = self.import_ok("broken.md", text)
        item = skill_store.get_item(result["id"])
        self.assertEqual(item["name"], "broken")
        self.assertEqual(item["description"], "")
        self.assertTrue(item["parse_error"])
        self.assertEqual(item["body"], text.strip())
        self.assertEqual(item["body_chars"], len(text.strip()))
        self.assertIn(result["id"], {i["id"] for i in skill_store.list_items()})
        block = skill_store.build_skill_block([result["id"]])
        self.assertIn("正文仍然可用", block)
        self.assertIn("name:", block)  # 回退时整份文本作为正文

    def test_frontmatter_missing_closing_marker_keeps_file(self):
        text = "---\nname: 没写完\n\n正文\n"
        result = self.import_ok("unclosed.md", text)
        item = skill_store.get_item(result["id"])
        self.assertIn("缺少结束标记", item["parse_error"])
        self.assertEqual(item["body"], text.strip())

    def test_list_without_body_has_metadata_fields(self):
        result = self.import_ok("fields.md", "---\nname: 字段\n---\n正文内容\n")
        items = skill_store.list_items()
        item = next(i for i in items if i["id"] == result["id"])
        for key in ("id", "name", "description", "source", "body_chars", "body_preview",
                    "parse_error", "read_error", "file_exists", "readonly"):
            self.assertIn(key, item)
        self.assertNotIn("body", item)
        full = skill_store.list_items(include_body=True)
        self.assertEqual(next(i for i in full if i["id"] == result["id"])["body"], "正文内容")

    def test_empty_and_whitespace_files_are_rejected(self):
        empty = self.root / "empty.md"
        empty.write_bytes(b"")
        blank = self.upload("blank.md", " \n\t\n")
        results = skill_store.import_paths([str(empty), str(blank)])
        self.assertEqual([r["ok"] for r in results], [False, False])
        self.assertEqual([r["code"] for r in results], ["empty", "empty"])
        self.assertEqual(skill_store.list_items(), [])

    def test_frontmatter_only_file_is_rejected_as_empty_body(self):
        result = skill_store.import_paths([str(self.upload("fm.md", "---\nname: x\n---\n"))])[0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "empty_body")
        self.assertEqual(skill_store.list_items(), [])

    def test_invalid_utf8_rejected(self):
        path = self.root / "bad-utf8.md"
        path.write_bytes(b"\xff\xfe\x00bad")
        result = skill_store.import_paths([str(path)])[0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "invalid_utf8")

    def test_bom_is_ignored(self):
        path = self.root / "bom.md"
        path.write_bytes("---\nname: BOM\n---\n正文\n".encode("utf-8-sig"))
        result = skill_store.import_paths([str(path)])[0]
        self.assertTrue(result["ok"], result)
        self.assertEqual(skill_store.get_item(result["id"])["name"], "BOM")

    def test_unknown_id_and_bad_id_raise_not_found(self):
        for ident in ("0" * 64, "../escape", "", "builtin_not-there"):
            with self.subTest(ident=ident):
                with self.assertRaises(skill_store.SkillError) as ctx:
                    skill_store.get_item(ident)
                self.assertEqual(ctx.exception.status, 404)


class BuiltinInventoryCase(unittest.TestCase):
    """真实内置技能：随仓库发布、只读、正文不含危险操作指令。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.skills_dir = Path(tmp.name) / "skills"
        patcher = mock.patch.object(skill_store, "SKILLS_DIR", self.skills_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_builtin_skills_are_shipped_and_read_only(self):
        items = skill_store.list_items()
        by_id = {item["id"]: item for item in items}
        expected = {"builtin_concise-answers", "builtin_code-review", "builtin_explain-clearly"}
        self.assertTrue(expected.issubset(by_id))
        for ident in expected:
            item = by_id[ident]
            self.assertEqual(item["source"], "builtin")
            self.assertTrue(item["readonly"])
            self.assertTrue(item["file_exists"])
            self.assertGreater(item["body_chars"], 0)
            self.assertEqual(item["read_error"], "")
        self.assertEqual(by_id["builtin_concise-answers"]["name"], "简洁回答")
        self.assertEqual(by_id["builtin_code-review"]["name"], "代码审查")
        self.assertEqual(by_id["builtin_explain-clearly"]["name"], "清晰讲解")
        blocks = skill_store.build_skill_block(sorted(expected))
        self.assertIn("=== 技能：简洁回答 ===", blocks)
        self.assertIn("=== 技能：代码审查 ===", blocks)
        self.assertIn("=== 技能：清晰讲解 ===", blocks)
        for word in ("rm -rf", "删除文件", "执行命令", "权限", "审批"):
            self.assertNotIn(word, blocks)

    def test_builtin_cannot_be_deleted(self):
        with self.assertRaises(skill_store.SkillError) as ctx:
            skill_store.delete_item("builtin_concise-answers", confirm=True)
        self.assertEqual(ctx.exception.code, "builtin_readonly")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("builtin_concise-answers",
                      {item["id"] for item in skill_store.list_items()})


class ImportCase(StoreCase):
    def test_non_md_and_missing_are_per_item_errors_valid_items_import(self):
        good = self.upload("good.md", "有效正文")
        txt = self.upload("notes.txt", "不是 markdown")
        bad = self.root / "missing.md"
        results = skill_store.import_paths([str(txt), str(bad), str(good)])
        self.assertEqual([r["ok"] for r in results], [False, False, True])
        self.assertEqual(results[0]["code"], "not_md")
        self.assertEqual(results[1]["code"], "missing")
        self.assertTrue(results[2]["ok"])
        self.assertEqual([i["source"] for i in skill_store.list_items()], ["user"])
        self.assertTrue(good.exists(), "不得删除操作者原始文件")

    def test_directory_with_md_suffix_is_not_a_file(self):
        folder = self.uploads / "folder.md"
        folder.mkdir()
        result = skill_store.import_paths([str(folder)])[0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "not_file")

    def test_dedupe_identical_content(self):
        first = self.import_ok("a.md", "同一份内容\n")
        second_path = self.upload("renamed.md", "同一份内容\n")
        result = skill_store.import_paths([str(second_path)])[0]
        self.assertTrue(result["ok"])
        self.assertTrue(result["duplicate"])
        self.assertFalse(result["created"])
        self.assertEqual(result["id"], first["id"])
        user_items = [i for i in skill_store.list_items() if i["source"] == "user"]
        self.assertEqual(len(user_items), 1)
        self.assertEqual(user_items[0]["filename"], "a.md")
        self.assertEqual(len(list(self.skills_dir.glob("*.md"))), 1)
        self.assertTrue(second_path.exists())

    def test_same_name_different_content_conflicts_without_overwrite(self):
        first = self.import_ok("same.md", "第一份内容", subdir="one")
        second_path = self.upload("same.md", "第二份内容", subdir="two")
        result = skill_store.import_paths([str(second_path)])[0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "name_conflict")
        self.assertEqual(result["conflict_id"], first["id"])
        self.assertEqual(skill_store.get_item(first["id"])["body"], "第一份内容")
        user_items = [i for i in skill_store.list_items() if i["source"] == "user"]
        self.assertEqual(len(user_items), 1)
        self.assertTrue(second_path.exists())
        self.assertEqual(second_path.read_text(encoding="utf-8"), "第二份内容")

    def test_frontmatter_display_name_conflict_is_reported(self):
        first = self.import_ok("one.md", "---\nname: 同名\n---\n第一份")
        second = self.upload("two.md", "---\nname: 同名\n---\n第二份")
        result = skill_store.import_paths([str(second)])[0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "name_conflict")
        self.assertEqual(result["conflict_id"], first["id"])

    def test_uploading_builtin_content_or_name_does_not_overwrite_builtin(self):
        builtin_file = self.builtin_dir / "safe.md"
        builtin_file.write_text("---\nname: 内置安全技能\n---\n内置正文", encoding="utf-8")
        # 注意：内置目录在 setUp 时被替换为临时目录；重新计算其 ID 后测试。
        ident = skill_store._builtin_id("safe.md")
        self.assertIn(ident, {i["id"] for i in skill_store.list_items()})
        same_content = self.upload("copy.md", builtin_file.read_text(encoding="utf-8"))
        result = skill_store.import_paths([str(same_content)])[0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "duplicate_builtin")
        self.assertEqual(result["conflict_id"], ident)
        same_name = self.upload("other.md", "---\nname: 内置安全技能\n---\n不同正文")
        result = skill_store.import_paths([str(same_name)])[0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "name_conflict")
        self.assertEqual(result["conflict_id"], ident)
        self.assertEqual(skill_store.get_item(ident)["body"], "内置正文")
        self.assertFalse([i for i in skill_store.list_items() if i["source"] == "user"])

    def test_size_limit_is_enforced_while_reading(self):
        big = self.upload("big.md", "x" * 500)
        with mock.patch.object(skill_store, "MAX_SKILL_BYTES", 128):
            result = skill_store.import_paths([str(big)])[0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "too_large")
        self.assertEqual(skill_store.list_items(), [])

    def test_missing_file_is_visible_and_reupload_restores_it(self):
        result = self.import_ok("vanish.md", "会消失的内容")
        ident = result["id"]
        managed = self.skills_dir / (ident + ".md")
        self.assertTrue(managed.exists())
        managed.unlink()
        items = skill_store.list_items()
        item = next(i for i in items if i["id"] == ident)
        self.assertFalse(item["file_exists"])
        self.assertTrue(item["read_error"])
        self.assertEqual(item["name"], "vanish")
        self.assertIn(ident, {i["id"] for i in skill_store.list_items(include_body=True)})
        with self.assertRaises(skill_store.SkillError):
            skill_store.get_item(ident)
        with self.assertRaises(skill_store.SkillError):
            skill_store.build_skill_block([ident])
        again = self.upload("vanish.md", "会消失的内容")
        restored = skill_store.import_paths([str(again)])[0]
        self.assertTrue(restored["ok"])
        self.assertTrue(restored["duplicate"])
        self.assertTrue(restored["restored"])
        self.assertTrue(managed.exists())
        self.assertEqual(skill_store.get_item(ident)["body"], "会消失的内容")
        self.assertEqual(skill_store.list_items()[0]["file_exists"], True)

    def test_corrupt_manifest_is_visible_error(self):
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        (self.skills_dir / "index.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(skill_store.SkillError) as ctx:
            skill_store.list_items()
        self.assertEqual(ctx.exception.code, "manifest_corrupt")
        with self.assertRaises(skill_store.SkillError):
            skill_store.build_skill_block(["0" * 64])

    def test_missing_builtin_file_fails_injection_visibly(self):
        path = self.builtin_dir / "gone.md"
        path.write_text("---\nname: 会缺失\ndescription: 内置\n---\n内置正文", encoding="utf-8")
        ident = skill_store._builtin_id(path.name)
        self.assertIn(ident, {i["id"] for i in skill_store.list_items()})
        path.unlink()
        self.assertNotIn(ident, {i["id"] for i in skill_store.list_items()})
        with self.assertRaises(skill_store.SkillError):
            skill_store.build_skill_block([ident])

    def test_list_with_body_always_has_body_for_every_item(self):
        self.builtin_dir.joinpath("ok.md").write_text("内置正文", encoding="utf-8")
        ident = self.import_ok("present.md", "上传正文")["id"]
        (self.skills_dir / (ident + ".md")).unlink()
        items = skill_store.list_items(include_body=True)
        self.assertTrue(items)
        for item in items:
            self.assertIn("body", item)
        missing = next(i for i in items if i["id"] == ident)
        self.assertEqual(missing["body"], "")
        self.assertTrue(missing["read_error"])


class SelectionAndBlockCase(StoreCase):
    def test_card_selection_reads_gpu_for_base_and_tokens_are_trimmed_deduped(self):
        ident = self.import_ok("sel.md", "选择测试")["id"]
        values = {
            "gpu": {"skills_enabled": f" {ident} ,, {ident} "},
            "model": {"qa": "models/qa.gguf"},
            "qa": {"skills_enabled": "builtin_other, other"},
        }
        self.assertEqual(skill_store.card_selection(values, "base"), {"ids": [ident]})
        self.assertEqual(skill_store.card_selection(values, "qa"),
                         {"ids": ["builtin_other", "other"]})
        self.assertEqual(skill_store.card_selection({}, "base"), {"ids": []})

    def test_enabled_specs_resolves_bodies_and_raises_on_unknown(self):
        ident = self.import_ok("enabled.md", "启用正文")["id"]
        values = {"gpu": {"skills_enabled": ident}}
        specs = skill_store.enabled_specs(values, "base")
        self.assertEqual([s["id"] for s in specs], [ident])
        self.assertEqual(specs[0]["body"], "启用正文")
        with self.assertRaises(skill_store.SkillError):
            skill_store.enabled_specs({"gpu": {"skills_enabled": "f" * 64}}, "base")

    def test_block_is_empty_without_ids_and_deterministic(self):
        self.assertEqual(skill_store.build_skill_block([]), "")
        self.assertEqual(skill_store.build_skill_block(""), "")
        self.assertEqual(skill_store.build_skill_block({"skills_enabled": []}), "")
        a = self.import_ok("aaa.md", "甲正文")["id"]
        b = self.import_ok("bbb.md", "乙正文")["id"]
        first = skill_store.build_skill_block([a, b])
        second = skill_store.build_skill_block([b, a, a])
        self.assertEqual(first, second)
        self.assertEqual(first, skill_store.build_skill_block({"skills_enabled": [a, b]}))
        self.assertEqual(first, skill_store.build_skill_block(a + "," + b))
        self.assertIn("甲正文", first)
        self.assertIn("乙正文", first)
        self.assertLess(first.index("甲正文"), first.index("乙正文"))  # 上传项按显示名排序
        self.assertEqual(first.count(skill_store.SKILL_BLOCK_HEADER), 1)

    def test_filename_and_display_name_ordering_is_fixed(self):
        a = self.import_ok("z-last.md", "---\nname: 甲\n---\n第一")["id"]
        b = self.import_ok("a-first.md", "---\nname: 乙\n---\n第二")["id"]
        block = skill_store.build_skill_block([b, a])
        self.assertIn("=== 技能：甲 ===", block)
        self.assertIn("=== 技能：乙 ===", block)
        self.assertLess(block.index("=== 技能：乙 ==="), block.index("=== 技能：甲 ==="))
        self.assertEqual(block, skill_store.build_skill_block([a, b]))

    def test_missing_managed_file_fails_block_and_enabled_specs(self):
        result = self.import_ok("gone.md", "启用后消失")
        ident = result["id"]
        (self.skills_dir / (ident + ".md")).unlink()
        with self.assertRaises(skill_store.SkillError):
            skill_store.build_skill_block([ident])
        with self.assertRaises(skill_store.SkillError):
            skill_store.enabled_specs({"gpu": {"skills_enabled": ident}}, "base")

    def test_unknown_card_reference_fails_block(self):
        with self.assertRaises(skill_store.SkillError) as ctx:
            skill_store.build_skill_block(["a" * 64])
        self.assertEqual(ctx.exception.code, "unknown_skill")


class DeleteAndCleanupCase(StoreCase):
    def test_delete_requires_confirm_and_lists_affected_cards(self):
        ident = self.import_ok("shared.md", "共享技能")["id"]
        self.set_conf(CONF_TEXT.replace(
            "[gpu]\nctx_size = 8192", f"[gpu]\nctx_size = 8192\nskills_enabled = {ident}, keep-me")
            .replace("[qa]\nctx_size = 8192", f"[qa]\nctx_size = 8192\nskills_enabled = {ident}"))
        managed = self.skills_dir / (ident + ".md")
        first = skill_store.delete_item(ident)
        self.assertFalse(first["ok"])
        self.assertTrue(first["need_confirm"])
        affected = {(item["role"], item["label"]) for item in first["affected"]}
        self.assertEqual(affected, {("base", "qwen3"), ("qa", "QA Card")})
        self.assertTrue(managed.exists())
        self.assertIn(ident, json.dumps(config.parse_conf(), ensure_ascii=False))
        second = skill_store.delete_item(ident, confirm=True)
        self.assertTrue(second["ok"])
        self.assertFalse(second["need_confirm"])
        self.assertEqual({i["role"] for i in second["affected"]}, {"base", "qa"})
        self.assertFalse(managed.exists())
        self.assertNotIn(ident, {i["id"] for i in skill_store.list_items()})
        values = config.parse_conf()
        self.assertEqual(values["gpu"]["skills_enabled"], "keep-me")
        self.assertEqual(values["qa"]["skills_enabled"], "")
        self.assertNotIn('"' + ident + '"', json.dumps(values))

    def test_delete_without_references_needs_no_confirm(self):
        ident = self.import_ok("solo.md", "无引用")["id"]
        result = skill_store.delete_item(ident)
        self.assertTrue(result["ok"])
        self.assertFalse(result["need_confirm"])
        self.assertEqual(result["affected"], [])
        self.assertEqual(skill_store.list_items(), [])

    def test_cleanup_refs_removes_all_card_references_and_keeps_other_ids(self):
        ident = self.import_ok("clean.md", "被清理")["id"]
        self.set_conf(CONF_TEXT.replace(
            "[gpu]\nctx_size = 8192", f"[gpu]\nctx_size = 8192\nskills_enabled = {ident},other")
            .replace("[qa]\nctx_size = 8192", f"[qa]\nctx_size = 8192\nskills_enabled = {ident}"))
        affected = skill_store.cleanup_refs(ident)
        self.assertEqual({item["role"] for item in affected}, {"base", "qa"})
        values = config.parse_conf()
        self.assertEqual(values["gpu"]["skills_enabled"], "other")
        self.assertEqual(values["qa"]["skills_enabled"], "")
        self.assertEqual(skill_store.cleanup_refs(ident), [])
        self.assertIn(ident, {i["id"] for i in skill_store.list_items()})

    def test_delete_keeps_original_upload_and_handles_missing_copy(self):
        source = self.upload("keep.md", "原始文件保留")
        ident = skill_store.import_paths([str(source)])[0]["id"]
        (self.skills_dir / (ident + ".md")).unlink()
        result = skill_store.delete_item(ident)
        self.assertTrue(result["ok"])
        self.assertEqual(skill_store.list_items(), [])
        self.assertTrue(source.exists())
        self.assertEqual(source.read_text(encoding="utf-8"), "原始文件保留")

    def test_builtin_prefix_is_not_deletable_even_if_manifest_claims_it(self):
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        (self.skills_dir / "index.json").write_text(
            json.dumps({"version": 1, "items": {"builtin_safe": {"filename": "x.md"}}}),
            encoding="utf-8")
        with self.assertRaises(skill_store.SkillError) as ctx:
            skill_store.delete_item("builtin_safe", confirm=True)
        self.assertEqual(ctx.exception.code, "builtin_readonly")
        with self.assertRaises(skill_store.SkillError):
            skill_store.list_items()


if __name__ == "__main__":
    unittest.main()
