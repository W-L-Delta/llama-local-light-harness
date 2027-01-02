# -*- coding: utf-8 -*-
"""自定义工具注册表单测：创建/校验/启停/更新/删除/跳过坏工具/路径逃逸/并发/原子保存。"""
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import custom_tools, panelpaths  # noqa: E402
from core.custom_tools import CustomToolStore, builtin_tool_names, default_root  # noqa: E402
from core.custom_tools_schema import CustomToolError  # noqa: E402

CODE = (
    "import json, sys\n"
    "args = json.load(sys.stdin)\n"
    "sys.stdout.write(str(args.get('text', '')) + '\\n')\n"
)


def make_dir_link(link, target):
    """符号链接优先；Windows 无权限时改用同权限要求的 junction。"""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            return True
        except Exception:  # noqa: BLE001
            return False
    return False


class StoreTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ct-store-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "custom-tools"
        self.workspace = self.base / "ws"
        self.workspace.mkdir()
        self.store = CustomToolStore(root=self.root)

    def payload(self, name="wordcount", **overrides):
        data = {
            "name": name,
            "display_name": "字数统计",
            "description": "统计文本字数；何时用：需要计数时。",
            "form": [
                {"name": "text", "type": "text", "required": True, "description": "文本"},
                {"name": "path", "type": "text", "description": "可选输出路径"},
            ],
            "suggested": {"modes": ["standard"], "min_tier": 2},
            "writes": {"params": ["path"], "snapshot": True},
        }
        data.update(overrides)
        return data

    def create(self, name="wordcount", code=CODE, **overrides):
        return self.store.create(self.payload(name, **overrides), code)

    def write_tool_dir(self, slug, manifest_text, code_text=CODE):
        target = self.root / slug
        target.mkdir(parents=True, exist_ok=True)
        (target / "tool.json").write_bytes(manifest_text.encode("utf-8"))
        if code_text is not None:
            (target / "tool.py").write_bytes(code_text.encode("utf-8"))
        return target

    def manifest_text(self, slug, **overrides):
        data = {
            "schema": 1,
            "name": f"custom_{slug}",
            "display_name": slug,
            "description": "测试工具",
            "params": {"type": "object", "properties": {}},
        }
        data.update(overrides)
        return json.dumps(data, ensure_ascii=False)


class CreateAndReadTests(StoreTestBase):
    def test_create_writes_files_and_exposes_metadata(self):
        record = self.create()
        self.assertEqual(record["name"], "custom_wordcount")
        self.assertEqual(record["slug"], "wordcount")
        self.assertEqual(record["display_name"], "字数统计")
        self.assertEqual(record["level"], "full")
        self.assertEqual(record["permission"], "full")
        self.assertEqual(record["source"], "tlh")
        self.assertEqual(record["origin"], "user")
        self.assertEqual(record["tags"], {"standard": 2})
        self.assertEqual(record["trust_counts"], {"t1": 0, "t2": 0, "t3": 0, "t4": 0})
        self.assertTrue(record["approval"])
        self.assertFalse(record["meta"])
        self.assertEqual(record["status"], "ready")
        self.assertEqual(record["version"], 1)
        self.assertTrue(record["created_at"])
        self.assertTrue(record["updated_at"])
        self.assertEqual(record["timeout_ms"], 30000)
        self.assertEqual(record["output_chars"], 8000)
        self.assertEqual(record["writes"], {"params": ["path"], "snapshot": True})
        tool_dir = self.root / "wordcount"
        self.assertEqual((tool_dir / "tool.py").read_text(encoding="utf-8"), CODE)
        manifest = json.loads((tool_dir / "tool.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], 1)
        self.assertEqual(manifest["name"], "custom_wordcount")
        self.assertEqual(manifest["permission"], "full")
        self.assertTrue(manifest["enabled"])
        self.assertEqual(manifest["version"], 1)
        self.assertEqual(manifest["params"]["required"], ["text"])
        self.assertEqual(manifest["suggested"], {"modes": ["standard"], "min_tier": 2})

    def test_load_read_source_scan_and_views(self):
        self.create()
        self.assertEqual(self.store.load("custom_wordcount")["name"], "custom_wordcount")
        self.assertEqual(self.store.load("wordcount")["name"], "custom_wordcount")
        self.assertEqual(self.store.read_source("custom_wordcount"), CODE)
        self.assertTrue(self.store.exists("wordcount"))
        scan = self.store.scan()
        self.assertEqual(scan["counts"], {"total": 1, "valid": 1, "enabled": 1,
                                          "disabled": 0, "error": 0})
        self.assertEqual(scan["tools"][0]["name"], "custom_wordcount")
        surface = self.store.surface_records()
        self.assertEqual(len(surface), 1)
        self.assertEqual(surface[0]["name"], "custom_wordcount")
        self.assertEqual(surface[0]["source"], "tlh")
        self.assertEqual(surface[0]["level"], "full")
        self.assertEqual(surface[0]["tags"], {"standard": 2})
        self.assertEqual(surface[0]["origin"], "user")
        self.assertEqual(len(self.store.catalog_entries()), 1)
        tools = self.store.openai_tools("zh")
        self.assertEqual(tools[0]["type"], "function")
        self.assertEqual(tools[0]["function"]["name"], "custom_wordcount")
        self.assertIn("统计文本字数", tools[0]["function"]["description"])
        self.assertEqual(tools[0]["function"]["parameters"],
                         self.store.load("wordcount")["params"])

    def test_default_root_is_data_dir_custom_tools(self):
        with tempfile.TemporaryDirectory(prefix="ct-default-") as td:
            fake_data = Path(td) / "data"
            with mock.patch.object(panelpaths, "DATA_DIR", fake_data):
                self.assertEqual(default_root(), fake_data / "custom-tools")
                self.assertFalse((fake_data / "custom-tools").exists())
        self.assertEqual(Path(default_root()), Path(panelpaths.DATA_DIR) / "custom-tools")

    def test_auto_prefix_and_slug_input(self):
        record = self.store.create({"slug": "demo", "description": "d", "form": []}, CODE)
        self.assertEqual(record["name"], "custom_demo")
        self.assertTrue((self.root / "demo" / "tool.json").is_file())
        with self.assertRaises(CustomToolError) as ctx:
            self.store.create({"name": "BadName", "description": "d"}, CODE)
        self.assertEqual(ctx.exception.code, "invalid_name")

    def test_create_conflicts_and_bad_payload(self):
        self.create()
        for name in ("wordcount", "custom_wordcount"):
            with self.subTest(name=name):
                with self.assertRaises(CustomToolError) as ctx:
                    self.create(name=name)
                self.assertEqual(ctx.exception.code, "already_exists")
        with self.assertRaises(CustomToolError) as ctx:
            self.store.create({"name": "a", "slug": "b", "description": "d"}, CODE)
        self.assertEqual(ctx.exception.code, "invalid_payload")
        with self.assertRaises(CustomToolError) as ctx:
            self.create(notes="typo")
        self.assertEqual(ctx.exception.code, "invalid_payload")
        with self.assertRaises(CustomToolError) as ctx:
            self.create(name="nocode", code=None)
        self.assertEqual(ctx.exception.code, "invalid_code")
        self.assertFalse((self.root / "nocode").exists())

    def test_invalid_code_and_permission_do_not_create_dir(self):
        with self.assertRaises(CustomToolError) as ctx:
            self.store.create(self.payload("broken"), "def broken(:\n")
        self.assertEqual(ctx.exception.code, "invalid_code")
        self.assertIn("行", str(ctx.exception))
        self.assertFalse((self.root / "broken").exists())
        with self.assertRaises(CustomToolError) as ctx:
            self.create(permission="read")
        self.assertEqual(ctx.exception.code, "invalid_manifest")
        self.assertEqual(ctx.exception.field, "permission")
        self.assertFalse((self.root / "wordcount").exists())

    def test_builtin_names_are_reported_and_reserved(self):
        names = builtin_tool_names()
        self.assertIn("read_file", names)
        self.assertIn("run_command_bg", names)
        with mock.patch.object(custom_tools, "_reserved_names",
                               return_value=frozenset({"custom_wordcount"})):
            with self.assertRaises(CustomToolError) as ctx:
                self.create()
            self.assertEqual(ctx.exception.code, "invalid_manifest")
            self.assertIn("内置工具", str(ctx.exception))
        self.assertFalse((self.root / "wordcount").exists())


class BrokenToolTests(StoreTestBase):
    def test_bad_tools_are_skipped_and_reported(self):
        self.create("good")
        self.write_tool_dir("badjson", "{not json")
        self.write_tool_dir("badfield", self.manifest_text("badfield", permission="read"))
        self.write_tool_dir("badcode", self.manifest_text("badcode"), "def broken(:\n")
        self.write_tool_dir("mismatch", self.manifest_text("other"))
        self.write_tool_dir("missing", self.manifest_text("missing"), None)
        self.write_tool_dir("dupe", '{"schema": 1, "schema": 1, "name": "custom_dupe"}')
        scan = self.store.scan()
        self.assertEqual([item["name"] for item in scan["tools"]], ["custom_good"])
        self.assertEqual(scan["counts"]["error"], 6)
        self.assertEqual(scan["counts"]["total"], 7)
        by_slug = {item["slug"]: item for item in scan["errors"]}
        self.assertIn("JSON 语法错误", by_slug["badjson"]["error"])
        self.assertEqual(by_slug["badfield"]["errors"][0]["field"], "permission")
        self.assertEqual(by_slug["badcode"]["errors"][0]["field"], "tool.py")
        self.assertIn("第 1 行", by_slug["badcode"]["error"])
        self.assertIn("目录", by_slug["mismatch"]["error"])
        self.assertIn("缺少 tool.py", by_slug["missing"]["error"])
        self.assertIn("重复的键", by_slug["dupe"]["error"])
        for slug in ("badjson", "badfield", "badcode", "mismatch", "missing", "dupe"):
            with self.subTest(slug=slug):
                with self.assertRaises(CustomToolError) as ctx:
                    self.store.load(slug)
                self.assertEqual(ctx.exception.code, "invalid_tool")
                self.assertTrue(ctx.exception.errors)
        self.assertEqual(self.store.load("good")["name"], "custom_good")

    def test_non_tool_entries_are_ignored(self):
        self.create("good")
        (self.root / "README.md").write_text("说明", encoding="utf-8")
        (self.root / "BadName").mkdir()
        (self.root / ".hidden").mkdir()
        (self.root / "not_a_tool.txt").write_text("x", encoding="utf-8")
        scan = self.store.scan()
        self.assertEqual(scan["counts"]["total"], 1)
        self.assertEqual(scan["counts"]["error"], 0)

    def test_read_source_works_when_manifest_is_broken(self):
        self.write_tool_dir("draft", "{bad", "print('hi')\n")
        self.assertEqual(self.store.read_source("draft"), "print('hi')\n")
        with self.assertRaises(CustomToolError):
            self.store.update("draft", {"description": "new"})

    def test_scan_and_errors_are_json_serializable(self):
        self.create("good")
        self.write_tool_dir("bad", "{bad")
        scan = self.store.scan()
        text = json.dumps(scan, ensure_ascii=False)
        self.assertIn("custom_good", text)
        self.assertIn("bad", text)
        self.assertIsInstance(scan["tools"][0]["path"], str)
        json.dumps(self.store.surface_records(), ensure_ascii=False)


class LifecycleTests(StoreTestBase):
    def test_disable_enable_and_version(self):
        record = self.create()
        self.assertEqual(record["version"], 1)
        with mock.patch.object(custom_tools, "_now_iso", return_value="2030-01-01T00:00:00Z"):
            disabled = self.store.disable("wordcount")
        self.assertFalse(disabled["enabled"])
        self.assertEqual(disabled["status"], "disabled")
        self.assertEqual(disabled["version"], 2)
        self.assertEqual(disabled["updated_at"], "2030-01-01T00:00:00Z")
        self.assertEqual(disabled["created_at"], record["created_at"])
        self.assertEqual(self.store.surface_records(), [])
        self.assertEqual(self.store.openai_tools(), [])
        self.assertEqual(len(self.store.catalog_entries()), 1)
        self.assertEqual(len(self.store.catalog_entries(include_disabled=False)), 0)
        with mock.patch.object(custom_tools, "_now_iso", return_value="2030-01-02T00:00:00Z"):
            enabled = self.store.enable("custom_wordcount")
        self.assertTrue(enabled["enabled"])
        self.assertEqual(enabled["version"], 3)
        self.assertEqual(enabled["updated_at"], "2030-01-02T00:00:00Z")
        self.assertEqual(len(self.store.surface_records()), 1)
        with self.assertRaises(CustomToolError) as ctx:
            self.store.set_enabled("wordcount", "yes")
        self.assertEqual(ctx.exception.code, "invalid_payload")

    def test_update_manifest_code_and_noop(self):
        first = self.create()
        with mock.patch.object(custom_tools, "_now_iso", return_value="2030-02-01T00:00:00Z"):
            second = self.store.update(
                "wordcount", {"description": "新的说明", "display_name": "新名字"},
                "print('new')\n")
        self.assertEqual(second["version"], 2)
        self.assertEqual(second["description"], "新的说明")
        self.assertEqual(second["display_name"], "新名字")
        self.assertEqual(second["created_at"], first["created_at"])
        self.assertEqual(second["updated_at"], "2030-02-01T00:00:00Z")
        self.assertEqual(self.store.read_source("wordcount"), "print('new')\n")
        self.assertEqual(second["tags"], first["tags"])
        before = self.store.load("wordcount")
        noop = self.store.update("wordcount", {"description": "新的说明"})
        self.assertEqual(noop["version"], before["version"])
        self.assertEqual(noop["updated_at"], before["updated_at"])

    def test_update_form_regenerates_params(self):
        self.create()
        form = [{"name": "name", "type": "text", "required": True, "description": "名字"}]
        updated = self.store.update("wordcount", {"form": form})
        self.assertEqual(updated["params"]["properties"], {
            "name": {"type": "string", "description": "名字"}})
        self.assertEqual(updated["params"]["required"], ["name"])
        self.assertEqual(updated["version"], 2)
        self.assertFalse(updated["writes"]["params"])
        self.assertTrue(updated["writes"]["snapshot"])

    def test_update_name_is_locked(self):
        self.create()
        with self.assertRaises(CustomToolError) as ctx:
            self.store.update("wordcount", {"name": "custom_other"})
        self.assertEqual(ctx.exception.code, "name_locked")
        self.assertTrue((self.root / "wordcount" / "tool.py").is_file())
        with self.assertRaises(CustomToolError) as ctx:
            self.store.update("wordcount", {"slug": "other"})
        self.assertEqual(ctx.exception.code, "name_locked")

    def test_invalid_update_leaves_files_untouched(self):
        self.create()
        code_before = self.store.read_source("wordcount")
        manifest_before = (self.root / "wordcount" / "tool.json").read_text(encoding="utf-8")
        for payload in ({"timeout_ms": 99}, {"permission": "read"},
                        {"suggested": {"modes": ["nope"]}}, {"unknown": 1}):
            with self.subTest(payload=payload):
                with self.assertRaises(CustomToolError):
                    self.store.update("wordcount", payload)
                self.assertEqual((self.root / "wordcount" / "tool.json").read_text(encoding="utf-8"),
                                 manifest_before)
        with self.assertRaises(CustomToolError) as ctx:
            self.store.update("wordcount", {"description": "x"}, "def broken(:\n")
        self.assertEqual(ctx.exception.code, "invalid_code")
        self.assertEqual(self.store.read_source("wordcount"), code_before)
        self.assertEqual(self.store.load("wordcount")["version"], 1)

    def test_delete_removes_only_that_tool(self):
        self.create("keep")
        self.create("drop")
        outside = self.base / "outside.txt"
        outside.write_text("keep me", encoding="utf-8")
        with self.assertRaises(CustomToolError) as ctx:
            self.store.delete("../outside")
        self.assertEqual(ctx.exception.code, "invalid_name")
        self.assertTrue(outside.is_file())
        result = self.store.delete("custom_drop")
        self.assertEqual(result, {"ok": True, "name": "custom_drop", "slug": "drop",
                                  "deleted": True})
        self.assertFalse((self.root / "drop").exists())
        self.assertTrue((self.root / "keep" / "tool.json").is_file())
        with self.assertRaises(CustomToolError) as ctx:
            self.store.delete("drop")
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertTrue(outside.is_file())
        self.assertEqual(self.store.scan()["counts"]["valid"], 1)


class SafetyTests(StoreTestBase):
    def test_failed_create_manifest_write_cleans_up(self):
        real_write = custom_tools._atomic_write_text

        def flaky(path, text):
            if path.name == "tool.json":
                raise OSError("disk full")
            return real_write(path, text)

        with mock.patch.object(custom_tools, "_atomic_write_text", side_effect=flaky):
            with self.assertRaises(CustomToolError) as ctx:
                self.create()
            self.assertEqual(ctx.exception.code, "io_error")
        self.assertFalse((self.root / "wordcount").exists())
        self.assertEqual(self.store.scan()["counts"]["total"], 0)
        self.assertEqual(self.create()["version"], 1)

    def test_update_manifest_failure_restores_old_code(self):
        self.create()
        real_write = custom_tools._atomic_write_text

        def flaky(path, text):
            if path.name == "tool.json":
                raise OSError("disk full")
            return real_write(path, text)

        with mock.patch.object(custom_tools, "_atomic_write_text", side_effect=flaky):
            with self.assertRaises(CustomToolError) as ctx:
                self.store.update("wordcount", {"description": "新说明"}, "print('new')\n")
            self.assertEqual(ctx.exception.code, "io_error")
        self.assertEqual(self.store.read_source("wordcount"), CODE)
        current = self.store.load("wordcount")
        self.assertEqual(current["version"], 1)
        self.assertEqual(current["description"], self.payload()["description"])

    def test_directory_link_escape_is_rejected(self):
        outside = self.base / "outside-tool"
        outside.mkdir()
        (outside / "tool.json").write_text(self.manifest_text("outside-tool"), encoding="utf-8")
        (outside / "tool.py").write_text(CODE, encoding="utf-8")
        self.root.mkdir(parents=True, exist_ok=True)
        link = self.root / "evil"
        if not make_dir_link(link, outside):
            self.skipTest("当前环境不能创建符号链接/联接")
        scan = self.store.scan()
        self.assertEqual(scan["tools"], [])
        self.assertEqual(scan["counts"]["error"], 1)
        self.assertIn("符号链接", scan["errors"][0]["error"])
        with self.assertRaises(CustomToolError) as ctx:
            self.store.load("evil")
        self.assertEqual(ctx.exception.code, "invalid_tool")
        with self.assertRaises(CustomToolError) as ctx:
            self.store.delete("evil")
        self.assertEqual(ctx.exception.code, "invalid_tool")
        self.assertTrue((outside / "tool.py").is_file())
        self.assertTrue((outside / "tool.json").is_file())

    def test_file_link_target_is_rejected(self):
        self.create()
        outside_code = self.base / "outside.py"
        outside_code.write_text("print('outside')\n", encoding="utf-8")
        target = self.root / "wordcount" / "tool.py"
        target.unlink()
        try:
            os.symlink(outside_code, target)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不能创建文件符号链接")
        with self.assertRaises(CustomToolError) as ctx:
            self.store.read_source("wordcount")
        self.assertIn("符号链接", str(ctx.exception))
        with self.assertRaises(CustomToolError) as ctx:
            self.store.load("wordcount")
        self.assertEqual(ctx.exception.code, "invalid_tool")

    def test_concurrent_updates_do_not_lose_writes(self):
        self.create()
        total = 8

        def job(index):
            return self.store.update("wordcount", {"description": f"并发说明 {index}"})

        with ThreadPoolExecutor(max_workers=total) as pool:
            results = list(pool.map(job, range(total)))
        final = self.store.load("wordcount")
        self.assertEqual(final["version"], 1 + total)
        self.assertEqual(sorted(item["version"] for item in results),
                         list(range(2, total + 2)))
        self.assertIn(final["description"], {f"并发说明 {i}" for i in range(total)})

    def test_concurrent_create_has_single_winner(self):
        def job(_index):
            try:
                return self.store.create(self.payload("race"), CODE)["version"]
            except CustomToolError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(job, range(6)))
        self.assertEqual(results.count(1), 1)
        self.assertEqual(results.count("already_exists"), 5)
        self.assertEqual(self.store.load("race")["name"], "custom_race")


if __name__ == "__main__":
    unittest.main()
