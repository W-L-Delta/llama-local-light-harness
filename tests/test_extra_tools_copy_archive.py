# -*- coding: utf-8 -*-
"""tools_extra2 copy_file / archive 后端单元测试。

全部在临时工作区里运行；不访问网络、不触碰真实工作区数据。
"""
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools_extra2  # noqa: E402
import tools_extra2_archive as archive_mod  # noqa: E402
from tools_extra2_util import set_overwrite_hook  # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.addCleanup(set_overwrite_hook, None)

    def _copy(self, args, level="write"):
        return tools_extra2._tool_copy_file(args, str(self.ws), level)

    def _archive(self, args, level="write"):
        return tools_extra2._tool_archive(args, str(self.ws), level)

    def _zip(self, rel, entries):
        path = self.ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries:
                zf.writestr(name, data)
        return path


class CopyFileTest(_Base):
    def test_binary_copy_default_no_overwrite(self):
        data = bytes(range(256)) * 3 + b"\x00\xff\xfe"
        (self.ws / "src.bin").write_bytes(data)
        out = self._copy({"path": "src.bin", "destination": "sub/dst.bin"})
        self.assertIsInstance(out, str)
        self.assertIn("已复制", out)
        dst = self.ws / "sub" / "dst.bin"
        self.assertEqual(dst.read_bytes(), data)
        (self.ws / "src.bin").write_bytes(b"changed")
        err = self._copy({"path": "src.bin", "destination": "sub/dst.bin"})
        self.assertIsInstance(err, dict)
        self.assertFalse(err["ok"])
        self.assertIn("已存在", err["error"])
        self.assertEqual(dst.read_bytes(), data)

    def test_overwrite_true_replaces_and_calls_hook(self):
        calls = []
        set_overwrite_hook(lambda *args: calls.append(args))
        (self.ws / "a.bin").write_bytes(b"new")
        dst = self.ws / "b.bin"
        dst.write_bytes(b"old")
        out = self._copy({"path": "a.bin", "destination": "b.bin", "overwrite": True})
        self.assertIsInstance(out, str)
        self.assertEqual(dst.read_bytes(), b"new")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "copy_file")
        self.assertEqual(calls[0][2], (str(dst),))
        self.assertTrue(calls[0][3]["overwrite"])

    def test_missing_and_directory_sources(self):
        err = self._copy({"path": "nope.bin", "destination": "x.bin"})
        self.assertIsInstance(err, dict)
        self.assertIn("不存在", err["error"])
        (self.ws / "d").mkdir()
        err = self._copy({"path": "d", "destination": "d2"})
        self.assertIsInstance(err, dict)
        self.assertIn("目录", err["error"])
        self.assertFalse((self.ws / "d2").exists())

    def test_destination_directory_rejected(self):
        (self.ws / "a.txt").write_text("x", encoding="utf-8")
        (self.ws / "out").mkdir()
        err = self._copy({"path": "a.txt", "destination": "out"})
        self.assertIsInstance(err, dict)
        self.assertIn("目录", err["error"])

    def test_same_file_rejected(self):
        (self.ws / "a.txt").write_text("x", encoding="utf-8")
        err = self._copy({"path": "a.txt", "destination": "a.txt", "overwrite": True})
        self.assertIsInstance(err, dict)
        self.assertIn("同一路径", err["error"])

    def test_missing_arguments(self):
        self.assertIsInstance(self._copy({"destination": "a"}), dict)
        self.assertIsInstance(self._copy({"path": "a"}), dict)

    def test_outside_destination_requires_full(self):
        (self.ws / "a.txt").write_text("payload", encoding="utf-8")
        outside = self.tmp / "outside.bin"
        err = self._copy({"path": "a.txt", "destination": str(outside)})
        self.assertIsInstance(err, dict)
        self.assertFalse(err["ok"])
        self.assertFalse(outside.exists())
        out = self._copy({"path": "a.txt", "destination": str(outside)}, level="full")
        self.assertIsInstance(out, str)
        self.assertEqual(outside.read_bytes(), b"payload")

    def test_outside_source_requires_full(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        err = self._copy({"path": str(outside), "destination": "inner.txt"})
        self.assertIsInstance(err, dict)
        self.assertFalse((self.ws / "inner.txt").exists())
        out = self._copy({"path": str(outside), "destination": "inner.txt"}, level="full")
        self.assertIsInstance(out, str)
        self.assertEqual((self.ws / "inner.txt").read_text(encoding="utf-8"), "x")

    def test_level_read_is_rejected(self):
        (self.ws / "a.txt").write_text("x", encoding="utf-8")
        err = self._copy({"path": "a.txt", "destination": "b.txt"}, level="read")
        self.assertIsInstance(err, dict)
        self.assertIn("权限不足", err["error"])


class ArchiveRoundtripTest(_Base):
    def _make_docs(self):
        (self.ws / "docs" / "sub").mkdir(parents=True)
        (self.ws / "docs" / "a.txt").write_text("hello", encoding="utf-8")
        (self.ws / "docs" / "sub" / "b.bin").write_bytes(b"\x00\x01\xff")
        (self.ws / "docs" / "empty").mkdir()

    def test_create_list_extract_roundtrip(self):
        self._make_docs()
        out = self._archive({"action": "create", "path": "out/bundle.zip", "sources": ["docs"]})
        self.assertIsInstance(out, str)
        self.assertIn("已创建压缩包", out)
        zip_path = self.ws / "out" / "bundle.zip"
        self.assertTrue(zip_path.is_file())

        listed = self._archive({"action": "list", "path": "out/bundle.zip"})
        self.assertIsInstance(listed, str)
        self.assertIn("压缩包：", listed)
        self.assertIn("[dir]  docs/", listed)
        self.assertIn("docs/a.txt", listed)
        self.assertIn("docs/sub/b.bin", listed)

        extracted = self._archive({"action": "extract", "path": "out/bundle.zip",
                                   "destination": "restore"})
        self.assertIsInstance(extracted, str)
        self.assertIn("已解压", extracted)
        restored = self.ws / "restore" / "docs"
        self.assertEqual((restored / "a.txt").read_text(encoding="utf-8"), "hello")
        self.assertEqual((restored / "sub" / "b.bin").read_bytes(), b"\x00\x01\xff")
        self.assertTrue((restored / "empty").is_dir())

    def test_extract_default_no_overwrite_and_hook(self):
        self._make_docs()
        self._archive({"action": "create", "path": "bundle.zip", "sources": ["docs"]})
        self._archive({"action": "extract", "path": "bundle.zip", "destination": "restore"})
        target = self.ws / "restore" / "docs" / "a.txt"
        target.write_text("keep", encoding="utf-8")
        err = self._archive({"action": "extract", "path": "bundle.zip", "destination": "restore"})
        self.assertIsInstance(err, dict)
        self.assertIn("默认不覆盖", err["error"])
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

        calls = []
        set_overwrite_hook(lambda *args: calls.append(args))
        out = self._archive({"action": "extract", "path": "bundle.zip",
                             "destination": "restore", "overwrite": True})
        self.assertIsInstance(out, str)
        self.assertEqual(target.read_text(encoding="utf-8"), "hello")
        self.assertTrue(any(c[0] == "archive" for c in calls))

    def test_create_default_no_overwrite(self):
        self._make_docs()
        self._archive({"action": "create", "path": "bundle.zip", "sources": ["docs"]})
        err = self._archive({"action": "create", "path": "bundle.zip", "sources": ["docs"]})
        self.assertIsInstance(err, dict)
        self.assertIn("已存在", err["error"])
        calls = []
        set_overwrite_hook(lambda *args: calls.append(args))
        out = self._archive({"action": "create", "path": "bundle.zip", "sources": ["docs"],
                             "overwrite": True})
        self.assertIsInstance(out, str)
        self.assertTrue(calls)

    def test_create_from_workspace_root_excludes_output(self):
        (self.ws / "one.txt").write_text("1", encoding="utf-8")
        out = self._archive({"action": "create", "path": "bundle.zip", "sources": ["."]})
        self.assertIsInstance(out, str)
        listed = self._archive({"action": "list", "path": "bundle.zip"})
        self.assertIn("one.txt", listed)
        self.assertNotIn("[file] bundle.zip", listed)

    def test_unknown_action_and_missing_path(self):
        err = self._archive({"action": "bogus"})
        self.assertIsInstance(err, dict)
        self.assertIn("未知 action", err["error"])
        err = self._archive({"action": "list"})
        self.assertIsInstance(err, dict)
        self.assertIn("缺少 path", err["error"])

    def test_invalid_zip_and_missing_zip(self):
        (self.ws / "bad.zip").write_bytes(b"not a zip")
        err = self._archive({"action": "list", "path": "bad.zip"})
        self.assertIsInstance(err, dict)
        self.assertFalse(err["ok"])
        err = self._archive({"action": "extract", "path": "missing.zip"})
        self.assertIsInstance(err, dict)
        self.assertIn("不存在", err["error"])

    def test_extract_conflict_with_directory(self):
        self._zip("bundle.zip", [("docs/a.txt", b"x")])
        (self.ws / "restore" / "docs" / "a.txt").mkdir(parents=True)
        err = self._archive({"action": "extract", "path": "bundle.zip",
                             "destination": "restore"})
        self.assertIsInstance(err, dict)
        self.assertIn("同名目录", err["error"])


class ArchiveSafetyTest(_Base):
    def test_zip_slip_and_absolute_names_rejected(self):
        bad_names = ["../evil.txt", "/abs.txt", "..\\evil.txt", "C:/evil.txt",
                     "a/../../evil.txt", "a/./b.txt"]
        for index, name in enumerate(bad_names):
            with self.subTest(name=name):
                zip_rel = f"bad{index}.zip"
                self._zip(zip_rel, [(name, b"evil")])
                dest = self.ws / f"dest{index}"
                err = self._archive({"action": "extract", "path": zip_rel,
                                     "destination": dest.name})
                self.assertIsInstance(err, dict, f"应拒绝条目名 {name!r}")
                self.assertFalse(err["ok"])
                self.assertFalse((self.ws / "evil.txt").exists())
                self.assertFalse((self.ws / "abs.txt").exists())
                self.assertFalse((self.tmp / "evil.txt").exists())
                listed = self._archive({"action": "list", "path": zip_rel})
                self.assertIsInstance(listed, dict)

    def test_symlink_member_rejected(self):
        path = self.ws / "link.zip"
        with zipfile.ZipFile(path, "w") as zf:
            info = zipfile.ZipInfo("link")
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "target")
        err = self._archive({"action": "extract", "path": "link.zip", "destination": "out"})
        self.assertIsInstance(err, dict)
        self.assertIn("符号链接", err["error"])
        self.assertFalse((self.ws / "out" / "link").exists())

    def test_entry_count_limit(self):
        self._zip("many.zip", [("a.txt", b"1"), ("b.txt", b"2"), ("c.txt", b"3")])
        with mock.patch.object(archive_mod, "MAX_ENTRIES", 2):
            err = self._archive({"action": "extract", "path": "many.zip",
                                 "destination": "out"})
            self.assertIsInstance(err, dict)
            self.assertIn("条目数", err["error"])
            self.assertFalse((self.ws / "out" / "a.txt").exists())

    def test_member_and_total_size_limits(self):
        data = os.urandom(2048)
        self._zip("big.zip", [("big.bin", data)])
        with mock.patch.object(archive_mod, "MAX_MEMBER_BYTES", 1000):
            err = self._archive({"action": "extract", "path": "big.zip",
                                 "destination": "out"})
            self.assertIsInstance(err, dict)
            self.assertIn("单条上限", err["error"])
        self._zip("total.zip", [("a.bin", data[:700]), ("b.bin", data[700:1400])])
        with mock.patch.object(archive_mod, "MAX_TOTAL_BYTES", 1000):
            err = self._archive({"action": "extract", "path": "total.zip",
                                 "destination": "out2"})
            self.assertIsInstance(err, dict)
            self.assertIn("总大小", err["error"])
            self.assertFalse((self.ws / "out2").exists())

    def test_compression_ratio_limit(self):
        self._zip("bomb.zip", [("zeros.bin", b"0" * 100000)])
        with mock.patch.object(archive_mod, "MAX_COMPRESSION_RATIO", 10):
            err = self._archive({"action": "extract", "path": "bomb.zip",
                                 "destination": "out"})
            self.assertIsInstance(err, dict)
            self.assertIn("压缩比", err["error"])
            self.assertFalse((self.ws / "out").exists())

    def test_create_rejects_symlink_source(self):
        target = self.ws / "real.txt"
        target.write_text("x", encoding="utf-8")
        link = self.ws / "link.txt"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不能创建符号链接")
        err = self._archive({"action": "create", "path": "out.zip", "sources": ["link.txt"]})
        self.assertIsInstance(err, dict)
        self.assertIn("符号链接", err["error"])
        self.assertFalse((self.ws / "out.zip").exists())

    def test_outside_paths_require_full(self):
        (self.ws / "docs").mkdir()
        (self.ws / "docs" / "a.txt").write_text("x", encoding="utf-8")
        outside_zip = self.tmp / "outside.zip"
        err = self._archive({"action": "create", "path": str(outside_zip), "sources": ["docs"]})
        self.assertIsInstance(err, dict)
        self.assertFalse(outside_zip.exists())
        out = self._archive({"action": "create", "path": str(outside_zip), "sources": ["docs"]},
                            level="full")
        self.assertIsInstance(out, str)
        self.assertTrue(outside_zip.is_file())

        dest = self.tmp / "outside_restore"
        err = self._archive({"action": "extract", "path": str(outside_zip),
                             "destination": str(dest)})
        self.assertIsInstance(err, dict)
        self.assertFalse((dest / "docs" / "a.txt").exists())
        out = self._archive({"action": "extract", "path": str(outside_zip),
                             "destination": str(dest)}, level="full")
        self.assertIsInstance(out, str)
        self.assertEqual((dest / "docs" / "a.txt").read_text(encoding="utf-8"), "x")

    def test_level_read_is_rejected(self):
        (self.ws / "a.txt").write_text("x", encoding="utf-8")
        err = self._archive({"action": "create", "path": "a.zip", "sources": ["a.txt"]},
                            level="read")
        self.assertIsInstance(err, dict)
        self.assertIn("权限不足", err["error"])


if __name__ == "__main__":
    unittest.main()
