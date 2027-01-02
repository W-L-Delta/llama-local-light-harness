# -*- coding: utf-8 -*-
"""env_info 依赖探测与工具就绪状态测试（注入假命令/环境，不联网、不启动外部程序）。"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import resource_runtime as rr  # noqa: E402
from core import tool_deps  # noqa: E402
from core.resource_governor import (AcquireTimeout, ResourceGovernor,  # noqa: E402
                                    classify_tool_pool)
import tools_devread as devread  # noqa: E402
import tools_extra2_screen as screen_mod  # noqa: E402
import tools_office as office_mod  # noqa: E402
import tools_pdf as pdf_mod  # noqa: E402


class BrowserProbeCase(unittest.TestCase):
    def test_windows_uses_path_and_fixed_install_paths(self):
        found = {"msedge": r"C:\Edge\msedge.exe"}
        rows = tool_deps.probe_browsers(
            which=lambda name: found.get(name),
            exists=lambda path: path.endswith(r"Google\Chrome\Application\chrome.exe"),
            system="Windows", env={})
        by = {row["label"]: row for row in rows}
        self.assertEqual(by["Edge"]["path"], r"C:\Edge\msedge.exe")
        self.assertTrue(by["Chrome"]["found"])
        self.assertIn("Google", by["Chrome"]["path"])
        self.assertFalse(by["Firefox"]["found"])
        self.assertEqual(by["Firefox"]["path"], "")

    def test_posix_browser_names_and_missing(self):
        rows = tool_deps.probe_browsers(
            which=lambda name: "/usr/bin/google-chrome" if name == "google-chrome" else None,
            exists=lambda path: False, system="Linux", env={})
        by = {row["label"]: row for row in rows}
        self.assertEqual(by["Chrome"]["path"], "/usr/bin/google-chrome")
        self.assertFalse(by["Edge"]["found"])
        self.assertFalse(by["Firefox"]["found"])

    def test_windows_env_candidate_is_expanded(self):
        rows = tool_deps.probe_browsers(
            which=lambda name: None,
            exists=lambda path: path == r"C:\Users\demo\AppData\Local\Google\Chrome\Application\chrome.exe",
            system="Windows", env={"LOCALAPPDATA": r"C:\Users\demo\AppData\Local"})
        by = {row["label"]: row for row in rows}
        self.assertTrue(by["Chrome"]["found"])
        self.assertNotIn("%LOCALAPPDATA%", by["Chrome"]["path"])


class CommandProbeCase(unittest.TestCase):
    def test_optional_commands_only_use_path(self):
        found = {"pandoc": "/usr/bin/pandoc", "libreoffice": "/usr/bin/libreoffice"}
        rows = tool_deps.probe_commands(which=lambda name: found.get(name))
        by = {row["label"]: row for row in rows}
        self.assertEqual(by["pandoc"]["path"], "/usr/bin/pandoc")
        self.assertTrue(by["libreoffice"]["found"])
        for name in ("soffice", "pdftoppm", "pdftotext"):
            self.assertFalse(by[name]["found"], name)

    def test_collect_report_never_spawns_processes(self):
        with mock.patch("subprocess.run", side_effect=AssertionError("不应启动进程")), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("不应启动进程")):
            report = tool_deps.collect_report(
                which=lambda name: None, find_spec=lambda name: None,
                exists=lambda path: False, env={}, system="Linux")
        self.assertEqual(set(report), {"browsers", "commands", "modules", "backends", "tools"})
        self.assertFalse(any(item["found"] for item in report["browsers"]))


class ModuleProbeCase(unittest.TestCase):
    def test_find_spec_exception_degrades_to_unknown(self):
        def fake_spec(name):
            if name == "docx":
                raise RuntimeError("probe failed")
            if name == "PIL":
                return object()
            return None

        rows = tool_deps.probe_modules(find_spec=fake_spec)
        by = {row["label"]: row for row in rows}
        self.assertEqual(by["docx 库"]["status"], "unknown")
        self.assertFalse(by["docx 库"]["found"])
        self.assertTrue(by["Pillow"]["found"])
        self.assertEqual(by["Pillow"]["status"], "ready")
        self.assertEqual(by["xlsx 库"]["status"], "missing")


class BackendAndReadinessCase(unittest.TestCase):
    def _rows(self, found_browser=False, pillow=False):
        browsers = [{"label": "Chrome", "found": found_browser, "path": "/usr/bin/chrome"},
                    {"label": "Edge", "found": False, "path": ""},
                    {"label": "Firefox", "found": False, "path": ""}]
        modules = [{"label": "Pillow", "found": pillow, "status": "ready" if pillow else "missing",
                    "note": "Pillow"}]
        return browsers, modules

    def test_linux_missing_screenshot_pillow_and_clipboard(self):
        browsers, modules = self._rows(False, False)
        backends = tool_deps.probe_backends(
            browsers=browsers, modules=modules, which=lambda name: None, env={}, system="Linux")
        by = {row["label"]: row for row in backends}
        self.assertFalse(by["桌面会话"]["found"])
        self.assertFalse(by["剪贴板后端"]["found"])
        self.assertIn("DISPLAY", by["桌面会话"]["detail"])
        tools = {row["tool"]: row for row in tool_deps.tool_readiness(
            browsers=browsers, modules=modules, backends=backends, system="Linux")}
        self.assertEqual(tools["screenshot"]["status"], "missing")
        self.assertIn("Edge/Chromium", tools["screenshot"]["missing"])
        self.assertIn("安装", tools["screenshot"]["hint"])
        self.assertEqual(tools["capture_desktop"]["status"], "missing")
        self.assertIn("Pillow", tools["capture_desktop"]["missing"])
        self.assertEqual(tools["capture_window"]["status"], "unsupported")
        self.assertEqual(tools["clipboard"]["status"], "missing")
        self.assertEqual(tools["export_pdf"]["status"], "partial")
        self.assertIn("降级", tools["export_pdf"]["hint"])
        self.assertIn("env_info", tools["export_pdf"]["hint"])
        for name in ("read_document", "create_docx", "edit_pptx", "pdf_pages", "diff_document"):
            self.assertEqual(tools[name]["status"], "ready", name)
            self.assertIn("标准库", tools[name]["hint"])

    def test_render_browser_and_pillow_ready(self):
        browsers, modules = self._rows(True, True)
        backends = tool_deps.probe_backends(
            browsers=browsers, modules=modules, which=lambda name: None,
            env={"DISPLAY": ":0"}, system="Linux")
        tools = {row["tool"]: row for row in tool_deps.tool_readiness(
            browsers=browsers, modules=modules, backends=backends, system="Linux")}
        self.assertEqual(tools["screenshot"]["status"], "ready")
        self.assertEqual(tools["capture_desktop"]["status"], "ready")
        self.assertEqual(tools["export_pdf"]["status"], "ready")
        self.assertEqual(tools["capture_window"]["status"], "unsupported")

    def test_clipboard_backend_selection(self):
        browsers, modules = self._rows(False, True)
        wayland_which = {"wl-paste": "/usr/bin/wl-paste", "wl-copy": "/usr/bin/wl-copy"}
        rows = tool_deps.probe_backends(
            browsers=browsers, modules=modules,
            which=lambda name: wayland_which.get(name),
            env={"WAYLAND_DISPLAY": "wayland-0"}, system="Linux")
        clip = {row["label"]: row for row in rows}["剪贴板后端"]
        self.assertTrue(clip["found"])
        self.assertIn("Wayland", clip["detail"])
        x11 = tool_deps.probe_backends(
            browsers=browsers, modules=modules,
            which=lambda name: "/usr/bin/xclip" if name == "xclip" else None,
            env={"DISPLAY": ":0"}, system="Linux")
        self.assertTrue({row["label"]: row for row in x11}["剪贴板后端"]["found"])
        mac = tool_deps.probe_backends(
            browsers=browsers, modules=modules,
            which=lambda name: "/usr/bin/" + name if name in ("pbpaste", "pbcopy") else None,
            env={}, system="Darwin")
        self.assertTrue({row["label"]: row for row in mac}["剪贴板后端"]["found"])
        win = tool_deps.probe_backends(
            browsers=browsers, modules=modules, which=lambda name: None, env={}, system="Windows")
        self.assertTrue({row["label"]: row for row in win}["剪贴板后端"]["found"])
        mac_missing = tool_deps.probe_backends(
            browsers=browsers, modules=modules, which=lambda name: None, env={}, system="Darwin")
        mac_tools = {row["tool"]: row for row in tool_deps.tool_readiness(
            browsers=browsers, modules=modules, backends=mac_missing, system="Darwin")}
        self.assertIn("pbpaste", mac_tools["clipboard"]["hint"])


class EnvInfoIntegrationCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tool-deps-env-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = str(Path(self._tmp.name) / "ws")
        Path(self.ws).mkdir()
        devread._CACHE.clear()
        self.addCleanup(devread._CACHE.clear)

    def test_new_sections_appended_after_old_structure(self):
        report = {
            "browsers": [{"label": "Edge", "found": False, "path": ""}],
            "commands": [{"label": "pandoc", "found": True, "path": "/usr/bin/pandoc"}],
            "modules": [{"label": "Pillow", "found": False, "status": "missing",
                         "note": "截图/图像可选库"}],
            "backends": [{"label": "截图渲染（Edge/Chromium 无头）", "found": False,
                          "detail": "", "hint": "安装 Microsoft Edge 或 Google Chrome"}],
            "tools": [{"tool": "screenshot", "status": "missing",
                       "missing": ["Edge/Chromium"], "hint": "安装浏览器"}],
        }
        with mock.patch.object(devread.shutil, "which", return_value=None), \
                mock.patch.object(devread.tool_deps, "collect_report", return_value=report):
            out = devread._tool_env_info({}, self.ws, "read")
        self.assertIn("工具链（固定白名单", out)
        self.assertIn("未找到: ", out)
        self.assertIn("浏览器（只查 PATH 与常见安装路径，不启动浏览器）:", out)
        self.assertIn("- Edge: 缺失", out)
        self.assertIn("可选命令（只在 PATH 查找，不执行）:", out)
        self.assertIn("- pandoc: 在 PATH [/usr/bin/pandoc]", out)
        self.assertIn("截图/剪贴板后端:", out)
        self.assertIn("工具依赖就绪状态:", out)
        self.assertIn("- screenshot: 缺失（缺少：Edge/Chromium）", out)
        self.assertIn("建议：安装浏览器", out)


class MissingDependencyErrorCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tool-deps-err-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir()

    def test_screenshot_without_browser_returns_actionable_error(self):
        (self.ws / "page.html").write_text("<h1>demo</h1>", encoding="utf-8")
        with mock.patch.object(screen_mod, "_find_edge", return_value=""):
            out = screen_mod._tool_screenshot(
                {"path": "page.html", "output": "shot.png"}, str(self.ws), "write")
        self.assertIsInstance(out, dict)
        self.assertFalse(out["ok"])
        self.assertIn("Edge/Chromium", out["error"])
        self.assertIn("安装", out.get("hint", ""))
        self.assertFalse((self.ws / "shot.png").exists())

    def test_export_pdf_without_browser_fails_for_docx_but_degrades_markdown(self):
        created = office_mod._tool_create_docx(
            {"path": "d.docx", "content": "段落"}, str(self.ws), "write")
        self.assertIsInstance(created, str)
        (self.ws / "doc.md").write_text("# 标题\n\n正文\n", encoding="utf-8")
        with mock.patch.object(pdf_mod, "EDGE_FINDER", lambda: ""):
            failed = pdf_mod._tool_export_pdf(
                {"source": "d.docx", "path": "d.pdf"}, str(self.ws), "write")
            fallback = pdf_mod._tool_export_pdf(
                {"source": "doc.md", "path": "doc.pdf"}, str(self.ws), "write")
        self.assertIsInstance(failed, dict)
        self.assertIn("Edge/Chromium", failed["error"])
        self.assertIn("env_info", failed.get("hint", ""))
        self.assertFalse((self.ws / "d.pdf").exists())
        self.assertIsInstance(fallback, str)
        self.assertIn("降级", fallback)
        self.assertTrue((self.ws / "doc.pdf").read_bytes().startswith(b"%PDF-"))


class HeavyPoolCase(unittest.TestCase):
    def tearDown(self):
        rr.reset()

    def test_screen_office_pdf_and_clipboard_are_heavy(self):
        names = ("screenshot", "capture_window", "capture_desktop", "clipboard",
                 "export_pdf", "pdf_pages", "read_document", "create_docx", "create_xlsx",
                 "create_pptx", "edit_docx", "edit_xlsx", "edit_pptx", "diff_document")
        for name in names:
            self.assertEqual(classify_tool_pool(name), "heavy", name)

    def test_heavy_lease_blocks_second_heavy_tool_until_release(self):
        gov = ResourceGovernor(capacities={"read": 1, "network": 1, "exec": 1, "heavy": 1})
        rr.set_governor(gov)
        first = rr.acquire_tool("screenshot", call_id="shot-1")
        self.assertEqual(first.pool, "heavy")
        with self.assertRaises(AcquireTimeout):
            rr.acquire_tool("export_pdf", call_id="pdf-1", timeout_ms=20)
        self.assertTrue(rr.release(first))
        second = rr.acquire_tool("export_pdf", call_id="pdf-2")
        self.assertEqual(second.pool, "heavy")
        self.assertTrue(rr.release(second))


class TextHygieneCase(unittest.TestCase):
    def test_changed_files_avoid_identity_word(self):
        paths = (ROOT / "panel" / "core" / "tool_deps.py",
                 ROOT / "panel" / "tools_devread.py",
                 ROOT / "panel" / "agent" / "prompt.py")
        for path in paths:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("\u7528\u6237", text, str(path))


if __name__ == "__main__":
    unittest.main()
