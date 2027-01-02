# -*- coding: utf-8 -*-
"""字节准入：download_file/组件安装的 disk/RAM 租约、排队与等待记账。"""
import stat
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent.executor import Executor  # noqa: E402
from core import component_errors as E  # noqa: E402
from core import components as C  # noqa: E402
from core import resource_runtime as rr  # noqa: E402
from core.resource_governor import ResourceGovernor  # noqa: E402
from test_components_operations import (  # noqa: E402
    ID, WIN, StaticFetch, build_index,
)
from _agent_loop_helpers import make_view  # noqa: E402
import tools_download  # noqa: E402

GIB = 1024 ** 3


def _probe(**over):
    data = {"ram_total": 16 * GIB, "ram_available": 8 * GIB,
            "vram_total": 4 * GIB, "vram_available": 4 * GIB,
            "disk_total": 100 * GIB, "disk_available": 90 * GIB}
    data.update(over)
    return data


def _wait(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class BaseAdmissionTest(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-resource-bytes-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self._old_timeout = rr.OPERATION_TIMEOUT_MS
        self.addCleanup(setattr, rr, "OPERATION_TIMEOUT_MS", self._old_timeout)

    def _governor(self, probe=None, **kwargs):
        selected = probe if probe is not None else _probe
        if isinstance(selected, dict):
            data = selected
            selected = lambda: data  # noqa: E731
        kwargs.setdefault("capacities", {"storage": 1})
        kwargs.setdefault("disk_reserve", 0)
        kwargs.setdefault("ram_reserve", 0)
        gov = ResourceGovernor(probe=selected, **kwargs)
        rr.set_governor(gov)
        return gov

    def _waiting(self, gov, pool="storage"):
        return [item for item in gov.snapshot()["waiting"] if item["pool"] == pool]


class DownloadAdmissionTest(BaseAdmissionTest):
    def setUp(self):
        super().setUp()
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.calls = []

        def fake_download(url, part, *, max_bytes, deadline=None):
            self.calls.append(max_bytes)
            Path(part).write_bytes(b"x" * 16)
            return {"bytes": 16, "sha256": "0" * 64,
                    "content_type": "application/octet-stream", "url": url}

        patcher = mock.patch.object(tools_download, "download_to_file", side_effect=fake_download)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _download(self, max_size_mb=1, dest="a.bin"):
        return tools_download._tool_download_file(
            {"url": "https://example.invalid/a.bin", "dest_path": dest,
             "max_size_mb": max_size_mb}, str(self.ws), "write")

    def test_download_holds_storage_lease_and_releases(self):
        gov = self._governor()
        out = self._download()
        self.assertIsInstance(out, str)
        self.assertIn("已下载", out)
        self.assertEqual(self.calls, [1024 * 1024])
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["resources"]["disk"]["admitted"], 0)
        self.assertEqual(gov.snapshot()["resources"]["ram"]["admitted"], 0)
        self.assertTrue((self.ws / "a.bin").is_file())

    def test_download_disk_and_ram_denied_by_injected_probe(self):
        for kind, probe in (
            ("disk", _probe(disk_available=0)),
            ("ram", _probe(ram_available=0)),
        ):
            rr.reset()
            rr.OPERATION_TIMEOUT_MS = 60
            gov = self._governor(probe)
            self.calls.clear()
            out = self._download(dest=kind + ".bin")
            self.assertIsInstance(out, dict)
            self.assertFalse(out.get("ok"), out)
            self.assertIn("资源准入未通过", out.get("error", ""))
            self.assertEqual(self.calls, [], f"{kind} 不足时不得开始下载")
            self.assertFalse((self.ws / (kind + ".bin")).exists())
            self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
            self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)

    def test_download_queues_until_storage_granted(self):
        gov = self._governor()
        rr.OPERATION_TIMEOUT_MS = 3000
        held = gov.acquire("storage", request_id="hold-download")
        result = {}

        def work():
            try:
                result["out"] = self._download(dest="queued.bin")
            except BaseException as exc:  # noqa: BLE001
                result["error"] = exc

        thread = threading.Thread(target=work)
        try:
            thread.start()
            self.assertTrue(_wait(lambda: bool(self._waiting(gov))), "下载应进入 storage 队列")
            self.assertEqual(self.calls, [], "排队时不得开始下载")
            gov.release(held)
            thread.join(3)
        finally:
            gov.release(held)
            thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", result)
        self.assertIn("已下载", result.get("out", ""))
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)


class ComponentAdmissionTest(BaseAdmissionTest):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "components"
        (self.tmp / "archives").mkdir()

    def _archive(self, name="demo.zip", payload=b"MZ tool"):
        path = self.tmp / "archives" / name
        files = {"bin/tool.exe": payload, "share/data.txt": b"data-" + payload[:8]}
        with zipfile.ZipFile(path, "w") as zf:
            for entry, data in files.items():
                info = zipfile.ZipInfo(entry)
                info.create_system = 3
                mode = 0o755 if entry.endswith(".exe") else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                zf.writestr(info, data)
        return path

    def _manager(self, archive, fetch=None):
        fetch_map = {}
        index = build_index({"1.0.0": archive}, fetch_map=fetch_map)
        return C.ComponentManager(
            root=self.root, index=index, tlh_version="0.4.0", platform="win32", arch="x64",
            fetch=fetch or StaticFetch(fetch_map), lock_timeout=5.0), fetch_map

    def test_component_install_disk_and_ram_denied_by_injected_probe(self):
        archive = self._archive()
        for kind, probe in (
            ("disk", _probe(disk_available=0)),
            ("ram", _probe(ram_available=0)),
        ):
            rr.reset()
            rr.OPERATION_TIMEOUT_MS = 60
            gov = self._governor(probe)
            mgr, fetch_map = self._manager(archive)
            fetch = StaticFetch(fetch_map)
            mgr._fetch = fetch
            with self.assertRaises(E.ResourceUnavailable) as ctx:
                mgr.install(ID, "1.0.0", WIN)
            self.assertEqual(ctx.exception.code, "resource_unavailable")
            self.assertIn("资源准入未通过", str(ctx.exception))
            self.assertEqual(fetch.calls, [], f"{kind} 不足时不得开始下载")
            self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
            self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)

    def test_component_install_holds_lease_and_releases(self):
        archive = self._archive()
        gov = self._governor()
        observed = {}

        class ObservingFetch(StaticFetch):
            def __call__(self, url, dest, *, max_bytes, cancel):
                snap = gov.snapshot()
                observed["storage"] = snap["pools"]["storage"]["used"]
                observed["admitted_disk"] = snap["resources"]["disk"]["admitted"]
                return super().__call__(url, dest, max_bytes=max_bytes, cancel=cancel)

        fetch_map = {}
        index = build_index({"1.0.0": archive}, fetch_map=fetch_map)
        fetch = ObservingFetch(fetch_map)
        mgr = C.ComponentManager(
            root=self.root, index=index, tlh_version="0.4.0", platform="win32", arch="x64",
            fetch=fetch, lock_timeout=5.0)
        result = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(result.installed)
        self.assertEqual(observed.get("storage"), 1, "安装下载阶段应持有 storage 租约")
        self.assertGreater(observed.get("admitted_disk", 0), 0)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["resources"]["disk"]["admitted"], 0)
        self.assertEqual(gov.snapshot()["resources"]["ram"]["admitted"], 0)

    def test_component_install_queues_until_storage_granted(self):
        archive = self._archive()
        gov = self._governor()
        rr.OPERATION_TIMEOUT_MS = 3000
        held = gov.acquire("storage", request_id="hold-component")
        mgr, _ = self._manager(archive)
        result = {}

        def work():
            try:
                result["result"] = mgr.install(ID, "1.0.0", WIN)
            except BaseException as exc:  # noqa: BLE001
                result["error"] = exc

        thread = threading.Thread(target=work)
        try:
            thread.start()
            self.assertTrue(_wait(lambda: bool(self._waiting(gov))), "安装应进入 storage 队列")
            gov.release(held)
            thread.join(3)
        finally:
            gov.release(held)
            thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", result)
        self.assertTrue(result["result"].installed)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)


class ToolBytesAndWaitTest(BaseAdmissionTest):
    def test_acquire_tool_optional_bytes_are_recorded_and_released(self):
        gov = self._governor(capacities={"read": 1})
        lease = rr.acquire_tool("read_file", call_id="bytes-1", disk_bytes=4096,
                                ram_bytes=1024, timeout_ms=1000)
        snap = gov.snapshot()
        self.assertEqual(snap["resources"]["disk"]["admitted"], 4096)
        self.assertEqual(snap["resources"]["ram"]["admitted"], 1024)
        rr.release(lease)
        self.assertEqual(gov.snapshot()["resources"]["disk"]["admitted"], 0)
        zero = rr.acquire_tool("read_file", call_id="bytes-0", timeout_ms=1000)
        self.assertEqual(zero.ram_bytes, 0)
        self.assertEqual(gov.snapshot()["resources"]["disk"]["admitted"], 0)
        rr.release(zero)

    def test_byte_queue_wait_is_added_to_executor_wait_ms(self):
        gov = self._governor(capacities={"read": 1, "storage": 1})
        held = gov.acquire("storage", request_id="hold-wait")
        view = make_view(tool_limits={"read_file": 10})
        executor = Executor(view, resource_governor=gov, context_archive_enabled=False,
                            runner=lambda payload: _byte_runner())
        outcome = {}

        def work():
            try:
                outcome["result"] = executor.run("read_file", {"path": "a.md"})
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc

        thread = threading.Thread(target=work)
        try:
            thread.start()
            self.assertTrue(_wait(lambda: any(
                item["request_id"] == "byte-wait" for item in gov.snapshot()["waiting"])))
            time.sleep(0.15)
            gov.release(held)
            thread.join(3)
        finally:
            gov.release(held)
            thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", outcome)
        self.assertTrue(outcome["result"].ok)
        self.assertGreaterEqual(executor.take_resource_wait_ms(), 50)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)


def _byte_runner():
    handle = rr.acquire_operation(
        "read_file", pool="storage", owner="download", request_id="byte-wait",
        timeout_ms=3000, disk_bytes=1)
    handle.release()
    return {"ok": True, "output": "ok"}


if __name__ == "__main__":
    unittest.main()
