# -*- coding: utf-8 -*-
"""download_file（2026-12-23 新工具）：受控 GET、SSRF、流式大小上限、原子写、覆盖策略、控制台上限。"""
import hashlib
import http.server
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
import tools  # noqa: E402
import tools_download  # noqa: E402
from core import net  # noqa: E402

BODY = b"hello download file\n" * 4 + "中文内容".encode("utf-8")


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/file":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)
        elif path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/file")
            self.end_headers()
        elif path == "/loop":
            self.send_response(302)
            self.send_header("Location", "/loop")
            self.end_headers()
        elif path == "/to-private":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/secret")
            self.end_headers()
        elif path == "/declared-big":
            self.send_response(200)
            self.send_header("Content-Length", str(3 * 1024 * 1024))
            self.end_headers()
            self.wfile.write(b"x" * 50)
        elif path == "/stream-big":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(64):
                    self.wfile.write(b"y" * 65536)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
        elif path == "/404":
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"not found")
        elif path == "/empty":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(500)
            self.end_headers()


class DownloadFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dl-test-")
        self.ws = Path(self.tmp.name)
        self.url = "http://127.0.0.1:%d" % self.port
        orig = net._split_checked_url

        def fake_split(url, *, trusted_local=False, force_block_private=False):
            if url.startswith("http://127.0.0.1:%d" % self.port):
                return url, "127.0.0.1", self.port, ["127.0.0.1"]
            return orig(url, trusted_local=trusted_local, force_block_private=force_block_private)

        self._p = mock.patch.object(net, "_split_checked_url", side_effect=fake_split)
        self._p.start()
        self.addCleanup(self._p.stop)
        self._cfg = mock.patch.object(tools_download, "configured_max_mb", return_value=512)
        self._cfg.start()
        self.addCleanup(self._cfg.stop)
        self.addCleanup(self.tmp.cleanup)

    def run_dl(self, **kw):
        args = {"url": self.url + "/file", "dest_path": "downloads/a.bin"}
        args.update(kw)
        return tools.run("download_file", args, "write", str(self.ws))

    def test_download_default_50_atomic_and_hash(self):
        r = self.run_dl()
        self.assertTrue(r.get("ok"), r)
        out = r["output"]
        self.assertIn("本次上限：50 MB（控制台硬上限 512 MB）", out)
        target = self.ws / "downloads" / "a.bin"
        self.assertEqual(target.read_bytes(), BODY)
        self.assertIn(hashlib.sha256(BODY).hexdigest(), out)
        self.assertIn("SHA256：", out)
        self.assertIn(str(len(BODY)), out)
        self.assertEqual(list((self.ws / "downloads").glob("*.part-*")), [], "失败/成功后不应留 .part")
        self.assertIn("Content-Type：application/octet-stream", out)

    def test_existing_target_refused_then_overwrite(self):
        target = self.ws / "keep.bin"
        target.write_bytes(b"old")
        r = tools.run("download_file", {"url": self.url + "/file", "dest_path": "keep.bin"}, "write", str(self.ws))
        self.assertFalse(r.get("ok"), r)
        self.assertIn("目标已存在", r.get("error", ""))
        self.assertEqual(target.read_bytes(), b"old")
        r2 = tools.run("download_file", {"url": self.url + "/file", "dest_path": "keep.bin", "overwrite": True},
                       "write", str(self.ws))
        self.assertTrue(r2.get("ok"), r2)
        self.assertEqual(target.read_bytes(), BODY)

    def test_redirect_followed(self):
        r = self.run_dl(url=self.url + "/redirect", dest_path="r.bin")
        self.assertTrue(r.get("ok"), r)
        self.assertEqual((self.ws / "r.bin").read_bytes(), BODY)
        self.assertIn("最终 URL：http://127.0.0.1:%d/file" % self.port, r["output"])

    def test_redirect_to_private_blocked(self):
        r = self.run_dl(url=self.url + "/to-private", dest_path="p.bin")
        self.assertFalse(r.get("ok"), r)
        self.assertIn("禁止", r.get("error", "") + r.get("hint", ""))
        self.assertFalse((self.ws / "p.bin").exists())

    def test_redirect_loop_refused(self):
        r = self.run_dl(url=self.url + "/loop", dest_path="loop.bin")
        self.assertFalse(r.get("ok"), r)
        self.assertIn("重定向", r.get("error", ""))
        self.assertFalse((self.ws / "loop.bin").exists())

    def test_declared_content_length_too_big_no_partial(self):
        r = self.run_dl(url=self.url + "/declared-big", dest_path="big.bin", max_size_mb=1)
        self.assertFalse(r.get("ok"), r)
        self.assertIn("超过本次上限", r.get("error", ""))
        self.assertFalse((self.ws / "big.bin").exists())
        self.assertEqual(list(self.ws.glob("*.part-*")), [])

    def test_stream_exceeds_limit_aborts_and_cleans(self):
        r = self.run_dl(url=self.url + "/stream-big", dest_path="stream.bin", max_size_mb=1)
        self.assertFalse(r.get("ok"), r)
        self.assertIn("超过本次上限", r.get("error", ""))
        self.assertFalse((self.ws / "stream.bin").exists())
        self.assertEqual(list(self.ws.glob("*.part-*")), [])

    def test_http_404_and_empty_file(self):
        r = self.run_dl(url=self.url + "/404", dest_path="no.bin")
        self.assertFalse(r.get("ok"), r)
        self.assertIn("404", r.get("error", ""))
        self.assertFalse((self.ws / "no.bin").exists())
        r2 = self.run_dl(url=self.url + "/empty", dest_path="empty.bin")
        self.assertTrue(r2.get("ok"), r2)
        self.assertEqual((self.ws / "empty.bin").read_bytes(), b"")
        self.assertIn("0 字节", r2["output"])

    def test_private_url_blocked_by_real_ssrf_guard(self):
        # 恢复真实 guard：直接调未打补丁的版本
        self._p.stop()
        try:
            r = tools.run("download_file", {"url": "http://127.0.0.1:9/x", "dest_path": "x.bin"},
                          "write", str(self.ws))
            self.assertFalse(r.get("ok"), r)
            self.assertTrue("禁止" in (r.get("error", "") + r.get("hint", "")) or "内网" in r.get("error", ""), r)
            self.assertFalse((self.ws / "x.bin").exists())
        finally:
            self._p.start()

    def test_invalid_url_and_dest(self):
        self.assertFalse(self.run_dl(url="file:///C:/Windows/win.ini").get("ok"))
        self.assertFalse(self.run_dl(url="").get("ok"))
        self.assertFalse(self.run_dl(dest_path="").get("ok"))
        r = self.run_dl(dest_path="../escape.bin")
        self.assertFalse(r.get("ok"), r)
        self.assertFalse((self.ws.parent / "escape.bin").exists())

    def test_write_level_cannot_escape_workspace(self):
        outside = Path(tempfile.mkdtemp(prefix="dl-out-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        r = tools.run("download_file", {"url": self.url + "/file", "dest_path": str(outside / "o.bin")},
                      "write", str(self.ws))
        self.assertFalse(r.get("ok"), r)
        self.assertFalse((outside / "o.bin").exists())

    def test_max_size_mb_clamped_to_console_hard_limit(self):
        with mock.patch.object(tools_download, "configured_max_mb", return_value=2):
            r = self.run_dl(dest_path="clamped.bin", max_size_mb=100)
            self.assertTrue(r.get("ok"), r)
            self.assertIn("本次上限：2 MB（控制台硬上限 2 MB）", r["output"])

    def test_configured_max_mb_parse_and_clamp(self):
        self._cfg.stop()  # setUp 把 configured_max_mb 整个 mock 成 512；这里测真实解析
        try:
            with mock.patch.object(tools_download, "parse_conf", return_value={"tools": {"download_max_mb": "1024"}}):
                self.assertEqual(tools_download.configured_max_mb(), 1024)
            with mock.patch.object(tools_download, "parse_conf", return_value={"tools": {"download_max_mb": "0"}}):
                self.assertEqual(tools_download.configured_max_mb(), 1)
            with mock.patch.object(tools_download, "parse_conf", return_value={"tools": {"download_max_mb": "99999"}}):
                self.assertEqual(tools_download.configured_max_mb(), 4096)
            with mock.patch.object(tools_download, "parse_conf", return_value={"tools": {}}):
                self.assertEqual(tools_download.configured_max_mb(), 512)
        finally:
            self._cfg.start()


class DownloadSettingsTest(unittest.TestCase):
    def test_apply_tool_config_download_limit(self):
        with mock.patch.object(ctl, "update_conf") as upd, \
                mock.patch.object(ctl, "tools_state", return_value={"level": "write"}), \
                mock.patch.object(ctl, "parse_conf", return_value={"tools": {}}):
            ctl.apply_tool_config({"download_max_mb": 1024})
            upd.assert_called_once_with({"tools": {"download_max_mb": "1024"}})
            with self.assertRaises(ValueError):
                ctl.apply_tool_config({"download_max_mb": 0})
            with self.assertRaises(ValueError):
                ctl.apply_tool_config({"download_max_mb": 4097})
            with self.assertRaises(ValueError):
                ctl.apply_tool_config({"download_max_mb": "abc"})

    def test_state_exposes_download_max_mb(self):
        src = (ROOT / "panel" / "ctl.py").read_text(encoding="utf-8")
        self.assertIn('"downloadMaxMb": max(1, min(4096, as_int(cfg_get(values, "tools", "download_max_mb", "512"), 512))),', src)


if __name__ == "__main__":
    unittest.main()
