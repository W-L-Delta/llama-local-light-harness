# -*- coding: utf-8 -*-
"""运行时本体安装测试：探测、固定哈希下载、隔离放置、取消清理与失败降级。"""
import hashlib
import io
import os
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import component_errors as E  # noqa: E402
from core import components as C  # noqa: E402
from core.component_runtime import validate_runtime_name  # noqa: E402

COMPONENT_ID = "mcp.demo"
VARIANT = "win-x64-cpu"
RUNTIME_URL = "https://example.invalid/node-v1.0.0-win-x64.tar.gz"
COMPONENT_URL = "https://example.invalid/mcp-demo-1.0.0.tgz"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_tgz(path: Path, entries: dict, modes: dict | None = None) -> bytes:
    modes = modes or {}
    with tarfile.open(path, "w:gz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = modes.get(name, 0o644)
            tf.addfile(info, io.BytesIO(data))
    return path.read_bytes()


class StaticFetch:
    def __init__(self, mapping):
        self.mapping = dict(mapping)
        self.calls = []

    def __call__(self, url, dest, *, max_bytes, cancel):
        self.calls.append(url)
        data = Path(self.mapping[url]).read_bytes()
        if len(data) > max_bytes:
            raise AssertionError("下载超过 max_bytes")
        Path(dest).write_bytes(data)
        return len(data)


def runtime_entry(version="1.0.0", sha=None, size=None, variant="win-x64"):
    return {
        "name": "node", "recommended": {"version": version, "variant": variant},
        "versions": [{"version": version, "variants": {variant: {
            "platform": "win32", "arch": "x64", "url": RUNTIME_URL,
            "size": size, "sha256": sha,
            "installType": "archive", "files": ["node.exe"], "entry": "node.exe",
            "command": ["{entry}"], "stripComponents": 1,
        }}}],
    }


def component_entry(version="1.0.0", runtime=(("node", ">=24"),), sha=None, size=None):
    body = {
        "platform": "win32", "arch": "x64", "backend": "node",
        "url": COMPONENT_URL, "size": size, "sha256": sha,
        "installType": "node-package",
        "entry": "node_modules/@demo/mcp/dist/index.js",
        "files": ["node_modules/@demo/mcp/dist/index.js",
                  "node_modules/@demo/mcp/package.json"],
        "command": ["node", "{entry}"], "stripComponents": 1,
        "installTo": "node_modules/@demo/mcp",
        "package": {"manager": "npm", "name": "@demo/mcp", "version": version,
                    **({"runtime": dict(runtime)} if runtime else {})},
        "postInstall": ["mcp-config"],
    }
    return {"id": COMPONENT_ID, "name": "Demo", "category": "mcp",
            "recommended": {"version": version, "variant": VARIANT},
            "versions": [{"version": version, "variants": {VARIANT: body}}]}


class RuntimeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-runtime-")
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "components"
        self.addCleanup(self._tmp.cleanup)
        self.runtime_archive = self.tmp / "node-runtime.tar.gz"
        self.runtime_bytes = make_tgz(
            self.runtime_archive,
            {"node-v1.0.0/node.exe": b"fake node runtime"},
            {"node-v1.0.0/node.exe": 0o755})
        self.component_archive = self.tmp / "mcp-demo.tgz"
        self.component_bytes = make_tgz(
            self.component_archive,
            {"package/dist/index.js": b"console.log('ok');",
             "package/package.json": b'{"name":"@demo/mcp","version":"1.0.0"}'})

    def runtime_index(self, runtime_kwargs=None, component_kwargs=None, include_component=True):
        runtime_spec = runtime_entry(sha=sha256(self.runtime_bytes),
                                     size=len(self.runtime_bytes),
                                     **(runtime_kwargs or {}))
        components = [component_entry(sha=sha256(self.component_bytes),
                                      size=len(self.component_bytes),
                                      **(component_kwargs or {}))]
        if not include_component:
            components = []
        return {"schemaVersion": 1, "components": components, "runtimes": [runtime_spec]}

    def manager(self, index, fetch_map, **over):
        fetch = over.pop("fetch", StaticFetch(fetch_map))
        kwargs = {"root": self.root, "index": index, "platform": "win32", "arch": "x64",
                  "fetch": fetch, "lock_timeout": 5.0,
                  "runtime_which": lambda name: "", "runtime_probe":
                  lambda name, path: "v24.21.0" if name == "node" else "3.14.5"}
        kwargs.update(over)
        return C.ComponentManager(**kwargs), fetch

    def test_install_runtime_isolated_reused_and_not_a_component(self):
        index = self.runtime_index(include_component=False)
        mgr, _ = self.manager(index, {RUNTIME_URL: self.runtime_archive})
        before = os.environ.get("PATH", "")
        first = mgr.install_runtime("node", "1.0.0", "win-x64")
        self.assertFalse(first["reused"])
        target = self.root / "runtimes" / "node" / "versions" / "1.0.0" / "win-x64"
        self.assertEqual(Path(first["path"]), target.resolve())
        self.assertEqual(Path(first["entry"]).read_bytes(), b"fake node runtime")
        state = mgr._read_runtime_state("node")
        self.assertEqual(state["active"]["version"], "1.0.0")
        self.assertEqual(state["active"]["sha256"], sha256(self.runtime_bytes))
        self.assertTrue(any(e.get("event") == "runtime-install" for e in mgr.store.read_audit()))
        self.assertEqual(mgr.snapshot()["components"], {})
        self.assertNotIn("runtimes", [p.name for p in mgr.store.component_dirs()])
        self.assertEqual(os.environ.get("PATH", ""), before)
        second = mgr.install_runtime("node", "1.0.0", "win-x64")
        self.assertTrue(second["reused"])
        self.assertTrue(second["alreadyActive"])
        status = {row["name"]: row for row in mgr.runtime_status()["runtimes"]}
        self.assertTrue(status["node"]["available"])
        self.assertTrue(status["node"]["indexed"])
        self.assertEqual(status["node"]["managed"]["version"], "1.0.0")
        self.assertFalse(mgr.runtime_status()["pathModified"])
        self.assertEqual(list((self.root / "runtimes" / "node").glob(".tmp-*")), [])
        self.assertEqual(list((self.root / "cache" / "parts").glob("*.part")), [])

    def test_host_and_managed_resolution_and_missing_runtime_failure(self):
        index = self.runtime_index(include_component=False)
        mgr, _ = self.manager(index, {RUNTIME_URL: self.runtime_archive},
                              runtime_which=lambda name: "C:/fake/node.exe"
                              if name == "node" else "")
        host = mgr.resolve_runtime("node", ">=24")
        self.assertEqual(host["source"], "host")
        self.assertEqual(host["version"], "24.21.0")
        with self.assertRaises(E.RuntimeUnavailable):
            mgr.resolve_runtime("node", ">=25")
        with self.assertRaises(E.RuntimeUnavailable):
            mgr.resolve_runtime("python", ">=3.10")
        with self.assertRaises(E.RuntimeUnavailable):
            mgr.install_runtime("python")
        self.assertEqual(mgr.snapshot()["components"], {})

    def test_ensure_runtime_acquires_when_host_missing(self):
        index = self.runtime_index(include_component=False)
        mgr, _ = self.manager(index, {RUNTIME_URL: self.runtime_archive})
        chosen = mgr.resolve_runtime("node", ">=1.0", acquire=True)
        self.assertEqual(chosen["source"], "managed")
        self.assertEqual(chosen["version"], "1.0.0")
        self.assertTrue((Path(chosen["entry"])).is_file())
        again = mgr.resolve_runtime("node", ">=1.0", acquire=True)
        self.assertEqual(again["source"], "managed")
        self.assertEqual(again["entry"], chosen["entry"])

    def test_runtime_install_checksum_failure_cleans_without_state(self):
        bad = self.runtime_index(include_component=False)
        bad["runtimes"][0]["versions"][0]["variants"]["win-x64"]["sha256"] = "0" * 64
        mgr, _ = self.manager(bad, {RUNTIME_URL: self.runtime_archive})
        with self.assertRaises(E.ChecksumMismatch):
            mgr.install_runtime("node", "1.0.0", "win-x64")
        self.assertFalse((self.root / "runtimes" / "node" / "versions" / "1.0.0").exists())
        self.assertEqual(mgr._read_runtime_state("node"), {})
        self.assertFalse((self.root / "cache" / "blobs" / ("0" * 64)).exists())
        self.assertEqual(list((self.root / "cache" / "parts").glob("*.part")), [])

    def test_runtime_install_cancel_and_target_conflict_leave_no_state(self):
        index = self.runtime_index(include_component=False)
        mgr, _ = self.manager(index, {RUNTIME_URL: self.runtime_archive})
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(E.InstallCancelled):
            mgr.install_runtime("node", "1.0.0", "win-x64", cancel=cancel)
        self.assertEqual(mgr._read_runtime_state("node"), {})
        target = self.root / "runtimes" / "node" / "versions" / "1.0.0" / "win-x64"
        target.mkdir(parents=True)
        (target / "stale.txt").write_text("stale", encoding="utf-8")
        with self.assertRaises(E.VersionConflict):
            mgr.install_runtime("node", "1.0.0", "win-x64")
        self.assertTrue((target / "stale.txt").is_file())
        self.assertEqual(mgr._read_runtime_state("node"), {})

    def test_runtime_name_validation_and_index_spec_errors(self):
        with self.assertRaises(E.ComponentSpecError):
            validate_runtime_name("../node")
        self.assertEqual(validate_runtime_name("Node"), "node")
        bad = self.runtime_index(include_component=False)
        bad["runtimes"][0]["versions"][0]["variants"]["win-x64"]["installType"] = "container"
        with self.assertRaises(E.ComponentSpecError):
            C.ComponentManager(root=self.root, index=bad, platform="win32", arch="x64",
                               runtime_which=lambda name: "")

    def test_component_install_runtime_auto_acquires_and_resolves_managed_node(self):
        index = self.runtime_index()
        mgr, fetch = self.manager(
            index, {RUNTIME_URL: self.runtime_archive, COMPONENT_URL: self.component_archive},
            runtime_auto=True)
        result = mgr.install(COMPONENT_ID, "1.0.0", VARIANT)
        self.assertTrue(result.installed)
        self.assertEqual(fetch.calls, [RUNTIME_URL, COMPONENT_URL])
        resolved = mgr.resolve(COMPONENT_ID)
        managed = mgr._managed_runtime("node")
        self.assertIsNotNone(managed)
        self.assertEqual(resolved.command[0], managed["entry"])
        self.assertEqual(resolved.command[1], result.entry)
        record = mgr.snapshot(COMPONENT_ID)["components"][COMPONENT_ID]["installed"][
            "1.0.0"][VARIANT]
        self.assertEqual(record["command"], ["node", "{entry}"])
        status = {row["name"]: row for row in mgr.runtime_status()["runtimes"]}
        self.assertEqual(status["node"]["managed"]["version"], "1.0.0")
        self.assertNotIn("runtime.node", mgr.snapshot()["components"])

    def test_component_install_degrades_when_runtime_acquisition_fails(self):
        index = self.runtime_index()
        index["runtimes"][0]["versions"][0]["variants"]["win-x64"]["sha256"] = "0" * 64
        mgr, fetch = self.manager(
            index, {RUNTIME_URL: self.runtime_archive, COMPONENT_URL: self.component_archive},
            runtime_auto=True)
        result = mgr.install(COMPONENT_ID, "1.0.0", VARIANT)
        self.assertTrue(result.installed)
        self.assertEqual(fetch.calls, [RUNTIME_URL, COMPONENT_URL])
        self.assertEqual(mgr.resolve(COMPONENT_ID).command[0], "node")
        warnings = [e for e in mgr.store.read_audit() if e.get("event") == "runtime-unavailable"]
        self.assertTrue(warnings)
        self.assertEqual(warnings[0]["code"], "checksum_mismatch")
        self.assertIsNone(mgr._managed_runtime("node"))
        self.assertTrue((Path(result.path) / "node_modules" / "@demo" / "mcp" / "package.json").is_file())

    def test_runtime_status_lists_default_names_without_host(self):
        mgr, _ = self.manager(self.runtime_index(include_component=False), {})
        status = mgr.runtime_status()
        rows = {row["name"]: row for row in status["runtimes"]}
        self.assertIn("node", rows)
        self.assertIn("python", rows)
        self.assertFalse(rows["node"]["host"])


if __name__ == "__main__":
    unittest.main()
