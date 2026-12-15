# -*- coding: utf-8 -*-
"""配置读写的单元测试（BOM / 注释 / 缩进 / CRLF / 新增 section）。"""
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import config  # noqa: E402


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-cfg-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.conf = self.dir / "llama.conf.ini"
        self._old_conf, self._old_backup = config.CONF, config.BACKUP_DIR
        config.CONF = self.conf
        config.BACKUP_DIR = self.dir / "backups"

    def tearDown(self):
        config.CONF, config.BACKUP_DIR = self._old_conf, self._old_backup

    def _write(self, text, bom=False):
        data = text.encode("utf-8")
        self.conf.write_bytes((b"\xef\xbb\xbf" + data) if bom else data)

    def test_parse_sections_and_inline_comments(self):
        self._write("[server]\nport = 8080  # 端口\n\n[tools]\nlevel = read\n")
        values = config.parse_conf()
        self.assertEqual(values["server"]["port"], "8080")
        self.assertEqual(values["tools"]["level"], "read")
        self.assertEqual(config.cfg_get(values, "tools", "missing", "x"), "x")

    def test_update_preserves_bom_comment_crlf(self):
        self._write("[server]\r\nport = 8080  # 端口\r\n", bom=True)
        config.update_conf({"server": {"port": "9090"}})
        raw = self.conf.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        text = raw.decode("utf-8-sig")
        self.assertIn("port = 9090  # 端口", text)
        self.assertIn("\r\n", text)

    def test_update_preserves_indent(self):
        self._write("[tools]\n    level = read\n")
        config.update_conf({"tools": {"level": "write"}})
        self.assertIn("    level = write", self.conf.read_text(encoding="utf-8"))

    def test_update_adds_new_section(self):
        self._write("[server]\nport = 8080\n")
        config.update_conf({"extra": {"key": "v"}})
        text = self.conf.read_text(encoding="utf-8")
        self.assertIn("[extra]", text)
        self.assertIn("key = v", text)

    def test_update_rejects_newline(self):
        self._write("[a]\nb = c\n")
        with self.assertRaises(ValueError):
            config.update_conf({"a": {"b": "x\ny"}})

    def test_resolve_path(self):
        self.assertEqual(config.resolve_path(str(self.dir / "x")), self.dir / "x")
        self.assertEqual(config.resolve_path("scripts/x"), config.ROOT / "scripts" / "x")

    def test_hash_inside_value_is_not_comment(self):
        self._write("[tools]\nworkspace = \n")
        config.update_conf({"tools": {"workspace": "C:\\ws#hash"}})
        self.assertEqual(config.parse_conf()["tools"]["workspace"], "C:\\ws#hash")

    def test_empty_value_with_inline_comment_keeps_comment(self):
        """`token =  # 待填` 写回后注释不能被吞进值里（审计 P1-12）。"""
        self._write("[panel]\ntoken =    # 待填\n")
        config.update_conf({"panel": {"token": "abc"}})
        raw = self.conf.read_text(encoding="utf-8")
        self.assertIn("abc # 待填", raw)
        self.assertEqual(config.parse_conf()["panel"]["token"], "abc")

    def test_update_rewrites_all_duplicate_sections(self):
        """同一个 section 出现两次时两处都要改，否则后者旧值覆盖新值（审计 P1-12）。"""
        self._write("[a]\nk = old\n[b]\nx = 1\n[a]\nk = older\n")
        config.update_conf({"a": {"k": "new"}})
        raw = self.conf.read_text(encoding="utf-8")
        self.assertEqual(raw.count("k = new"), 2, raw)
        self.assertEqual(config.parse_conf()["a"]["k"], "new")

    def test_update_appends_missing_key_after_last_duplicate_section(self):
        """文件里没有的键追加到该 section 最后一次出现之后，不制造重复 section。"""
        self._write("[a]\nk = 1\n[b]\nx = 1\n[a]\nm = 2\n")
        config.update_conf({"a": {"z": "9"}})
        raw = self.conf.read_text(encoding="utf-8")
        self.assertEqual(raw.count("[a]"), 2, raw)
        self.assertEqual(config.parse_conf()["a"]["z"], "9")

    def test_semicolon_inline_comment_is_kept_out_of_value(self):
        self._write("[a]\nk = v ; 注释\n")
        self.assertEqual(config.parse_conf()["a"]["k"], "v")

    def test_custom_api_headers_keeps_semicolon_and_space(self):
        """B-05/BE-06：自由文本键里的 ` ; ` 是多个请求头分隔符，不是行内注释。"""
        raw = "X-API-Key: abc ; Accept: application/json"
        self._write("[web]\ncustom_api_headers = %s\n" % raw)
        self.assertEqual(config.parse_conf()["web"]["custom_api_headers"], raw)

    def test_custom_api_headers_update_roundtrip_no_duplicate_tail(self):
        """B-05：写回含 ` ; ` 的值不能把旧尾注释再拼一遍（旧实现会重复 Accept）。"""
        raw = "X-API-Key: abc ; Accept: application/json"
        self._write("[web]\ncustom_api_headers = X-API-Key: old ; Accept: text/plain\n")
        config.update_conf({"web": {"custom_api_headers": raw}})
        text = self.conf.read_text(encoding="utf-8")
        self.assertIn("custom_api_headers = " + raw, text)
        self.assertEqual(text.count("Accept:"), 1, text)
        self.assertEqual(config.parse_conf()["web"]["custom_api_headers"], raw)
        # 再写一次同一个值：不应累积任何尾串
        config.update_conf({"web": {"custom_api_headers": raw}})
        text2 = self.conf.read_text(encoding="utf-8")
        self.assertEqual(text2, text)

    def test_custom_api_headers_bom_crlf_roundtrip(self):
        raw = "Authorization: Bearer x ; X-Key: k#2 ; Accept: application/json"
        self._write("[web]\r\ncustom_api_headers =   \r\n", bom=True)
        config.update_conf({"web": {"custom_api_headers": raw}})
        data = self.conf.read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", data)
        self.assertEqual(config.parse_conf()["web"]["custom_api_headers"], raw)
        self.assertEqual(data.decode("utf-8-sig").count(raw), 1)

    def test_update_value_with_comment_like_text_does_not_duplicate_old_tail(self):
        """B-05 写侧通用修复：新值自带 ` ; `/` # ` 时不再拼旧 tail。"""
        self._write("[a]\nk = old  # 旧注释\n")
        config.update_conf({"a": {"k": "new ; x"}})
        text = self.conf.read_text(encoding="utf-8")
        self.assertIn("k = new ; x\n", text)
        self.assertNotIn("旧注释", text)
        self.assertEqual(text.count("new ; x"), 1)

    def test_normal_inline_comment_still_preserved_and_not_duplicated(self):
        self._write("[server]\nport = 8080  # 端口\n")
        config.update_conf({"server": {"port": "9090"}})
        config.update_conf({"server": {"port": "9091"}})
        text = self.conf.read_text(encoding="utf-8")
        self.assertIn("port = 9091  # 端口", text)
        self.assertEqual(text.count("端口"), 1)

    def test_path_with_hash_and_semicolon_roundtrip(self):
        # 这两个字符都合法出现在 Windows 文件名里；只有「空白 + #/;」才是注释
        self._write("[tools]\nworkspace = \n")
        config.update_conf({"tools": {"workspace": "C:\\m\\qwen#4;x.gguf"}})
        self.assertEqual(config.parse_conf()["tools"]["workspace"], "C:\\m\\qwen#4;x.gguf")

    def test_empty_value_with_semicolon_comment(self):
        self._write("[panel]\ntoken =  ; 待填\n")
        config.update_conf({"panel": {"token": "abc"}})
        self.assertEqual(config.parse_conf()["panel"]["token"], "abc")

    def test_concurrent_updates_keep_all_sections(self):
        self._write("[server]\nport = 8080\n")
        errors = []

        def worker(i):
            try:
                for n in range(20):
                    config.update_conf({f"sec{i}": {"k": f"{n}"}})
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        values = config.parse_conf()
        for i in range(8):
            self.assertEqual(values[f"sec{i}"]["k"], "19")

    def test_backup_keeps_latest_20(self):
        self._write("[a]\nb = c\n")
        config.backup_conf()
        self.assertEqual(len(list((self.dir / "backups").glob("llama.conf.*.ini"))), 1)


if __name__ == "__main__":
    unittest.main()
