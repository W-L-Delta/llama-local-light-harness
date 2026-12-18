# -*- coding: utf-8 -*-
"""2026-12-19 审计的次要加固：fs_attach 权限顺序 / GGUF 字符串数组长度上限。"""
import base64
import io
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import gguf, panelfs  # noqa: E402


class FsAttachPermissionOrderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-fs-attach-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.home = self.tmp / "home"
        self.outside = self.tmp / "outside"
        for d in (self.ws, self.home, self.outside):
            d.mkdir()
        self.png = b"\x89PNG\r\n\x1a\nfake"
        (self.ws / "ok.png").write_bytes(self.png)
        (self.outside / "secret.png").write_bytes(self.png)
        self._home = mock.patch.object(panelfs.Path, "home", classmethod(lambda cls: self.home))
        self._home.start()
        self.addCleanup(self._home.stop)
        self._state = mock.patch.object(panelfs, "tools_state", lambda: {"workspace": str(self.ws)})
        self._state.start()
        self.addCleanup(self._state.stop)

    def test_inside_workspace_image_allowed(self):
        out = panelfs.fs_attach(str(self.ws / "ok.png"))
        self.assertEqual(out["mime"], "image/png")
        self.assertEqual(out["size"], len(self.png))
        self.assertEqual(base64.b64decode(out["url"].split(",", 1)[1]), self.png)

    def test_outside_existing_path_is_permission_error(self):
        with self.assertRaises(PermissionError):
            panelfs.fs_attach(str(self.outside / "secret.png"))

    def test_outside_nonexistent_path_is_permission_error_not_file_not_found(self):
        """权限检查必须在 is_file()/stat() 之前，不能泄漏越界路径的存在性。"""
        with self.assertRaises(PermissionError):
            panelfs.fs_attach(str(self.outside / "does-not-exist.png"))


class GgufStringArrayLimitTest(unittest.TestCase):
    def test_huge_declared_string_element_is_rejected_before_allocating(self):
        class _Guard(io.BytesIO):
            def read(self, size=-1):
                if size is not None and size > 1024 * 1024:
                    raise AssertionError("requested an unbounded allocation: %r" % (size,))
                return super().read(size)

        header = (struct.pack("<I", 8) + struct.pack("<Q", 1)
                  + struct.pack("<Q", gguf._MAX_STRING_BYTES + 1))
        with self.assertRaises(ValueError) as ctx:
            gguf._skip_val(_Guard(header), 9)
        self.assertIn("string too large", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
