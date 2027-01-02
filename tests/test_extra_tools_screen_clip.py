# -*- coding: utf-8 -*-
"""tools_extra2 screenshot / capture_window / capture_desktop / clipboard 单元测试。

屏幕捕获与剪贴板都用 mock（不实际截取 live 桌面、不读写真实剪贴板）。
screenshot 的 Edge/校验代理也 mock；不访问网络。
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools_extra2  # noqa: E402
import tools_extra2_clipboard as clip_mod  # noqa: E402
import tools_extra2_screen as screen_mod  # noqa: E402
import tools_extra2_win as win_mod  # noqa: E402
from tools_extra2_util import set_overwrite_hook  # noqa: E402

try:
    from PIL import Image
except Exception:  # pragma: no cover - 环境缺 PIL 时相关测试跳过
    Image = None


def _write_png(path, width, height):
    """写一张指定尺寸的纯色 PNG（测试假 Edge 输出）。"""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), (10, 20, 30)).save(str(path), format="PNG")


class _FakeProxy:
    def __init__(self):
        self.url = "http://127.0.0.1:43210"
        self.stopped = False

    def stop(self):
        self.stopped = True


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.addCleanup(set_overwrite_hook, None)


@unittest.skipIf(Image is None, "缺少 Pillow")
class ScreenshotTest(_Base):
    def setUp(self):
        super().setUp()
        self.proxy = _FakeProxy()
        self.commands = []

        def fake_run(cmd, timeout):
            self.commands.append(list(cmd))
            width = height = 0
            shot = ""
            for item in cmd:
                if item.startswith("--window-size="):
                    left, right = item.split("=", 1)[1].split(",")
                    width, height = int(left), int(right)
                elif item.startswith("--screenshot="):
                    shot = item.split("=", 1)[1]
            _write_png(shot, width, height)
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        p1 = mock.patch.object(screen_mod, "_find_edge", return_value="fake-edge")
        p2 = mock.patch.object(screen_mod, "_run_edge", side_effect=fake_run)
        p3 = mock.patch.object(screen_mod, "_start_proxy", return_value=self.proxy)
        for patcher in (p1, p2, p3):
            patcher.start()
            self.addCleanup(patcher.stop)
        self._fake_run = fake_run

    def _shot(self, args, level="write"):
        return tools_extra2._tool_screenshot(args, str(self.ws), level)

    def test_local_html_renders_png_with_size_and_proxy(self):
        (self.ws / "page.html").write_text("<h1>demo</h1>", encoding="utf-8")
        out = self._shot({"path": "page.html", "width": 320, "height": 200,
                          "output": "out/shot.png"})
        self.assertIsInstance(out, str)
        target = self.ws / "out" / "shot.png"
        self.assertTrue(target.is_file())
        with Image.open(target) as img:
            self.assertEqual(img.size, (320, 200))
        self.assertIn("320×200", out)
        self.assertIn(str(target), out)
        self.assertTrue(self.proxy.stopped)
        cmd = self.commands[0]
        self.assertIn("--proxy-server=http://127.0.0.1:43210", cmd)
        self.assertIn("--proxy-bypass-list=<-loopback>", cmd)
        self.assertTrue(any(item.startswith("--user-data-dir=") for item in cmd))
        self.assertTrue(cmd[-1].startswith("file:///") and cmd[-1].endswith("page.html"))

    def test_local_svg_and_region_crop(self):
        (self.ws / "pic.svg").write_text(
            "<svg xmlns='http://www.w3.org/2000/svg' width='320' height='200'></svg>",
            encoding="utf-8")
        out = self._shot({"path": "pic.svg", "width": 320, "height": 200,
                          "output": "crop.png", "region": [10, 20, 100, 50]})
        self.assertIsInstance(out, str)
        with Image.open(self.ws / "crop.png") as img:
            self.assertEqual(img.size, (100, 50))
        self.assertIn("100×50", out)

    def test_region_out_of_bounds_rejected_and_cleaned(self):
        (self.ws / "page.html").write_text("<h1>demo</h1>", encoding="utf-8")
        out = self._shot({"path": "page.html", "width": 320, "height": 200,
                          "output": "shot.png", "region": {"x": 300, "y": 0, "width": 100,
                                                           "height": 50}})
        self.assertIsInstance(out, dict)
        self.assertIn("超出截图范围", out["error"])
        self.assertFalse((self.ws / "shot.png").exists())
        self.assertTrue(self.proxy.stopped)

    def test_invalid_sizes_clamped(self):
        (self.ws / "page.html").write_text("<h1>demo</h1>", encoding="utf-8")
        out = self._shot({"path": "page.html", "width": 1, "height": 999999,
                          "output": "clamped.png"})
        self.assertIsInstance(out, str)
        with Image.open(self.ws / "clamped.png") as img:
            self.assertEqual(img.size, (64, 4096))

    def test_output_no_overwrite_and_hook(self):
        (self.ws / "page.html").write_text("<h1>demo</h1>", encoding="utf-8")
        target = self.ws / "existing.png"
        _write_png(target, 10, 10)
        out = self._shot({"path": "page.html", "output": "existing.png"})
        self.assertIsInstance(out, dict)
        self.assertIn("已存在", out["error"])
        self.assertEqual(len(self.commands), 0)

        calls = []
        set_overwrite_hook(lambda *args: calls.append(args))
        out = self._shot({"path": "page.html", "output": "existing.png", "overwrite": True,
                          "width": 100, "height": 80})
        self.assertIsInstance(out, str)
        self.assertTrue(calls)
        with Image.open(target) as img:
            self.assertEqual(img.size, (100, 80))

    def test_local_outside_workspace_requires_full(self):
        outside = self.tmp / "outside.html"
        outside.write_text("<h1>x</h1>", encoding="utf-8")
        out = self._shot({"path": str(outside), "output": "shot.png"})
        self.assertIsInstance(out, dict)
        self.assertTrue("越界" in out["error"] or "权限" in out["error"], out["error"])
        out = self._shot({"path": str(outside), "output": "shot.png"}, level="full")
        self.assertIsInstance(out, str)
        self.assertTrue((self.ws / "shot.png").is_file())

    def test_private_url_rejected_before_edge(self):
        out = self._shot({"url": "http://127.0.0.1:8090/api/tools", "output": "x.png"})
        self.assertIsInstance(out, dict)
        self.assertIn("内网", out["error"])
        self.assertEqual(len(self.commands), 0)

    def test_public_url_uses_safe_url_pin_and_proxy(self):
        with mock.patch.object(screen_mod.net, "safe_url",
                               return_value="https://example.test/page") as safe, \
                mock.patch.object(screen_mod, "_resolver_flags",
                                  return_value=["--host-resolver-rules=MAP example.test 93.184.216.34"]):
            out = self._shot({"url": "https://example.test/page", "output": "web.png",
                              "width": 300, "height": 150})
        self.assertIsInstance(out, str)
        safe.assert_called_once_with("https://example.test/page")
        cmd = self.commands[0]
        self.assertIn("https://example.test/page", cmd)
        self.assertIn("--host-resolver-rules=MAP example.test 93.184.216.34", cmd)
        self.assertIn("--proxy-bypass-list=<-loopback>", cmd)

    def test_rejects_both_path_and_url_and_bad_suffix(self):
        out = self._shot({"path": "a.html", "url": "https://example.test"})
        self.assertIsInstance(out, dict)
        self.assertIn("只能给一个", out["error"])
        (self.ws / "a.html").write_text("x", encoding="utf-8")
        (self.ws / "a.txt").write_text("x", encoding="utf-8")
        out = self._shot({"path": "a.html", "output": "a.jpg"})
        self.assertIsInstance(out, dict)
        self.assertIn(".png", out["error"])
        out = self._shot({"path": "a.txt", "output": "a.png"})
        self.assertIsInstance(out, dict)
        self.assertIn("不支持", out["error"])

    def test_no_edge_and_proxy_failure_are_explicit(self):
        (self.ws / "page.html").write_text("x", encoding="utf-8")
        with mock.patch.object(screen_mod, "_find_edge", return_value=""):
            out = self._shot({"path": "page.html", "output": "a.png"})
        self.assertIsInstance(out, dict)
        self.assertIn("没有可用的", out["error"])
        with mock.patch.object(screen_mod, "_start_proxy",
                               side_effect=RuntimeError("boom")):
            out = self._shot({"path": "page.html", "output": "b.png"})
        self.assertIsInstance(out, dict)
        self.assertIn("校验代理启动失败", out["error"])
        self.assertFalse((self.ws / "b.png").exists())

    def test_render_failure_cleans_temp_dir_and_proxy(self):
        (self.ws / "page.html").write_text("x", encoding="utf-8")
        scratch = self.tmp / "shot-tmp"
        scratch.mkdir()
        self.proxy.stopped = False
        with mock.patch.object(screen_mod.tempfile, "mkdtemp", return_value=str(scratch)), \
                mock.patch.object(screen_mod, "_run_edge",
                                  return_value=subprocess.CompletedProcess([], 1, b"",
                                                                          b"boom")):
            out = self._shot({"path": "page.html", "output": "fail.png"})
        self.assertIsInstance(out, dict)
        self.assertIn("渲染失败", out["error"])
        self.assertIn("boom", out["error"])
        self.assertFalse(scratch.exists())
        self.assertTrue(self.proxy.stopped)
        self.assertFalse((self.ws / "fail.png").exists())

    def test_level_read_rejected(self):
        (self.ws / "page.html").write_text("x", encoding="utf-8")
        out = self._shot({"path": "page.html", "output": "a.png"}, level="read")
        self.assertIsInstance(out, dict)
        self.assertIn("权限不足", out["error"])


@unittest.skipIf(Image is None, "缺少 Pillow")
class CaptureDesktopTest(_Base):
    def test_mocked_grab_saves_png(self):
        with mock.patch.object(screen_mod, "_grab_desktop",
                               return_value=Image.new("RGB", (120, 80), (1, 2, 3))):
            out = tools_extra2._tool_capture_desktop({"output": "desk.png"}, str(self.ws), "full")
        self.assertIsInstance(out, str)
        target = self.ws / "desk.png"
        self.assertTrue(target.is_file())
        with Image.open(target) as img:
            self.assertEqual(img.size, (120, 80))
        self.assertIn("120×80", out)
        self.assertIn("全部屏幕", out)

    def test_requires_full_and_default_no_overwrite(self):
        with mock.patch.object(screen_mod, "_grab_desktop",
                               return_value=Image.new("RGB", (50, 40))):
            out = tools_extra2._tool_capture_desktop({"output": "desk.png"}, str(self.ws), "write")
            self.assertIsInstance(out, dict)
            self.assertIn("权限不足", out["error"])
            out = tools_extra2._tool_capture_desktop({"output": "desk.png"}, str(self.ws), "full")
            self.assertIsInstance(out, str)
            out = tools_extra2._tool_capture_desktop({"output": "desk.png"}, str(self.ws), "full")
            self.assertIsInstance(out, dict)
            self.assertIn("已存在", out["error"])

    def test_grab_error_and_no_graphics(self):
        err = screen_mod.ScreenError("无图形环境（测试）", "在桌面会话中运行")
        with mock.patch.object(screen_mod, "_grab_desktop", side_effect=err):
            out = tools_extra2._tool_capture_desktop({"output": "d.png"}, str(self.ws), "full")
        self.assertIsInstance(out, dict)
        self.assertIn("无图形环境", out["error"])
        with mock.patch.object(screen_mod, "IS_WIN", False), \
                mock.patch.object(screen_mod.sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(screen_mod.ScreenError) as ctx:
                screen_mod._grab_desktop(True)
        self.assertIn("无图形环境", str(ctx.exception))


@unittest.skipIf(Image is None, "缺少 Pillow")
class CaptureWindowTest(_Base):
    def test_title_match_mocked_capture(self):
        with mock.patch.object(win_mod, "IS_WIN", True), \
                mock.patch.object(win_mod, "_find_windows_by_title",
                                  return_value=[{"hwnd": 123, "title": "Demo Window"}]), \
                mock.patch.object(win_mod, "_capture_window_image",
                                  return_value=Image.new("RGB", (200, 100))):
            out = tools_extra2._tool_capture_window({"title": "Demo", "output": "win.png"},
                                                    str(self.ws), "full")
        self.assertIsInstance(out, str)
        self.assertIn("Demo Window", out)
        self.assertIn("200×100", out)
        with Image.open(self.ws / "win.png") as img:
            self.assertEqual(img.size, (200, 100))

    def test_hwnd_direct_and_invalid(self):
        with mock.patch.object(win_mod, "IS_WIN", True), \
                mock.patch.object(win_mod, "_capture_window_image",
                                  return_value=Image.new("RGB", (30, 20))) as capture:
            out = tools_extra2._tool_capture_window({"hwnd": "0x7B", "output": "w.png"},
                                                    str(self.ws), "full")
        self.assertIsInstance(out, str)
        capture.assert_called_once_with(123)
        self.assertIn("hwnd=123", out)
        with mock.patch.object(win_mod, "IS_WIN", True):
            out = tools_extra2._tool_capture_window({"hwnd": "0xZZ", "output": "w2.png"},
                                                    str(self.ws), "full")
        self.assertIsInstance(out, dict)
        self.assertIn("不合法", out["error"])

    def test_ambiguous_or_missing_window(self):
        matches = [{"hwnd": 1, "title": "Note A"}, {"hwnd": 2, "title": "Note B"}]
        with mock.patch.object(win_mod, "IS_WIN", True), \
                mock.patch.object(win_mod, "_find_windows_by_title", return_value=matches), \
                mock.patch.object(win_mod, "_capture_window_image") as capture:
            out = tools_extra2._tool_capture_window({"title": "Note", "output": "w.png"},
                                                    str(self.ws), "full")
        self.assertIsInstance(out, dict)
        self.assertIn("多个窗口", out["error"])
        self.assertIn("hwnd=1", out["error"])
        capture.assert_not_called()
        with mock.patch.object(win_mod, "IS_WIN", True), \
                mock.patch.object(win_mod, "_find_windows_by_title", return_value=[]):
            out = tools_extra2._tool_capture_window({"title": "None", "output": "w.png"},
                                                    str(self.ws), "full")
        self.assertIsInstance(out, dict)
        self.assertIn("未找到", out["error"])

    def test_capture_error_no_crash_and_requires_full(self):
        with mock.patch.object(win_mod, "IS_WIN", True), \
                mock.patch.object(win_mod, "_capture_window_image",
                                  side_effect=win_mod.WindowCaptureError("窗口已最小化", "恢复窗口")):
            out = tools_extra2._tool_capture_window({"hwnd": 5, "output": "w.png"},
                                                    str(self.ws), "full")
        self.assertIsInstance(out, dict)
        self.assertIn("最小化", out["error"])
        self.assertFalse((self.ws / "w.png").exists())
        with mock.patch.object(win_mod, "IS_WIN", True):
            out = tools_extra2._tool_capture_window({"hwnd": 5, "output": "w.png"},
                                                    str(self.ws), "write")
        self.assertIsInstance(out, dict)
        self.assertIn("权限不足", out["error"])

    def test_unsupported_platform_and_selection_validation(self):
        with mock.patch.object(win_mod, "IS_WIN", False):
            out = tools_extra2._tool_capture_window({"hwnd": 5, "output": "w.png"},
                                                    str(self.ws), "full")
        self.assertIsInstance(out, dict)
        self.assertIn("仅支持 Windows", out["error"])
        with mock.patch.object(win_mod, "IS_WIN", True):
            out = tools_extra2._tool_capture_window({"output": "w.png"}, str(self.ws), "full")
            self.assertIsInstance(out, dict)
            self.assertIn("缺少窗口选择条件", out["error"])
            out = tools_extra2._tool_capture_window(
                {"hwnd": 5, "title": "x", "output": "w.png"}, str(self.ws), "full")
            self.assertIsInstance(out, dict)
            self.assertIn("只能给一个", out["error"])

    def test_parse_hwnd(self):
        self.assertEqual(win_mod._parse_hwnd("123"), 123)
        self.assertEqual(win_mod._parse_hwnd("0x7b"), 123)
        self.assertEqual(win_mod._parse_hwnd(456), 456)
        for bad in ("", "abc", "0", "-1", True, None):
            self.assertIsNone(win_mod._parse_hwnd(bad))


class ClipboardTest(_Base):
    def setUp(self):
        super().setUp()
        p1 = mock.patch.object(clip_mod, "_clipboard_read", return_value="secret text")
        p2 = mock.patch.object(clip_mod, "_clipboard_write")
        self.fake_read = p1.start()
        self.fake_write = p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

    def _call(self, args, level="write"):
        return tools_extra2._tool_clipboard(args, str(self.ws), level)

    def test_read_returns_text(self):
        out = self._call({"action": "read"})
        self.assertIsInstance(out, str)
        self.assertIn("secret text", out)
        self.assertIn("11 字符", out)

    def test_read_empty(self):
        self.fake_read.return_value = ""
        out = self._call({"action": "read"})
        self.assertIsInstance(out, str)
        self.assertIn("为空", out)

    def test_write_passes_text_but_does_not_echo(self):
        out = self._call({"action": "write", "text": "PRIVATE-CONTENT"})
        self.assertIsInstance(out, str)
        self.assertIn("已写入", out)
        self.assertIn("15 字符", out)
        self.assertNotIn("PRIVATE-CONTENT", out)
        self.fake_write.assert_called_once_with("PRIVATE-CONTENT")

    def test_length_limits(self):
        with mock.patch.object(clip_mod, "MAX_CLIPBOARD_CHARS", 5):
            out = self._call({"action": "write", "text": "123456"})
            self.assertIsInstance(out, dict)
            self.assertIn("太长", out["error"])
            self.fake_write.assert_not_called()
            self.fake_read.return_value = "abcdefgh"
            out = self._call({"action": "read"})
            self.assertIsInstance(out, str)
            self.assertIn("只显示前 5 字符", out)
            self.assertIn("abcde", out)
            self.assertNotIn("fgh", out)
            self.assertIn("已截断", out)

    def test_missing_text_and_unknown_action(self):
        out = self._call({"action": "write"})
        self.assertIsInstance(out, dict)
        self.assertIn("缺少 text", out["error"])
        out = self._call({"action": "write", "text": 5})
        self.assertIsInstance(out, dict)
        self.assertIn("必须是字符串", out["error"])
        out = self._call({"action": "copy"})
        self.assertIsInstance(out, dict)
        self.assertIn("未知 action", out["error"])

    def test_requires_write_level(self):
        out = self._call({"action": "read"}, level="read")
        self.assertIsInstance(out, dict)
        self.assertIn("权限不足", out["error"])

    def test_errors_do_not_echo_content(self):
        self.fake_write.side_effect = RuntimeError("PRIVATE-CONTENT")
        out = self._call({"action": "write", "text": "PRIVATE-CONTENT"})
        self.assertIsInstance(out, dict)
        self.assertNotIn("PRIVATE-CONTENT", str(out))
        self.fake_read.side_effect = clip_mod.ClipboardError("无图形环境", "在桌面会话中运行")
        out = self._call({"action": "read"})
        self.assertIsInstance(out, dict)
        self.assertIn("无图形环境", out["error"])
        self.assertIn("在桌面会话中运行", out["hint"])

    def test_linux_no_display_raises(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(clip_mod.ClipboardError) as ctx:
                clip_mod._linux_commands()
        self.assertIn("无图形环境", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
