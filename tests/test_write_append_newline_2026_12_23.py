# -*- coding: utf-8 -*-
"""write_file append=true 在末尾没有换行时先补换行。

2026-12-23 用户会话回传：原文件第三行以「。」结尾、末尾无换行，追加
「追加行：验证 append 功能。」后粘成了 `…存活。追加行：验证 append 功能。`。
根因：旧实现只读最后 1 字节再 `decode("utf-8", "ignore")`；当末字符是多字节
（中文句号/emoji）时，截出的末字节解码为空串，`if last and …` 被跳过。修复：
按原始字节（b"\\n"/b"\\r"）判断并补换行；已以换行结尾/新内容自带换行时不重复补。
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools_fs  # noqa: E402

BASE_LINES = [
    "工具链自检 - 第一行",
    "这一行用来验证 write_file 写入的内容能被 read_file 完整读回。",
    "中文、emoji(⚡)、特殊字符 !@#$%^&*() 都要能存活。",
]


class WriteAppendNewlineTest(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="append-newline-"))
        self.addCleanup(shutil.rmtree, self.ws, True)

    def _write_raw(self, name, raw: bytes):
        p = self.ws / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        return p

    def _append(self, name, content):
        out = tools_fs._tool_write_file(
            {"path": name, "content": content, "append": True}, str(self.ws), "write")
        self.assertTrue(out.startswith("已追加 "), out)
        # 用文本模式读（通用换行）断言“另起一行”；Windows 上换行符写成 \r\n 属正常。
        return (self.ws / name).read_text(encoding="utf-8")

    def test_incident_chinese_period_appends_on_new_line(self):
        # 复现用户原文件：第 3 行以中文句号结尾且无末尾换行
        raw = "\n".join(BASE_LINES).encode("utf-8")
        self.assertFalse(raw.endswith(b"\n"))
        self._write_raw("tool_test/hello.txt", raw)
        data = self._append("tool_test/hello.txt", "追加行：验证 append 功能。")
        text = data
        self.assertIn("都要能存活。\n追加行：验证 append 功能。", text)
        self.assertNotIn("。追加行", text, "追加内容不能粘在中文句号后")
        self.assertEqual(len(text.splitlines()), 4)
        self.assertEqual(text.splitlines()[3], "追加行：验证 append 功能。")

    def test_ascii_last_char_without_newline_also_gets_newline(self):
        self._write_raw("a.txt", b"line1\nline2")
        data = self._append("a.txt", "line3")
        self.assertEqual(data, "line1\nline2\nline3")

    def test_emoji_last_char_without_newline_gets_newline(self):
        self._write_raw("e.txt", "第一行 🚀".encode("utf-8"))
        data = self._append("e.txt", "next")
        self.assertEqual(data, "第一行 🚀\nnext")

    def test_file_already_ending_with_lf_gets_no_extra_blank_line(self):
        self._write_raw("n.txt", b"line1\n")
        data = self._append("n.txt", "line2")
        self.assertEqual(data, "line1\nline2")

    def test_file_ending_with_crlf_gets_no_extra_blank_line(self):
        self._write_raw("crlf.txt", b"line1\r\n")
        data = self._append("crlf.txt", "line2")
        self.assertEqual(data, "line1\nline2")

    def test_content_starting_with_newline_is_not_double_blanked(self):
        self._write_raw("s.txt", "line1".encode("utf-8"))
        data = self._append("s.txt", "\nline2")
        self.assertEqual(data, "line1\nline2")

    def test_append_to_empty_or_missing_file_has_no_leading_newline(self):
        self._write_raw("empty.txt", b"")
        self.assertEqual(self._append("empty.txt", "first"), "first")
        self.assertEqual(self._append("new.txt", "first"), "first")

    def test_overwrite_still_overwrites(self):
        self._write_raw("o.txt", b"old\n")
        out = tools_fs._tool_write_file(
            {"path": "o.txt", "content": "new"}, str(self.ws), "write")
        self.assertTrue(out.startswith("已写入 "), out)
        self.assertEqual((self.ws / "o.txt").read_bytes(), b"new")


if __name__ == "__main__":
    unittest.main()
