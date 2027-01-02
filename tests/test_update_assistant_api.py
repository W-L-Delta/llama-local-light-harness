# -*- coding: utf-8 -*-
"""TLH 自更新助手 API / UI 接入测试。

全部使用 tmp 安装根、tmp 组件根、本地 zip 与假下载器；不联网、不启动真实更新进程、
不替换仓库或 live 安装目录。静态健康探针会在 tmp 目录里真实启动一个 Python 子进程。
"""
import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from api import POST_ROUTES  # noqa: E402
from api import post_update_assistant as routes  # noqa: E402
from api import post_update_support as support  # noqa: E402
from core.component_locks import FileLock  # noqa: E402
from core.update_assistant_plan import UpdatePlanError, validate_plan  # noqa: E402
from test_update_assistant import (  # noqa: E402
    ARCH, ID, PLATFORM, VARIANT, FakeFetch, TlhUpdateCase, make_index, variant_spec,
    version_entry,
)

UPDATE_ROUTES = (
    "/api/components/update/status",
    "/api/components/update/check",
    "/api/components/update/stage",
    "/api/components/update/prepare",
    "/api/components/update/apply",
)
UI_IDS = (
    "tlhUpdateTitle", "tlhUpdateHint", "tlhUpdateVersion", "tlhUpdateStatus",
    "tlhUpdateLinks", "tlhUpdateCheck", "tlhUpdateStage", "tlhUpdateApply",
    "tlhUpdateRefresh", "tlhUpdateApplyHint", "tlhUpdateRollbackHint",
    "tlhUpdateResult", "tlhUpdateError",
)
API_MODULE = ROOT / "panel" / "assets" / "ui" / "update-assistant.js"
I18N_UPDATE = ROOT / "panel" / "assets" / "ui" / "i18n-en-update.js"
UI_HTML = ROOT / "panel" / "ui.html"
SETTINGS_MARKUP = ROOT / "web" / "assets" / "chat" / "settings-markup.js"
CHAT_MAIN = ROOT / "web" / "assets" / "chat" / "main.js"


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = None
        self.kind = ""

    def _json(self, payload, status=200, extra=None):
        self.kind = "json"
        self.payload = payload
        self.status = status
        return status

    def _error(self, message, status=400):
        self.kind = "error"
        self.payload = {"ok": False, "error": message}
        self.status = status
        return status


class UpdateApiCase(TlhUpdateCase):
    def setUp(self):
        super().setUp()
        (self.install_root / "pyproject.toml").write_text(
            '[project]\nname = "TLH"\nversion = "1.0.0"\n', encoding="utf-8")
        (self.install_root / "scripts").mkdir()
        (self.install_root / "scripts" / "apply-tlh-update.py").write_text(
            "# test placeholder; real end-to-end uses a copy of scripts/apply-tlh-update.py\n",
            encoding="utf-8")
        self.index, self.mapping = self.standard_fixture()
        self.install_old()
        self.A = SimpleNamespace()
        self.patch_const("UPDATE_COMPONENT_ROOT", str(self.components))
        self.patch_const("UPDATE_INSTALL_ROOT", str(self.install_root))
        self.patch_const("UPDATE_INDEX", self.index)
        self.patch_const("UPDATE_FETCH", self.fetch)
        self.patch_const("UPDATE_HELPER", None)
        self.patch_const("UPDATE_PYTHON", None)
        self.patch_const("UPDATE_HEALTH_COMMAND", None)
        self.patch_const("LOCAL_VERSION", None)
        self.patch_const("UPDATE_LOCK_TIMEOUT", 0.3)
        self.baseline_fetch = len(self.fetch_calls)

    def patch_const(self, name, value):
        patcher = mock.patch.object(support, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, fn, payload=None):
        handler = FakeHandler()
        fn(handler, "/api/test", payload if payload is not None else {}, self.A)
        return handler.status, handler.payload

    def assert_install_root_old(self):
        self.assertEqual((self.install_root / "bin" / "tlh.exe").read_bytes(), b"old-exe")
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"old-app")
        self.assertEqual((self.install_root / "panel" / "data" / "keep.json").read_bytes(),
                         b"keep-data")
        self.assertFalse((self.install_root / "web" / "index.html").exists())

    def stage(self):
        status, body = self.call(routes.post_update_stage, {})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertTrue(body["staged"])
        self.assertEqual(body["targetVersion"], "1.1.0")
        return body


class StatusAndCheckTests(UpdateApiCase):
    def test_status_reports_current_target_and_links_without_download(self):
        status, body = self.call(routes.post_update_status)
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["component"], ID)
        self.assertEqual(body["status"], "update-available")
        self.assertEqual(body["currentVersion"], "1.0.0")
        self.assertEqual(body["targetVersion"], "1.1.0")
        self.assertEqual(body["variant"], VARIANT)
        self.assertTrue(body["indexed"])
        self.assertTrue(body["index"]["indexed"])
        self.assertEqual(body["index"]["recommendedVersion"], "1.1.0")
        self.assertTrue(body["updateAvailable"])
        self.assertEqual(body["upstreamLinks"][0]["variant"], VARIANT)
        self.assertTrue(body["upstreamLinks"][0]["url"].startswith("https://example.invalid/"))
        for key in ("backup", "logs", "error", "warnings", "state", "lastResult"):
            self.assertIn(key, body)
        self.assertEqual(body["backup"]["dir"], None)
        self.assertEqual(body["logs"]["tail"], "")
        self.assertEqual(body["error"], "")
        self.assertTrue(body["state"]["installed"])
        self.assertEqual(body["state"]["active"], {"version": "1.0.0", "variant": VARIANT})
        self.assertEqual(len(self.fetch_calls), self.baseline_fetch)
        self.assert_install_root_old()

    def test_check_reads_index_returns_candidates_and_ignores_network(self):
        status, body = self.call(routes.post_update_check)
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertFalse(body["networkUsed"])
        self.assertEqual(body["latest"]["version"], "1.1.0")
        self.assertEqual(body["bestCompatible"]["version"], "1.1.0")
        self.assertEqual(body["targetVersion"], "1.1.0")
        self.assertEqual([item["version"] for item in body["candidates"]], ["1.1.0"])
        self.assertEqual(len(self.fetch_calls), self.baseline_fetch)
        self.assert_install_root_old()

    def test_missing_tlh_index_entry_is_explicit(self):
        empty = {"schemaVersion": 1, "components": []}
        with mock.patch.object(support, "UPDATE_INDEX", empty):
            status, body = self.call(routes.post_update_status)
            self.assertEqual(status, 200, body)
            self.assertTrue(body["ok"])
            self.assertFalse(body["indexed"])
            self.assertFalse(body["index"]["indexed"])
            self.assertIsNone(body["updateAvailable"])
            self.assertTrue(body["warnings"])
            status, body = self.call(routes.post_update_check)
            self.assertEqual(status, 409, body)
            self.assertFalse(body["ok"])
            self.assertEqual(body["code"], "tlh_not_in_index")
            status, body = self.call(routes.post_update_stage, {})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["code"], "tlh_not_in_index")
            status, body = self.call(routes.post_update_apply, {"confirm": True})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["code"], "tlh_not_in_index")

    def test_missing_local_version_is_explicit(self):
        (self.install_root / "pyproject.toml").unlink()
        status, body = self.call(routes.post_update_status)
        self.assertEqual(status, 200, body)
        self.assertIsNone(body["currentVersion"])
        self.assertTrue(any("pyproject" in item for item in body["warnings"]))
        status, body = self.call(routes.post_update_check)
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "local_version_unavailable")
        status, body = self.call(routes.post_update_stage, {})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "local_version_unavailable")
        self.assertEqual(len(self.fetch_calls), self.baseline_fetch)


class StageAndPlanTests(UpdateApiCase):
    def test_stage_is_explicit_verifies_archive_and_keeps_install_root(self):
        status, before = self.call(routes.post_update_status)
        self.assertEqual(before["status"], "update-available")
        self.assertEqual(len(self.fetch_calls), self.baseline_fetch)
        body = self.stage()
        self.assertEqual(len(self.fetch_calls), self.baseline_fetch + 1)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["status"], "staged")
        self.assertTrue(body["verified"])
        self.assertEqual(body["variant"], VARIANT)
        self.assertTrue(Path(body["stagedPath"]).is_dir())
        self.assertIn("1.1.0", body["stagedPath"])
        self.assert_install_root_old()
        self.assertEqual(self.manager.snapshot(ID)["components"][ID]["active"],
                         {"version": "1.1.0", "variant": VARIANT})
        self.assertEqual(self.manager.snapshot(ID)["components"][ID]["previous"],
                         {"version": "1.0.0", "variant": VARIANT})
        status, body = self.call(routes.post_update_status)
        self.assertEqual(body["status"], "staged")
        self.assertEqual(body["targetVersion"], "1.1.0")
        self.assertTrue(body["state"]["stagedMatchesActive"])
        self.assertEqual(body["state"]["health"]["status"], "pending")
        self.assertEqual(body["error"], "")

    def test_stage_rejects_unknown_or_non_newer_version_without_download(self):
        status, body = self.call(routes.post_update_stage, {"version": "1.0.0", "variant": VARIANT})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "version_not_available")
        status, body = self.call(routes.post_update_stage, {"version": "9.9.9", "variant": VARIANT})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "version_not_available")
        self.assertEqual(len(self.fetch_calls), self.baseline_fetch)
        self.assertEqual(self.manager.snapshot(ID)["components"][ID]["active"],
                         {"version": "1.0.0", "variant": VARIANT})

    def test_stage_rejects_checksum_mismatch_and_keeps_old_active(self):
        bad = self.tlh_archive("tlh-1.2.0.zip", "bad")
        bad_spec = variant_spec(bad)
        bad_spec["sha256"] = "0" * 64
        old = self.tlh_archive("tlh-1.0.0.zip", "old")
        old_spec = variant_spec(old)
        versions = [
            version_entry("1.0.0", {VARIANT: old_spec}),
            version_entry("1.2.0", {VARIANT: bad_spec}),
        ]
        index = make_index(versions)
        mapping = {old_spec["url"]: old, bad_spec["url"]: bad}
        calls = []
        with mock.patch.object(support, "UPDATE_INDEX", index), \
                mock.patch.object(support, "UPDATE_FETCH", FakeFetch(mapping, calls)):
            status, body = self.call(routes.post_update_stage,
                                     {"version": "1.2.0", "variant": VARIANT})
            self.assertEqual(status, 400, body)
            self.assertFalse(body["ok"])
            self.assertEqual(body["code"], "checksum_mismatch")
            self.assertEqual(len(calls), 1)
        self.assertEqual(self.manager.snapshot(ID)["components"][ID]["active"],
                         {"version": "1.0.0", "variant": VARIANT})
        self.assert_install_root_old()
        self.assertFalse((self.components / ID / "versions" / "1.2.0").exists())

    def test_prepare_writes_plan_without_executing_or_touching_install_root(self):
        self.stage()
        status, body = self.call(routes.post_update_prepare, {})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertFalse(body["plan"]["applied"])
        self.assertFalse(body["plan"]["executed"])
        self.assertTrue(body["plan"]["written"])
        self.assertEqual(body["plan"]["kind"], "tlh-update-plan")
        self.assertEqual(body["plan"]["fromVersion"], "1.0.0")
        self.assertEqual(body["plan"]["toVersion"], "1.1.0")
        self.assertEqual(body["plan"]["fileCount"], 3)
        self.assertEqual(body["plan"]["files"],
                         ["bin/tlh.exe", "panel/app.py", "web/index.html"])
        self.assertEqual(body["variant"], VARIANT)
        self.assertEqual(body["status"], "planned")
        self.assertIsNone(body["plan"]["waitForExit"])
        self.assertTrue(body["plan"]["healthCheck"])
        # fixture 的 entry 是 bin/tlh.exe，但 TLH 路径不按 entry 派生重启；安装根没有启动器。
        self.assertFalse(body["plan"]["restartConfigured"])
        self.assertTrue(body["plan"]["manualStartRequired"])
        self.assertIsNone(body["plan"]["restart"])
        self.assertIsNone(body["plan"]["launcher"])
        plan_path = Path(body["planPath"])
        self.assertTrue(plan_path.is_file())
        self.assertTrue(Path(body["plan"]["psScriptPath"]).is_file())
        self.assertTrue(Path(body["plan"]["shScriptPath"]).is_file())
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(plan["kind"], "tlh-update-plan")
        self.assertEqual(plan["requiresFullExit"], True)
        self.assertIsNone(plan["waitForExit"])
        self.assertIsNone(plan["restart"])
        self.assertTrue(Path(plan["backupDir"]).resolve().is_relative_to(
            (self.components / ".update-assistant" / "backups").resolve()))
        self.assertEqual(Path(plan["healthCheck"]["command"][0]), Path(sys.executable))
        self.assertIn("1.1.0", plan["healthCheck"]["command"])
        self.assertEqual(Path(plan["healthCheck"]["cwd"]).resolve(), self.install_root.resolve())
        self.assertEqual([item["relativePath"] for item in plan["files"]], body["plan"]["files"])
        self.assertFalse(Path(plan["backupDir"]).exists())
        self.assertEqual(len(self.fetch_calls), self.baseline_fetch + 1)
        self.assert_install_root_old()

    def test_prepare_without_staged_update_is_rejected(self):
        status, body = self.call(routes.post_update_prepare, {})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["code"], "not_staged")
        self.assertFalse((self.components / ".update-assistant" / "plans").exists())
        status, body = self.call(routes.post_update_apply, {"confirm": True})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["code"], "not_staged")

    def test_generic_plan_rejects_script_entry_as_restart_executable(self):
        self.stage()
        status, body = self.call(routes.post_update_prepare, {})
        self.assertEqual(status, 200, body)
        plan = json.loads(Path(body["planPath"]).read_text(encoding="utf-8"))
        broken = copy.deepcopy(plan)
        broken["restart"] = {
            "command": [str(self.install_root / "setup.ps1")],
            "cwd": str(self.install_root),
        }
        with self.assertRaises(UpdatePlanError):
            validate_plan(broken)
        broken = copy.deepcopy(plan)
        broken["waitForExit"] = {"pid": 0, "timeoutSeconds": 10}
        with self.assertRaises(UpdatePlanError):
            validate_plan(broken)
        broken = copy.deepcopy(plan)
        broken["waitForExit"] = {"pid": 1234, "timeoutSeconds": 99999}
        with self.assertRaises(UpdatePlanError):
            validate_plan(broken)

    def test_launcher_reuses_existing_install_root_launcher_not_entry(self):
        self.stage()
        if PLATFORM == "win32":
            launcher = self.install_root / "chat-app" / "tlh.exe"
        else:
            launcher = self.install_root / "scripts" / "open-tlh.sh"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_bytes(b"launcher-placeholder")
        if PLATFORM != "win32":
            launcher.chmod(0o755)
        status, body = self.call(routes.post_update_prepare, {})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["plan"]["restartConfigured"])
        self.assertFalse(body["plan"]["manualStartRequired"])
        self.assertEqual(body["plan"]["restart"], [str(launcher.resolve())])
        self.assertEqual(body["plan"]["launcher"]["source"], "install_root")
        self.assertEqual(body["plan"]["launcher"]["relativePath"],
                         "chat-app/tlh.exe" if PLATFORM == "win32"
                         else "scripts/open-tlh.sh")
        plan = json.loads(Path(body["planPath"]).read_text(encoding="utf-8"))
        self.assertEqual(plan["restart"]["command"], [str(launcher.resolve())])
        self.assertEqual(Path(plan["restart"]["cwd"]).resolve(), self.install_root.resolve())

    def test_launcher_uses_declared_index_launchers_before_defaults(self):
        self.stage()
        custom = self.install_root / "custom" / "launch.exe"
        custom.parent.mkdir(parents=True)
        custom.write_bytes(b"launcher-placeholder")
        custom.chmod(0o755)
        spec = variant_spec(self.new_archive)
        spec["restart"] = {"mode": "external", "entryIsLauncher": False,
                           "launchers": ["custom/launch.exe"]}
        index = make_index([version_entry("1.0.0", {VARIANT: variant_spec(self.old_archive)}),
                            version_entry("1.1.0", {VARIANT: spec})])
        with mock.patch.object(support, "UPDATE_INDEX", index):
            status, body = self.call(routes.post_update_prepare, {})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["plan"]["restart"], [str(custom.resolve())])
        self.assertEqual(body["plan"]["launcher"]["relativePath"], "custom/launch.exe")


class ApplyTests(UpdateApiCase):
    def test_apply_requires_confirm_and_only_then_starts_helper(self):
        self.stage()
        calls = []

        def fake_launch(**kwargs):
            calls.append(kwargs)
            return 4321

        with mock.patch.object(support, "_wait_pid", return_value=4242), \
                mock.patch.object(support, "_launch_helper", side_effect=fake_launch):
            status, body = self.call(routes.post_update_apply, {})
            self.assertEqual(status, 400, body)
            self.assertEqual(body["code"], "confirmation_required")
            self.assertEqual(calls, [])
            self.assertFalse((self.components / ".update-assistant" / "plans").exists())
            self.assert_install_root_old()

            status, body = self.call(routes.post_update_apply, {"confirm": False})
            self.assertEqual(status, 400, body)
            self.assertEqual(calls, [])

            status, body = self.call(routes.post_update_apply, {"confirm": True})
            self.assertEqual(status, 200, body)
            self.assertTrue(body["ok"])
            self.assertEqual(body["status"], "apply-pending")
            self.assertTrue(body["started"])
            self.assertTrue(body["requiresExit"])
            self.assertEqual(body["pid"], 4321)
            self.assertEqual(body["currentVersion"], "1.0.0")
            self.assertEqual(body["toVersion"], "1.1.0")
            self.assertEqual(body["targetVersion"], "1.1.0")
            self.assertEqual(body["waitForExit"]["pid"], 4242)
            self.assertEqual(body["backupDir"], json.loads(
                Path(body["planPath"]).read_text(encoding="utf-8"))["backupDir"])
            self.assertEqual(len(calls), 1)
            kwargs = calls[0]
            self.assertEqual(Path(kwargs["install_root"]).resolve(),
                             self.install_root.resolve())
            self.assertEqual(Path(kwargs["helper"]).resolve(),
                             (self.install_root / "scripts" / "apply-tlh-update.py").resolve())
            self.assertEqual(Path(kwargs["python_exe"]).resolve(), Path(sys.executable).resolve())
            self.assertEqual(Path(kwargs["plan_path"]).resolve(),
                             Path(body["planPath"]).resolve())
            self.assertEqual(Path(kwargs["log_path"]).resolve(),
                             Path(body["logPath"]).resolve())
            plan = json.loads(Path(body["planPath"]).read_text(encoding="utf-8"))
            self.assertEqual(plan["waitForExit"], {"pid": 4242, "timeoutSeconds": 600.0})
            self.assertIn("healthCheck", plan)
            self.assertFalse(Path(body["resultPath"]).exists())
            self.assertFalse(Path(body["logPath"]).exists())
            self.assert_install_root_old()
            self.assertEqual(self.manager.snapshot(ID)["components"][ID]["active"],
                             {"version": "1.1.0", "variant": VARIANT})

    def test_apply_reports_missing_helper_without_starting_it(self):
        self.stage()
        (self.install_root / "scripts" / "apply-tlh-update.py").unlink()
        with mock.patch.object(support, "_launch_helper") as launch:
            status, body = self.call(routes.post_update_apply, {"confirm": True})
            self.assertEqual(status, 500, body)
            self.assertEqual(body["code"], "helper_missing")
            launch.assert_not_called()
        self.assertFalse((self.components / ".update-assistant" / "plans").exists())
        self.assert_install_root_old()

    def test_api_lock_rejects_concurrent_update(self):
        self.stage()
        lock_path = self.components / ".update-assistant" / "update.lock"
        with FileLock(lock_path, timeout=1.0):
            status, body = self.call(routes.post_update_stage, {})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["code"], "component_busy")
            self.assertEqual(len(self.fetch_calls), self.baseline_fetch + 1)
            status, body = self.call(routes.post_update_prepare, {})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "component_busy")
        self.assert_install_root_old()


class HealthProbeAndUiTests(UpdateApiCase):
    def test_static_health_probe_checks_version_and_key_files(self):
        with tempfile.TemporaryDirectory(prefix="tlh-health-") as td:
            root = Path(td)
            (root / "panel" / "core").mkdir(parents=True)
            (root / "web").mkdir()
            (root / "pyproject.toml").write_text(
                '[project]\nname = "TLH"\nversion = "1.1.0"\n', encoding="utf-8")
            (root / "panel" / "app.py").write_text("print('ok')\n", encoding="utf-8")
            (root / "panel" / "httpbase.py").write_text("print('ok')\n", encoding="utf-8")
            (root / "panel" / "core" / "update_assistant.py").write_text(
                "print('ok')\n", encoding="utf-8")
            (root / "web" / "chat.html").write_text("<!doctype html>\n", encoding="utf-8")
            (root / "panel" / "ui.html").write_text("<!doctype html>\n", encoding="utf-8")
            command = support._health_command(root, "1.1.0")
            self.assertEqual(Path(command[0]), Path(sys.executable))
            ok = subprocess.run(command, cwd=str(root), capture_output=True, text=True,
                                timeout=30, check=False)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("1.1.0", ok.stdout)
            bad = subprocess.run(support._health_command(root, "1.2.0"), cwd=str(root),
                                 capture_output=True, text=True, timeout=30, check=False)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("version=1.1.0", bad.stdout)

    def test_routes_are_registered(self):
        for path in UPDATE_ROUTES:
            self.assertIn(path, POST_ROUTES)

    def test_ui_card_ids_exist_only_in_chat_markup(self):
        module = API_MODULE.read_text(encoding="utf-8")
        console = UI_HTML.read_text(encoding="utf-8")
        chat = SETTINGS_MARKUP.read_text(encoding="utf-8")
        for item in UI_IDS:
            self.assertIn('id="%s"' % item, chat, "chat markup missing " + item)
            self.assertNotIn('id="%s"' % item, console, "console must not expose " + item)
            self.assertIn('"%s"' % item, module, "module does not reference " + item)
        self.assertNotIn('id="tlhUpdateGroupTitle"', console)
        self.assertIn('"tlhUpdateGroupTitle"', module)
        self.assertNotIn('id="updateAssistantGroup"', console)

    def test_ui_uses_registered_routes_and_is_loaded_by_chat_page(self):
        module = API_MODULE.read_text(encoding="utf-8")
        for path in ("/api/components/update/status", "/api/components/update/check",
                     "/api/components/update/stage", "/api/components/update/apply"):
            self.assertIn(path, module)
        for path in UPDATE_ROUTES:
            self.assertIn(path, POST_ROUTES)
        console = UI_HTML.read_text(encoding="utf-8")
        main_js = CHAT_MAIN.read_text(encoding="utf-8")
        self.assertNotIn('/ui-assets/ui/update-assistant.js', console)
        self.assertNotIn('id="updateAssistantGroup"', console)
        self.assertIn('/ui-assets/ui/i18n-en-update.js', console)
        self.assertIn('import "../../ui-assets/ui/update-assistant.js";', main_js)
        self.assertIn('import "../../ui-assets/ui/i18n-en-update.js";', main_js)
        self.assertLess(main_js.index('import "./events-settings.js";'),
                        main_js.index('import "../../ui-assets/ui/update-assistant.js";'))
        self.assertIn("UI_I18N_UPDATE", module)
        self.assertIn("I18N.register", module)
        self.assertIn("confirm: true", module)
        self.assertIn("退出并重启", module)

    def test_update_i18n_has_english_values_without_duplicates(self):
        text = I18N_UPDATE.read_text(encoding="utf-8")
        pairs = re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:\s*"((?:[^"\\]|\\.)*)"', text, re.M)
        self.assertGreater(len(pairs), 20)
        cjk = re.compile(r"[\u4e00-\u9fff]")
        for key, value in pairs:
            self.assertNotRegex(value, cjk, "英文词条残留中文：" + key)
        keys = [key for key, _ in pairs]
        self.assertEqual(len(keys), len(set(keys)))
        for name in ("i18n-en.js", "i18n-en-console.js", "i18n-advice.js"):
            existing = (ROOT / "panel" / "assets" / "ui" / name).read_text(encoding="utf-8")
            for key in keys:
                self.assertNotIn('"%s":' % key, existing, f"{name} duplicate {key}")

    def test_new_update_files_have_no_forbidden_identity_terms(self):
        forbidden_cjk = chr(0x7528) + chr(0x6237)
        forbidden_en = "".join(chr(code) for code in (117, 115, 101, 114))
        paths = [
            ROOT / "panel" / "api" / "post_update_assistant.py",
            ROOT / "panel" / "api" / "post_update_support.py",
            ROOT / "panel" / "core" / "update_assistant_apply.py",
            ROOT / "panel" / "assets" / "ui" / "update-assistant.js",
            ROOT / "panel" / "assets" / "ui" / "i18n-en-update.js",
            ROOT / "scripts" / "apply-tlh-update.py",
            ROOT / "tests" / "test_update_assistant_api.py",
            ROOT / "tests" / "test_update_assistant_e2e.py",
        ]
        for path in paths:
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(forbidden_cjk, text, str(path))
            self.assertNotIn(forbidden_en, text.lower(), str(path))


if __name__ == "__main__":
    unittest.main()
