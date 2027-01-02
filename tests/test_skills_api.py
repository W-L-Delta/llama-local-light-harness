# -*- coding: utf-8 -*-
"""`api.post_skills` 行为测试：路由表、清单/详情/导入/删除的响应与错误映射。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import config  # noqa: E402
from api import post_skills  # noqa: E402
from core import skill_store  # noqa: E402

CONF_TEXT = """[model]
model = models/qwen3.gguf

[gpu]
ctx_size = 8192
"""


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = 200
        self.calls = []

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status
        self.calls.append(("json", status))
        return payload

    def _error(self, message, status=400):
        self.payload = {"error": message}
        self.status = status
        self.calls.append(("error", status))
        return self.payload


class SkillsApiCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.skills_dir = self.root / "data" / "skills"
        self.builtin_dir = self.root / "builtins"
        self.builtin_dir.mkdir()
        (self.builtin_dir / "one.md").write_text(
            "---\nname: 内置一\n---\n内置正文\n", encoding="utf-8")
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

    def call(self, handler, path, payload):
        h = FakeHandler()
        handler(h, path, payload, None)
        return h

    def upload(self, name: str, text: str) -> Path:
        path = self.uploads / name
        path.write_text(text, encoding="utf-8")
        return path

    def import_ok(self, name: str, text: str) -> str:
        h = self.call(post_skills.post_skills_import, "/api/skills/import",
                      {"paths": [str(self.upload(name, text))]})
        self.assertEqual(h.status, 200)
        self.assertTrue(h.payload["ok"], h.payload)
        return h.payload["results"][0]["id"]

    def set_conf(self, text: str) -> None:
        self.conf.write_text(text, encoding="utf-8")

    def test_routes_exported(self):
        self.assertEqual(set(post_skills.ROUTES), {
            "/api/skills/list", "/api/skills/get", "/api/skills/import",
            "/api/skills/delete",
        })
        for path, fn in post_skills.ROUTES.items():
            self.assertTrue(callable(fn), path)

    def test_list_returns_metadata_without_body(self):
        ident = self.import_ok("meta.md", "---\nname: 元数据\ndescription: 说明\n---\n正文\n")
        h = self.call(post_skills.post_skills_list, "/api/skills/list", {})
        self.assertEqual(h.status, 200)
        self.assertTrue(h.payload["ok"])
        skills = h.payload["skills"]
        self.assertEqual({s["source"] for s in skills}, {"builtin", "user"})
        for item in skills:
            self.assertNotIn("body", item)
            for key in ("id", "name", "description", "source", "body_chars",
                        "body_preview", "parse_error", "read_error", "file_exists",
                        "readonly"):
                self.assertIn(key, item)
        user = next(s for s in skills if s["id"] == ident)
        self.assertEqual(user["name"], "元数据")
        self.assertEqual(user["description"], "说明")
        self.assertEqual(user["body_chars"], len("正文"))
        self.assertTrue(user["file_exists"])
        self.assertFalse(user["readonly"])

    def test_get_returns_full_body_and_preview(self):
        ident = self.import_ok("detail.md", "完整正文第一行\n第二行\n")
        h = self.call(post_skills.post_skills_get, "/api/skills/get", {"id": ident})
        self.assertEqual(h.status, 200)
        skill = h.payload["skill"]
        self.assertEqual(skill["body"], "完整正文第一行\n第二行")
        self.assertEqual(skill["body_preview"], skill["body"])
        self.assertEqual(skill["id"], ident)
        self.assertEqual(skill["source"], "user")

    def test_get_errors(self):
        h = self.call(post_skills.post_skills_get, "/api/skills/get", {})
        self.assertEqual(h.status, 400)
        self.assertIn("error", h.payload)
        h = self.call(post_skills.post_skills_get, "/api/skills/get", {"id": "0" * 64})
        self.assertEqual(h.status, 404)
        h = self.call(post_skills.post_skills_get, "/api/skills/get", None)
        self.assertEqual(h.status, 400)

    def test_import_mixed_batch_reports_each_item_and_keeps_valid(self):
        good = self.upload("good.md", "有效正文")
        txt = self.upload("bad.txt", "不是 md")
        empty = self.root / "empty.md"
        empty.write_bytes(b"")
        h = self.call(post_skills.post_skills_import, "/api/skills/import", {
            "paths": [str(good), str(txt), str(empty)],
        })
        self.assertEqual(h.status, 200)
        self.assertFalse(h.payload["ok"])
        self.assertEqual(h.payload["imported"], 1)
        self.assertEqual(h.payload["failed"], 2)
        results = h.payload["results"]
        self.assertEqual([r["ok"] for r in results], [True, False, False])
        self.assertEqual(results[1]["code"], "not_md")
        self.assertEqual(results[2]["code"], "empty")
        self.assertIn("error", results[1])
        self.assertIn("not_md", results[1]["code"])
        user = [i for i in h.payload["items"] if i["source"] == "user"]
        self.assertEqual(len(user), 1)
        self.assertEqual(user[0]["id"], results[0]["id"])
        self.assertEqual(user[0]["name"], "good")
        self.assertTrue(good.exists())

    def test_import_requires_paths_array(self):
        for payload in (None, {}, {"paths": "not-a-list"}, {"paths": {"a": "b"}}):
            with self.subTest(payload=payload):
                h = self.call(post_skills.post_skills_import, "/api/skills/import", payload)
                self.assertEqual(h.status, 400)
                self.assertIn("error", h.payload)

    def test_import_empty_paths_is_noop(self):
        h = self.call(post_skills.post_skills_import, "/api/skills/import", {"paths": []})
        self.assertEqual(h.status, 200)
        self.assertTrue(h.payload["ok"])
        self.assertEqual(h.payload["results"], [])
        self.assertEqual(h.payload["imported"], 0)

    def test_delete_with_references_returns_need_confirm_http_200(self):
        ident = self.import_ok("used.md", "被卡引用")
        self.set_conf(CONF_TEXT.replace(
            "[gpu]\nctx_size = 8192",
            f"[gpu]\nctx_size = 8192\nskills_enabled = {ident}"))
        managed = self.skills_dir / (ident + ".md")
        h = self.call(post_skills.post_skills_delete, "/api/skills/delete", {"id": ident})
        self.assertEqual(h.status, 200)
        self.assertFalse(h.payload["ok"])
        self.assertTrue(h.payload["need_confirm"])
        self.assertEqual([a["role"] for a in h.payload["affected"]], ["base"])
        self.assertTrue(managed.exists(), "未确认前不得删除")
        self.assertIn(ident, self.conf.read_text(encoding="utf-8"))

        h = self.call(post_skills.post_skills_delete, "/api/skills/delete",
                      {"id": ident, "confirm": "false"})
        self.assertEqual(h.status, 200)
        self.assertTrue(h.payload["need_confirm"])
        self.assertTrue(managed.exists(), '"false" 不能当成已确认')

        h = self.call(post_skills.post_skills_delete, "/api/skills/delete",
                      {"id": ident, "confirm": True})
        self.assertEqual(h.status, 200)
        self.assertTrue(h.payload["ok"])
        self.assertFalse(h.payload["need_confirm"])
        self.assertTrue(h.payload["removed"])
        self.assertFalse(managed.exists())
        self.assertNotIn(ident, self.conf.read_text(encoding="utf-8"))
        self.assertEqual(self.conf.read_text(encoding="utf-8").count("skills_enabled = "), 1)

    def test_delete_builtin_and_unknown_map_to_400_and_404(self):
        h = self.call(post_skills.post_skills_delete, "/api/skills/delete", {"id": "builtin_one"})
        self.assertEqual(h.status, 400)
        self.assertIn("只读", h.payload["error"])
        h = self.call(post_skills.post_skills_delete, "/api/skills/delete", {"id": "0" * 64})
        self.assertEqual(h.status, 404)
        h = self.call(post_skills.post_skills_delete, "/api/skills/delete", {})
        self.assertEqual(h.status, 400)
        self.assertTrue((self.builtin_dir / "one.md").exists())

    def test_missing_managed_file_is_visible_in_list_and_get_404(self):
        ident = self.import_ok("lost.md", "会丢失")
        (self.skills_dir / (ident + ".md")).unlink()
        h = self.call(post_skills.post_skills_list, "/api/skills/list", {})
        item = next(i for i in h.payload["skills"] if i["id"] == ident)
        self.assertFalse(item["file_exists"])
        self.assertTrue(item["read_error"])
        h = self.call(post_skills.post_skills_get, "/api/skills/get", {"id": ident})
        self.assertEqual(h.status, 404)
        self.assertIn("缺失", h.payload["error"])

    def test_corrupt_manifest_maps_to_400_error(self):
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        (self.skills_dir / "index.json").write_text("{broken", encoding="utf-8")
        h = self.call(post_skills.post_skills_list, "/api/skills/list", {})
        self.assertEqual(h.status, 400)
        self.assertIn("index.json", h.payload["error"])


if __name__ == "__main__":
    unittest.main()
