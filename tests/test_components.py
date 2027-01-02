# -*- coding: utf-8 -*-
"""组件管理内核测试（一）：安装、校验、解压拒绝、幂等、原子切换、postInstall 回滚、安装类型边界。

全部使用 tmp 目录与本地 zip/tar 字节流，不联网、不启动进程。
"""
import hashlib
import io
import os
import stat
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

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
    command = opts.pop("command", ("{entry}",))
    requires = opts.pop("requires", None)
    post_install = opts.pop("post_install", ())
    sha_override = opts.pop("sha_override", None)
    size_override = opts.pop("size_override", None)
    mirrors = opts.pop("mirrors", ())
    url_prefix = opts.pop("url_prefix", "https://example.invalid/")
    recommended = opts.pop("recommended", True)
    fetch_map = opts.pop("fetch_map", None)
    component_id = opts.pop("id", ID)
    assert not opts, opts
    versions = []
    for version, archive in version_archives.items():
        data = Path(archive).read_bytes()
        url = f"{url_prefix}{version}/{Path(archive).name}"
        spec = {
            "url": url, "size": len(data) if size_override is None else size_override,
            "sha256": sha256_bytes(data) if sha_override is None else sha_override,
            "installType": install_type, "entry": entry, "files": list(files),
            "requires": dict(requires or {}), "postInstall": list(post_install),
            "mirrors": list(mirrors), "command": list(command),
        }
        versions.append({"version": version, "variants": {variant_name: spec}})
        if fetch_map is not None:
            fetch_map[url] = Path(archive)
    component = {"id": component_id, "name": "Demo", "category": "mcp", "versions": versions}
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

    def zip_archive(self, name, payload=b"MZ tool", extra=None):
        files = {"bin/tool.exe": payload, "share/data.txt": b"data-" + payload[:8]}
        if extra:
            files.update(extra)
        return self.custom_zip(name, files)

    def custom_zip(self, name, entries, symlinks=None):
        path = self.tmp / "archives" / name
        with zipfile.ZipFile(path, "w") as zf:
            for entry, data in entries.items():
                info = zipfile.ZipInfo(entry)
                info.create_system = 3
                mode = 0o755 if entry.endswith(".exe") else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                zf.writestr(info, data)
            for entry, target in (symlinks or {}).items():
                info = zipfile.ZipInfo(entry)
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, target)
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


class InstallFlowTests(ComponentCase):
    def test_install_resolve_state_layout(self):
        archive = self.zip_archive("v1.zip", b"MZ v1")
        index, fetch_map = self.build({"1.0.0": archive})
        mgr, fetch = self.manager(index, fetch_map)
        result = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(result.installed)
        self.assertTrue(result.switched)
        self.assertTrue(result.verified)
        self.assertFalse(result.reused)
        version_dir = (self.root / ID / "versions" / "1.0.0" / WIN).resolve()
        self.assertEqual(Path(result.path), version_dir)
        self.assertEqual(Path(result.entry), version_dir / "bin" / "tool.exe")
        with self.subTest("resolve"):
            resolved = mgr.resolve(ID)
            self.assertEqual(resolved.path, version_dir)
            self.assertEqual(resolved.entry, version_dir / "bin" / "tool.exe")
            self.assertEqual(resolved.command, (str(version_dir / "bin" / "tool.exe"),))
            self.assertEqual(resolved.version, "1.0.0")
            self.assertEqual(resolved.variant, WIN)
            self.assertEqual(resolved.install_type, "archive")
            standalone = C.resolve(ID, root=self.root, tlh_version="0.4.0",
                                   platform="win32", arch="x64")
            self.assertEqual(standalone.command, resolved.command)
        state = mgr.snapshot(ID)
        self.assertEqual(state["schemaVersion"], 1)
        comp = state["components"][ID]
        for key in ("installed", "active", "previous", "variant", "verified", "pinned", "source"):
            self.assertIn(key, comp)
        self.assertEqual(comp["active"], {"version": "1.0.0", "variant": WIN})
        self.assertIsNone(comp["previous"])
        self.assertEqual(comp["variant"], WIN)
        self.assertTrue(comp["verified"])
        self.assertFalse(comp["pinned"])
        self.assertEqual(comp["source"]["sha256"], sha256_bytes(archive.read_bytes()))
        record = comp["installed"]["1.0.0"][WIN]
        self.assertEqual(record["installType"], "archive")
        self.assertEqual(record["sha256"], sha256_bytes(archive.read_bytes()))
        self.assertEqual(record["size"], archive.stat().st_size)
        blob = self.root / "cache" / "blobs" / sha256_bytes(archive.read_bytes())
        self.assertTrue(blob.is_file())
        self.assertEqual(fetch.calls, ["https://example.invalid/1.0.0/v1.zip"])
        self.assertTrue((self.root / "state.json").is_file())
        self.assertTrue(any(e.get("event") == "install" for e in mgr.store.read_audit()))
        self.assertCleanTemps()

    def test_checksum_and_size_mismatch_keep_old_active(self):
        archive1 = self.zip_archive("v1.zip", b"MZ v1")
        archive2 = self.zip_archive("v2.zip", b"MZ v2")
        index, fetch_map = self.build({"1.0.0": archive1})
        mgr, _ = self.manager(index, fetch_map)
        mgr.install(ID, "1.0.0", WIN)
        bad_sha, bad_map = self.build({"3.0.0": archive2}, sha_override="0" * 64)
        bad_mgr, bad_fetch = self.manager(bad_sha, bad_map)
        with self.assertRaises(E.ChecksumMismatch) as ctx:
            bad_mgr.install(ID, "3.0.0", WIN)
        self.assertEqual(ctx.exception.code, "checksum_mismatch")
        self.assertEqual(len(bad_fetch.calls), 1)
        self.assertFalse((self.root / ID / "versions" / "3.0.0").exists())
        self.assertFalse((self.root / "cache" / "blobs" / ("0" * 64)).exists())
        self.assertEqual(bad_mgr.resolve(ID).version, "1.0.0")
        self.assertEqual(bad_mgr.snapshot(ID)["components"][ID]["active"]["version"], "1.0.0")
        bad_size, size_map = self.build({"4.0.0": archive2},
                                        size_override=archive2.stat().st_size + 1)
        size_mgr, _ = self.manager(bad_size, size_map)
        with self.assertRaises(E.SizeMismatch) as ctx:
            size_mgr.install(ID, "4.0.0", WIN)
        self.assertEqual(ctx.exception.code, "size_mismatch")
        self.assertFalse((self.root / ID / "versions" / "4.0.0").exists())
        self.assertFalse((self.root / "cache" / "blobs" / sha256_bytes(archive2.read_bytes())).exists())
        self.assertEqual(mgr.resolve(ID).version, "1.0.0")
        self.assertEqual(mgr.snapshot(ID)["components"][ID]["previous"], None)
        codes = [e.get("code") for e in mgr.store.read_audit() if e.get("event") == "install-failed"]
        self.assertIn("checksum_mismatch", codes)
        self.assertIn("size_mismatch", codes)
        self.assertCleanTemps()

    def test_zip_slip_and_symlink_rejected(self):
        slip = self.custom_zip("slip.zip", {
            "../evil.txt": b"evil", "bin/tool.exe": b"MZ", "share/data.txt": b"data"})
        index, fetch_map = self.build({"1.0.0": slip})
        mgr, _ = self.manager(index, fetch_map)
        with self.assertRaises(E.UnsafeArchive):
            mgr.install(ID, "1.0.0", WIN)
        for candidate in (self.tmp / "evil.txt", self.root / "evil.txt",
                          self.root / ID / "evil.txt"):
            self.assertFalse(candidate.exists(), str(candidate))
        self.assertFalse((self.root / ID / "versions").exists())
        self.assertEqual(mgr.snapshot()["components"], {})
        blobs = self.root / "cache" / "blobs"
        self.assertEqual(list(blobs.iterdir()) if blobs.is_dir() else [], [])
        self.assertCleanTemps()
        link_zip = self.custom_zip(
            "link.zip", {"bin/tool.exe": b"MZ", "share/data.txt": b"data"},
            symlinks={"bin/escape.exe": "../../outside"})
        index2, map2 = self.build({"1.0.0": link_zip})
        mgr2, _ = self.manager(index2, map2)
        with self.assertRaises(E.UnsafeArchive):
            mgr2.install(ID, "1.0.0", WIN)
        versions = self.root / ID / "versions"
        self.assertEqual([p for p in versions.rglob("escape.exe")] if versions.is_dir() else [], [])
        self.assertEqual(mgr2.snapshot()["components"], {})
        self.assertCleanTemps()

    def test_missing_required_file_rejected_and_cleaned(self):
        archive = self.custom_zip("incomplete.zip", {"bin/tool.exe": b"MZ"})
        index, fetch_map = self.build({"1.0.0": archive})
        mgr, _ = self.manager(index, fetch_map)
        with self.assertRaises(E.InstallVerificationError):
            mgr.install(ID, "1.0.0", WIN)
        self.assertEqual(mgr.snapshot()["components"], {})
        self.assertFalse((self.root / ID / "versions").exists())
        blobs = self.root / "cache" / "blobs"
        self.assertEqual(list(blobs.iterdir()) if blobs.is_dir() else [], [])
        self.assertCleanTemps()

    def test_duplicate_install_idempotent_and_atomic_switch(self):
        archive1 = self.zip_archive("v1.zip", b"MZ v1")
        archive2 = self.zip_archive("v2.zip", b"MZ v2")
        index, fetch_map = self.build({"1.0.0": archive1, "2.0.0": archive2},
                                      post_install=["config"])
        seen = []

        def callback(ctx):
            if ctx.version == "2.0.0":
                seen.append(mgr.resolve(ID).version)

        mgr, fetch = self.manager(index, fetch_map, post_install={"config": callback})
        first = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(first.installed)
        again = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(again.already_active)
        self.assertFalse(again.installed)
        self.assertTrue(again.reused)
        self.assertFalse(again.switched)
        self.assertEqual(fetch.calls, ["https://example.invalid/1.0.0/v1.zip"])
        state = mgr.snapshot(ID)["components"][ID]
        self.assertEqual(state["active"], {"version": "1.0.0", "variant": WIN})
        self.assertIsNone(state["previous"])
        self.assertEqual(seen, [])
        second = mgr.install(ID, "2.0.0", WIN)
        self.assertTrue(second.switched)
        self.assertTrue(second.installed)
        self.assertEqual(seen, ["1.0.0"])
        self.assertEqual(second.previous.as_dict(), {"version": "1.0.0", "variant": WIN})
        state = mgr.snapshot(ID)["components"][ID]
        self.assertEqual(state["active"], {"version": "2.0.0", "variant": WIN})
        self.assertEqual(state["previous"], {"version": "1.0.0", "variant": WIN})
        versions = sorted(p.name for p in (self.root / ID / "versions").iterdir())
        self.assertEqual(versions, ["1.0.0", "2.0.0"])
        self.assertEqual(len(fetch.calls), 2)
        self.assertEqual(mgr.resolve(ID).version, "2.0.0")
        self.assertCleanTemps()

    def test_post_install_failure_rolls_back_new_version(self):
        archive1 = self.zip_archive("v1.zip", b"MZ v1")
        archive2 = self.zip_archive("v2.zip", b"MZ v2")
        archive3 = self.zip_archive("v3.zip", b"MZ v3")
        index, fetch_map = self.build({"1.0.0": archive1, "2.0.0": archive2},
                                      post_install=["config"])
        mgr, fetch = self.manager(index, fetch_map,
                                  post_install={"config": lambda ctx: None})
        mgr.install(ID, "1.0.0", WIN)

        def boom(ctx):
            raise RuntimeError("配置写入失败")

        with self.assertRaises(E.PostInstallError) as ctx:
            mgr.install(ID, "2.0.0", WIN, post_install={"config": boom})
        self.assertEqual(ctx.exception.code, "post_install_failed")
        self.assertIn("config", ctx.exception.details.get("step", ""))
        state = mgr.snapshot(ID)["components"][ID]
        self.assertEqual(state["active"], {"version": "1.0.0", "variant": WIN})
        self.assertIsNone(state["previous"])
        self.assertNotIn("2.0.0", state["installed"])
        self.assertFalse((self.root / ID / "versions" / "2.0.0").exists())
        self.assertFalse((self.root / "cache" / "blobs" / sha256_bytes(archive2.read_bytes())).exists())
        self.assertEqual(mgr.resolve(ID).version, "1.0.0")
        self.assertCleanTemps()
        no_cb_index, no_cb_map = self.build({"3.0.0": archive3}, post_install=["missing"])
        no_cb_mgr, _ = self.manager(no_cb_index, no_cb_map)
        with self.assertRaises(E.PostInstallError):
            no_cb_mgr.install(ID, "3.0.0", WIN)
        self.assertEqual(no_cb_mgr.resolve(ID).version, "1.0.0")
        self.assertFalse((self.root / ID / "versions" / "3.0.0").exists())
        retry = mgr.install(ID, "2.0.0", WIN)
        self.assertTrue(retry.switched)
        self.assertEqual(mgr.resolve(ID).version, "2.0.0")
        self.assertEqual(mgr.snapshot(ID)["components"][ID]["previous"]["version"], "1.0.0")
        failed = [e for e in mgr.store.read_audit() if e.get("event") == "install-failed"]
        self.assertEqual(failed[-1].get("code"), "post_install_failed")
        self.assertCleanTemps()

    def test_single_binary_node_package_and_container_boundaries(self):
        binary = self.tmp / "tool.bin"
        binary.write_bytes(b"MZ single binary")
        index, fetch_map = self.build({"1.0.0": binary}, install_type="single-binary",
                                      files=("bin/tool.exe",), entry="bin/tool.exe")
        mgr, _ = self.manager(index, fetch_map, root=self.tmp / "single-root")
        result = mgr.install(ID, "1.0.0", WIN)
        self.assertEqual(result.install_type, "single-binary")
        self.assertEqual((Path(result.path) / "bin" / "tool.exe").read_bytes(), b"MZ single binary")
        self.assertEqual(mgr.resolve(ID).command[0], result.entry)
        if os.name != "nt":
            self.assertTrue(os.stat(result.entry).st_mode & stat.S_IXUSR)
        tgz = self.tmp / "node-package.tgz"
        with tarfile.open(tgz, "w:gz") as tf:
            for name, data in (("package/index.js", b"console.log('ok');"),
                               ("package/package.json", b"{}")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
        node_index, node_map = self.build({"1.0.0": tgz}, install_type="node-package",
                                          entry="index.js", files=("index.js", "package.json"),
                                          command=("node", "{entry}"))
        node_mgr, _ = self.manager(node_index, node_map, root=self.tmp / "node-root")
        node_result = node_mgr.install(ID, "1.0.0", WIN)
        self.assertEqual(node_result.install_type, "node-package")
        self.assertTrue((Path(node_result.path) / "index.js").is_file())
        self.assertTrue((Path(node_result.path) / "package.json").is_file())
        resolved = node_mgr.resolve(ID)
        self.assertEqual(resolved.command, ("node", str(Path(node_result.path) / "index.js")))
        container_index = {"schemaVersion": 1, "components": [{
            "id": ID, "versions": [{"version": "1.0.0", "variants": {
                "win-x64-cpu": {
                    "installType": "container",
                    "container": {"image": "example.invalid/demo@sha256:" + "a" * 64},
                }}}]}]}
        container_mgr, _ = self.manager(container_index, fetch_map={},
                                        root=self.tmp / "container-root",
                                        container_which=lambda name: "")
        with self.assertRaises(E.ContainerRuntimeUnavailable):
            container_mgr.install(ID, "1.0.0", WIN)
        self.assertEqual(container_mgr.snapshot()["components"], {})


if __name__ == "__main__":
    unittest.main()
