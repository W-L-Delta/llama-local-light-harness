# -*- coding: utf-8 -*-
"""TLH 更新真实端到端：临时安装根 + 临时组件根 + 真实外部助手进程。

使用受控临时目录树：安装根内复制真实 ``panel/core``（供助手导入与状态回滚子进程使用）
和 ``apply-tlh-update.py`` 副本，组件用本地 zip 暂存。不会触碰仓库、live 安装、
正在运行的 llama-server/面板，也不启动真实 TLH 外壳；重启由临时启动器进程模拟。
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from api import post_update_assistant as routes  # noqa: E402
from api import post_update_support as support  # noqa: E402
from core import components as C  # noqa: E402
from core.component_locks import FileLock  # noqa: E402
from core.component_model import detect_platform  # noqa: E402
from core.update_assistant import UpdateAssistant  # noqa: E402
from core.update_assistant_apply import wait_for_exit as wait_pid_exit  # noqa: E402

PLATFORM, ARCH = detect_platform()
VARIANT = f"{PLATFORM}-{ARCH}-cpu"
ID = "tlh"
HELPER_SOURCE = ROOT / "scripts" / "apply-tlh-update.py"


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = None

    def _json(self, payload, status=200, extra=None):
        self.payload = payload
        self.status = status
        return status

    def _error(self, message, status=400):
        self.payload = {"ok": False, "error": message}
        self.status = status
        return status


class LocalFetch:
    def __init__(self, mapping):
        self.mapping = dict(mapping)
        self.calls = []

    def __call__(self, url, dest, *, max_bytes, cancel):
        self.calls.append(url)
        source = self.mapping.get(url)
        if source is None:
            raise RuntimeError("offline fetch in test")
        data = Path(source).read_bytes()
        Path(dest).write_bytes(data)
        return len(data)


class UpdateE2ECase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-update-e2e-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._cleanup_tmp)
        self.components = self.tmp / "components"
        self.install_root = self.tmp / "install"
        self.archives = self.tmp / "archives"
        self.archives.mkdir()
        panel = self.install_root / "panel"
        panel.mkdir(parents=True)
        (panel / "data").mkdir()
        (panel / "data" / "keep.json").write_bytes(b"keep-data")
        (panel / "app.py").write_bytes(b"old-app")
        (panel / "httpbase.py").write_text("print('ok')\n", encoding="utf-8")
        (panel / "ui.html").write_text("<!doctype html>\n", encoding="utf-8")
        (self.install_root / "web").mkdir()
        (self.install_root / "web" / "chat.html").write_text(
            "<!doctype html>\n", encoding="utf-8")
        (self.install_root / "bin").mkdir()
        (self.install_root / "bin" / "tlh.exe").write_bytes(b"old-exe")
        (self.install_root / "scripts").mkdir()
        shutil.copy2(HELPER_SOURCE, self.install_root / "scripts" / "apply-tlh-update.py")
        shutil.copytree(ROOT / "panel" / "core", panel / "core", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        self.write_pyproject("1.0.0")
        self.A = SimpleNamespace()
        self.helper = self.install_root / "scripts" / "apply-tlh-update.py"
        self.baseline_root = self.snapshot(self.install_root)

    def _cleanup_tmp(self):
        # Windows 刚退出的助手/启动器句柄释放可能晚几十到几百毫秒，重试清理临时目录。
        for _ in range(25):
            try:
                self._tmp.cleanup()
                return
            except OSError:
                time.sleep(0.2)
        self._tmp.cleanup()

    # ---- 临时目录与假启动器 ----
    def write_pyproject(self, version):
        (self.install_root / "pyproject.toml").write_text(
            '[project]\nname = "TLH"\nversion = "%s"\n' % version, encoding="utf-8")

    def snapshot(self, root):
        out = {}
        for path in sorted(Path(root).rglob("*")):
            rel = path.relative_to(root).as_posix()
            if "__pycache__" in rel or rel.startswith("scripts/apply-tlh-update.py"):
                continue
            if rel.startswith("panel/core/"):
                continue
            if path.is_file():
                out[rel] = path.read_bytes()
        return out

    def launcher_bytes(self):
        if os.name == "nt":
            source = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe"
            if not source.is_file():
                self.fail("测试环境缺少 cmd.exe，无法构造临时 Windows 启动器")
            return source.read_bytes()
        return ('#!/bin/sh\n: > "$(dirname "$0")/restarted.txt"\n').encode("ascii")

    def install_launcher(self):
        if PLATFORM == "win32":
            target = self.install_root / "chat-app" / "tlh.exe"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.launcher_bytes())
        else:
            target = self.install_root / "scripts" / "open-tlh.sh"
            target.write_bytes(self.launcher_bytes())
            target.chmod(0o755)
        return target

    def launcher_relative(self):
        return ("chat-app/tlh.exe" if PLATFORM == "win32"
                else "scripts/open-tlh.sh")

    def make_archive(self, name, entries, *, runnable=()):
        path = self.archives / name
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel, data in entries.items():
                info = zipfile.ZipInfo(rel)
                info.create_system = 3
                mode = 0o755 if (rel in runnable or rel.endswith((".exe", ".sh"))) else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                zf.writestr(info, data)
        return path

    def spec_for(self, archive, *, entry, files, restart=None):
        data = Path(archive).read_bytes()
        spec = {
            "platform": PLATFORM, "arch": ARCH, "backend": "cpu",
            "installType": "archive", "url": "https://example.invalid/" + Path(archive).name,
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "entry": entry, "files": list(files), "command": ["{entry}"], "mirrors": [],
        }
        if restart is not None:
            spec["restart"] = dict(restart)
        return spec

    def make_index(self, old_spec, new_spec):
        return {
            "schemaVersion": 1,
            "components": [{
                "id": ID, "name": "TL Harness", "category": "app-update",
                "recommended": {"version": "1.1.0", "variant": VARIANT},
                "versions": [
                    {"version": "1.0.0", "variants": {VARIANT: old_spec}},
                    {"version": "1.1.0", "variants": {VARIANT: new_spec}},
                ],
            }],
        }

    def install_old(self, index, fetch):
        manager = C.ComponentManager(
            root=self.components, index=index, tlh_version="1.0.0",
            platform=PLATFORM, arch=ARCH, fetch=fetch, lock_timeout=5.0)
        manager.install(ID, "1.0.0", VARIANT)

    def patch(self, name, value):
        patcher = mock.patch.object(support, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def configure_api(self, index, fetch, *, restart_command=None, wait_timeout=10.0):
        self.patch("UPDATE_COMPONENT_ROOT", str(self.components))
        self.patch("UPDATE_INSTALL_ROOT", str(self.install_root))
        self.patch("UPDATE_INDEX", index)
        self.patch("UPDATE_FETCH", fetch)
        self.patch("UPDATE_HELPER", None)
        self.patch("UPDATE_PYTHON", None)
        self.patch("UPDATE_HEALTH_COMMAND", None)
        self.patch("UPDATE_RESTART_COMMAND", restart_command)
        self.patch("LOCAL_VERSION", None)
        self.patch("UPDATE_LOCK_TIMEOUT", 5.0)
        self.patch("UPDATE_APPLY_WAIT_TIMEOUT", wait_timeout)

    def call(self, fn, payload=None):
        handler = FakeHandler()
        fn(handler, "/api/test", payload if payload is not None else {}, self.A)
        return handler.status, handler.payload

    def stage(self):
        status, body = self.call(routes.post_update_stage, {})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["staged"])
        return body

    def spawn_soon_exit(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(0.5)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        self.addCleanup(child.wait)
        return child

    def wait_result(self, path, timeout=40.0):
        deadline = time.time() + timeout
        last = ""
        while time.time() < deadline:
            candidate = Path(path)
            if candidate.is_file():
                try:
                    data = json.loads(candidate.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
                except (OSError, ValueError) as exc:
                    last = str(exc)
            time.sleep(0.1)
        self.fail(f"等待外部助手结果超时：{path} {last}")

    def await_helper_exit(self, body):
        pid = body.get("pid")
        self.assertIsInstance(pid, int)
        wait = wait_pid_exit({"pid": pid, "timeoutSeconds": 20})
        self.assertTrue(wait.get("exited"), wait)

    def run_helper(self, helper, plan_path, *args, timeout=40.0):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, str(helper), "--plan", str(plan_path), *args, "--json"],
            cwd=str(self.install_root), capture_output=True, text=True, encoding="utf-8",
            timeout=timeout, env=env, check=False)

    def standard_round(self, *, with_pyproject=True, launcher=True, entry="bin/tlh.exe"):
        if launcher:
            self.install_launcher()
        launcher_rel = self.launcher_relative()
        old_files = [entry, "panel/app.py"]
        old_entries = {entry: b"old-entry", "panel/app.py": b"old-app"}
        old_archive = self.make_archive("tlh-1.0.0.zip", old_entries, runnable=(entry,))
        new_files = [entry, "panel/app.py", "web/index.html"]
        new_entries = {
            entry: b"new-entry", "panel/app.py": b"new-app", "web/index.html": b"new-web",
            "panel/data/keep.json": b"new-data-must-not-apply", "__pycache__/junk.pyc": b"pyc",
        }
        if with_pyproject:
            new_files.append("pyproject.toml")
            new_entries["pyproject.toml"] = b'[project]\nname = "TLH"\nversion = "1.1.0"\n'
        new_archive = self.make_archive("tlh-1.1.0.zip", new_entries, runnable=(entry,))
        old_spec = self.spec_for(old_archive, entry=entry, files=old_files)
        new_spec = self.spec_for(
            new_archive, entry=entry, files=new_files,
            restart={"mode": "external", "entryIsLauncher": False,
                     "launchers": [launcher_rel]})
        index = self.make_index(old_spec, new_spec)
        mapping = {old_spec["url"]: old_archive, new_spec["url"]: new_archive}
        fetch = LocalFetch(mapping)
        self.install_old(index, fetch)
        self.configure_api(index, fetch)
        self.index = index
        self.fetch = fetch
        return {"index": index, "fetch": fetch, "old_archive": old_archive,
                "new_archive": new_archive, "launcher_rel": launcher_rel}


class RealApplyTests(UpdateE2ECase):
    def test_apply_waits_exit_replaces_health_restarts_and_manual_rollback(self):
        self.standard_round(with_pyproject=True, launcher=True)
        self.stage()
        child = self.spawn_soon_exit()
        with mock.patch.object(support, "_wait_pid", return_value=child.pid):
            status, body = self.call(routes.post_update_apply, {"confirm": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "apply-pending")
        self.assertTrue(body["started"])
        self.assertEqual(body["waitForExit"]["pid"], child.pid)
        self.assertFalse(body["needsManualStart"])
        self.assertEqual(body["launcher"]["relativePath"], self.launcher_relative())
        result = self.wait_result(body["resultPath"])
        self.await_helper_exit(body)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["applied"])
        self.assertEqual(result["filesApplied"], 4)
        self.assertEqual(result["health"]["checked"], True)
        self.assertEqual(result["health"]["healthy"], True)
        self.assertEqual(result["restart"]["status"], "started")
        self.assertTrue(result["restarted"])
        self.assertFalse(result["needsManualStart"])
        self.assertIsInstance(result["pid"], int)
        self.assertEqual(result["wait"]["pid"], child.pid)
        self.assertTrue(result["wait"]["exited"])
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"new-app")
        self.assertEqual((self.install_root / "web" / "index.html").read_bytes(), b"new-web")
        self.assertEqual((self.install_root / "panel" / "data" / "keep.json").read_bytes(),
                         b"keep-data")
        self.assertIn('version = "1.1.0"',
                      (self.install_root / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertFalse((self.install_root / "panel" / "data" / "tlh.json").exists())
        state = C.ComponentManager(root=self.components, index=self.index).snapshot(ID)
        component = state["components"][ID]
        self.assertEqual(component["active"], {"version": "1.1.0", "variant": VARIANT})
        self.assertEqual(component["previous"], {"version": "1.0.0", "variant": VARIANT})
        sidecar = json.loads((self.components / ".update-assistant" / f"{ID}.json").read_text(
            encoding="utf-8"))
        self.assertEqual(sidecar["status"], "applied")
        self.assertEqual(sidecar["healthStatus"], "healthy")
        self.assertEqual(sidecar["restart"]["status"], "started")
        backup = Path(body["backupDir"])
        self.assertTrue((backup / "journal.json").is_file())
        self.assertEqual((backup / "files" / "panel" / "app.py").read_bytes(), b"old-app")
        if PLATFORM != "win32":
            self.assertTrue((self.install_root / "scripts" / "restarted.txt").is_file())
        status, status_body = self.call(routes.post_update_status)
        self.assertEqual(status, 200, status_body)
        self.assertEqual(status_body["status"], "applied")
        self.assertEqual(status_body["currentVersion"], "1.1.0")
        self.assertEqual(status_body["targetVersion"], "1.1.0")
        self.assertTrue(status_body["lastResult"]["ok"])
        self.assertEqual(status_body["backup"]["dir"], str(backup))
        self.assertFalse(status_body["backup"]["rolledBack"])
        self.assertTrue(status_body["logs"]["path"])
        self.assertIn("filesApplied", Path(status_body["logs"]["path"]).read_text(
            encoding="utf-8"))
        self.assertEqual(status_body["error"], "")

        rollback = self.run_helper(self.helper, body["planPath"], "--rollback")
        self.assertEqual(rollback.returncode, 0, rollback.stdout + rollback.stderr)
        rolled = json.loads(rollback.stdout)
        self.assertTrue(rolled["ok"], rolled)
        self.assertEqual(rolled["filesRestored"], 4)
        self.assertTrue(rolled["componentState"]["ok"])
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"old-app")
        self.assertFalse((self.install_root / "web" / "index.html").exists())
        self.assertIn('version = "1.0.0"',
                      (self.install_root / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual((self.install_root / "panel" / "data" / "keep.json").read_bytes(),
                         b"keep-data")
        state = C.ComponentManager(root=self.components, index=self.index).snapshot(ID)
        self.assertEqual(state["components"][ID]["active"],
                         {"version": "1.0.0", "variant": VARIANT})
        sidecar = json.loads((self.components / ".update-assistant" / f"{ID}.json").read_text(
            encoding="utf-8"))
        self.assertEqual(sidecar["status"], "rolled-back")

    def test_missing_launcher_with_ps1_entry_reports_manual_state_without_rollback(self):
        self.standard_round(with_pyproject=True, launcher=False, entry="setup.ps1")
        self.stage()
        status, plan_body = self.call(routes.post_update_prepare, {})
        self.assertEqual(status, 200, plan_body)
        self.assertIsNone(plan_body["plan"]["restart"])
        self.assertTrue(plan_body["plan"]["manualStartRequired"])
        child = self.spawn_soon_exit()
        with mock.patch.object(support, "_wait_pid", return_value=child.pid):
            status, body = self.call(routes.post_update_apply, {"confirm": True})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["needsManualStart"])
        result = self.wait_result(body["resultPath"])
        self.await_helper_exit(body)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["applied"])
        self.assertEqual(result["health"]["checked"], True)
        self.assertEqual(result["health"]["healthy"], True)
        self.assertFalse(result["restarted"])
        self.assertTrue(result["needsManualStart"])
        self.assertEqual(result["restart"]["status"], "manual_required")
        self.assertFalse(result["restart"]["configured"])
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"new-app")
        self.assertEqual((self.install_root / "setup.ps1").read_bytes(), b"new-entry")
        self.assertEqual((self.install_root / "panel" / "data" / "keep.json").read_bytes(),
                         b"keep-data")
        state = C.ComponentManager(root=self.components,
                                   index=self.index).snapshot(ID)
        self.assertEqual(state["components"][ID]["active"],
                         {"version": "1.1.0", "variant": VARIANT})
        sidecar = json.loads((self.components / ".update-assistant" / f"{ID}.json").read_text(
            encoding="utf-8"))
        self.assertEqual(sidecar["status"], "applied")
        self.assertTrue(sidecar["needsManualStart"])
        status, status_body = self.call(routes.post_update_status)
        self.assertEqual(status_body["status"], "applied")
        self.assertTrue(status_body["needsManualStart"])
        self.assertTrue(any("手动启动" in item or "TLH" in item
                            for item in status_body["warnings"]))


class RollbackAndGuardTests(UpdateE2ECase):
    def test_default_health_failure_restores_files_and_component_state(self):
        self.standard_round(with_pyproject=False, launcher=True)
        self.stage()
        child = self.spawn_soon_exit()
        with mock.patch.object(support, "_wait_pid", return_value=child.pid):
            status, body = self.call(routes.post_update_apply, {"confirm": True})
        self.assertEqual(status, 200, body)
        result = self.wait_result(body["resultPath"])
        self.await_helper_exit(body)
        self.assertFalse(result["ok"], result)
        self.assertFalse(result["applied"])
        self.assertEqual(result["health"]["checked"], True)
        self.assertFalse(result["health"]["healthy"])
        self.assertTrue(result["health"]["error"])
        self.assertIn("version=1.0.0", result["health"]["stdout"])
        self.assertEqual(result["rollback"]["filesRestored"], 3)
        self.assertEqual(result["rollback"]["errors"], [])
        self.assertTrue(result["rollback"]["componentState"]["ok"])
        self.assertFalse(result["restarted"])
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"old-app")
        self.assertFalse((self.install_root / "web" / "index.html").exists())
        self.assertEqual((self.install_root / "panel" / "data" / "keep.json").read_bytes(),
                         b"keep-data")
        self.assertIn('version = "1.0.0"',
                      (self.install_root / "pyproject.toml").read_text(encoding="utf-8"))
        state = C.ComponentManager(root=self.components,
                                   index=self.index).snapshot(ID)
        self.assertEqual(state["components"][ID]["active"],
                         {"version": "1.0.0", "variant": VARIANT})
        journal = json.loads((Path(body["backupDir"]) / "journal.json").read_text(
            encoding="utf-8"))
        self.assertTrue(journal["rolledBack"])
        sidecar = json.loads((self.components / ".update-assistant" / f"{ID}.json").read_text(
            encoding="utf-8"))
        self.assertEqual(sidecar["status"], "rolled-back")
        self.assertEqual(sidecar["healthStatus"], "failed")
        status, status_body = self.call(routes.post_update_status)
        self.assertEqual(status_body["status"], "rolled-back")
        self.assertTrue(status_body["backup"]["rolledBack"])
        self.assertEqual(status_body["backup"]["filesRestored"], 3)
        self.assertFalse(status_body["lastResult"]["ok"])
        self.assertIn("健康检查", status_body["error"])

    def test_wait_timeout_changes_nothing(self):
        self.standard_round(with_pyproject=True, launcher=True)
        self.stage()
        manager = C.ComponentManager(
            root=self.components, index=self.index, tlh_version="1.0.0",
            platform=PLATFORM, arch=ARCH, fetch=LocalFetch({}), lock_timeout=5.0)
        assistant = UpdateAssistant(manager=manager, install_root=self.install_root)
        plan_result = assistant.apply_after_exit(
            self.install_root, health_check=None, wait_pid=os.getpid(), wait_timeout=0.3,
            write=True, helper_path=str(self.helper), python_executable=sys.executable,
            derive_restart=False)
        plan_path = Path(plan_result["planPath"])
        backup_dir = Path(plan_result["plan"]["backupDir"])
        proc = self.run_helper(self.helper, plan_path, "--apply", timeout=30)
        self.assertNotEqual(proc.returncode, 0)
        result = json.loads(proc.stdout)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "wait_timeout")
        self.assertEqual(result["filesApplied"], 0)
        self.assertTrue(result["wait"]["timeout"])
        self.assertFalse(backup_dir.exists())
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"old-app")
        self.assertFalse((self.install_root / "web" / "index.html").exists())
        self.assertEqual((self.install_root / "panel" / "data" / "keep.json").read_bytes(),
                         b"keep-data")
        state = C.ComponentManager(root=self.components,
                                   index=self.index).snapshot(ID)
        self.assertEqual(state["components"][ID]["active"],
                         {"version": "1.1.0", "variant": VARIANT})
        sidecar = json.loads((self.components / ".update-assistant" / f"{ID}.json").read_text(
            encoding="utf-8"))
        self.assertEqual(sidecar["status"], "staged")

    def test_restart_launch_failure_does_not_rollback_updated_files(self):
        self.standard_round(with_pyproject=True, launcher=False)
        broken = self.install_root / "bin" / "broken.exe"
        broken.write_bytes(b"not a real executable")
        self.configure_api(self.index, self.fetch, restart_command=[str(broken)])
        self.stage()
        child = self.spawn_soon_exit()
        with mock.patch.object(support, "_wait_pid", return_value=child.pid):
            status, body = self.call(routes.post_update_apply, {"confirm": True})
        self.assertEqual(status, 200, body)
        result = self.wait_result(body["resultPath"])
        self.await_helper_exit(body)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["applied"])
        self.assertEqual(result["health"]["healthy"], True)
        self.assertFalse(result["restarted"])
        self.assertTrue(result["needsManualStart"])
        self.assertEqual(result["restart"]["status"], "failed")
        self.assertTrue(result["restart"]["error"])
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"new-app")
        self.assertEqual((self.install_root / "web" / "index.html").read_bytes(), b"new-web")
        state = C.ComponentManager(root=self.components,
                                   index=self.index).snapshot(ID)
        self.assertEqual(state["components"][ID]["active"],
                         {"version": "1.1.0", "variant": VARIANT})
        sidecar = json.loads((self.components / ".update-assistant" / f"{ID}.json").read_text(
            encoding="utf-8"))
        self.assertEqual(sidecar["status"], "applied")
        self.assertTrue(sidecar["needsManualStart"])

    def test_helper_lock_busy_changes_nothing(self):
        self.standard_round(with_pyproject=True, launcher=False)
        self.stage()
        status, plan_body = self.call(routes.post_update_prepare, {})
        self.assertEqual(status, 200, plan_body)
        lock_path = self.components / ".update-assistant" / "update.lock"
        with FileLock(lock_path, timeout=1.0):
            proc = self.run_helper(self.helper, plan_body["planPath"], "--apply", timeout=30)
        self.assertNotEqual(proc.returncode, 0)
        result = json.loads(proc.stdout)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "component_busy")
        self.assertEqual(result["filesApplied"], 0)
        self.assertFalse(Path(plan_body["backupDir"]).exists())
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"old-app")
        state = C.ComponentManager(root=self.components,
                                   index=self.index).snapshot(ID)
        self.assertEqual(state["components"][ID]["active"],
                         {"version": "1.1.0", "variant": VARIANT})
        sidecar = json.loads((self.components / ".update-assistant" / f"{ID}.json").read_text(
            encoding="utf-8"))
        self.assertEqual(sidecar["status"], "staged")

    def test_helper_refuses_foreign_install_root(self):
        self.standard_round(with_pyproject=True, launcher=False)
        self.stage()
        status, plan_body = self.call(routes.post_update_prepare, {})
        self.assertEqual(status, 200, plan_body)
        proc = self.run_helper(HELPER_SOURCE, plan_body["planPath"], "--apply", timeout=30)
        self.assertNotEqual(proc.returncode, 0)
        result = json.loads(proc.stdout)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "install_root_mismatch")
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"old-app")
        self.assertFalse(Path(plan_body["backupDir"]).exists())

if __name__ == "__main__":
    unittest.main()
