# -*- coding: utf-8 -*-
"""多选原生文件选择：lora(.gguf) / skill(.md) 的核心对话框、API、JS VM 与 C# 守卫。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import pickfile  # noqa: E402
from api import post_sys  # noqa: E402

PICK_JS = (ROOT / "panel" / "assets" / "ui" / "pick-file.js").read_text(encoding="utf-8")
PICK_CS = (ROOT / "chat-app" / "src" / "PickFile.cs").read_text(encoding="utf-8-sig")
APP_PY = (ROOT / "panel" / "app.py").read_text(encoding="utf-8")
I18N_EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")


class _H:
    def __init__(self):
        self.sent = None

    def _json(self, body, code=200):
        self.sent = ("json", body, code)
        return self.sent

    def _error(self, msg, code=400):
        self.sent = ("error", msg, code)
        return self.sent


def _win_run(stdout=b"", returncode=0, stderr=b""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _win_pick(func, kind, run=None, **kwargs):
    """在 Windows + PowerShell 打桩环境下调用 pick_file/pick_files。"""
    with mock.patch.object(pickfile, "IS_WIN", True), \
         mock.patch.object(pickfile.shutil, "which",
                           side_effect=lambda n: r"C:\Windows\powershell.exe"
                           if n.startswith("powershell") else None), \
         mock.patch.object(pickfile.subprocess, "run", return_value=run) as spy:
        out = func(kind, **kwargs)
    return out, spy


def _linux_pick(func, kind, run, desktop="GNOME", both=False, **kwargs):
    """在 Linux + 指定桌面打桩环境下调用 pick_file/pick_files。"""
    preferred = "kdialog" if "KDE" in desktop else "zenity"

    def which(name):
        if both or name == preferred:
            return "/usr/bin/" + name
        return None

    with mock.patch.object(pickfile, "IS_WIN", False), \
         mock.patch.dict(os.environ, {"DISPLAY": ":99", "XDG_CURRENT_DESKTOP": desktop},
                         clear=True), \
         mock.patch.object(pickfile.shutil, "which", side_effect=which), \
         mock.patch.object(pickfile.subprocess, "run", return_value=run) as spy:
        out = func(kind, **kwargs)
    return out, spy


class PickFilesKindsTest(unittest.TestCase):
    def test_kinds_and_titles_include_lora_and_skill(self):
        for kind in ("lora", "skill"):
            self.assertIn(kind, pickfile.KINDS)
            self.assertIn(kind, pickfile.TITLES)
        self.assertEqual(pickfile.TITLES["lora"], "选择 LoRA 文件")
        self.assertEqual(pickfile.TITLES["skill"], "选择 Skill 文件")

    def test_invalid_kind_never_opens_dialog(self):
        with mock.patch.object(pickfile.subprocess, "run") as run:
            out = pickfile.pick_files("bogus")
        self.assertFalse(out["ok"])
        self.assertIn("未知文件类型", out["error"])
        run.assert_not_called()


class PickFilesWindowsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pickfiles-win-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_windows_lora_multi_command_and_json_output(self):
        paths = [r"C:\Models\a b.gguf", r"D:\数据\LoRA 中文.gguf"]
        run = _win_run(stdout=json.dumps(paths, ensure_ascii=False).encode("utf-8"))
        out, spy = _win_pick(pickfile.pick_files, "lora", run,
                             start_dir=str(self.tmp), title="选择 LoRA 文件")
        self.assertEqual(out, {"ok": True, "paths": paths})
        args = spy.call_args[0][0]
        self.assertIsInstance(args, list)
        command = " ".join(args)
        self.assertIn("OpenFileDialog", command)
        self.assertIn("$d.Multiselect = $true", command)
        self.assertIn("ConvertTo-Json", command)
        self.assertIn("$d.FileNames", command)
        self.assertEqual(args[0], r"C:\Windows\powershell.exe")
        self.assertIn("-Command", args)
        kwargs = spy.call_args[1]
        env = kwargs["env"]
        self.assertEqual(env["TLH_PICK_TITLE"], "选择 LoRA 文件")
        self.assertEqual(env["TLH_PICK_INIT"], str(self.tmp.resolve()))
        self.assertIn("*.gguf", env["TLH_PICK_FILTER"])
        self.assertNotIn("*.md", env["TLH_PICK_FILTER"])
        self.assertEqual(kwargs["timeout"], pickfile.DIALOG_TIMEOUT)
        self.assertEqual(kwargs["creationflags"], pickfile.CREATE_NO_WINDOW)

    def test_windows_skill_multi_filter_is_only_md(self):
        paths = [r"C:\skills\a.md", r"C:\skills\b c.md"]
        run = _win_run(stdout=json.dumps(paths, ensure_ascii=False).encode("utf-8"))
        out, spy = _win_pick(pickfile.pick_files, "skill", run, title="选择 Skill 文件")
        self.assertEqual(out, {"ok": True, "paths": paths})
        command = " ".join(spy.call_args[0][0])
        self.assertIn("$d.Multiselect = $true", command)
        env = spy.call_args[1]["env"]
        self.assertIn("*.md", env["TLH_PICK_FILTER"])
        self.assertNotIn("*.gguf", env["TLH_PICK_FILTER"])
        self.assertEqual(env["TLH_PICK_TITLE"], "选择 Skill 文件")

    def test_windows_skill_single_uses_md_single_select(self):
        run = _win_run(stdout="C:\\skills\\one.md\n".encode("utf-8"))
        out, spy = _win_pick(pickfile.pick_file, "skill", run)
        self.assertEqual(out, {"ok": True, "path": "C:\\skills\\one.md"})
        command = " ".join(spy.call_args[0][0])
        self.assertIn("$d.Multiselect = $false", command)
        self.assertNotIn("$d.Multiselect = $true", command)
        self.assertIn("*.md", spy.call_args[1]["env"]["TLH_PICK_FILTER"])

    def test_windows_model_single_result_shape_unchanged(self):
        out, spy = _win_pick(pickfile.pick_file, "model", _win_run(stdout=b"C:\\m.gguf\n"))
        self.assertEqual(out, {"ok": True, "path": "C:\\m.gguf"})
        command = " ".join(spy.call_args[0][0])
        self.assertIn("$d.Multiselect = $false", command)
        self.assertNotIn("ConvertTo-Json", command)

    def test_windows_pick_files_multi_false_returns_single_in_paths(self):
        out, spy = _win_pick(pickfile.pick_files, "lora",
                             _win_run(stdout=b"C:\\lora\\a.gguf\n"), multi=False)
        self.assertEqual(out, {"ok": True, "paths": ["C:\\lora\\a.gguf"]})
        command = " ".join(spy.call_args[0][0])
        self.assertIn("$d.Multiselect = $false", command)
        self.assertNotIn("ConvertTo-Json", command)

    def test_windows_existing_kinds_stay_single_even_with_multi_true(self):
        run = _win_run(stdout=b"C:\\models\\a.gguf\n")
        out, spy = _win_pick(pickfile.pick_files, "model", run)
        self.assertEqual(out, {"ok": True, "paths": ["C:\\models\\a.gguf"]})
        command = " ".join(spy.call_args[0][0])
        self.assertIn("$d.Multiselect = $false", command)
        self.assertNotIn("ConvertTo-Json", command)

    def test_windows_multi_cancel_is_not_error(self):
        out, _ = _win_pick(pickfile.pick_files, "lora", _win_run(returncode=3))
        self.assertEqual(out, {"ok": False, "canceled": True})

    def test_windows_multi_failure_error_is_readable(self):
        out, _ = _win_pick(pickfile.pick_files, "lora", _win_run(returncode=1, stderr=b"boom"))
        self.assertFalse(out["ok"])
        self.assertIn("boom", out["error"])

    def test_windows_multi_malformed_output_is_error(self):
        for stdout in (b"not-json", b'{"a":1}', b"[]", b'["", "  "]',
                       b'["C:\\\\a.gguf", 1]'):
            with self.subTest(stdout=stdout):
                out, _ = _win_pick(pickfile.pick_files, "lora", _win_run(stdout=stdout))
                self.assertFalse(out["ok"])
                self.assertFalse(out.get("canceled"))
                self.assertTrue(out.get("error"))

    def test_windows_multi_timeout_and_oserror_are_visible(self):
        with mock.patch.object(pickfile, "IS_WIN", True), \
             mock.patch.object(pickfile.shutil, "which", return_value="powershell.exe"), \
             mock.patch.object(pickfile.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("powershell", 1)):
            out = pickfile.pick_files("skill")
        self.assertIn("超时", out["error"])
        with mock.patch.object(pickfile, "IS_WIN", True), \
             mock.patch.object(pickfile.shutil, "which", return_value="powershell.exe"), \
             mock.patch.object(pickfile.subprocess, "run", side_effect=OSError("no exec")):
            out = pickfile.pick_files("skill")
        self.assertIn("启动失败", out["error"])

    def test_windows_multi_no_powershell(self):
        with mock.patch.object(pickfile, "IS_WIN", True), \
             mock.patch.object(pickfile.shutil, "which", return_value=None):
            out = pickfile.pick_files("lora")
        self.assertFalse(out["ok"])
        self.assertIn("powershell", out["error"])


class PickFilesLinuxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pickfiles-linux-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_zenity_lora_multi_args_and_newline_split(self):
        run = _win_run(stdout=b"/home/u/a b.gguf\n/home/u/c.gguf\n")
        out, spy = _linux_pick(pickfile.pick_files, "lora", run,
                               start_dir=str(self.tmp), title="t")
        self.assertEqual(out, {"ok": True, "paths": ["/home/u/a b.gguf", "/home/u/c.gguf"]})
        args = spy.call_args[0][0]
        self.assertEqual(args[0], "zenity")
        self.assertIn("--file-selection", args)
        self.assertIn("--multiple", args)
        self.assertIn("--separator", args)
        self.assertEqual(args[args.index("--separator") + 1], "\n")
        self.assertTrue(any(a.startswith("--file-filter=") and "*.gguf" in a for a in args))
        self.assertFalse(any("*.md" in a for a in args))
        self.assertIn("--filename", args)
        kwargs = spy.call_args[1]
        self.assertEqual(kwargs["timeout"], pickfile.DIALOG_TIMEOUT)
        self.assertEqual(kwargs["creationflags"], pickfile.CREATE_NO_WINDOW)

    def test_zenity_skill_filter_md(self):
        run = _win_run(stdout=b"/home/u/a.md\n/home/u/b.md\n")
        out, spy = _linux_pick(pickfile.pick_files, "skill", run)
        self.assertEqual(out, {"ok": True, "paths": ["/home/u/a.md", "/home/u/b.md"]})
        args = spy.call_args[0][0]
        self.assertIn("--multiple", args)
        self.assertTrue(any(a.startswith("--file-filter=") and "*.md" in a for a in args))
        self.assertFalse(any("*.gguf" in a for a in args))

    def test_zenity_multi_strips_cr(self):
        run = _win_run(stdout=b"/home/u/a.md\r\n/home/u/b.md\r\n")
        out, _ = _linux_pick(pickfile.pick_files, "skill", run)
        self.assertEqual(out, {"ok": True, "paths": ["/home/u/a.md", "/home/u/b.md"]})

    def test_zenity_single_has_no_multiple_flags(self):
        out, spy = _linux_pick(pickfile.pick_file, "model",
                               _win_run(stdout=b"/home/u/a.gguf\n"))
        self.assertEqual(out, {"ok": True, "path": "/home/u/a.gguf"})
        args = spy.call_args[0][0]
        self.assertNotIn("--multiple", args)
        self.assertNotIn("--separator", args)

    def test_zenity_pick_files_multi_false_single(self):
        out, spy = _linux_pick(pickfile.pick_files, "lora",
                               _win_run(stdout=b"/home/u/a.gguf\n"), multi=False)
        self.assertEqual(out, {"ok": True, "paths": ["/home/u/a.gguf"]})
        args = spy.call_args[0][0]
        self.assertNotIn("--multiple", args)
        self.assertNotIn("--separator", args)

    def test_kdialog_multi_args_for_lora_and_skill(self):
        for kind, ext in (("lora", "*.gguf"), ("skill", "*.md")):
            with self.subTest(kind=kind):
                run = _win_run(stdout=("/home/u/a" + ext[1:] + "\n/home/u/b" + ext[1:] + "\n")
                               .encode("utf-8"))
                out, spy = _linux_pick(pickfile.pick_files, kind, run,
                                       desktop="KDE", title="t")
                self.assertEqual(out, {"ok": True, "paths": [
                    "/home/u/a" + ext[1:], "/home/u/b" + ext[1:]]})
                args = spy.call_args[0][0]
                self.assertEqual(args[0], "kdialog")
                self.assertIn("--getopenfilename", args)
                self.assertIn("--multiple", args)
                # kdialog 不支持 --separator（那是 zenity 的）；逐行输出靠 --separate-output。
                self.assertIn("--separate-output", args)
                self.assertNotIn("--separator", args)
                self.assertTrue(any(a.startswith(ext + "|") for a in args))

    def test_kdialog_single_has_no_multiple_flags(self):
        out, spy = _linux_pick(pickfile.pick_file, "model",
                               _win_run(stdout=b"/home/u/a.gguf\n"), desktop="KDE")
        self.assertEqual(out, {"ok": True, "path": "/home/u/a.gguf"})
        args = spy.call_args[0][0]
        self.assertEqual(args[0], "kdialog")
        self.assertNotIn("--multiple", args)
        self.assertNotIn("--separate-output", args)

    def test_linux_multi_cancel_is_not_error(self):
        out, _ = _linux_pick(pickfile.pick_files, "lora", _win_run(returncode=1))
        self.assertEqual(out, {"ok": False, "canceled": True})

    def test_linux_multi_failure_error_and_fallback(self):
        runs = [_win_run(returncode=2, stderr=b"zenity broken"),
                _win_run(stdout=b"/home/u/a.md\n")]
        with mock.patch.object(pickfile, "IS_WIN", False), \
             mock.patch.dict(os.environ, {"DISPLAY": ":99", "XDG_CURRENT_DESKTOP": "GNOME"},
                             clear=True), \
             mock.patch.object(pickfile.shutil, "which", return_value="/usr/bin/tool"), \
             mock.patch.object(pickfile.subprocess, "run", side_effect=runs) as spy:
            out = pickfile.pick_files("skill")
        self.assertEqual(out, {"ok": True, "paths": ["/home/u/a.md"]})
        self.assertEqual(spy.call_count, 2)
        self.assertEqual(spy.call_args_list[0][0][0][0], "zenity")
        self.assertEqual(spy.call_args_list[1][0][0][0], "kdialog")

    def test_linux_multi_no_display_or_tools_is_explicit(self):
        with mock.patch.object(pickfile, "IS_WIN", False), \
             mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}, clear=True):
            out = pickfile.pick_files("lora")
        self.assertIn("当前无桌面会话", out["error"])
        with mock.patch.object(pickfile, "IS_WIN", False), \
             mock.patch.dict(os.environ, {"DISPLAY": ":1"}, clear=True), \
             mock.patch.object(pickfile.shutil, "which", return_value=None):
            out = pickfile.pick_files("skill")
        self.assertIn("zenity", out["error"])


class PickFilesRouteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pickfiles-route-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.a_gguf = self.tmp / "a b.gguf"
        self.a_gguf.write_bytes(b"")
        self.b_gguf = self.tmp / "b.gguf"
        self.b_gguf.write_bytes(b"")
        self.a_md = self.tmp / "a.md"
        self.a_md.write_bytes(b"")
        self.b_md = self.tmp / "b.md"
        self.b_md.write_bytes(b"")
        self.txt = self.tmp / "a.txt"
        self.txt.write_bytes(b"")
        self.h = _H()

    def _A(self, single=None, multi=None, validate=None):
        calls = {"single": [], "multi": []}

        def pick_file(kind, start_dir="", title=""):
            calls["single"].append((kind, start_dir, title))
            return dict(single or {"ok": False, "error": "unexpected single"})

        def pick_files(kind, start_dir="", title=""):
            calls["multi"].append((kind, start_dir, title))
            return dict(multi or {"ok": False, "error": "unexpected multi"})

        A = SimpleNamespace(
            PICK_FILE_KINDS=pickfile.KINDS,
            pick_file=pick_file,
            pick_files=pick_files,
            validate_server_exe=validate or (lambda raw: {"ok": True, "raw": raw}),
        )
        return A, calls

    def test_route_reuses_pick_file_and_app_exports_pick_files(self):
        from api import get_routes, post_routes
        self.assertIn("/api/pick-file", post_sys.ROUTES)
        self.assertIn("/api/pick-file", post_routes.ROUTES)
        self.assertNotIn("/api/pick-file", get_routes.ROUTES)
        self.assertIn("from core.pickfile import KINDS as PICK_FILE_KINDS, pick_file, pick_files",
                      APP_PY)

    def test_lora_multi_success_returns_paths_and_path(self):
        A, calls = self._A(multi={"ok": True, "paths": [str(self.a_gguf), str(self.b_gguf)]})
        out = post_sys.post_pick_file(
            self.h, "/api/pick-file",
            {"kind": "lora", "multi": True, "start_dir": str(self.tmp), "title": "选择 LoRA 文件"},
            A)
        self.assertEqual(out, ("json", {
            "ok": True, "paths": [str(self.a_gguf), str(self.b_gguf)],
            "path": str(self.a_gguf),
        }, 200))
        self.assertEqual(calls["multi"], [("lora", str(self.tmp), "选择 LoRA 文件")])
        self.assertEqual(calls["single"], [])

    def test_skill_multi_success_returns_md_paths(self):
        A, calls = self._A(multi={"ok": True, "paths": [str(self.a_md), str(self.b_md)]})
        out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                      {"kind": "skill", "multi": True}, A)
        self.assertEqual(out, ("json", {
            "ok": True, "paths": [str(self.a_md), str(self.b_md)],
            "path": str(self.a_md),
        }, 200))
        self.assertEqual(calls["multi"], [("skill", "", "")])

    def test_multi_flag_accepts_bool_and_strings(self):
        for flag in (True, "true", "TRUE", "1", "yes", 1):
            with self.subTest(flag=flag):
                A, calls = self._A(multi={"ok": True, "paths": [str(self.a_gguf)]})
                out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                              {"kind": "lora", "multi": flag}, A)
                self.assertEqual(out[0], "json", out)
                self.assertEqual(out[1]["paths"], [str(self.a_gguf)])
                self.assertEqual(len(calls["multi"]), 1)

    def test_multi_false_uses_single_file_path(self):
        payloads = [{}, {"multi": False}, {"multi": "false"}, {"multi": 0}]
        for extra in payloads:
            with self.subTest(extra=extra):
                A, calls = self._A(single={"ok": True, "path": str(self.a_gguf)})
                out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                              {"kind": "lora", **extra}, A)
                self.assertEqual(out, ("json", {"ok": True, "path": str(self.a_gguf)}, 200))
                self.assertEqual(calls["multi"], [])
                self.assertEqual(calls["single"], [("lora", "", "")])

    def test_existing_kinds_remain_single_even_with_multi_true(self):
        for kind in ("model", "mtp", "engram", "mmproj"):
            with self.subTest(kind=kind):
                A, calls = self._A(single={"ok": True, "path": str(self.a_gguf)})
                out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                              {"kind": kind, "multi": True}, A)
                self.assertEqual(out, ("json", {"ok": True, "path": str(self.a_gguf)}, 200))
                self.assertEqual(calls["multi"], [])
                self.assertEqual(len(calls["single"]), 1)

    def test_server_remains_single_with_multi_true(self):
        A, calls = self._A(single={"ok": True, "path": str(self.a_gguf)})
        out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                      {"kind": "server", "multi": True}, A)
        self.assertEqual(out[0], "json")
        self.assertTrue(out[1]["ok"])
        self.assertIn("path", out[1])
        self.assertNotIn("paths", out[1])
        self.assertEqual(calls["multi"], [])
        self.assertEqual(len(calls["single"]), 1)

    def test_lora_single_still_works(self):
        A, calls = self._A(single={"ok": True, "path": str(self.a_gguf)})
        out = post_sys.post_pick_file(self.h, "/api/pick-file", {"kind": "lora"}, A)
        self.assertEqual(out, ("json", {"ok": True, "path": str(self.a_gguf)}, 200))
        self.assertEqual(len(calls["single"]), 1)

    def test_skill_single_rejects_non_md(self):
        A, _ = self._A(single={"ok": True, "path": str(self.a_gguf)})
        out = post_sys.post_pick_file(self.h, "/api/pick-file", {"kind": "skill"}, A)
        self.assertEqual(out[0], "error")
        self.assertIn("只能选择 .md 文件", out[1])

    def test_lora_multi_rejects_any_non_gguf_item(self):
        A, _ = self._A(multi={"ok": True, "paths": [str(self.a_gguf), str(self.txt)]})
        out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                      {"kind": "lora", "multi": True}, A)
        self.assertEqual(out[0], "error")
        self.assertIn(".gguf", out[1])
        self.assertEqual(out[2], 400)

    def test_skill_multi_rejects_any_non_md_item(self):
        A, _ = self._A(multi={"ok": True, "paths": [str(self.a_md), str(self.a_gguf)]})
        out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                      {"kind": "skill", "multi": True}, A)
        self.assertEqual(out[0], "error")
        self.assertIn("只能选择 .md 文件", out[1])
        self.assertEqual(out[2], 400)

    def test_multi_rejects_missing_file(self):
        A, _ = self._A(multi={"ok": True,
                              "paths": [str(self.a_gguf), str(self.tmp / "nope.gguf")]})
        out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                      {"kind": "lora", "multi": True}, A)
        self.assertEqual(out[0], "error")
        self.assertIn("不存在", out[1])

    def test_multi_rejects_bad_paths_shape(self):
        bad_shapes = [[], "x", [str(self.a_gguf), ""], [str(self.a_gguf), 5], None]
        for paths in bad_shapes:
            with self.subTest(paths=paths):
                A, _ = self._A(multi={"ok": True, "paths": paths})
                out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                              {"kind": "lora", "multi": True}, A)
                self.assertEqual(out[0], "error", out)
                self.assertEqual(out[2], 400)
                self.assertIn("文件选择框", out[1])

    def test_multi_cancel_is_200_not_error(self):
        A, _ = self._A(multi={"ok": False, "canceled": True})
        out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                      {"kind": "skill", "multi": True}, A)
        self.assertEqual(out, ("json", {"ok": False, "canceled": True}, 200))

    def test_multi_error_passthrough_and_exception(self):
        A, _ = self._A(multi={"ok": False, "error": "当前无桌面会话，请手填路径"})
        out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                      {"kind": "lora", "multi": True}, A)
        self.assertEqual(out[0], "error")
        self.assertIn("当前无桌面会话", out[1])

        def boom(kind, start_dir="", title=""):
            raise RuntimeError("dialog boom")

        A, _ = self._A()
        A.pick_files = boom
        out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                      {"kind": "lora", "multi": True}, A)
        self.assertEqual(out[0], "error")
        self.assertIn("dialog boom", out[1])
        self.assertEqual(out[2], 500)

    def test_multi_invalid_kind_is_rejected(self):
        A, calls = self._A(single={"ok": True, "path": str(self.a_gguf)})
        out = post_sys.post_pick_file(self.h, "/api/pick-file",
                                      {"kind": "bogus", "multi": True}, A)
        self.assertEqual(out[0], "error")
        self.assertIn("未知文件类型", out[1])
        self.assertEqual(calls, {"single": [], "multi": []})


class PickFilesJsGuardTest(unittest.TestCase):
    def test_js_exports_and_multi_wire(self):
        self.assertIn("window.pickFile = pickFile;", PICK_JS)
        self.assertIn("window.pickFiles = pickFiles;", PICK_JS)
        self.assertIn("msg.multi = true", PICK_JS)
        self.assertIn("multi: true", PICK_JS)
        self.assertIn("Array.isArray(data.paths)", PICK_JS)
        self.assertIn("只能选择 .md 文件", PICK_JS)
        self.assertIn('"只能选择 .md 文件": "Only .md files can be selected"', I18N_EN)

    def test_node_multi_bridge_assertions(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过 pickFiles 桥测试")
        script = ROOT / "tests" / "js" / "pick_files.test.cjs"
        proc = subprocess.run([node, str(script)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)


class PickFilesCSharpGuardTest(unittest.TestCase):
    def test_csharp_accepts_lora_skill_and_filters(self):
        self.assertIn('kind != "lora"', PICK_CS)
        self.assertIn('kind != "skill"', PICK_CS)
        self.assertIn('kind == "skill"', PICK_CS)
        self.assertIn("*.md", PICK_CS)
        self.assertIn("*.gguf", PICK_CS)

    def test_csharp_multiselect_and_multi_parsing(self):
        self.assertIn("if (multi) dlg.Multiselect = true;", PICK_CS)
        self.assertIn("dlg.Multiselect = false;", PICK_CS)
        self.assertIn('if (kind == "lora" || kind == "skill")', PICK_CS)
        self.assertIn('MiniJson.Bool(msg, "multi")', PICK_CS)
        self.assertIn('MiniJson.Str(msg, "multi")', PICK_CS)
        self.assertIn("dlg.FileNames", PICK_CS)

    def test_csharp_reply_keeps_path_and_adds_quoted_paths(self):
        self.assertIn('\\"paths\\":', PICK_CS)
        self.assertIn('MiniJson.Quote(paths[i] ?? "")', PICK_CS)
        self.assertIn('\\"path\\":', PICK_CS)
        self.assertIn("pick-file-result", PICK_CS)
        self.assertIn("另一个文件选择框已经打开", PICK_CS)
        self.assertIn("new string[0]", PICK_CS)
        source = (ROOT / "chat-app" / "src" / "PickFile.cs").read_bytes()
        self.assertTrue(source.startswith(b"\xef\xbb\xbf"), "PickFile.cs 需要 UTF-8 BOM")


if __name__ == "__main__":
    unittest.main()
