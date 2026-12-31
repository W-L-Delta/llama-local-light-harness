# -*- coding: utf-8 -*-
"""W9 原生文件选择：核心对话框、/api/pick-file、模型/投影手动路径与 UI/C# 守卫。"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_en, render_card_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_en, render_card_source

ROOT = Path(__file__).resolve().parents[1]
from _chat_assets import loaded_urls
sys.path.insert(0, str(ROOT / "panel"))

from core import pickfile  # noqa: E402
from api import post_models, post_routes, post_sys  # noqa: E402
from config import resolve_path  # noqa: E402
from models import (mmproj_dim_ok, mmproj_identity, mmproj_matches,  # noqa: E402
                    split_of)

PANEL = ROOT / "panel"
UI = (PANEL / "ui.html").read_text(encoding="utf-8")
CHAT_HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
ACTIONS = (PANEL / "assets" / "ui" / "actions.js").read_text(encoding="utf-8")
CARD = render_card_source()
PICK_JS = (PANEL / "assets" / "ui" / "pick-file.js").read_text(encoding="utf-8")
I18N_EN = console_en()


class _H:
    def __init__(self):
        self.sent = None

    def _json(self, body, code=200):
        self.sent = ("json", body, code)
        return self.sent

    def _error(self, msg, code=400):
        self.sent = ("error", msg, code)
        return self.sent


class PickFileCoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pickfile-core-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_invalid_kind_does_not_open_dialog(self):
        with mock.patch.object(pickfile.subprocess, "run") as run:
            out = pickfile.pick_file("bogus")
        self.assertFalse(out["ok"])
        self.assertIn("未知文件类型", out["error"])
        run.assert_not_called()

    def test_mtp_kind_title_is_generic_draft_head(self):
        # kind 名保留 mtp（C# PickFile.cs 已接受，不改 C#/无需重编 exe），仅标题通用
        self.assertIn("mtp", pickfile.KINDS)
        self.assertEqual(pickfile.TITLES["mtp"], "选择草稿头文件")

    def test_windows_success_passes_title_start_dir_and_filter(self):
        out_path = r"C:\Models\my model.gguf"
        run = SimpleNamespace(returncode=0, stdout=(out_path + "\r\n").encode("utf-8"), stderr=b"")
        with mock.patch.object(pickfile, "IS_WIN", True), \
             mock.patch.object(pickfile.shutil, "which",
                               side_effect=lambda n: r"C:\Windows\powershell.exe"
                               if n.startswith("powershell") else None), \
             mock.patch.object(pickfile.subprocess, "run", return_value=run) as spy:
            out = pickfile.pick_file("model", start_dir=str(self.tmp), title="选择模型文件")
        self.assertTrue(out["ok"])
        self.assertEqual(out["path"], out_path)
        args = spy.call_args[0][0]
        self.assertIn("OpenFileDialog", " ".join(args))
        env = spy.call_args[1]["env"]
        self.assertEqual(env["TLH_PICK_TITLE"], "选择模型文件")
        self.assertEqual(env["TLH_PICK_INIT"], str(self.tmp.resolve()))
        self.assertIn("*.gguf", env["TLH_PICK_FILTER"])

    def test_windows_cancel_is_not_error(self):
        run = SimpleNamespace(returncode=3, stdout=b"", stderr=b"")
        with mock.patch.object(pickfile, "IS_WIN", True), \
             mock.patch.object(pickfile.shutil, "which", return_value="powershell.exe"), \
             mock.patch.object(pickfile.subprocess, "run", return_value=run):
            out = pickfile.pick_file("mtp")
        self.assertFalse(out["ok"])
        self.assertTrue(out["canceled"])

    def test_windows_failure_error_is_readable(self):
        run = SimpleNamespace(returncode=1, stdout=b"", stderr=b"boom")
        with mock.patch.object(pickfile, "IS_WIN", True), \
             mock.patch.object(pickfile.shutil, "which", return_value="powershell.exe"), \
             mock.patch.object(pickfile.subprocess, "run", return_value=run):
            out = pickfile.pick_file("engram")
        self.assertFalse(out["ok"])
        self.assertIn("boom", out["error"])

    def test_windows_no_powershell(self):
        with mock.patch.object(pickfile, "IS_WIN", True), \
             mock.patch.object(pickfile.shutil, "which", return_value=None):
            out = pickfile.pick_file("mmproj")
        self.assertFalse(out["ok"])
        self.assertIn("powershell", out["error"])

    def test_linux_no_display_is_explicit(self):
        with mock.patch.object(pickfile, "IS_WIN", False), \
             mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}, clear=True):
            out = pickfile.pick_file("model")
        self.assertFalse(out["ok"])
        self.assertIn("当前无桌面会话，请手填路径", out["error"])

    def test_linux_zenity_success(self):
        run = SimpleNamespace(returncode=0, stdout=b"/home/u/a b.gguf\n", stderr=b"")
        with mock.patch.object(pickfile, "IS_WIN", False), \
             mock.patch.dict(os.environ, {"DISPLAY": ":99", "XDG_CURRENT_DESKTOP": "GNOME"},
                             clear=True), \
             mock.patch.object(pickfile.shutil, "which",
                               side_effect=lambda n: "/usr/bin/zenity" if n == "zenity" else None), \
             mock.patch.object(pickfile.subprocess, "run", return_value=run) as spy:
            out = pickfile.pick_file("engram")
        self.assertTrue(out["ok"])
        self.assertEqual(out["path"], "/home/u/a b.gguf")
        args = spy.call_args[0][0]
        self.assertEqual(args[0], "zenity")
        self.assertIn("--file-selection", args)

    def test_linux_kde_prefers_kdialog(self):
        run = SimpleNamespace(returncode=0, stdout=b"/home/u/x.gguf\n", stderr=b"")
        with mock.patch.object(pickfile, "IS_WIN", False), \
             mock.patch.dict(os.environ, {"DISPLAY": ":1", "XDG_CURRENT_DESKTOP": "KDE"},
                             clear=True), \
             mock.patch.object(pickfile.shutil, "which", return_value="/usr/bin/tool"), \
             mock.patch.object(pickfile.subprocess, "run", return_value=run) as spy:
            out = pickfile.pick_file("mmproj")
        self.assertTrue(out["ok"])
        self.assertEqual(spy.call_args[0][0][0], "kdialog")

    def test_linux_no_tools_is_explicit(self):
        with mock.patch.object(pickfile, "IS_WIN", False), \
             mock.patch.dict(os.environ, {"DISPLAY": ":1"}, clear=True), \
             mock.patch.object(pickfile.shutil, "which", return_value=None):
            out = pickfile.pick_file("model")
        self.assertFalse(out["ok"])
        self.assertIn("zenity", out["error"])

    def test_linux_cancel_is_not_error(self):
        run = SimpleNamespace(returncode=1, stdout=b"", stderr=b"")
        with mock.patch.object(pickfile, "IS_WIN", False), \
             mock.patch.dict(os.environ, {"DISPLAY": ":1"}, clear=True), \
             mock.patch.object(pickfile.shutil, "which",
                               side_effect=lambda n: "/usr/bin/zenity" if n == "zenity" else None), \
             mock.patch.object(pickfile.subprocess, "run", return_value=run):
            out = pickfile.pick_file("model")
        self.assertFalse(out["ok"])
        self.assertTrue(out["canceled"])


class PickFileRouteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pickfile-route-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.gguf = self.tmp / "a b.gguf"
        self.gguf.write_bytes(b"")
        self.txt = self.tmp / "a.txt"
        self.txt.write_bytes(b"")
        self.h = _H()

    def _A(self, result):
        return SimpleNamespace(PICK_FILE_KINDS=pickfile.KINDS,
                               pick_file=lambda kind, start_dir="", title="": dict(result))

    def test_route_is_post_only(self):
        self.assertIn("/api/pick-file", post_routes.ROUTES)
        self.assertIn("/api/pick-file", post_sys.ROUTES)
        from api import get_routes
        self.assertNotIn("/api/pick-file", get_routes.ROUTES)

    def test_success_returns_selected_path(self):
        out = post_sys.post_pick_file(self.h, "/api/pick-file", {"kind": "model"},
                                      self._A({"ok": True, "path": str(self.gguf)}))
        self.assertEqual(out[0], "json")
        self.assertTrue(out[1]["ok"])
        self.assertEqual(out[1]["path"], str(self.gguf))

    def test_cancel_returns_200_not_error(self):
        out = post_sys.post_pick_file(self.h, "/api/pick-file", {"kind": "mtp"},
                                      self._A({"ok": False, "canceled": True}))
        self.assertEqual(out, ("json", {"ok": False, "canceled": True}, 200))

    def test_invalid_kind_is_rejected(self):
        out = post_sys.post_pick_file(self.h, "/api/pick-file", {"kind": "bogus"},
                                      self._A({"ok": True, "path": str(self.gguf)}))
        self.assertEqual(out[0], "error")
        self.assertIn("未知文件类型", out[1])
        self.assertEqual(out[2], 400)

    def test_non_gguf_is_rejected(self):
        out = post_sys.post_pick_file(self.h, "/api/pick-file", {"kind": "model"},
                                      self._A({"ok": True, "path": str(self.txt)}))
        self.assertEqual(out[0], "error")
        self.assertIn(".gguf", out[1])

    def test_missing_selection_is_rejected(self):
        out = post_sys.post_pick_file(
            self.h, "/api/pick-file", {"kind": "model"},
            self._A({"ok": True, "path": str(self.tmp / "nope.gguf")}))
        self.assertEqual(out[0], "error")
        self.assertIn("不存在", out[1])

    def test_no_desktop_error_passthrough(self):
        out = post_sys.post_pick_file(
            self.h, "/api/pick-file", {"kind": "model"},
            self._A({"ok": False, "error": "当前无桌面会话，请手填路径"}))
        self.assertEqual(out[0], "error")
        self.assertIn("当前无桌面会话", out[1])


class ModelFileEndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="model-file-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "my model.gguf"
        self.model.write_bytes(b"")
        self.updates, self.logs = [], []
        self.h = _H()

    def _A(self, role="base", file_key="model"):
        return SimpleNamespace(
            parse_conf=lambda: {"models": {"active": role}, "model": {}},
            all_roles=lambda values: {role: {"file_key": file_key}},
            resolve_path=resolve_path,
            split_of=split_of,
            os=os,
            backup_conf=lambda: None,
            update_conf=lambda upd: self.updates.append(upd),
            log=lambda msg: self.logs.append(msg),
            build_models=lambda values: {role: {"path": str(self.model), "vision_ok": True}},
        )

    def test_route_is_registered(self):
        self.assertIn("/api/model/file", post_routes.ROUTES)

    def test_changes_existing_card_model_file(self):
        out = post_models.post_model_file(self.h, "/api/model/file",
                                          {"role": "base", "file": str(self.model)},
                                          self._A())
        self.assertEqual(out[0], "json")
        self.assertTrue(out[1]["ok"])
        norm = str(self.model).replace("/", os.sep).replace("\\", os.sep)
        self.assertEqual(self.updates[0], {"model": {"model": norm}})
        self.assertTrue(out[1]["vision_ok"])

    def test_empty_file_is_rejected(self):
        out = post_models.post_model_file(self.h, "/api/model/file",
                                          {"role": "base", "file": ""}, self._A())
        self.assertEqual(out[0], "error")
        self.assertIn("不能为空", out[1])
        self.assertEqual(self.updates, [])

    def test_unknown_role(self):
        out = post_models.post_model_file(self.h, "/api/model/file",
                                          {"role": "nope", "file": str(self.model)}, self._A())
        self.assertEqual(out[0], "error")
        self.assertIn("没有这个槽位", out[1])

    def test_mmproj_and_draft_head_are_not_main_models(self):
        mm = self.tmp / "mmproj-x.gguf"
        mm.write_bytes(b"")
        mtp = self.tmp / "mtp-x.gguf"
        mtp.write_bytes(b"")
        dspark = self.tmp / "Qwen3.5-0.8B-DSpark.gguf"
        dspark.write_bytes(b"")
        out = post_models.post_model_file(self.h, "/api/model/file",
                                          {"role": "base", "file": str(mm)}, self._A())
        self.assertIn("视觉投影", out[1])
        for draft in (mtp, dspark):
            out = post_models.post_model_file(self.h, "/api/model/file",
                                              {"role": "base", "file": str(draft)}, self._A())
            self.assertIn("这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）", out[1])
        self.assertEqual(self.updates, [])

    def test_split_part_two_is_rejected(self):
        part = self.tmp / "m-00002-of-00002.gguf"
        part.write_bytes(b"")
        out = post_models.post_model_file(self.h, "/api/model/file",
                                          {"role": "base", "file": str(part)}, self._A())
        self.assertEqual(out[0], "error")
        self.assertIn("第 1 片", out[1])


class ManualMmprojTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="manual-mmproj-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(b"")
        self.mm = self.tmp / "mmproj-m.gguf"
        self.mm.write_bytes(b"")
        self.updates, self.logs = [], []
        self.h = _H()

    def _A(self, proj_dim=4096):
        model = self.model
        mm = self.mm

        def gguf(path):
            if Path(path) == mm:
                return {"proj_dim": proj_dim}
            return {"embd": 4096}

        return SimpleNamespace(
            parse_conf=lambda: {"models": {"active": "base"}},
            all_roles=lambda values: {"base": {}},
            build_models=lambda values: {"base": {"path": str(model)}},
            gguf_meta=gguf,
            mmproj_dim_ok=mmproj_dim_ok,
            mmproj_matches=mmproj_matches,
            mmproj_identity=mmproj_identity,
            resolve_path=resolve_path,
            ROOT=self.tmp,
            os=os,
            backup_conf=lambda: None,
            update_conf=lambda upd: self.updates.append(upd),
            log=lambda msg: self.logs.append(msg),
        )

    def test_manual_path_validates_and_writes(self):
        out = post_models.post_9_model_auto_mmproj(
            self.h, "/api/model-auto-mmproj", {"role": "base", "path": str(self.mm)},
            self._A())
        self.assertEqual(out[0], "json")
        self.assertTrue(out[1]["ok"])
        self.assertEqual(out[1]["source"], "manual")
        self.assertEqual(self.updates[0], {"gpu": {"mmproj": "mmproj-m.gguf"}})

    def test_auto_pair_still_works_without_path(self):
        out = post_models.post_9_model_auto_mmproj(
            self.h, "/api/model-auto-mmproj", {"role": "base"}, self._A())
        self.assertEqual(out[0], "json")
        self.assertTrue(out[1]["ok"])
        self.assertEqual(out[1]["source"], str(self.tmp))
        self.assertEqual(self.updates[0], {"gpu": {"mmproj": "mmproj-m.gguf"}})

    def test_manual_path_empty_is_rejected(self):
        out = post_models.post_9_model_auto_mmproj(
            self.h, "/api/model-auto-mmproj", {"role": "base", "path": ""}, self._A())
        self.assertEqual(out[0], "error")
        self.assertIn("请选择投影文件", out[1])
        self.assertEqual(self.updates, [])

    def test_manual_dimension_mismatch_warns(self):
        out = post_models.post_9_model_auto_mmproj(
            self.h, "/api/model-auto-mmproj", {"role": "base", "path": str(self.mm)},
            self._A(proj_dim=2048))
        self.assertEqual(out[0], "json", out)
        self.assertIn("投影维度与模型不匹配", "；".join(out[1]["warnings"]))
        self.assertTrue(self.updates)

    def test_manual_name_mismatch_warns(self):
        self.mm.write_bytes(b"")
        self.mm = self.tmp / "mmproj-other.gguf"
        self.mm.write_bytes(b"")
        out = post_models.post_9_model_auto_mmproj(
            self.h, "/api/model-auto-mmproj", {"role": "base", "path": str(self.mm)},
            self._A())
        self.assertEqual(out[0], "json", out)
        self.assertIn("投影与模型名不匹配", "；".join(out[1]["warnings"]))
        self.assertTrue(self.updates)


class PickFileUiGuardTest(unittest.TestCase):
    def test_picker_is_loaded_by_both_pages(self):
        self.assertIn('/ui-assets/ui/pick-file.js', UI)
        self.assertIn('/ui-assets/ui/pick-file.js', loaded_urls())

    def test_csharp_bridge_and_fallback(self):
        src = (ROOT / "chat-app" / "src" / "PickFile.cs").read_text(encoding="utf-8")
        main = (ROOT / "chat-app" / "src" / "MainForm.cs").read_text(encoding="utf-8")
        console = (ROOT / "chat-app" / "src" / "ConsoleForm.cs").read_text(encoding="utf-8")
        self.assertIn("OpenFileDialog", src)
        self.assertIn("PostWebMessageAsJson", src)
        self.assertIn("pick-file-result", src)
        self.assertIn("PickFile.Handle(raw, this, chatView.CoreWebView2)", main)
        self.assertIn("PickFile.Handle(raw, this, consoleView.CoreWebView2)", main)
        self.assertIn("PickFile.Handle(raw, this, view.CoreWebView2)", console)
        self.assertIn("__tlhPickFileShell", main)
        self.assertIn("__tlhPickFileShell", console)
        mini = (ROOT / "chat-app" / "src" / "MiniJson.cs").read_text(encoding="utf-8")
        self.assertIn("public static string Quote(", mini)

    def test_browse_buttons_and_handlers(self):
        for needle in ('id="btnPickModelFile"', 'id="btnSaveModelFile"',
                       'id="btnPickMmproj"', 'id="btnSaveMmproj"',
                       'id="btnPickMtp"', 'id="btnPickEngram"'):
            self.assertIn(needle, UI)
        for needle in ('id="nmBrowse"', 'id="nmMmBrowse"'):
            self.assertIn(needle, CARD)
        for needle in ("/api/model/file", "/api/model-auto-mmproj", "window.pickFile",
                       'pickIntoInput("model"', 'pickIntoInput("mtp"',
                       'pickIntoInput("engram"', 'pickIntoInput("mmproj"'):
            self.assertIn(needle, ACTIONS)
        for needle in ('window.pickFile("model"', 'window.pickFile("mmproj"'):
            self.assertIn(needle, CARD)
        self.assertIn("/api/pick-file", PICK_JS)
        # 草稿头文件选择标题通用（MTP / DSpark 共用）
        self.assertIn('T("选择草稿头文件")', ACTIONS)
        self.assertIn('T("选择草稿头文件")', CARD)

    def test_new_i18n_keys_present(self):
        for key in ("浏览…", "选择模型文件", "保存模型文件", "保存投影",
                    "选择草稿头文件",
                    "模型文件已更换；点「应用并重启」生效",
                    "投影已保存；点「应用并重启」生效"):
            self.assertIn(key, I18N_EN)

    def test_form_fills_new_paths(self):
        form = (PANEL / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
        self.assertIn('$("#modelFile")', form)
        self.assertIn('$("#mmprojFile")', form)


class PickFileNodeBridgeTest(unittest.TestCase):
    def test_node_bridge_assertions(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过 pick-file 桥测试")
        script = ROOT / "tests" / "js" / "pick_file.test.cjs"
        proc = subprocess.run([node, str(script)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
