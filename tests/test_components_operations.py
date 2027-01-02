# -*- coding: utf-8 -*-
"""组件管理内核测试（二）：回滚、清理与缓存引用、link-only、并发锁、变体/requires、
未知来源/版本、陈旧临时清理、取消、固定标记。

全部使用 tmp 目录与本地 zip 字节流，不联网、不启动进程。
"""
import hashlib
import os
import shutil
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

from core import component_errors as E  # noqa: E402
from core import components as C  # noqa: E402

ID = "mcp.demo"
WIN = "win-x64-cpu"
LINUX = "linux-x64-cpu"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


class StaticFetch:
    def __init__(self, mapping):
        self.mapping = dict(mapping)
        self.calls = []

    def __call__(self, url, dest, *, max_bytes, cancel):
        self.calls.append(url)
        data = Path(self.mapping[url]).read_bytes()
        if len(data) > max_bytes:
            raise AssertionError("注入下载器收到超过 max_bytes 的数据")
        Path(dest).write_bytes(data)
        return len(data)


def build_index(version_archives, **opts):
    variant_name = opts.pop("variant_name", WIN)
    install_type = opts.pop("install_type", "archive")
    entry = opts.pop("entry", "bin/tool.exe")
    files = opts.pop("files", ("bin/tool.exe", "share/data.txt"))
    post_install = opts.pop("post_install", ())
    requires = opts.pop("requires", None)
    url_prefix = opts.pop("url_prefix", "https://example.invalid/")
    recommended = opts.pop("recommended", True)
    fetch_map = opts.pop("fetch_map", None)
    assert not opts, opts
    versions = []
    for version, archive in version_archives.items():
        data = Path(archive).read_bytes()
        url = f"{url_prefix}{version}/{Path(archive).name}"
        spec = {
            "url": url, "size": len(data), "sha256": sha256_bytes(data),
            "installType": install_type, "entry": entry, "files": list(files),
            "requires": dict(requires or {}), "postInstall": list(post_install),
            "command": ["{entry}"],
        }
        versions.append({"version": version, "variants": {variant_name: spec}})
        if fetch_map is not None:
            fetch_map[url] = Path(archive)
    component = {"id": ID, "name": "Demo", "category": "mcp", "versions": versions}
    if recommended:
        component["recommended"] = {"version": sorted(version_archives)[0],
                                    "variant": variant_name}
    return {"schemaVersion": 1, "components": [component]}


class ComponentCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-components-")
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "components"
        (self.tmp / "archives").mkdir()
        self.addCleanup(self._tmp.cleanup)

    def zip_archive(self, name, payload=b"MZ tool"):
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

    def build(self, versions, **opts):
        fetch_map = {}
        return build_index(versions, fetch_map=fetch_map, **opts), fetch_map

    def manager(self, index, fetch_map=None, **over):
        fetch = over.pop("fetch", StaticFetch(fetch_map or {}))
        kwargs = {"root": self.root, "index": index, "tlh_version": "0.4.0",
                  "platform": "win32", "arch": "x64", "fetch": fetch, "lock_timeout": 5.0}
        kwargs.update(over)
        return C.ComponentManager(**kwargs), fetch

    def assertCleanTemps(self):
        parts = self.root / "cache" / "parts"
        if parts.is_dir():
            self.assertEqual([p.name for p in parts.iterdir() if p.name.endswith(".part")], [])
        if self.root.is_dir():
            for entry in self.root.iterdir():
                if entry.is_dir() and entry.name not in ("cache", ".locks"):
                    self.assertEqual([p.name for p in entry.glob(".tmp-*")], [])


class OperationTests(ComponentCase):
    def test_rollback_toggle_health_and_missing_previous(self):
        archive1 = self.zip_archive("v1.zip", b"MZ v1")
        archive2 = self.zip_archive("v2.zip", b"MZ v2")
        index, fetch_map = self.build({"1.0.0": archive1, "2.0.0": archive2})
        calls = []
        mgr, _ = self.manager(index, fetch_map,
                              health_check=lambda ctx: calls.append(ctx.version) or True)
        mgr.install(ID, "1.0.0", WIN)
        with self.assertRaises(E.NoPreviousVersion):
            mgr.rollback(ID)
        mgr.install(ID, "2.0.0", WIN)
        first = mgr.rollback(ID)
        self.assertEqual((first.version, first.variant), ("1.0.0", WIN))
        self.assertEqual(first.command[0], str(
            (self.root / ID / "versions" / "1.0.0" / WIN / "bin" / "tool.exe").resolve()))
        self.assertEqual(first.previous.as_dict(), {"version": "2.0.0", "variant": WIN})
        self.assertEqual(mgr.resolve(ID).version, "1.0.0")
        state = mgr.snapshot(ID)["components"][ID]
        self.assertEqual(state["active"]["version"], "1.0.0")
        self.assertEqual(state["previous"]["version"], "2.0.0")
        self.assertTrue(any(e.get("event") == "rollback" for e in mgr.store.read_audit()))
        second = mgr.rollback(ID)
        self.assertEqual(second.version, "2.0.0")
        self.assertEqual(second.previous.version, "1.0.0")
        self.assertEqual(calls, ["1.0.0", "2.0.0"])
        before = mgr.snapshot(ID)["components"][ID]
        bad, _ = self.manager(index, fetch_map, health_check=lambda ctx: False)
        with self.assertRaises(E.RollbackError):
            bad.rollback(ID)
        after = mgr.snapshot(ID)["components"][ID]
        self.assertEqual(after["active"], before["active"])
        self.assertEqual(after["previous"], before["previous"])
        self.assertEqual(mgr.resolve(ID).version, "2.0.0")
        shutil.rmtree(self.root / ID / "versions" / "1.0.0" / WIN)
        with self.assertRaises(E.RollbackError):
            mgr.rollback(ID)
        self.assertEqual(mgr.resolve(ID).version, "2.0.0")
        self.assertEqual(mgr.snapshot(ID)["components"][ID]["previous"]["version"], "1.0.0")

    def test_cleanup_keeps_active_previous_and_referenced_blobs(self):
        archive1 = self.zip_archive("a.zip", b"MZ same")
        archive2 = self.tmp / "archives" / "a-copy.zip"
        archive2.write_bytes(archive1.read_bytes())
        archive3 = self.zip_archive("c.zip", b"MZ c")
        archive4 = self.zip_archive("d.zip", b"MZ d")
        index, fetch_map = self.build(
            {"1.0.0": archive1, "2.0.0": archive2, "3.0.0": archive3, "4.0.0": archive4})
        mgr, fetch = self.manager(index, fetch_map)
        sha_a = sha256_bytes(archive1.read_bytes())
        sha_c = sha256_bytes(archive3.read_bytes())
        sha_d = sha256_bytes(archive4.read_bytes())
        mgr.install(ID, "1.0.0", WIN)
        mgr.install(ID, "2.0.0", WIN)
        self.assertEqual(len(fetch.calls), 1)
        state = mgr.snapshot(ID)["components"][ID]
        self.assertEqual(state["active"]["version"], "2.0.0")
        self.assertEqual(state["previous"]["version"], "1.0.0")
        mgr.install(ID, "3.0.0", WIN)
        self.assertEqual(len(fetch.calls), 2)
        blobs = self.root / "cache" / "blobs"
        self.assertTrue((blobs / sha_a).is_file())
        self.assertTrue((blobs / sha_c).is_file())
        result = mgr.cleanup(ID)
        self.assertTrue(result["ok"])
        self.assertEqual([x["version"] for x in result["removedVersions"]], ["1.0.0"])
        names = {p.name for p in blobs.iterdir()}
        self.assertIn(sha_a, names)
        self.assertIn(sha_c, names)
        self.assertFalse((self.root / ID / "versions" / "1.0.0").exists())
        self.assertTrue((self.root / ID / "versions" / "2.0.0" / WIN).is_dir())
        self.assertTrue((self.root / ID / "versions" / "3.0.0" / WIN).is_dir())
        state = mgr.snapshot(ID)["components"][ID]
        self.assertNotIn("1.0.0", state["installed"])
        self.assertEqual(state["active"]["version"], "3.0.0")
        self.assertEqual(state["previous"]["version"], "2.0.0")
        mgr.install(ID, "4.0.0", WIN)
        self.assertEqual(len(fetch.calls), 3)
        result2 = mgr.cleanup(ID)
        names = {p.name for p in blobs.iterdir()}
        self.assertNotIn(sha_a, names)
        self.assertIn(sha_c, names)
        self.assertIn(sha_d, names)
        self.assertEqual([x["version"] for x in result2["removedVersions"]], ["2.0.0"])
        self.assertGreater(result2["freedBytes"], 0)
        self.assertFalse((self.root / ID / "versions" / "2.0.0").exists())
        kept = {x["version"] for x in result2["kept"] if x["component"] == ID}
        self.assertEqual(kept, {"3.0.0", "4.0.0"})
        result3 = mgr.cleanup(ID)
        self.assertEqual(result3["removedVersions"], [])
        self.assertEqual(result3["removedBlobs"], [])

    def test_link_only_binding_cleanup_and_uninstall_keep_target(self):
        external = self.tmp / "external"
        external.mkdir()
        tool = external / "tool.exe"
        tool.write_bytes(b"MZ external")
        tool.chmod(0o755)
        link_index = {"schemaVersion": 1, "components": [{
            "id": ID, "versions": [{"version": "1.0.0", "variants": {
                "win-x64-cpu": {"installType": "link-only", "entry": "tool.exe",
                                "files": ["tool.exe"]}}}]}]}
        mgr, _ = self.manager(link_index, fetch_map={})
        result = mgr.link(ID, "1.0.0", WIN, external)
        self.assertEqual(result.install_type, "link-only")
        self.assertFalse(result.verified)
        self.assertFalse(result.installed)
        self.assertEqual(Path(result.path), external.resolve())
        self.assertEqual(Path(result.entry), tool.resolve())
        self.assertEqual(mgr.resolve(ID).command, (str(tool.resolve()),))
        self.assertFalse((self.root / ID / "versions").exists())
        record = mgr.snapshot(ID)["components"][ID]["installed"]["1.0.0"][WIN]
        self.assertEqual(record["installType"], "link-only")
        self.assertEqual(record["linkPath"], str(external.resolve()))
        self.assertEqual(record["blobSha"], "")
        self.assertFalse(record["verified"])
        cleaned = mgr.cleanup(ID)
        self.assertEqual(cleaned["removedVersions"], [])
        self.assertTrue(tool.exists())
        again = mgr.link(ID, "1.0.0", WIN, external)
        self.assertTrue(again.already_active)
        removed = mgr.uninstall(ID)
        self.assertTrue(removed["ok"])
        self.assertEqual(removed["unbound"], [str(external.resolve())])
        self.assertTrue(tool.exists())
        self.assertTrue(external.exists())
        with self.assertRaises(E.ComponentNotInstalled):
            mgr.resolve(ID)
        single = self.tmp / "single-tool.exe"
        single.write_bytes(b"MZ single")
        single.chmod(0o755)
        single_sha = sha256_bytes(single.read_bytes())
        file_index = {"schemaVersion": 1, "components": [{
            "id": ID, "versions": [{"version": "1.0.0", "variants": {
                "win-x64-cpu": {"installType": "link-only", "sha256": single_sha,
                                "entry": "single-tool.exe"}}}]}]}
        file_mgr, _ = self.manager(file_index, fetch_map={},
                                   root=self.tmp / "file-link-root")
        file_result = file_mgr.link(ID, "1.0.0", WIN, single)
        self.assertTrue(file_result.verified)
        self.assertEqual(file_mgr.resolve(ID).command, (str(single.resolve()),))
        with self.assertRaises(E.ChecksumMismatch):
            file_mgr.link(ID, "1.0.0", WIN, single, sha256="0" * 64)
        file_mgr.uninstall(ID)
        self.assertTrue(single.exists())
        archive = self.zip_archive("v1.zip", b"MZ v1")
        archive_index, archive_map = self.build({"1.0.0": archive})
        archive_mgr, _ = self.manager(archive_index, archive_map)
        with self.assertRaises(E.UnsupportedInstallType):
            archive_mgr.link(ID, "1.0.0", WIN, single)
        with self.assertRaises(E.LinkError):
            mgr.install(ID, "1.0.0", WIN)
        self.assertEqual(mgr.snapshot()["components"], {})

    def test_same_component_concurrent_install_is_serialized(self):
        archive = self.zip_archive("v1.zip", b"MZ v1")
        index, fetch_map = self.build({"1.0.0": archive})
        mgr, fetch = self.manager(index, fetch_map)
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker():
            barrier.wait(timeout=5)
            try:
                results.append(mgr.install(ID, "1.0.0", WIN))
            except Exception as exc:  # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(fetch.calls, ["https://example.invalid/1.0.0/v1.zip"])
        self.assertEqual(sum(1 for r in results if r.already_active), 1)
        self.assertEqual(sum(1 for r in results if r.installed), 1)
        self.assertEqual(len(list((self.root / ID / "versions").iterdir())), 1)
        self.assertEqual(mgr.snapshot(ID)["components"][ID]["active"]["version"], "1.0.0")
        self.assertCleanTemps()
        busy = C.ComponentManager(
            root=self.root, index=index, tlh_version="0.4.0", platform="win32",
            arch="x64", fetch=fetch, lock_timeout=0.05)
        with mgr.store.component_lock(ID, 1.0):
            with self.assertRaises(E.ComponentBusy):
                busy.install(ID, "1.0.0", WIN)
        self.assertEqual(mgr.resolve(ID).version, "1.0.0")

    def test_mirror_fallback_records_used_source(self):
        archive = self.zip_archive("v1.zip", b"MZ v1")
        index, fetch_map = self.build({"1.0.0": archive})
        spec = index["components"][0]["versions"][0]["variants"][WIN]
        primary = spec["url"]
        mirror = "https://mirror.invalid/v1.zip"
        spec["mirrors"] = [mirror]
        fetch_map[mirror] = archive
        del fetch_map[primary]
        fallback = StaticFetch(fetch_map)

        def fetch(url, dest, *, max_bytes, cancel):
            if url == primary:
                raise OSError("primary unreachable")
            return fallback(url, dest, max_bytes=max_bytes, cancel=cancel)

        mgr, _ = self.manager(index, fetch_map, fetch=fetch)
        result = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(result.installed)
        self.assertEqual(result.source["url"], mirror)
        record = mgr.snapshot(ID)["components"][ID]["installed"]["1.0.0"][WIN]
        self.assertEqual(record["source"]["url"], mirror)
        self.assertEqual(fallback.calls, [mirror])
        self.assertTrue((self.root / "cache" / "blobs" / sha256_bytes(
            archive.read_bytes())).is_file())

    def test_mirror_fallback_after_checksum_mismatch(self):
        archive = self.zip_archive("v1.zip", b"MZ v1")
        bad = self.zip_archive("bad.zip", b"MZ bad")
        index, fetch_map = self.build({"1.0.0": archive})
        spec = index["components"][0]["versions"][0]["variants"][WIN]
        primary = spec["url"]
        mirror = "https://mirror.invalid/v1.zip"
        spec["mirrors"] = [mirror]
        fetch_map[primary] = bad
        fetch_map[mirror] = archive
        mgr, fetch = self.manager(index, fetch_map)
        result = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(result.installed)
        self.assertEqual(result.source["url"], mirror)
        self.assertEqual(fetch.calls, [primary, mirror])
        self.assertCleanTemps()

    def test_mirror_order_env_reorders_fallback_with_official_first(self):
        archive = self.zip_archive("v1.zip", b"MZ v1")
        index, fetch_map = self.build({"1.0.0": archive})
        spec = index["components"][0]["versions"][0]["variants"][WIN]
        primary = spec["url"]
        m1 = "https://gh-proxy.com/v1.zip"
        m2 = "https://gh-proxy.org/v1.zip"
        spec["mirrors"] = [m1, m2]
        for url in (primary, m1, m2):
            fetch_map[url] = archive
        calls = []

        def fetch(url, dest, *, max_bytes, cancel):
            calls.append(url)
            if url in (primary, m2):
                raise OSError("source unreachable")
            Path(dest).write_bytes(archive.read_bytes())
            return archive.stat().st_size

        with mock.patch.dict(os.environ, {"TLH_COMPONENTS_MIRROR_ORDER":
                                          "gh-proxy.org,gh-proxy.com"}):
            mgr, _ = self.manager(index, fetch_map, fetch=fetch)
            result = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(result.installed)
        self.assertEqual(calls, [primary, m2, m1])
        self.assertEqual(result.source["url"], m1)
        self.assertCleanTemps()

    def test_mirror_order_config_is_used_and_checksum_still_enforced(self):
        import config as panel_config

        archive = self.zip_archive("v1.zip", b"MZ v1")
        bad = self.zip_archive("bad.zip", b"MZ bad")
        index, fetch_map = self.build({"1.0.0": archive})
        spec = index["components"][0]["versions"][0]["variants"][WIN]
        primary = spec["url"]
        m1 = "https://gh-proxy.com/v1.zip"
        m2 = "https://gh-proxy.org/v1.zip"
        spec["mirrors"] = [m1, m2]
        fetch_map[primary] = bad
        fetch_map[m2] = bad
        fetch_map[m1] = archive
        old = panel_config.CONF
        panel_config.CONF = self.tmp / "llama.conf.ini"
        self.addCleanup(setattr, panel_config, "CONF", old)
        panel_config.CONF.write_text(
            "[components]\nmirror_order = gh-proxy.org, gh-proxy.com\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"TLH_COMPONENTS_MIRROR_ORDER": ""}):
            mgr, fetch = self.manager(index, fetch_map)
            result = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(result.installed)
        self.assertEqual(fetch.calls, [primary, m2, m1])
        self.assertEqual(result.source["url"], m1)
        self.assertCleanTemps()

    def test_variant_mismatch_and_requires(self):
        archive = self.zip_archive("v1.zip", b"MZ v1")
        linux_index, linux_map = self.build({"1.0.0": archive}, variant_name=LINUX)
        mgr, fetch = self.manager(linux_index, linux_map)
        with self.assertRaises(E.VariantMismatch):
            mgr.install(ID, "1.0.0", LINUX)
        self.assertEqual(fetch.calls, [])
        self.assertEqual(mgr.snapshot()["components"], {})
        win_index, win_map = self.build({"1.0.0": archive})
        win_mgr, _ = self.manager(win_index, win_map)
        win_mgr.install(ID, "1.0.0", WIN)
        other = C.ComponentManager(root=self.root, index=None, tlh_version="0.4.0",
                                   platform="linux", arch="x64")
        with self.assertRaises(E.VariantMismatch):
            other.resolve(ID)
        req_index, req_map = self.build({"1.0.0": archive}, requires={"tlh": ">=0.5.0"})
        low, low_fetch = self.manager(req_index, req_map, root=self.tmp / "req-root")
        with self.assertRaises(E.RequirementNotMet):
            low.install(ID, "1.0.0", WIN)
        self.assertEqual(low_fetch.calls, [])
        high, _ = self.manager(req_index, req_map, root=self.tmp / "req-root",
                               tlh_version="0.5.0")
        self.assertTrue(high.install(ID, "1.0.0", WIN).installed)
        hw_index, hw_map = self.build({"1.0.0": archive}, requires={"hardware": ["cuda>=12"]})
        no_cuda, no_fetch = self.manager(hw_index, hw_map, root=self.tmp / "hw-root",
                                         hardware={"cuda": "11.8"})
        with self.assertRaises(E.RequirementNotMet):
            no_cuda.install(ID, "1.0.0", WIN)
        self.assertEqual(no_fetch.calls, [])
        ok_cuda, ok_fetch = self.manager(hw_index, hw_map, root=self.tmp / "hw-root",
                                         hardware={"cuda": "12.4"})
        self.assertTrue(ok_cuda.install(ID, "1.0.0", WIN).installed)
        self.assertEqual(len(ok_fetch.calls), 1)
        no_hw = C.ComponentManager(root=self.tmp / "hw-root", index=None,
                                   tlh_version="0.4.0", platform="win32", arch="x64")
        with self.assertRaises(E.RequirementNotMet):
            no_hw.resolve(ID)
        with self.assertRaises(E.RequirementNotMet):
            self.manager(hw_index, hw_map, root=self.tmp / "hw-root",
                         hardware={"cuda": "11.8"})[0].install(ID, "1.0.0", WIN)

    def test_unknown_source_version_and_no_silent_switch(self):
        archive1 = self.zip_archive("v1.zip", b"MZ v1")
        archive2 = self.zip_archive("v2.zip", b"MZ v2")
        index, fetch_map = self.build({"1.0.0": archive1, "2.0.0": archive2})
        mgr, fetch = self.manager(index, fetch_map)
        with self.assertRaises(E.UnknownComponent):
            mgr.install("mcp.nope", "1.0.0", WIN)
        with self.assertRaises(E.UnknownVersion):
            mgr.install(ID, "9.9.9", WIN)
        with self.assertRaises(E.UnknownVariant):
            mgr.install(ID, "1.0.0", "win-x64-vulkan")
        self.assertEqual(fetch.calls, [])
        self.assertEqual(mgr.snapshot()["components"], {})
        mgr.install(ID, "1.0.0", WIN)
        bad_index, bad_map = self.build({"3.0.0": archive2},
                                        url_prefix="ftp://example.invalid/")
        bad, bad_fetch = self.manager(bad_index, bad_map)
        with self.assertRaises(E.SourceError):
            bad.install(ID, "3.0.0", WIN)
        self.assertEqual(bad_fetch.calls, [])
        self.assertEqual(bad.resolve(ID).version, "1.0.0")
        self.assertEqual(bad.snapshot(ID)["components"][ID]["active"]["version"], "1.0.0")
        self.assertCleanTemps()
        no_rec, _ = self.build({"1.0.0": archive1, "2.0.0": archive2}, recommended=False)
        mgr2, _ = self.manager(no_rec, root=self.tmp / "norec-root")
        with self.assertRaises(E.UnknownVersion):
            mgr2.install(ID, None, WIN)

    def test_cleanup_stale_and_cancel(self):
        archive1 = self.zip_archive("v1.zip", b"MZ v1")
        archive2 = self.zip_archive("v2.zip", b"MZ v2")
        index, fetch_map = self.build({"1.0.0": archive1, "2.0.0": archive2})
        mgr, fetch = self.manager(index, fetch_map)
        mgr.install(ID, "1.0.0", WIN)
        stale_dir = self.root / ID / ".tmp-dead"
        stale_dir.mkdir()
        (stale_dir / "junk").write_bytes(b"x")
        parts_dir = self.root / "cache" / "parts"
        parts_dir.mkdir(parents=True, exist_ok=True)
        (parts_dir / "dead.part").write_bytes(b"x")
        blobs_dir = self.root / "cache" / "blobs"
        (blobs_dir / "tmp-dead.tmp").write_bytes(b"y")
        state_tmp = self.root / ".state.json.dead.tmp"
        state_tmp.write_text("x", encoding="utf-8")
        past = time.time() - 10
        for path in (stale_dir, stale_dir / "junk", parts_dir / "dead.part",
                     blobs_dir / "tmp-dead.tmp", state_tmp):
            os.utime(path, (past, past))
        cleaned = mgr.cleanup_stale(older_than_seconds=0)
        self.assertTrue(cleaned["ok"])
        self.assertFalse(stale_dir.exists())
        self.assertFalse((parts_dir / "dead.part").exists())
        self.assertFalse((blobs_dir / "tmp-dead.tmp").exists())
        self.assertFalse(state_tmp.exists())
        self.assertTrue((self.root / ID / "versions" / "1.0.0" / WIN).is_dir())
        self.assertEqual(mgr.resolve(ID).version, "1.0.0")
        event = threading.Event()
        event.set()
        with self.assertRaises(E.InstallCancelled):
            mgr.install(ID, "2.0.0", WIN, cancel=event)
        self.assertEqual(fetch.calls, ["https://example.invalid/1.0.0/v1.zip"])
        self.assertEqual(mgr.snapshot(ID)["components"][ID]["active"]["version"], "1.0.0")
        data = archive2.read_bytes()
        event2 = threading.Event()

        class CancelResponse:
            headers = {"Content-Length": str(len(data))}

            def __init__(self):
                self.sent = False

            def read(self, size=-1):
                if self.sent:
                    return b""
                self.sent = True
                event2.set()
                return data[:8]

            def close(self):
                pass

        class CancelOpener:
            def open(self, request, timeout=None):
                return CancelResponse()

        op_mgr, _ = self.manager(index, fetch_map, opener=CancelOpener(), fetch=None)
        with self.assertRaises(E.InstallCancelled):
            op_mgr.install(ID, "2.0.0", WIN, cancel=event2)
        self.assertEqual(mgr.snapshot(ID)["components"][ID]["active"]["version"], "1.0.0")
        self.assertFalse((self.root / ID / "versions" / "2.0.0").exists())
        self.assertFalse((self.root / "cache" / "blobs" / sha256_bytes(data)).exists())
        failed = [e for e in mgr.store.read_audit() if e.get("event") == "install-failed"]
        self.assertEqual(failed[-1].get("code"), "install_cancelled")
        self.assertCleanTemps()

    def test_pinned_blocks_cleanup_and_uninstall(self):
        archive1 = self.zip_archive("v1.zip", b"MZ v1")
        archive2 = self.zip_archive("v2.zip", b"MZ v2")
        index, fetch_map = self.build({"1.0.0": archive1, "2.0.0": archive2})
        mgr, _ = self.manager(index, fetch_map)
        mgr.install(ID, "1.0.0", WIN)
        mgr.install(ID, "2.0.0", WIN)
        self.assertTrue(mgr.set_pinned(ID, True)["pinned"])
        self.assertTrue(mgr.snapshot(ID)["components"][ID]["pinned"])
        cleaned = mgr.cleanup(ID)
        self.assertEqual(cleaned["removedVersions"], [])
        self.assertEqual(cleaned["skipped"][0]["reason"], "pinned")
        self.assertTrue((self.root / ID / "versions" / "1.0.0" / WIN).is_dir())
        with self.assertRaises(E.PinnedError):
            mgr.uninstall(ID)
        self.assertTrue(mgr.snapshot(ID)["components"][ID]["pinned"])
        mgr.set_pinned(ID, False)
        blobs_before = sorted(p.name for p in (self.root / "cache" / "blobs").iterdir())
        removed = mgr.uninstall(ID)
        self.assertTrue(removed["ok"])
        self.assertFalse((self.root / ID).exists())
        self.assertEqual(sorted(p.name for p in (self.root / "cache" / "blobs").iterdir()),
                         blobs_before)
        with self.assertRaises(E.ComponentNotInstalled):
            mgr.resolve(ID)


if __name__ == "__main__":
    unittest.main()
