# -*- coding: utf-8 -*-
"""组件后台任务：任务表、进度字段、取消、侧车与 HTTP 路由行为。"""
import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api import post_component_tasks as tasks_api  # noqa: E402
from api import post_update_assistant as update_stage_api  # noqa: E402
from api import post_routes  # noqa: E402
from core import component_errors as E  # noqa: E402
from core import component_tasks  # noqa: E402
from core import components as C  # noqa: E402

ID = "mcp.demo"
WIN = "win-x64-cpu"
URL = "https://example.invalid/tool.bin"
CONTENT = b"0123456789abcdef"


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


class HoldingResponse:
    """先返回一块数据，再等测试放行/取消，用于观察进行中的进度。"""

    def __init__(self, chunks, gate, entered):
        self.chunks = list(chunks)
        self.gate = gate
        self.entered = entered
        self.headers = {"Content-Length": str(sum(len(c) for c in chunks))}
        self.status = 200
        self.reads = 0

    def read(self, size=-1):
        self.reads += 1
        if self.reads == 1:
            return self.chunks.pop(0)
        self.entered.set()
        self.gate.wait(timeout=5)
        return self.chunks.pop(0) if self.chunks else b""

    def close(self):
        pass


class HolderOpener:
    def __init__(self, response):
        self.response = response

    def open(self, request, timeout=None):
        return self.response


class FakeAssistant:
    def __init__(self, root):
        self.root = str(root)
        self.install_root = str(root)
        self.calls = []

    def check(self, current, *, network=False):
        del network
        candidate = {"version": "2.0.0", "compatibleVariants": ["v"],
                     "recommendedVariant": "v"}
        return {"candidates": [candidate], "bestCompatible": candidate}

    def stage(self, version, variant=None, cancel=None, path=None, progress=None):
        self.calls.append((version, variant))
        if progress:
            progress({"stage": "download", "downloaded": 5, "total": 10,
                      "url": "https://example.invalid/u.zip"})
        return {"ok": True, "version": version, "variant": variant, "staged": True}


def make_index(content, url=URL, version="1.0.0"):
    return {"schemaVersion": 1, "components": [{
        "id": ID, "name": "Demo", "category": "mcp",
        "recommended": {"version": version, "variant": WIN},
        "versions": [{"version": version, "variants": {WIN: {
            "url": url, "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
            "installType": "single-binary", "entry": "bin/tool.bin",
            "files": ["bin/tool.bin"], "command": ["{entry}"], "platform": "win32", "arch": "x64",
        }}}],
    }]}


class TaskRegistryCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-tasks-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.registry = component_tasks.ComponentTasks()

    def wait_terminal(self, task_id, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            task = self.registry.get(task_id=task_id)
            if task and task["status"] in component_tasks.TERMINAL:
                return task
            time.sleep(0.01)
        self.fail("任务没有在时限内结束")

    def test_progress_busy_and_cancel_with_sidecar(self):
        started = threading.Event()
        cancel_seen = threading.Event()

        def runner(cancel, progress):
            started.set()
            progress({"stage": "download", "downloaded": 10, "total": 100,
                      "url": URL})
            time.sleep(0.06)
            progress({"stage": "download", "downloaded": 40, "total": 100})
            while not cancel.is_set():
                time.sleep(0.005)
            cancel_seen.set()
            raise E.InstallCancelled("安装已取消")

        first = self.registry.start(component_id=ID, kind="install", runner=runner,
                                    version="1.0.0", variant=WIN, root=self.tmp)
        self.assertTrue(first["ok"])
        task_id = first["task"]["taskId"]
        self.assertTrue(started.wait(2))
        duplicate = self.registry.start(component_id=ID, kind="update", runner=runner,
                                        root=self.tmp)
        self.assertFalse(duplicate["ok"])
        self.assertEqual(duplicate["code"], "component_busy")
        deadline = time.time() + 2
        running = None
        while time.time() < deadline:
            running = self.registry.get(component_id=ID, kind="install")
            if running and running["downloaded"] >= 40:
                break
            time.sleep(0.01)
        self.assertEqual(running["status"], "running")
        self.assertEqual(running["stage"], "download")
        self.assertEqual(running["stageText"], "下载")
        self.assertEqual(running["total"], 100)
        self.assertEqual(running["percent"], 40)
        self.assertGreater(running["rate"], 0)
        self.assertIn("40%", running["progress"])
        self.assertIn("MB/s", running["progress"])
        self.assertEqual(running["source"], URL)
        self.assertIn("taskId", running)
        cancelled = self.registry.cancel(component_id=ID, kind="install")
        self.assertTrue(cancelled["cancelRequested"])
        self.assertTrue(cancel_seen.wait(2))
        done = self.wait_terminal(task_id)
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(done["code"], "install_cancelled")
        self.assertEqual(done["stage"], "cancelled")
        sidecar = component_tasks.sidecar_path(self.tmp, ID, "install")
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "cancelled")
        self.assertEqual(data["taskId"], task_id)
        self.assertIsNone(self.registry.cancel(component_id=ID))

    def test_failure_and_success_records(self):
        boom = self.registry.start(component_id=ID, kind="install",
                                   runner=lambda cancel, progress: (_ for _ in ()).throw(
                                       RuntimeError("boom")), root=self.tmp)
        failed = self.wait_terminal(boom["task"]["taskId"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["code"], "component_task_failed")
        self.assertIn("boom", failed["error"])

        class Result:
            def as_dict(self):
                return {"version": "1.0.0", "variant": WIN}

        ok = self.registry.start(component_id="tlh", kind="update",
                                 runner=lambda cancel, progress: Result(), root=self.tmp)
        done = self.wait_terminal(ok["task"]["taskId"])
        self.assertEqual(done["status"], "succeeded", done)
        self.assertEqual(done["stage"], "done")
        self.assertEqual((done["version"], done["variant"]), ("1.0.0", WIN))
        self.assertEqual(done["stageText"], "完成")

    def test_stale_sidecar_is_reported_as_interrupted(self):
        path = component_tasks.sidecar_path(self.tmp, ID, "install")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "taskId": "ct_old", "component": ID, "kind": "install",
            "status": "running", "stage": "download", "downloaded": 3, "total": 9,
            "startedAt": 100.0, "updatedAt": 101.0,
        }), encoding="utf-8")
        task = component_tasks.read_sidecar(self.tmp, ID, "install")
        self.assertEqual(task["status"], "interrupted")
        self.assertEqual(task["stageText"], "已中断")
        self.assertIn("续传", task["error"])
        self.assertIsNone(component_tasks.read_sidecar(self.tmp, ID, "update"))


class TaskApiCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-tasks-api-")
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "components"
        self.addCleanup(self._tmp.cleanup)
        component_tasks.TASKS.reset()
        self.addCleanup(component_tasks.TASKS.reset)
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.response = HoldingResponse([CONTENT[:6], CONTENT[6:]], self.gate, self.entered)
        self.manager = C.ComponentManager(
            root=self.root, index=make_index(CONTENT), platform="win32", arch="x64",
            lock_timeout=5.0, opener=HolderOpener(self.response))
        patcher = mock.patch.object(tasks_api, "_component_manager", lambda: self.manager)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, fn, payload=None):
        handler = FakeHandler()
        fn(handler, "/api/test", payload or {}, None)
        return handler.status, handler.payload

    def wait_for(self, predicate, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.01)
        self.fail("等待条件超时")

    def test_start_progress_cancel_and_sidecar_fallback(self):
        status, body = self.call(tasks_api.post_component_tasks_start,
                                 {"id": ID, "version": "1.0.0", "variant": WIN})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertTrue(body["background"])
        self.assertFalse(body["sync"])
        task_id = body["task"]["taskId"]
        self.assertEqual(body["task"]["kind"], "install")
        self.assertIn(body["task"]["status"], ("queued", "running"))

        running = self.wait_for(lambda: (
            self.call(tasks_api.post_component_tasks_status, {"id": ID})[1].get("task")
            if (self.call(tasks_api.post_component_tasks_status, {"id": ID})[1].get("task") or {}).get("downloaded") == 6
            else None))
        status, _ = self.call(tasks_api.post_component_tasks_start, {"id": ID})
        self.assertEqual(status, 409)
        self.assertTrue(self.entered.wait(2))
        _, current = self.call(tasks_api.post_component_tasks_status, {"taskId": task_id})
        task = current["task"]
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["stage"], "download")
        self.assertEqual(task["stageText"], "下载")
        self.assertEqual(task["downloaded"], 6)
        self.assertEqual(task["total"], 16)
        self.assertEqual(task["percent"], 38)
        self.assertIn("38%", task["progress"])
        self.assertIn("/", task["progress"])
        self.assertEqual(len(current["tasks"]), 1)

        status, cancelled = self.call(tasks_api.post_component_tasks_cancel,
                                      {"taskId": task_id})
        self.assertEqual(status, 200)
        self.assertTrue(cancelled["task"]["cancelRequested"])
        self.gate.set()
        done = self.wait_for(lambda: (
            self.call(tasks_api.post_component_tasks_status, {"taskId": task_id})[1]["task"]
            if self.call(tasks_api.post_component_tasks_status, {"taskId": task_id})[1]["task"]["status"]
            in component_tasks.TERMINAL else None))
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(done["code"], "install_cancelled")
        parts = self.root / "cache" / "parts"
        self.assertEqual(list(parts.iterdir()) if parts.is_dir() else [], [])
        blobs = self.root / "cache" / "blobs"
        self.assertEqual(list(blobs.iterdir()) if blobs.is_dir() else [], [])
        self.assertEqual(self.manager.snapshot()["components"], {})
        self.assertEqual(running["taskId"], task_id)

        component_tasks.TASKS.reset()
        _, from_disk = self.call(tasks_api.post_component_tasks_status,
                                 {"id": ID, "kind": "install"})
        self.assertEqual(from_disk["task"]["taskId"], task_id)
        self.assertEqual(from_disk["task"]["status"], "cancelled")
        self.assertEqual(from_disk["tasks"], [])

    def test_validation_and_no_active_task(self):
        status, body = self.call(tasks_api.post_component_tasks_start,
                                 {"id": ID, "kind": "unknown"})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "component_spec_error")
        status, body = self.call(tasks_api.post_component_tasks_start, {"kind": "install"})
        self.assertEqual(status, 400)
        status, body = self.call(tasks_api.post_component_tasks_start,
                                 {"id": "bad/id", "kind": "install"})
        self.assertEqual(status, 400)
        self.assertEqual(self.call(tasks_api.post_component_tasks_cancel, {"id": ID})[0], 404)
        self.assertEqual(self.call(tasks_api.post_component_tasks_cancel, {"id": ID})[1]["code"],
                         "no_active_task")
        status, body = self.call(tasks_api.post_component_tasks_status, {"id": ID})
        self.assertEqual(status, 200)
        self.assertIsNone(body["task"])
        for path in ("/api/components/tasks/start", "/api/components/tasks/status",
                     "/api/components/tasks/cancel"):
            self.assertIn(path, post_routes.ROUTES)

    def test_update_kind_uses_assistant_stage_with_progress(self):
        assistant = FakeAssistant(self.root)
        with mock.patch.object(tasks_api.S, "_assistant", lambda: assistant), \
                mock.patch.object(tasks_api.S, "_index_spec", lambda a: object()), \
                mock.patch.object(update_stage_api, "_index_spec", lambda a: object()), \
                mock.patch.object(update_stage_api, "_local_version", lambda root: "0.3.1"):
            status, body = self.call(tasks_api.post_component_tasks_start,
                                     {"id": "tlh", "kind": "update"})
            self.assertEqual(status, 200, body)
            task_id = body["task"]["taskId"]
            done = self.wait_for(lambda: (
                self.call(tasks_api.post_component_tasks_status, {"taskId": task_id})[1]["task"]
                if self.call(tasks_api.post_component_tasks_status, {"taskId": task_id})[1]["task"]["status"]
                in component_tasks.TERMINAL else None))
        self.assertEqual(done["status"], "succeeded", done)
        self.assertEqual(done["stage"], "done")
        self.assertEqual(done["stageText"], "完成")
        self.assertEqual(done["version"], "2.0.0")
        self.assertEqual(done["variant"], "v")
        self.assertEqual(done["downloaded"], 5)
        self.assertEqual(done["total"], 10)
        self.assertTrue(done["result"]["staged"])
        self.assertEqual(assistant.calls, [("2.0.0", "v")])
        self.assertTrue((self.root / ".tasks" / "tlh-update.json").is_file())


if __name__ == "__main__":
    unittest.main()
