# -*- coding: utf-8 -*-
"""全局 LoRA 清单存储（panel/core/lora_store.py）的行为测试。

覆盖：去重/同名冲突/坏文件/空文件/元数据不可读不拒绝/缺失状态/删除确认与清理/
scale 边界与坏值回退/卡选择与 enabled_specs/update_scale 只改单项/LLAMA_PANEL_DATA 口径。
全部用临时目录与临时配置，不写仓库 panel/data、不联网、不碰 live。
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))

try:
    from _gguf import build, kv_str  # noqa: E402
except ImportError:  # `-m unittest tests.x` 包模式
    from tests._gguf import build, kv_str  # noqa: E402
import config  # noqa: E402
from core import card_loraconf, lora_store  # noqa: E402
from core.lora_store import LoraError  # noqa: E402


def good_gguf(path, arch="qwen2", name="Base"):
    path.write_bytes(build([], [kv_str("general.architecture", arch),
                                kv_str("general.name", name)]))
    return path


class _StoreBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-store-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.data = self.tmp / "data"
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text("[model]\nmodel = m.gguf\n[gpu]\n", encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {"LLAMA_PANEL_DATA": str(self.data)})
        self._env.start()
        self.addCleanup(self._env.stop)
        self._conf = mock.patch.object(config, "CONF", self.conf)
        self._conf.start()
        self.addCleanup(self._conf.stop)
        self._backup = mock.patch.object(config, "BACKUP_DIR", self.tmp / "backups")
        self._backup.start()
        self.addCleanup(self._backup.stop)
        lora_store.set_data_dir(None)

    def write_conf(self, text):
        self.conf.write_text(text, encoding="utf-8")

    def conf_values(self):
        return config.parse_conf()

    def make_src(self, name, content=b"GGUF-fake-content", sub="src"):
        folder = self.tmp / sub
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_bytes(content)
        return path


class ImportTest(_StoreBase):
    def test_import_valid_records_metadata_and_keeps_original(self):
        src = good_gguf(self.tmp / "Qwen-Q4-lora.gguf")
        results = lora_store.import_paths([str(src)])
        self.assertEqual(len(results), 1)
        row = results[0]
        self.assertTrue(row["ok"], row)
        self.assertRegex(row["id"], r"^lora_[0-9a-f]{16}$")
        self.assertFalse(row["deduplicated"])
        self.assertEqual(row["name"], "Qwen-Q4-lora.gguf")
        items = lora_store.list_items()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["sha256"], hashlib.sha256(src.read_bytes()).hexdigest())
        self.assertEqual(item["size"], src.stat().st_size)
        self.assertTrue(item["created_at"])
        self.assertEqual(item["arch"], "qwen2")
        self.assertEqual(item["base"], "Base")
        self.assertTrue(item["file_exists"])
        self.assertFalse(item["missing"])
        self.assertEqual(item["status"], "ok")
        self.assertTrue(Path(item["path"]).is_absolute())
        self.assertTrue(Path(item["path"]).is_file())
        self.assertTrue(Path(item["path"]).resolve().is_relative_to((self.data / "loras").resolve()))
        self.assertIn(b"GGUF", src.read_bytes())  # 源文件未被移动/删除
        self.assertTrue(lora_store.get_item(row["id"])["file_exists"])
        self.assertIsNone(lora_store.get_item("lora_missing"))

    def test_same_content_dedupes_by_sha256(self):
        src = self.make_src("first.gguf", b"same-bytes")
        other = self.make_src("second-name.gguf", b"same-bytes")
        r1 = lora_store.import_paths([str(src)])[0]
        r2 = lora_store.import_paths([str(other)])[0]
        r3 = lora_store.import_paths([str(src)])[0]
        self.assertTrue(r1["ok"] and r2["ok"] and r3["ok"])
        self.assertFalse(r1["deduplicated"])
        self.assertTrue(r2["deduplicated"])
        self.assertTrue(r3["deduplicated"])
        self.assertEqual(r1["id"], r2["id"])
        self.assertEqual(r1["id"], r3["id"])
        self.assertEqual(r2["name"], "first.gguf")  # 去重不覆盖已有显示名
        self.assertEqual(len(lora_store.list_items()), 1)
        self.assertEqual(len(list((self.data / "loras" / "files").glob("*.gguf"))), 1)

    def test_same_name_different_content_conflicts_without_overwrite(self):
        a = self.make_src("same.gguf", b"content-A", sub="a")
        b = self.make_src("same.gguf", b"content-B", sub="b")
        r1 = lora_store.import_paths([str(a)])[0]
        r2 = lora_store.import_paths([str(b)])[0]
        self.assertTrue(r1["ok"], r1)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["code"], "name_conflict")
        self.assertIn("同名", r2["error"])
        self.assertEqual(r2["id"], r1["id"])
        items = lora_store.list_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(Path(items[0]["path"]).read_bytes(), b"content-A")

    def test_bad_items_are_reported_individually_and_good_item_still_imports(self):
        good = self.make_src("good.gguf", b"good-bytes")
        missing = self.tmp / "missing.gguf"
        folder = self.tmp / "adir.gguf"
        folder.mkdir()
        txt = self.make_src("note.txt", b"hello")
        empty = self.make_src("empty.gguf", b"")
        results = lora_store.import_paths(
            [str(missing), str(folder), str(txt), str(empty), "", str(good)])
        codes = [row.get("code") for row in results]
        self.assertEqual(codes, ["missing", "not_file", "not_gguf", "empty", "empty_path", None])
        self.assertTrue(results[-1]["ok"])
        self.assertFalse(results[0]["ok"])
        self.assertIn("目录", results[1]["error"])
        self.assertIn(".gguf", results[2]["error"])
        self.assertIn("为空", results[3]["error"])
        self.assertEqual([i["name"] for i in lora_store.list_items()], ["good.gguf"])

    def test_unreadable_source_is_per_item_error(self):
        a = self.make_src("a.gguf", b"aaa")
        b = self.make_src("b.gguf", b"bbb")
        real_hash = lora_store._hash_file
        calls = {"n": 0}

        def flaky(path):
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError("denied")
            return real_hash(path)

        with mock.patch.object(lora_store, "_hash_file", side_effect=flaky):
            results = lora_store.import_paths([str(a), str(b)])
        self.assertFalse(results[0]["ok"])
        self.assertEqual(results[0]["code"], "unreadable")
        self.assertTrue(results[1]["ok"], results[1])

    def test_unreadable_metadata_still_imports(self):
        src = self.make_src("broken.gguf", b"this is not a real gguf header")
        r = lora_store.import_paths([str(src)])[0]
        self.assertTrue(r["ok"], r)
        item = r["item"]
        self.assertEqual(item["base"], "")
        self.assertEqual(item["arch"], "")
        self.assertTrue(item["file_exists"])

    def test_missing_copy_is_visible_in_manifest(self):
        src = self.make_src("x.gguf", b"xyz")
        row = lora_store.import_paths([str(src)])[0]
        Path(row["item"]["path"]).unlink()
        item = lora_store.get_item(row["id"])
        self.assertFalse(item["file_exists"])
        self.assertTrue(item["missing"])
        self.assertEqual(item["status"], "missing")
        # 清单仍认得该 ID（缺文件是状态，不是未知 ID）
        self.assertTrue(lora_store.validate_enabled([row["id"]])["ok"])
        # 再导入同一内容会把副本补回来
        again = lora_store.import_paths([str(src)])[0]
        self.assertTrue(again["ok"])
        self.assertTrue(again["deduplicated"])
        self.assertTrue(lora_store.get_item(row["id"])["file_exists"])

    def test_corrupt_manifest_does_not_crash(self):
        (self.data / "loras").mkdir(parents=True, exist_ok=True)
        (self.data / "loras" / "manifest.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(lora_store.list_items(), [])
        src = self.make_src("y.gguf", b"yyy")
        self.assertTrue(lora_store.import_paths([str(src)])[0]["ok"])
        self.assertEqual(len(lora_store.list_items()), 1)

    def test_data_dir_follows_llama_panel_data(self):
        other = self.tmp / "other-data"
        from core import panelpaths
        with mock.patch.dict(os.environ, {"LLAMA_PANEL_DATA": str(other)}):
            self.assertEqual(lora_store.data_dir(), other / "loras")
            src = self.make_src("z.gguf", b"zzz")
            self.assertTrue(lora_store.import_paths([str(src)])[0]["ok"])
        self.assertTrue((other / "loras" / "manifest.json").is_file())
        self.assertFalse((self.data / "loras" / "manifest.json").exists())
        self.assertEqual(panelpaths.DATA_DIR.name, "data")


class DeleteTest(_StoreBase):
    def setUp(self):
        super().setUp()
        src = self.make_src("adapter.gguf", b"adapter-bytes")
        self.original = src
        self.id = lora_store.import_paths([str(src)])[0]["id"]

    def test_delete_not_enabled_removes_copy_and_manifest_only(self):
        result = lora_store.delete_item(self.id)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["deleted"], self.id)
        self.assertEqual(result["affected"], [])
        self.assertFalse((self.data / "loras" / "files" / (self.id + ".gguf")).exists())
        self.assertIsNone(lora_store.get_item(self.id))
        self.assertTrue(self.original.is_file())
        self.assertEqual(self.original.read_bytes(), b"adapter-bytes")

    def test_delete_unknown_raises_404(self):
        with self.assertRaises(LoraError) as cm:
            lora_store.delete_item("lora_0000000000000000")
        self.assertEqual(cm.exception.status, 404)
        self.assertTrue(self.original.is_file())

    def test_delete_enabled_needs_confirm_and_lists_affected_cards(self):
        self.write_conf(
            "[model]\nmodel = m.gguf\ncoder = c.gguf\n"
            "[gpu]\nn_gpu_layers = 12\nlora_enabled = " + self.id + "\n"
            'lora_scales = {"' + self.id + '":1.5,"lora_other":0.5}\n'
            "[coder]\nlora_enabled = " + self.id + ",lora_other\n"
            'lora_scales = {"' + self.id + '":0.75}\n'
        )
        pending = lora_store.delete_item(self.id, confirm=False)
        self.assertFalse(pending["ok"])
        self.assertTrue(pending["need_confirm"])
        self.assertEqual(pending["id"], self.id)
        self.assertEqual({a["role"] for a in pending["affected"]}, {"base", "coder"})
        self.assertTrue(all("label" in a for a in pending["affected"]))
        # 未确认时什么都不改
        self.assertIsNotNone(lora_store.get_item(self.id))
        self.assertEqual(self.conf_values()["gpu"]["lora_enabled"], self.id)
        self.assertTrue(self.original.is_file())

        done = lora_store.delete_item(self.id, confirm=True)
        self.assertTrue(done["ok"], done)
        self.assertEqual({a["role"] for a in done["affected"]}, {"base", "coder"})
        self.assertEqual(set(done["cards_updated"]), {"base", "coder"})
        values = self.conf_values()
        self.assertEqual(values["gpu"]["lora_enabled"], "")
        self.assertEqual(json.loads(values["gpu"]["lora_scales"]), {"lora_other": 0.5})
        self.assertEqual(values["gpu"]["n_gpu_layers"], "12")
        self.assertEqual(values["coder"]["lora_enabled"], "lora_other")
        self.assertEqual(json.loads(values["coder"]["lora_scales"]), {})
        self.assertIsNone(lora_store.get_item(self.id))
        self.assertFalse((self.data / "loras" / "files" / (self.id + ".gguf")).exists())
        self.assertTrue(self.original.is_file())
        self.assertEqual(self.original.read_bytes(), b"adapter-bytes")

    def test_delete_cleans_scale_only_reference(self):
        self.write_conf("[gpu]\n" + 'lora_scales = {"' + self.id + '":0.5,"lora_keep":1.0}\n')
        result = lora_store.delete_item(self.id)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["affected"], [])
        self.assertEqual(result["cards_updated"], ["base"])
        values = self.conf_values()
        self.assertEqual(json.loads(values["gpu"]["lora_scales"]), {"lora_keep": 1.0})


class ScaleAndSelectionTest(_StoreBase):
    def setUp(self):
        super().setUp()
        self.src1 = self.make_src("one.gguf", b"one-bytes")
        self.src2 = good_gguf(self.make_src("two.gguf", b""))
        self.id1 = lora_store.import_paths([str(self.src1)])[0]["id"]
        self.id2 = lora_store.import_paths([str(self.src2)])[0]["id"]

    def test_normalize_scale_rules(self):
        self.assertEqual(card_loraconf.normalize_scale("1"), 1.0)
        self.assertEqual(card_loraconf.normalize_scale("0"), 0.0)
        self.assertEqual(card_loraconf.normalize_scale("2"), 2.0)
        self.assertEqual(card_loraconf.normalize_scale("1.236"), 1.24)
        self.assertEqual(card_loraconf.normalize_scale("0.005"), 0.01)
        self.assertEqual(card_loraconf.normalize_scale("1.999"), 2.0)
        self.assertEqual(card_loraconf.normalize_scale("0.50"), 0.5)
        for bad in ("-0.01", "2.01", "nan", "NaN", "inf", "-Infinity", "abc", "", True, None, 9):
            with self.assertRaises(ValueError, msg=repr(bad)):
                card_loraconf.normalize_scale(bad)

    def test_card_selection_and_enabled_specs(self):
        unknown = "lora_ffffffffffffffff"
        values = {"gpu": {
            "lora_enabled": f" {self.id1}, {self.id2},{self.id1},{unknown}",
            "lora_scales": json.dumps({self.id1: "1.25", self.id2: 0.5, "lora_unused": 1.5}),
            "skills_enabled": "skill_a,skill_b,skill_a",
        }}
        selected = lora_store.card_selection(values, "base")
        self.assertEqual(selected["ids"], [self.id1, self.id2, unknown])
        self.assertEqual(selected["scales"], {self.id1: 1.25, self.id2: 0.5, unknown: 1.0})
        specs = lora_store.enabled_specs(values, "base")
        self.assertEqual([s["id"] for s in specs], [self.id1, self.id2, unknown])
        first = specs[0]
        for key in ("id", "name", "path", "size", "scale", "file_exists", "sha256"):
            self.assertIn(key, first)
        self.assertEqual(first["name"], "one.gguf")
        self.assertEqual(first["scale"], 1.25)
        self.assertTrue(first["file_exists"])
        self.assertTrue(Path(first["path"]).is_absolute())
        self.assertEqual(first["size"], self.src1.stat().st_size)
        self.assertEqual(first["sha256"], hashlib.sha256(b"one-bytes").hexdigest())
        last = specs[2]
        self.assertEqual(last["path"], "")
        self.assertFalse(last["file_exists"])
        self.assertTrue(last["missing"])
        self.assertTrue(last["unknown"])
        self.assertEqual(last["scale"], 1.0)

    def test_bad_scale_values_fall_back_to_one_with_hint(self):
        values = {"gpu": {
            "lora_enabled": self.id1,
            "lora_scales": '{"' + self.id1 + '": 9, "' + self.id2 + '": "x"}',
        }}
        selected = lora_store.card_selection(values, "base")
        self.assertEqual(selected["scales"][self.id1], 1.0)
        self.assertIn(self.id1, selected["scale_issues"])
        self.assertIn(self.id2, selected["scale_issues"])
        self.assertTrue(selected["warnings"])
        # JSON NaN / Infinity 也逐项回退并给提示
        nan_values = {"gpu": {"lora_enabled": self.id1,
                              "lora_scales": '{"' + self.id1 + '": NaN}'}}
        sel = lora_store.card_selection(nan_values, "base")
        self.assertEqual(sel["scales"][self.id1], 1.0)
        self.assertIn(self.id1, sel["scale_issues"])
        # 整段 JSON 损坏：不崩溃，启用的 ID 仍按 1.0
        broken = {"gpu": {"lora_enabled": self.id1, "lora_scales": "{not json"}}
        sel = lora_store.card_selection(broken, "base")
        self.assertEqual(sel["ids"], [self.id1])
        self.assertEqual(sel["scales"][self.id1], 1.0)
        self.assertTrue(sel["warnings"])

    def test_non_base_role_and_empty_section(self):
        values = {"coder": {"lora_enabled": self.id2, "lora_scales": json.dumps({self.id2: 0.25})},
                  "gpu": {"lora_enabled": self.id1}}
        sel = lora_store.card_selection(values, "coder")
        self.assertEqual(sel["ids"], [self.id2])
        self.assertEqual(sel["scales"], {self.id2: 0.25})
        self.assertTrue(lora_store.enabled_specs({"coder": {"lora_enabled": self.id2}}, "coder"))
        self.assertEqual(lora_store.card_selection(values, "nope")["ids"], [])
        self.assertEqual(lora_store.enabled_specs(values, "nope"), [])

    def test_validate_enabled(self):
        good = lora_store.validate_enabled([self.id1, self.id1])
        self.assertTrue(good["ok"])
        self.assertEqual(good["known"], [self.id1])
        bad = lora_store.validate_enabled([self.id1, "lora_ffffffffffffffff", "bad id"])
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["unknown"], ["lora_ffffffffffffffff"])
        self.assertEqual(bad["invalid"], ["bad id"])

    def test_update_scale_only_changes_that_scale(self):
        self.write_conf(
            "# keep comment\n[model]\nmodel = m.gguf\n[gpu]\n"
            "n_gpu_layers = 12\n"
            "lora_enabled = " + self.id1 + "," + self.id2 + "\n"
            'lora_scales = {"' + self.id1 + '":1.5,"' + self.id2 + '":0.5}\n'
            "extra_args = --foo bar\n"
        )
        before = self.conf.read_text(encoding="utf-8").splitlines()
        result = lora_store.update_scale("base", self.id1, "1.236")
        self.assertEqual(result["scale"], 1.24)
        self.assertEqual(result["id"], self.id1)
        self.assertEqual(result["role"], "base")
        self.assertEqual(result["section"], "gpu")
        self.assertEqual(result["lora_scales"][self.id1], 1.24)
        self.assertEqual(result["lora_scales"][self.id2], 0.5)
        after = self.conf.read_text(encoding="utf-8").splitlines()
        changed = [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
        self.assertEqual(len(changed), 1, (before, after))
        self.assertTrue(after[changed[0]].startswith("lora_scales = "))
        self.assertIn("lora_enabled = " + self.id1 + "," + self.id2, after)
        self.assertIn("n_gpu_layers = 12", after)
        self.assertIn("extra_args = --foo bar", after)
        self.assertIn("# keep comment", after)
        values = self.conf_values()
        self.assertEqual(json.loads(values["gpu"]["lora_scales"]),
                         {self.id1: 1.24, self.id2: 0.5})
        self.assertEqual(values["gpu"]["lora_enabled"], self.id1 + "," + self.id2)

    def test_update_scale_preserves_other_raw_scale_entries(self):
        self.write_conf('[gpu]\nlora_scales = {"' + self.id1 + '":1.5,"' + self.id2 + '":9}\n')
        lora_store.update_scale("base", self.id1, "0.5")
        raw = json.loads(self.conf_values()["gpu"]["lora_scales"])
        self.assertEqual(raw[self.id1], 0.5)
        self.assertEqual(raw[self.id2], 9)  # 其它项原样保留，只改目标项

    def test_update_scale_does_not_write_lora_enabled(self):
        self.write_conf('[gpu]\nlora_enabled = ' + self.id2 + '\n')
        lora_store.update_scale("base", self.id1, "0.5")  # 未勾选项也能改缩放
        values = self.conf_values()
        self.assertEqual(values["gpu"]["lora_enabled"], self.id2)
        self.assertEqual(json.loads(values["gpu"]["lora_scales"]), {self.id1: 0.5})

    def test_update_scale_rejects_bad_values_without_writing(self):
        self.write_conf('[gpu]\nlora_scales = {"' + self.id1 + '":1.5}\n')
        before = self.conf.read_text(encoding="utf-8")
        for bad in ("-0.01", "2.01", "nan", "inf", "abc", True, None):
            with self.assertRaises(LoraError, msg=repr(bad)) as cm:
                lora_store.update_scale("base", self.id1, bad)
            self.assertEqual(cm.exception.status, 400)
        self.assertEqual(self.conf.read_text(encoding="utf-8"), before)
        with self.assertRaises(LoraError) as cm:
            lora_store.update_scale("base", "lora_ffffffffffffffff", "1.0")
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(LoraError) as cm:
            lora_store.update_scale("unknown-card", self.id1, "1.0")
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(LoraError) as cm:
            lora_store.update_scale("base", "not-a-lora", "1.0")
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(self.conf.read_text(encoding="utf-8"), before)

    def test_update_scale_on_custom_card_section(self):
        self.write_conf("[model]\nmodel = m.gguf\ncoder = c.gguf\n[coder]\n")
        result = lora_store.update_scale("coder", self.id1, 2)
        self.assertEqual(result["section"], "coder")
        self.assertEqual(self.conf_values()["coder"]["lora_scales"],
                         json.dumps({self.id1: 2.0}, separators=(",", ":")))


if __name__ == "__main__":
    unittest.main()
