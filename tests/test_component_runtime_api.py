# -*- coding: utf-8 -*-
"""运行时 API：状态查询、后台获取任务、容器状态与任务状态接线。"""
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api import post_component_runtime as runtime_api  # noqa: E402
from api import post_component_tasks as tasks_api  # noqa: E402
from api import post_routes  # noqa: E402
from core import component_tasks  # noqa: E402
from core import components as C  # noqa: E402

RUNTIME_URL = "https://example.invalid/node-v1.0.0-win-x64.tar.gz"


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = None

    def _json(self, payload, status=200, extra=None):
        self.payload = payload
        self.status = status
        return status

    def _error(self, message, status=400, extra=None):
        self.payload = {"ok": False, "error": message}
        self.status = status
        return status


class FakeTasks:
    def __init__(self):
        self.started = None

    def start(self, **kwargs):
        self.started = kwargs
        return {"ok": True, "task": {"taskId": "ct_fake", "status": "queued"}}

    def active(self):
        return []


def make_runtime_archive(path: Path) -> bytes:
    with tarfile.open(path, "w:gz") as tf:
        data = b"fake node"
        info = tarfile.TarInfo("node-v1.0.0/node.exe")
        info.size = len(data)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(data))
    return path.read_bytes()


class StaticFetch:
    def __init__(self, mapping):
        self.mapping = dict(mapping)

    def __call__(self, url, dest, *, max_bytes, cancel):
        data = Path(self.mapping[url]).read_bytes()
        Path(dest).write_bytes(data)
        return len(data)


class RuntimeApiCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-runtime-api-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.root = self.tmp / "components"
        self.index_path = self.tmp / "components.index.json"
        self.archive = self.tmp / "node.tar.gz"
        data = make_runtime_archive(self.archive)
        self.index_path.write_text(json.dumps({
            "schemaVersion": 1, "components": [],
            "runtimes": [{
                "name": "node", "recommended": {"version": "1.0.0", "variant": "win-x64"},
                "versions": [{"version": "1.0.0", "variants": {"win-x64": {
                    "platform": "win32", "arch": "x64", "url": RUNTIME_URL,
                    "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                    "installType": "archive", "files": ["node.exe"], "entry": "node.exe",
                    "command": ["{entry}"], "stripComponents": 1,
                }}}],
            }],
        }), encoding="utf-8")
        component_tasks.TASKS.reset()
        self.addCleanup(component_tasks.TASKS.reset)
        self.A = SimpleNamespace(DATA_DIR=self.tmp, load_sessions=lambda: None)

    def call(self, fn, payload=None):
        handler = FakeHandler()
        fn(handler, "/api/test", payload if payload is not None else {}, self.A)
        return handler.status, handler.payload

    def manager(self):
        return C.ComponentManager(
            root=self.root, index=self.index_path, platform="win32", arch="x64",
            lock_timeout=5.0, fetch=StaticFetch({RUNTIME_URL: self.archive}),
            runtime_which=lambda name: "", runtime_probe=lambda name, path: "")

    def test_status_route_combines_runtime_and_container_status(self):
        manager = mock.MagicMock()
        manager.runtime_status.return_value = {"runtimes": [], "pathModified": False}
        manager.container_status.return_value = {"runtimes": [], "available": []}
        with mock.patch.object(runtime_api, "_component_manager", return_value=manager):
            status, body = self.call(runtime_api.post_components_runtimes_status)
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["runtime"], {"runtimes": [], "pathModified": False})
        self.assertEqual(body["container"], {"runtimes": [], "available": []})
        with mock.patch.object(runtime_api, "_component_manager", return_value=manager):
            status, body = self.call(runtime_api.post_components_container_status)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["container"]["available"], [])

    def test_install_starts_background_task_and_status_reads_sidecar(self):
        manager = self.manager()
        with mock.patch.object(runtime_api, "_component_manager", return_value=manager), \
                mock.patch.object(tasks_api, "_component_manager", return_value=manager):
            status, body = self.call(runtime_api.post_components_runtimes_install,
                                     {"name": "node", "version": "1.0.0",
                                      "variant": "win-x64"})
            self.assertEqual(status, 200, body)
            self.assertTrue(body["background"])
            task_id = body["task"]["taskId"]
            deadline = time.time() + 10
            done = None
            while time.time() < deadline:
                current = component_tasks.TASKS.get(task_id=task_id)
                if current and current["status"] in component_tasks.TERMINAL:
                    done = current
                    break
                time.sleep(0.05)
            self.assertIsNotNone(done, "运行时安装任务未结束")
            self.assertEqual(done["status"], "succeeded", done)
            self.assertEqual(done["component"], "runtime.node")
            self.assertEqual(done["kind"], "runtime")
            status, status_body = self.call(tasks_api.post_component_tasks_status,
                                            {"taskId": task_id})
            self.assertEqual(status, 200, status_body)
            self.assertEqual(status_body["task"]["status"], "succeeded")
            sidecar = self.root / ".tasks" / "runtime.node-runtime.json"
            self.assertTrue(sidecar.is_file())
        status, body = self.call(runtime_api.post_components_runtimes_install,
                                 {"name": "../bad"})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "component_spec_error")

    def test_install_busy_and_route_registration(self):
        fake = FakeTasks()
        manager = mock.MagicMock()
        manager.select_runtime_target.return_value = ("1.0.0", "win-x64", object())
        manager.root = self.root
        with mock.patch.object(runtime_api, "_component_manager", return_value=manager), \
                mock.patch.object(runtime_api.component_tasks, "TASKS", fake):
            status, body = self.call(runtime_api.post_components_runtimes_install,
                                     {"id": "runtime.node", "version": "1.0.0",
                                      "variant": "win-x64"})
            self.assertEqual(status, 200, body)
            started = fake.started
            self.assertEqual(started["component_id"], "runtime.node")
            self.assertEqual(started["kind"], "runtime")
            self.assertEqual(started["version"], "1.0.0")
            self.assertEqual(started["variant"], "win-x64")
            result = started["runner"](None, lambda event: None)
            self.assertTrue(manager.install_runtime.called)
        for path in ("/api/components/runtimes/status", "/api/components/runtimes/install",
                     "/api/components/container/status"):
            self.assertIn(path, post_routes.ROUTES)
            self.assertIs(post_routes.ROUTES[path], runtime_api.ROUTES[path])


if __name__ == "__main__":
    unittest.main()
