# -*- coding: utf-8 -*-
"""DATA-01：edit 必须按字节保留编码/行尾，非 UTF-8 文件直接拒绝（原文件不动）。

旧实现 `read_text(encoding="utf-8", errors="replace")` + `write_text(...)`：
GBK 文件改一行 → 汉字全变 EF BF BD；带 BOM 的文件丢 BOM；CRLF 被统一成 LF。
这里用真实字节断言锁死新行为。
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402


class EditEncodingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edit-enc-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.file = self.ws / "target.txt"

    def _edit(self, raw: bytes, old: str, new: str) -> dict:
        self.file.write_bytes(raw)
        return tools.run("edit_file", {"path": "target.txt", "old": old, "new": new},
                         "write", str(self.ws))

    def test_gbk_bytes_rejected_and_untouched(self):
        raw = "中文内容\r\n第二行：旧值\r\n结尾\r\n".encode("gbk")
        out = self._edit(raw, "第二行：旧值", "第二行：新值")
        self.assertFalse(out["ok"], out)
        self.assertIn("UTF-8", out["error"])
        self.assertEqual(self.file.read_bytes(), raw, "拒绝编辑后原文件字节必须不变")

    def test_gbk_file_rejected_even_when_old_is_ascii(self):
        # 只要整份文件不是 UTF-8 就拒绝：不能因为 old 恰好是 ASCII 就重编码整份文件
        raw = "header\r\nname=测试\r\nfooter\r\n".encode("gbk")
        out = self._edit(raw, "header", "HEADER")
        self.assertFalse(out["ok"], out)
        self.assertIn("UTF-8", out["error"])
        self.assertEqual(self.file.read_bytes(), raw)

    def test_invalid_utf8_byte_rejected(self):
        raw = b"ok\n" + b"\xff\xfe" + b"tail\n"
        out = self._edit(raw, "tail", "TAIL")
        self.assertFalse(out["ok"], out)
        self.assertEqual(self.file.read_bytes(), raw)

    def test_utf8_bom_is_preserved(self):
        bom = b"\xef\xbb\xbf"
        raw = bom + "中文标题\r\nold line\r\n结尾\r\n".encode("utf-8")
        out = self._edit(raw, "old line", "new line")
        self.assertTrue(out["ok"], out)
        got = self.file.read_bytes()
        self.assertTrue(got.startswith(bom), "UTF-8 BOM 必须保留")
        self.assertEqual(got, bom + "中文标题\r\nnew line\r\n结尾\r\n".encode("utf-8"))

    def test_utf8_bom_still_matches_when_model_copies_it(self):
        # read 工具会把 BOM（U+FEFF）显示在首行；模型照着复制时 old 带 BOM 也要能命中
        bom = b"\xef\xbb\xbf"
        raw = bom + "标题\r\n正文\r\n".encode("utf-8")
        out = self._edit(raw, "\ufeff标题", "\ufeff新标题")
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.file.read_bytes(), bom + "新标题\r\n正文\r\n".encode("utf-8"))

    def test_crlf_is_preserved(self):
        raw = b"alpha\r\nbeta\r\ngamma\r\n"
        out = self._edit(raw, "beta", "BETA")
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.file.read_bytes(), b"alpha\r\nBETA\r\ngamma\r\n")

    def test_crlf_multiline_replacement_keeps_line_endings(self):
        raw = b"head\r\nkeep\r\nold-a\r\nold-b\r\ntail\r\n"
        out = self._edit(raw, "old-a\r\nold-b", "new-a\r\nnew-b")
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.file.read_bytes(),
                         b"head\r\nkeep\r\nnew-a\r\nnew-b\r\ntail\r\n")

    def test_crlf_multiline_with_lf_old_from_read(self):
        # read 工具显示的是 LF；模型按显示内容复制 old 时也要能命中
        raw = b"head\r\nkeep\r\nold-a\r\nold-b\r\ntail\r\n"
        out = self._edit(raw, "old-a\nold-b", "new-a\nnew-b")
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.file.read_bytes(),
                         b"head\r\nkeep\r\nnew-a\r\nnew-b\r\ntail\r\n")

    def test_normal_utf8_only_changes_target(self):
        raw = "第一行：保持不变\r\n中文目标在这里\r\n最后一行\r\n".encode("utf-8")
        out = self._edit(raw, "中文目标在这里", "全新的中文目标")
        self.assertTrue(out["ok"], out)
        self.assertEqual(
            self.file.read_bytes(),
            "第一行：保持不变\r\n全新的中文目标\r\n最后一行\r\n".encode("utf-8"))

    def test_no_bom_added_to_plain_utf8(self):
        raw = "no bom here\n".encode("utf-8")
        out = self._edit(raw, "here", "HERE")
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.file.read_bytes(), b"no bom HERE\n")

    def test_ambiguous_match_leaves_file_untouched(self):
        raw = b"same\nsame\n"
        out = self._edit(raw, "same", "other")
        self.assertFalse(out["ok"], out)
        self.assertIn("2", out["error"])
        self.assertEqual(self.file.read_bytes(), raw)

    def test_missing_match_leaves_file_untouched(self):
        raw = b"abc\n"
        out = self._edit(raw, "not-there", "x")
        self.assertFalse(out["ok"], out)
        self.assertEqual(self.file.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
