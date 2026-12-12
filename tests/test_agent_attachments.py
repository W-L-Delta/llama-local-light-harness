# -*- coding: utf-8 -*-
"""阶段 3：附件上传（`panel/agent/attachments.py`）。

要证明的四件事：
1. 只收**真图片**：靠 magic bytes，不看扩展名（扩展名是用户可控的）；
2. 有体积上限，且解码前先挡一层（否则会先解出一个巨大的字符串）；
3. id 是 16 位十六进制，路径由它拼出来 —— `../` 结构上不可能；
4. 过期文件会被清掉，上传目录不会无限长大。
"""

import base64
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import attachments  # noqa: E402
from core import panelpaths  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
GIF = b"GIF89a" + b"\x00" * 32
WEBP = b"RIFF" + (40).to_bytes(4, "little") + b"WEBP" + b"\x00" * 32


def data_url(data: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


class AttachmentCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-attach-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        patcher = mock.patch.object(panelpaths, "DATA_DIR", self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_sniff_known_types(self):
        self.assertEqual(attachments.sniff(PNG), ("png", "image/png"))
        self.assertEqual(attachments.sniff(JPG), ("jpg", "image/jpeg"))
        self.assertEqual(attachments.sniff(GIF), ("gif", "image/gif"))
        self.assertEqual(attachments.sniff(WEBP), ("webp", "image/webp"))
        self.assertIsNone(attachments.sniff(b"not an image at all"))

    def test_save_and_read_roundtrip(self):
        stored = attachments.save("截图.png", data_url(PNG))
        self.assertEqual(stored.mime, "image/png")
        self.assertEqual(stored.name, "截图.png")
        self.assertEqual(stored.bytes, len(PNG))
        self.assertRegex(stored.id, r"^[0-9a-f]{16}$")
        self.assertTrue((self.tmp / "attachments" / f"{stored.id}.png").is_file())

        got = attachments.read(stored.id)
        self.assertIsNotNone(got)
        self.assertEqual(got[0], PNG)
        self.assertTrue(attachments.data_url(stored.id).startswith("data:image/png;base64,"))

    def test_accepts_raw_base64(self):
        stored = attachments.save("x.png", base64.b64encode(PNG).decode("ascii"))
        self.assertTrue(stored.id)

    def test_rejects_non_image_by_content(self):
        # 扩展名叫 .png 也没用：内容是文本
        with self.assertRaises(attachments.AttachmentError):
            attachments.save("evil.png", base64.b64encode(b"<script>").decode("ascii"))

    def test_rejects_oversize(self):
        big = PNG + b"\x00" * attachments.MAX_BYTES
        with self.assertRaises(attachments.AttachmentError) as ctx:
            attachments.save("big.png", data_url(big))
        self.assertIn("太大", str(ctx.exception))

    def test_rejects_bad_base64(self):
        with self.assertRaises(attachments.AttachmentError):
            attachments.save("x.png", "data:image/png;base64,!!!!")

    def test_rejects_non_base64_data_url(self):
        with self.assertRaises(attachments.AttachmentError):
            attachments.save("x.png", "data:image/png,abcdef")

    def test_id_must_be_hex(self):
        """路径由 id 拼出来 —— 非十六进制一律不认，`../` 没有落点。"""
        for bad in ("../../etc/passwd", "..", "abc", "0123456789abcdef0", "", None):
            self.assertIsNone(attachments.path_for(bad), bad)
            self.assertIsNone(attachments.read(bad), bad)

    def test_unknown_id_is_none_not_error(self):
        self.assertIsNone(attachments.read("0" * 16))
        self.assertEqual(attachments.as_message_images(["0" * 16, "bad"]), [])

    def test_as_message_images_keeps_order(self):
        a = attachments.save("a.png", data_url(PNG))
        b = attachments.save("b.jpg", data_url(JPG))
        urls = attachments.as_message_images([a.id, "bad", b.id])
        self.assertEqual(len(urls), 2)
        self.assertTrue(urls[0].startswith("data:image/png;base64,"))
        self.assertTrue(urls[1].startswith("data:image/jpeg;base64,"))

    def test_cleanup_removes_only_old_files(self):
        folder = self.tmp / "attachments"
        folder.mkdir()
        old = folder / "aaaaaaaaaaaaaaaa.png"
        fresh = folder / "bbbbbbbbbbbbbbbb.png"
        old.write_bytes(PNG)
        fresh.write_bytes(PNG)
        long_ago = time.time() - attachments.MAX_AGE_SECONDS - 60
        import os

        os.utime(old, (long_ago, long_ago))
        removed = attachments.cleanup()
        self.assertEqual(removed, 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_cleanup_without_dir_is_noop(self):
        self.assertEqual(attachments.cleanup(), 0)


if __name__ == "__main__":
    unittest.main()
