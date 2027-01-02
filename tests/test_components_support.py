# -*- coding: utf-8 -*-
"""组件内核支撑层测试：模型、索引、安全解压、下载、状态序列化（全部离线、tmp 目录）。"""
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import component_archive as A  # noqa: E402
from core import component_fetch as F  # noqa: E402
from core import component_index as I  # noqa: E402
from core import component_model as M  # noqa: E402
from core import component_state as S  # noqa: E402
from core.component_errors import (  # noqa: E402
    ArchiveLimitError, ComponentSpecError, DownloadTooLarge, InstallCancelled,
    InstallVerificationError, RequirementNotMet, SourceError, StateCorrupt, StateSchemaError,
    UnknownComponent, UnknownVariant, UnknownVersion, UnsafeArchive, UnsupportedArchive,
    VariantAmbiguous, VariantMismatch,
)
from core.component_store import ComponentStore  # noqa: E402

SHA = "a" * 64


def _index_body():
    return {
        "schemaVersion": 1,
        "components": [
            {
                "id": "mcp.demo", "name": "演示组件", "category": "mcp",
                "recommended": {"version": "1.0.0", "variant": "win-x64-cpu"},
                "versions": [
                    {
                        "version": "1.0.0", "releasedAt": "2027-01-01",
                        "variants": {
                            "win-x64-cpu": {
                                "url": "https://example.invalid/demo-win.zip", "size": 10,
                                "sha256": SHA, "installType": "archive",
                                "entry": "bin/tool.exe", "files": ["bin/tool.exe"],
                                "requires": {"tlh": ">=0.3.1"},
                                "postInstall": ["generate-config"],
                            },
                            "linux-x64-cpu": {
                                "url": "https://example.invalid/demo-linux.tar.gz", "size": 20,
                                "sha256": "b" * 64, "installType": "archive",
                                "entry": "bin/tool", "files": ["bin/tool"],
                            },
                        },
                    },
                    {
                        "version": "1.1.0",
                        "variants": {
                            "win-x64-cpu": {
                                "url": "https://example.invalid/demo-win-1.1.zip", "size": 11,
                                "sha256": "c" * 64, "installType": "archive",
                                "entry": "bin/tool.exe",
                            },
                        },
                    },
                ],
            },
        ],
    }


def _write_zip(path, files, *, symlinks=None):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            if data is None:
                info.external_attr = (stat.S_IFDIR | 0o755) << 16
                zf.writestr(info, b"")
            else:
                mode = 0o755 if name.endswith(".exe") else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                zf.writestr(info, data)
        for name, target in (symlinks or {}).items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target)
    return path


class ModelTests(unittest.TestCase):
    def test_ids_paths_and_versions(self):
        self.assertEqual(M.validate_component_id("llama.cpp"), "llama.cpp")
        self.assertEqual(M.validate_component_id("tlh"), "tlh")
        self.assertEqual(M.validate_component_id("mcp.filesystem"), "mcp.filesystem")
        for bad in ("mcp", "mcp.", "../mcp.x", "mcp.a/b", "other", ""):
            with self.assertRaises(ComponentSpecError):
                M.validate_component_id(bad)
        self.assertEqual(M.safe_relative_path("a\\b/c.txt"), "a/b/c.txt")
        self.assertEqual(M.safe_relative_path("a/./b"), "a/b")
        for bad in ("../x", "a/../../x", "/abs", "C:/x", "a/b:c", "a/CON", "a/b.",
                    "a/b ", "a\x00b", "a\nb", "", None):
            self.assertIsNone(M.safe_relative_path(bad), bad)
        self.assertEqual(M.compare_versions("0.3.1", "0.3.0"), 1)
        self.assertEqual(M.compare_versions("0.4", "0.4.0"), 0)
        self.assertEqual(M.compare_versions("b4000", "b3999"), 1)
        self.assertTrue(M.satisfies("0.4.0", ">=0.3.1,<0.5"))
        self.assertFalse(M.satisfies("0.5.0", ">=0.3.1,<0.5"))
        self.assertTrue(M.satisfies("0.4.0", ">=0.3.1 <0.5 !=0.4.1"))
        self.assertTrue(M.satisfies("0.4.0", ""))
        with self.assertRaises(ValueError):
            M.parse_specifiers(">=not a spec!!")
        self.assertEqual(M.infer_variant("win-x64-cuda12"), ("win32", "x64", "cuda12"))
        self.assertEqual(M.infer_variant("linux-arm64"), ("linux", "arm64", ""))


class IndexTests(unittest.TestCase):
    def test_parse_lookup_and_variant_pick(self):
        index = I.ComponentIndex.from_dict(_index_body())
        spec = index.component("mcp.demo")
        self.assertEqual(spec.versions["1.0.0"].variants["win-x64-cpu"].platform, "win32")
        self.assertEqual(spec.versions["1.0.0"].variants["win-x64-cpu"].arch, "x64")
        self.assertEqual(spec.versions["1.0.0"].variants["win-x64-cpu"].backend, "cpu")
        self.assertEqual(index.pick_version("mcp.demo"), "1.0.0")
        self.assertEqual(index.pick_variant("mcp.demo", "1.0.0", platform="win32", arch="x64"),
                         "win-x64-cpu")
        self.assertEqual(index.pick_variant("mcp.demo", "1.0.0", platform="linux", arch="x64"),
                         "linux-x64-cpu")
        with self.assertRaises(VariantMismatch):
            index.pick_variant("mcp.demo", "1.0.0", platform="darwin", arch="arm64")
        with self.assertRaises(UnknownComponent):
            index.component("mcp.missing")
        with self.assertRaises(UnknownVersion):
            index.version("mcp.demo", "9.9.9")
        with self.assertRaises(UnknownVariant):
            index.variant("mcp.demo", "1.0.0", "win-x64-vulkan")

    def test_ambiguous_variant_and_bad_specs(self):
        body = _index_body()
        body["components"][0]["recommended"] = {}
        variants = body["components"][0]["versions"][0]["variants"]
        variants["win-x64-cuda12"] = dict(variants["win-x64-cpu"])
        index = I.ComponentIndex.from_dict(body)
        with self.assertRaises(VariantAmbiguous):
            index.pick_variant("mcp.demo", "1.0.0", platform="win32", arch="x64")
        bad_variants = [
            {"url": "https://x.invalid/a.zip", "size": 1, "sha256": "aa", "entry": "a.exe"},
            {"url": "https://x.invalid/a.zip", "size": 1, "sha256": "a" * 64,
             "installType": "zipx", "entry": "a.exe"},
            {"url": "https://x.invalid/a.zip", "size": 1, "sha256": "a" * 64},
            {"url": "", "size": 1, "sha256": "a" * 64, "entry": "a.exe"},
            {"url": "https://x.invalid/a.zip", "size": 0, "sha256": "a" * 64, "entry": "a.exe"},
            {"url": "https://x.invalid/a.zip", "size": 1, "sha256": "a" * 64,
             "entry": "a.exe", "command": ["--flag", "{weird}"]},
            {"url": "https://x.invalid/a.zip", "size": 1, "sha256": "a" * 64,
             "entry": "../a.exe"},
        ]
        for bad in bad_variants:
            body = {"components": [{"id": "mcp.bad", "versions": [
                {"version": "1.0.0", "variants": {"win-x64-cpu": bad}}]}]}
            with self.assertRaises(ComponentSpecError, msg=str(bad)):
                I.ComponentIndex.from_dict(body)
        link_only = {"components": [{"id": "mcp.link", "versions": [
            {"version": "1.0.0", "variants": {"win-x64-cpu": {
                "installType": "link-only", "entry": "tool.exe"}}}]}]}
        spec = I.ComponentIndex.from_dict(link_only).variant("mcp.link", "1.0.0", "win-x64-cpu")
        self.assertEqual(spec.install_type, "link-only")
        self.assertEqual(spec.sha256, "")
        node = {"components": [{"id": "mcp.node", "versions": [
            {"version": "1.0.0", "variants": {"win-x64-cpu": {
                "installType": "node-package", "url": "https://x.invalid/p.tgz", "size": 1,
                "sha256": "a" * 64, "entry": "index.js", "command": ["node", "{entry}"]}}}]}]}
        node_spec = I.ComponentIndex.from_dict(node).variant("mcp.node", "1.0.0", "win-x64-cpu")
        self.assertEqual(node_spec.strip_components, 1)

    def test_require_evaluation(self):
        good = I.evaluate_requires(
            {"tlh": ">=0.3.1", "hardware": ["cuda>=12", "avx2"],
             "components": {"mcp.base": ">=1.0.0"}},
            tlh_version="0.4.0", hardware={"cuda": "12.4", "avx2": True},
            active_versions={"mcp.base": "1.2.0"})
        self.assertEqual(good, [])
        missing_tlh = I.evaluate_requires({"tlh": ">=0.5.0"}, tlh_version="0.4.0",
                                          hardware={}, active_versions={})
        self.assertEqual([f["kind"] for f in missing_tlh], ["tlh"])
        no_tlh = I.evaluate_requires({"tlh": ">=0.3.1"}, tlh_version=None,
                                     hardware={}, active_versions={})
        self.assertEqual(len(no_tlh), 1)
        bad_hw = I.evaluate_requires({"hardware": ["cuda>=12", "avx2"]}, tlh_version="0.4.0",
                                     hardware={"cuda": "11.8"}, active_versions={})
        self.assertEqual([f["kind"] for f in bad_hw], ["hardware", "hardware"])
        bad_comp = I.evaluate_requires({"components": {"mcp.base": ">=2.0.0"}},
                                       tlh_version="0.4.0", hardware={},
                                       active_versions={"mcp.base": "1.2.0"})
        self.assertEqual([f["kind"] for f in bad_comp], ["component"])
        marker_only = I.evaluate_requires({"hardware": ["cuda>=12"]}, tlh_version="0.4.0",
                                          hardware={"cuda": True}, active_versions={})
        self.assertEqual([f["kind"] for f in marker_only], ["hardware"])
        with self.assertRaises(RequirementNotMet) as ctx:
            I.check_requires({"tlh": ">=0.9.0"}, tlh_version="0.4.0", hardware={},
                             active_versions={}, component_id="mcp.demo",
                             version="1.0.0", variant="win-x64-cpu")
        self.assertEqual(len(ctx.exception.details["missing"]), 1)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-components-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_zip_extract_strip_and_layout(self):
        archive = _write_zip(self.tmp / "a.zip", {
            "pkg/": None, "pkg/bin/tool.exe": b"binary", "pkg/share/data.txt": b"config",
        })
        dest = self.tmp / "out"
        result = A.safe_extract(archive, dest, strip_components=1, max_entries=10,
                                max_total_bytes=100, max_entry_bytes=50)
        self.assertEqual(result["format"], "zip")
        self.assertEqual((result["entries"], result["files"], result["bytes"]), (2, 2, 12))
        self.assertEqual((dest / "bin/tool.exe").read_bytes(), b"binary")
        self.assertEqual((dest / "share/data.txt").read_bytes(), b"config")
        if os.name != "nt":
            self.assertTrue(os.stat(dest / "bin/tool.exe").st_mode & stat.S_IXUSR)
        entry = A.verify_layout(dest, files=["bin/tool.exe", "share/data.txt"],
                                entry="bin/tool.exe", command=["{entry}"])
        self.assertEqual(entry.name, "tool.exe")
        with self.assertRaises(InstallVerificationError):
            A.verify_layout(dest, files=["missing.txt"], entry="bin/tool.exe")
        with self.assertRaises(InstallVerificationError):
            A.verify_layout(dest, files=["bin/tool.exe"], entry="bin/missing.exe")
        with self.assertRaises(InstallVerificationError):
            A.verify_layout(dest, files=["../escape"], entry="bin/tool.exe")

    def test_zip_rejects_traversal_absolute_symlink(self):
        cases = [
            ({"../evil.txt": b"x"}, None),
            ({"a/../../evil.txt": b"x"}, None),
            ({"/abs-evil.txt": b"x"}, None),
            ({"C:/evil.txt": b"x"}, None),
            ({"ok.txt": b"ok"}, {"link": "../../outside"}),
        ]
        for index, (files, links) in enumerate(cases):
            archive = _write_zip(self.tmp / f"bad-{index}.zip", files, symlinks=links)
            dest = self.tmp / f"bad-out-{index}"
            with self.assertRaises(UnsafeArchive, msg=str(files.keys())):
                A.safe_extract(archive, dest, max_entries=10, max_total_bytes=100,
                               max_entry_bytes=50)
            self.assertFalse((self.tmp / "evil.txt").exists())
            self.assertFalse((dest / "link").exists())

    def test_zip_limits(self):
        archive = _write_zip(self.tmp / "limits.zip", {"a": b"123", "b": b"456"})
        with self.assertRaises(ArchiveLimitError):
            A.safe_extract(archive, self.tmp / "o1", max_entries=1, max_total_bytes=100,
                           max_entry_bytes=100)
        with self.assertRaises(ArchiveLimitError):
            A.safe_extract(archive, self.tmp / "o2", max_entries=10, max_total_bytes=5,
                           max_entry_bytes=100)
        with self.assertRaises(ArchiveLimitError):
            A.safe_extract(archive, self.tmp / "o3", max_entries=10, max_total_bytes=100,
                           max_entry_bytes=2)

    def test_tar_extract_and_reject_links_and_traversal(self):
        good = self.tmp / "good.tar.gz"
        with tarfile.open(good, "w:gz") as tf:
            for name, data in (("pkg/tool", b"tar-binary"), ("pkg/share.txt", b"data")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o755 if name.endswith("tool") else 0o644
                tf.addfile(info, io.BytesIO(data))
        dest = self.tmp / "tar-out"
        result = A.safe_extract(good, dest, strip_components=1, max_entries=10,
                                max_total_bytes=100, max_entry_bytes=50)
        self.assertEqual(result["format"], "tar")
        self.assertEqual((dest / "tool").read_bytes(), b"tar-binary")
        self.assertEqual((dest / "share.txt").read_bytes(), b"data")
        for index, kind in enumerate(("symlink", "traversal")):
            bad = self.tmp / f"bad-{kind}.tar"
            with tarfile.open(bad, "w") as tf:
                info = tarfile.TarInfo("../evil.txt" if kind == "traversal" else "link")
                if kind == "symlink":
                    info.type = tarfile.SYMTYPE
                    info.linkname = "../../outside"
                    tf.addfile(info)
                else:
                    info.size = 1
                    tf.addfile(info, io.BytesIO(b"x"))
            with self.assertRaises(UnsafeArchive, msg=kind):
                A.safe_extract(bad, self.tmp / f"bad-tar-{index}")
        not_archive = self.tmp / "plain.bin"
        not_archive.write_bytes(b"definitely not an archive")
        with self.assertRaises(UnsupportedArchive):
            A.safe_extract(not_archive, self.tmp / "none")

    def test_layout_executable_requirement(self):
        if os.name == "nt":
            self.skipTest("POSIX 执行位检查在 Windows 上不适用")
        root = self.tmp / "posix"
        (root / "bin").mkdir(parents=True)
        tool = root / "bin/tool"
        tool.write_bytes(b"#!/bin/sh\n")
        os.chmod(tool, 0o644)
        with self.assertRaises(InstallVerificationError):
            A.verify_layout(root, files=["bin/tool"], entry="bin/tool", command=["{entry}"])
        os.chmod(tool, 0o755)
        self.assertEqual(A.verify_layout(root, files=["bin/tool"], entry="bin/tool",
                                         command=["{entry}"]), tool)


class _Response:
    def __init__(self, chunks, headers=None):
        self.chunks = list(chunks)
        self.headers = headers or {}
        self.closed = False

    def read(self, size=-1):
        return self.chunks.pop(0) if self.chunks else b""

    def close(self):
        self.closed = True


class _Opener:
    def __init__(self, response):
        self.response = response
        self.urls = []

    def open(self, request, timeout=None):
        self.urls.append((request.full_url, timeout))
        return self.response


class FetchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-components-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_source_validation(self):
        self.assertEqual(F.validate_source_url("https://example.invalid/a.zip"),
                         "https://example.invalid/a.zip")
        for bad in ("", "ftp://example.invalid/a", "https:///a", "file://"):
            with self.assertRaises(SourceError, msg=bad):
                F.validate_source_url(bad)

    def test_opener_download_and_size_limits(self):
        dest = self.tmp / "a.part"
        response = _Response([b"ab", b"cd"], {"Content-Length": "4"})
        opener = _Opener(response)
        written = F.default_download("https://example.invalid/a.zip", dest, max_bytes=10,
                                     opener=opener, timeout=5)
        self.assertEqual(written, 4)
        self.assertEqual(dest.read_bytes(), b"abcd")
        self.assertTrue(response.closed)
        self.assertEqual(opener.urls[0][0], "https://example.invalid/a.zip")
        self.assertEqual(opener.urls[0][1], 5)
        dest2 = self.tmp / "b.part"
        with self.assertRaises(DownloadTooLarge):
            F.default_download("https://example.invalid/a.zip", dest2, max_bytes=3,
                               opener=_Opener(_Response([b"ab", b"cd"], {"Content-Length": "4"})))
        self.assertFalse(dest2.exists())
        dest3 = self.tmp / "c.part"
        with self.assertRaises(DownloadTooLarge):
            F.default_download("https://example.invalid/a.zip", dest3, max_bytes=5,
                               opener=_Opener(_Response([b"abcd", b"efgh"])))
        self.assertLessEqual(dest3.stat().st_size, 5)

    def test_cancel_and_local_file_source(self):
        dest = self.tmp / "cancel.part"
        event = threading.Event()
        event.set()
        with self.assertRaises(InstallCancelled):
            F.default_download("https://example.invalid/a.zip", dest, max_bytes=10,
                               cancel=event, opener=_Opener(_Response([b"abcd"])))
        self.assertFalse(dest.exists())
        source = self.tmp / "local.zip"
        source.write_bytes(b"local-bytes")
        out = self.tmp / "out.part"
        written = F.default_download(source.as_uri(), out, max_bytes=100)
        self.assertEqual(written, len(b"local-bytes"))
        self.assertEqual(out.read_bytes(), b"local-bytes")


class StateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-components-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.store = ComponentStore(self.tmp / "components")

    def _sample(self):
        record = S.InstalledRecord(
            sha256=SHA, size=12, install_type="archive", installed_at=1.5,
            source={"url": "https://example.invalid/a.zip"}, entry="bin/tool.exe",
            command=["{entry}", "--flag"], platform="win32", arch="x64", backend="cpu",
            verified=True, requires={"tlh": ">=0.3.1"}, files=["bin/tool.exe"],
            extra={"futureField": {"x": 1}},
        )
        comp = S.ComponentState(
            installed={"1.0.0": {"win-x64-cpu": record}},
            active=M.ActiveRef("1.0.0", "win-x64-cpu"),
            previous=M.ActiveRef("0.9.0", "win-x64-cpu"),
            variant="win-x64-cpu", verified=True, pinned=True,
            source={"url": "https://example.invalid/a.zip"}, extra={"futureState": True},
        )
        return S.RegistryState(components={"mcp.demo": comp}, extra={"futureRoot": [1, 2]})

    def test_roundtrip_layout_and_unknown_fields(self):
        state = self._sample()
        data = state.as_dict()
        self.assertEqual(data["schemaVersion"], 1)
        comp = data["components"]["mcp.demo"]
        for key in ("installed", "active", "previous", "variant", "verified", "pinned", "source"):
            self.assertIn(key, comp)
        for key in ("installType", "sha256", "size", "installedAt", "entry", "command",
                    "platform", "arch", "verified", "requires", "source"):
            self.assertIn(key, comp["installed"]["1.0.0"]["win-x64-cpu"])
        self.store.save_state(state)
        loaded = self.store.load_state()
        self.assertEqual(loaded.as_dict(), data)
        raw = json.loads(self.store.state_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["futureRoot"], [1, 2])
        self.assertEqual(raw["components"]["mcp.demo"]["futureState"], True)
        self.assertEqual(
            raw["components"]["mcp.demo"]["installed"]["1.0.0"]["win-x64-cpu"]["futureField"],
            {"x": 1})
        self.assertEqual(loaded.components["mcp.demo"].record("1.0.0", "win-x64-cpu").sha256, SHA)

    def test_bad_state_is_explicit(self):
        for name, payload, error in (
            ("missing-version", {"components": {}}, StateCorrupt),
            ("future-version", {"schemaVersion": 2, "components": {}}, StateSchemaError),
            ("bad-components", {"schemaVersion": 1, "components": []}, StateCorrupt),
            ("bad-installed", {"schemaVersion": 1, "components": {"mcp.demo": {
                "installed": []}}}, StateCorrupt),
            ("bad-json", None, StateCorrupt),
        ):
            self.store.root.mkdir(parents=True, exist_ok=True)
            text = "{broken" if payload is None else json.dumps(payload)
            self.store.state_path.write_text(text, encoding="utf-8")
            with self.assertRaises(error, msg=name):
                self.store.load_state()
        self.store.state_path.unlink()
        self.assertEqual(self.store.load_state().as_dict(),
                         {"schemaVersion": 1, "components": {}})


if __name__ == "__main__":
    unittest.main()
