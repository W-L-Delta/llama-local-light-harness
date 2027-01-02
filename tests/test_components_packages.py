# -*- coding: utf-8 -*-
"""组件索引新条目（MCP filesystem / TLH）与隔离包安装测试。

全部使用 tmp 目录、本地归档与注入下载器，不联网、不启动真实安装脚本。
"""
import base64
import hashlib
import io
import json
import stat
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import component_archive as A  # noqa: E402
from core import component_errors as E  # noqa: E402
from core import component_package as PKG  # noqa: E402
from core import components as C  # noqa: E402
from core.component_index import ComponentIndex  # noqa: E402

INDEX = ROOT / "panel" / "components.index.json"
ID = "mcp.demo"
VARIANT = "win-x64-node"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sri(data, algorithm="sha512"):
    digest = hashlib.new(algorithm, data).digest()
    return algorithm + "-" + base64.b64encode(digest).decode("ascii")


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


class DefaultIndexEntriesCase(unittest.TestCase):
    def test_mcp_filesystem_entry_is_complete_and_platform_neutral(self):
        idx = ComponentIndex.from_file(INDEX)
        self.assertEqual(idx.ids(), ["llama.cpp", "mcp.episoda", "mcp.filesystem", "tlh"])
        self.assertEqual(set(idx.component("llama.cpp").versions["b13893"].variants),
                         {"win-x64-cpu", "win-x64-vulkan", "linux-x64-cpu"})
        spec = idx.component("mcp.filesystem")
        self.assertEqual(spec.category, "mcp")
        self.assertEqual(spec.recommended_version, "3.0.0")
        self.assertEqual(spec.recommended_variant, "any-any-node24")
        self.assertTrue(spec.homepage.startswith("https://github.com/modelcontextprotocol/servers"))
        variant = idx.variant("mcp.filesystem", "3.0.0", "any-any-node24")
        self.assertEqual(variant.install_type, "node-package")
        self.assertEqual((variant.platform, variant.arch, variant.backend), ("any", "any", "node"))
        self.assertEqual(variant.install_to, "node_modules/@modelcontextprotocol/server-filesystem")
        self.assertEqual(variant.entry,
                         "node_modules/@modelcontextprotocol/server-filesystem/dist/index.js")
        self.assertEqual(variant.command, ("node", "{entry}"))
        self.assertEqual(variant.strip_components, 1)
        self.assertEqual(variant.post_install, ("mcp-config",))
        self.assertEqual(variant.url,
                         "https://registry.npmjs.org/@modelcontextprotocol/server-filesystem/-/"
                         "server-filesystem-3.0.0.tgz")
        self.assertEqual(variant.size, 103018)
        self.assertEqual(variant.sha256,
                         "59b79ca2d5a7b3f2ccdf267243407dd8eb2c133d9f4b1cd90cb8beb97e663089")
        self.assertEqual(variant.package["manager"], "npm")
        self.assertEqual(variant.package["name"], "@modelcontextprotocol/server-filesystem")
        self.assertEqual(variant.package["version"], "3.0.0")
        self.assertEqual(variant.package["runtime"], {"node": ">=24"})
        self.assertEqual(variant.package["registry"], "https://registry.npmjs.org/")
        self.assertTrue(variant.package["integrity"].startswith("sha512-"))
        self.assertIn("dist/index.js", variant.entry)
        self.assertIn("node_modules/@modelcontextprotocol/server-filesystem/package.json",
                      variant.files)
        self.assertEqual(len(variant.dependencies), 12)
        deps = {dep.name: dep for dep in variant.dependencies}
        self.assertEqual(deps["zod"].version, "4.6.7")
        self.assertEqual(deps["zod"].sha256,
                         "84efd155bed93270286e793fc951be270b536cbd5b0eeb111f0fa3967201d698")
        self.assertEqual(deps["zod"].size, 1141941)
        self.assertEqual(deps["@modelcontextprotocol/server"].version, "2.6.0")
        self.assertEqual(deps["@modelcontextprotocol/node"].version, "2.1.3")
        self.assertEqual(deps["@modelcontextprotocol/core"].version, "2.6.0")
        self.assertEqual(deps["diff"].version, "9.0.0")
        self.assertEqual(deps["minimatch"].version, "11.0.33")
        self.assertEqual(deps["@hono/node-server"].version, "2.2.0")
        for dep in variant.dependencies:
            self.assertEqual(dep.install_to, "node_modules/" + dep.name)
            self.assertEqual(dep.strip_components, 1)
            self.assertGreater(dep.size, 0)
            self.assertEqual(len(dep.sha256), 64)
            self.assertTrue(dep.url.startswith("https://registry.npmjs.org/"))
            self.assertTrue(dep.integrity.startswith("sha512-"))
        for platform, arch in (("win32", "x64"), ("linux", "arm64"), ("darwin", "arm64")):
            with self.subTest(platform=platform, arch=arch):
                self.assertEqual(
                    idx.pick_variant("mcp.filesystem", "3.0.0", platform=platform, arch=arch),
                    "any-any-node24")

    def test_tlh_entry_matches_release_assets(self):
        idx = ComponentIndex.from_file(INDEX)
        spec = idx.component("tlh")
        self.assertEqual(spec.category, "app-update")
        self.assertEqual(spec.recommended_version, "0.3.1")
        self.assertEqual(spec.homepage,
                         "https://github.com/W-L-Delta/llama-local-light-harness/releases")
        version = idx.version("tlh", "0.3.1")
        self.assertEqual(version.released_at, "2026-12-24")
        self.assertEqual(set(version.variants), {"win-x64", "linux-x64"})
        win = version.variants["win-x64"]
        linux = version.variants["linux-x64"]
        self.assertEqual((win.platform, win.arch), ("win32", "x64"))
        self.assertEqual((linux.platform, linux.arch), ("linux", "x64"))
        self.assertEqual(win.size, 2823316)
        self.assertEqual(win.sha256,
                         "1b25980f33fb05728431a389360204453a2e0b72f2f89a77b00454670eba7997")
        self.assertEqual(linux.size, 2850808)
        self.assertEqual(linux.sha256,
                         "f49cc0bf131ae1fb9619145d3558f62565c850ffcd1d8d38ee6c17dbe92afaa3")
        self.assertEqual(win.url,
                         "https://github.com/W-L-Delta/llama-local-light-harness/releases/"
                         "download/v0.3.1/TLH-v0.3.1-win.zip")
        self.assertEqual(linux.url,
                         "https://github.com/W-L-Delta/llama-local-light-harness/releases/"
                         "download/v0.3.1/TLH-v0.3.1-linux.zip")
        self.assertEqual(win.homepage, linux.homepage)
        self.assertTrue(win.homepage.endswith("/releases/tag/v0.3.1"))
        self.assertEqual((win.install_type, linux.install_type), ("archive", "archive"))
        self.assertEqual((win.strip_components, linux.strip_components), (1, 1))
        self.assertEqual((win.entry, linux.entry), ("setup.ps1", "scripts/open-tlh.sh"))
        self.assertEqual(win.restart["mode"], "external")
        self.assertFalse(win.restart["entryIsLauncher"])
        self.assertEqual(win.restart["launchers"], ["chat-app/tlh.exe"])
        self.assertFalse(linux.restart["entryIsLauncher"])
        self.assertEqual(linux.restart["launchers"], ["scripts/open-tlh.sh"])
        self.assertIn("不是重启命令", win.restart["note"])
        self.assertIn("不自动启动", linux.restart["note"])
        self.assertIn("panel/app.py", win.files)
        self.assertIn("panel/app.py", linux.files)
        self.assertEqual(win.post_install, ())
        self.assertEqual(win.dependencies, ())
        self.assertEqual(idx.pick_variant("tlh", "0.3.1", platform="win32", arch="x64"), "win-x64")
        self.assertEqual(idx.pick_variant("tlh", "0.3.1", platform="linux", arch="x64"), "linux-x64")
        with self.assertRaises(E.VariantMismatch):
            idx.pick_variant("tlh", "0.3.1", platform="win32", arch="arm64")

    def test_index_rejects_bad_package_metadata(self):
        def variant(**extra):
            body = {
                "platform": "win32", "arch": "x64", "backend": "node",
                "url": "https://example.invalid/main.tgz", "size": 10, "sha256": "a" * 64,
                "installType": "node-package", "entry": "index.js",
                "package": {"manager": "npm", "name": "@demo/main", "version": "1.0.0"},
            }
            body.update(extra)
            return {"schemaVersion": 1, "components": [{
                "id": ID, "versions": [{"version": "1.0.0",
                                        "variants": {"win-x64-node": body}}]}]}

        ComponentIndex.from_dict(variant())
        bad_cases = [
            {"package": {"manager": "npm", "name": "@demo/main",
                         "version": "1.0.0", "integrity": "sha512-***"}},
            {"package": {"manager": "pypi", "name": "demo", "version": "1.0.0"}},
            {"installTo": "../escape"},
            {"dependencies": [{"name": "demo", "version": "1.0.0",
                               "url": "https://example.invalid/d.tgz", "size": 1,
                               "sha256": "a" * 64, "installTo": "../../escape"}]},
            {"dependencies": [{"name": "demo", "version": "1.0.0",
                               "url": "https://example.invalid/d.tgz", "size": 1}]},
            {"dependencies": [{"name": "demo", "version": "1.0.0",
                               "url": "https://example.invalid/d.tgz", "size": 1,
                               "sha256": "a" * 64},
                              {"name": "demo", "version": "2.0.0",
                               "url": "https://example.invalid/d2.tgz", "size": 1,
                               "sha256": "b" * 64}]},
            {"dependencies": [{"name": "demo", "version": "1.0.0",
                               "url": "https://example.invalid/d.tgz", "size": 1,
                               "sha256": "a" * 64}], "installType": "archive",
             "sha256": "a" * 64},
        ]
        for extra in bad_cases:
            with self.subTest(extra=extra):
                with self.assertRaises(E.ComponentSpecError):
                    ComponentIndex.from_dict(variant(**extra))
        with self.assertRaises(E.ComponentSpecError):
            ComponentIndex.from_dict(variant(restart={"mode": "external",
                                                      "entryIsLauncher": False,
                                                      "launchers": ["../escape.exe"]}))


class PackageInstallCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-pkg-")
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "components"
        self.addCleanup(self._tmp.cleanup)

    def npm_tgz(self, rel, name, version, *, files=None, package_version=None,
                package_name=None, symlink=None):
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        manifest = json.dumps({
            "name": package_name or name, "version": package_version or version,
            "scripts": {"postinstall": "node -e \"require('fs').writeFileSync('pwned','1')\""},
        }).encode("utf-8")
        members = {"package/package.json": manifest}
        for key, data in (files or {"dist/index.js": b"console.log('ok');"}).items():
            members["package/" + key] = data
        with tarfile.open(path, "w:gz") as tf:
            for member_name, data in members.items():
                info = tarfile.TarInfo(member_name)
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
            if symlink:
                info = tarfile.TarInfo("package/" + symlink)
                info.type = tarfile.SYMTYPE
                info.linkname = "../../outside"
                tf.addfile(info)
        return path, path.read_bytes()

    def wheel(self, rel, name, version, module, extra=None):
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        dist = f"{module}-{version}.dist-info"
        entries = {
            f"{module}/__init__.py": b"VALUE = 1\n",
            f"{dist}/METADATA": (f"Metadata-Version: 2.1\nName: {name}\n"
                                 f"Version: {version}\n").encode("utf-8"),
            f"{dist}/WHEEL": b"Wheel-Version: 1.0\n",
        }
        entries.update(extra or {})
        with zipfile.ZipFile(path, "w") as zf:
            for entry, data in entries.items():
                zf.writestr(entry, data)
        return path, path.read_bytes()

    def index_for(self, version, main_name, main_version, main_bytes, main_path,
                  dep_name, dep_version, dep_bytes, dep_path, **over):
        main_url = f"https://example.invalid/{version}/{main_name.replace('/', '_')}.tgz"
        dep_url = (f"https://example.invalid/{version}/"
                   f"{dep_name.replace('/', '_')}-{dep_version}.tgz")
        entry = f"node_modules/{main_name}/dist/index.js"
        body = {
            "platform": "win32", "arch": "x64", "backend": "node",
            "url": main_url, "size": len(main_bytes),
            "sha256": over.pop("main_sha", sha256_bytes(main_bytes)),
            "installType": "node-package", "entry": entry,
            "files": [entry, f"node_modules/{main_name}/package.json",
                      f"node_modules/{dep_name}/package.json"],
            "command": ["node", "{entry}"], "stripComponents": 1,
            "installTo": f"node_modules/{main_name}",
            "package": {"manager": "npm", "name": main_name, "version": main_version,
                        "integrity": over.pop("main_integrity", sri(main_bytes)),
                        "runtime": {"node": ">=24"}},
            "dependencies": [{
                "name": dep_name, "version": dep_version, "url": dep_url,
                "size": len(dep_bytes),
                "sha256": over.pop("dep_sha", sha256_bytes(dep_bytes)),
                "integrity": over.pop("dep_integrity", sri(dep_bytes)),
                "installTo": f"node_modules/{dep_name}", "stripComponents": 1,
            }],
            "postInstall": list(over.pop("post_install", ("mcp-config",))),
        }
        body.update(over)
        index = {"schemaVersion": 1, "components": [{
            "id": ID, "name": "Demo", "category": "mcp",
            "versions": [{"version": version, "variants": {VARIANT: body}}]}]}
        return index, {main_url: main_path, dep_url: dep_path}

    def manager(self, index, fetch_map, **over):
        root = over.pop("root", self.root)
        fetch = StaticFetch(fetch_map)
        kwargs = {"root": root, "index": index, "tlh_version": "0.4.0",
                  "platform": "win32", "arch": "x64", "fetch": fetch, "lock_timeout": 5.0}
        kwargs.update(over)
        return C.ComponentManager(**kwargs), fetch

    def build_pair(self, version="1.0.0", dep_version="2.0.0", **kw):
        main_path, main_bytes = self.npm_tgz(
            f"archives/main-{version}.tgz", "@demo/mcp", version, **kw.pop("main_kw", {}))
        dep_path, dep_bytes = self.npm_tgz(
            f"archives/dep-{version}.tgz", "@demo/dep", dep_version, **kw.pop("dep_kw", {}))
        return self.index_for(version, "@demo/mcp", version, main_bytes, main_path,
                              "@demo/dep", dep_version, dep_bytes, dep_path, **kw)

    def assertCleanTemps(self):
        parts = self.root / "cache" / "parts"
        if parts.is_dir():
            self.assertEqual([p.name for p in parts.iterdir() if p.name.endswith(".part")], [])
        if self.root.is_dir():
            for entry in self.root.iterdir():
                if entry.is_dir() and entry.name not in ("cache", ".locks"):
                    self.assertEqual([p.name for p in entry.glob(".tmp-*")], [])


class NodePackageInstallCase(PackageInstallCase):
    def test_install_is_isolated_pinned_and_only_writes_suggestion(self):
        index, fetch_map = self.build_pair()
        mgr, fetch = self.manager(index, fetch_map)
        with mock.patch("subprocess.Popen", side_effect=AssertionError("不得执行安装脚本")), \
                mock.patch("subprocess.run", side_effect=AssertionError("不得执行安装脚本")):
            result = mgr.install(ID, "1.0.0", VARIANT)
        self.assertTrue(result.installed)
        self.assertTrue(result.verified)
        version_dir = (self.root / ID / "versions" / "1.0.0" / VARIANT).resolve()
        self.assertEqual(Path(result.path), version_dir)
        self.assertTrue((version_dir / "node_modules" / "@demo" / "mcp" / "package.json").is_file())
        self.assertTrue((version_dir / "node_modules" / "@demo" / "dep" / "package.json").is_file())
        self.assertFalse((self.tmp / "node_modules").exists())
        self.assertFalse((self.tmp / "pwned").exists())
        self.assertEqual(fetch.calls, [index["components"][0]["versions"][0]["variants"][VARIANT]["url"],
                                       index["components"][0]["versions"][0]["variants"][VARIANT][
                                           "dependencies"][0]["url"]])
        blob_dir = self.root / "cache" / "blobs"
        self.assertEqual(len(list(blob_dir.iterdir())), 2)
        suggestion = json.loads((version_dir / PKG.SUGGESTION_FILE).read_text(encoding="utf-8"))
        self.assertEqual(suggestion["executionProfile"], "read")
        self.assertTrue(suggestion["requiresConfirmation"])
        self.assertFalse(suggestion["applied"])
        self.assertFalse(suggestion["toolInjection"])
        self.assertFalse(suggestion["trustChanged"])
        self.assertTrue(suggestion["needsAllowedRoots"])
        self.assertEqual(suggestion["server"]["command"][0], "node")
        self.assertEqual(suggestion["server"]["args"], [])
        self.assertEqual(suggestion["allowedRoots"], [])
        self.assertEqual(list(self.root.rglob("mcp-servers.json")), [])
        resolved = mgr.resolve(ID)
        self.assertEqual(resolved.command[0], "node")
        self.assertEqual(resolved.command[1], str(Path(result.entry)))
        state = mgr.snapshot(ID)["components"][ID]
        record = state["installed"]["1.0.0"][VARIANT]
        self.assertEqual(record["installType"], "node-package")
        self.assertEqual(record["entry"], "node_modules/@demo/mcp/dist/index.js")
        self.assertEqual(record["command"], ["node", "{entry}"])
        self.assertEqual(record["sha256"], sha256_bytes(
            (self.tmp / "archives" / "main-1.0.0.tgz").read_bytes()))
        workspace = self.tmp / "workspace"
        workspace.mkdir()
        api = mgr.mcp_suggestion(ID, [str(workspace)])
        self.assertEqual(api["allowedRoots"], [str(workspace.resolve())])
        self.assertEqual(api["server"]["args"], [str(workspace.resolve())])
        self.assertFalse(api["needsAllowedRoots"])
        self.assertEqual(api["executionProfile"], "read")
        self.assertFalse(api["applied"])
        self.assertTrue(api["requiresConfirmation"])
        main_sha = sha256_bytes((self.tmp / "archives" / "main-1.0.0.tgz").read_bytes())
        dep_sha = sha256_bytes((self.tmp / "archives" / "dep-1.0.0.tgz").read_bytes())
        self.assertEqual(record["packageBlobs"], [dep_sha])
        cleanup = mgr.cleanup(ID, prune_blobs=True)
        self.assertEqual(cleanup["removedVersions"], [])
        self.assertTrue((blob_dir / main_sha).is_file())
        self.assertTrue((blob_dir / dep_sha).is_file())
        mgr.uninstall(ID)
        mgr.cleanup(None, prune_blobs=True)
        self.assertFalse((blob_dir / main_sha).exists())
        self.assertFalse((blob_dir / dep_sha).exists())
        self.assertCleanTemps()

    def test_identity_checksum_and_dependency_failures_clean_up(self):
        good_index, good_map = self.build_pair("1.0.0")
        mgr, _ = self.manager(good_index, good_map)
        mgr.install(ID, "1.0.0", VARIANT)
        old_blob = sha256_bytes((self.tmp / "archives" / "main-1.0.0.tgz").read_bytes())
        old_dep_blob = sha256_bytes((self.tmp / "archives" / "dep-1.0.0.tgz").read_bytes())
        cases = [
            ("2.0.0", {"main_kw": {"package_version": "9.9.9"}}, E.InstallVerificationError),
            ("3.0.0", {"dep_sha": "0" * 64}, E.ChecksumMismatch),
            ("4.0.0", {"main_integrity": "sha512-" + base64.b64encode(b"x" * 64).decode()},
             E.ChecksumMismatch),
            ("5.0.0", {"dep_integrity": "sha512-" + base64.b64encode(b"y" * 64).decode()},
             E.ChecksumMismatch),
        ]
        for version, over, exc_type in cases:
            with self.subTest(version=version):
                index, fetch_map = self.build_pair(version, **over)
                bad_mgr, _ = self.manager(index, fetch_map)
                with self.assertRaises(exc_type):
                    bad_mgr.install(ID, version, VARIANT)
                self.assertFalse((self.root / ID / "versions" / version).exists())
                self.assertEqual(bad_mgr.resolve(ID).version, "1.0.0")
                blob_names = {p.name for p in (self.root / "cache" / "blobs").iterdir()}
                self.assertIn(old_blob, blob_names)
                self.assertIn(old_dep_blob, blob_names)
                main_sha = sha256_bytes(
                    (self.tmp / "archives" / f"main-{version}.tgz").read_bytes())
                self.assertNotIn(main_sha, blob_names)
                if version == "5.0.0":
                    dep_sha = sha256_bytes(
                        (self.tmp / "archives" / f"dep-{version}.tgz").read_bytes())
                    self.assertNotIn(dep_sha, blob_names)
                self.assertCleanTemps()
        self.assertFalse((self.root / ID / "versions" / "2.0.0").exists())

    def test_symlinked_package_entry_is_rejected(self):
        index, fetch_map = self.build_pair("1.0.0", main_kw={"symlink": "dist/link.js"})
        mgr, _ = self.manager(index, fetch_map)
        with self.assertRaises(E.UnsafeArchive):
            mgr.install(ID, "1.0.0", VARIANT)
        self.assertFalse((self.root / ID / "versions" / "1.0.0").exists())
        self.assertFalse((self.root / ID / "versions").exists())
        self.assertCleanTemps()

    def test_version_switch_rollback_and_serialized_concurrent_install(self):
        index1, map1 = self.build_pair("1.0.0", dep_version="2.0.0")
        mgr, fetch = self.manager(index1, map1)
        mgr.install(ID, "1.0.0", VARIANT)
        index2, map2 = self.build_pair("2.0.0", dep_version="2.0.0")
        mgr2, fetch2 = self.manager(index2, map2)
        mgr2.install(ID, "2.0.0", VARIANT)
        state = mgr2.snapshot(ID)["components"][ID]
        self.assertEqual(state["active"], {"version": "2.0.0", "variant": VARIANT})
        self.assertEqual(state["previous"], {"version": "1.0.0", "variant": VARIANT})
        self.assertTrue((self.root / ID / "versions" / "1.0.0" / VARIANT / "node_modules"
                         / "@demo" / "dep" / "package.json").is_file())
        rolled = mgr2.rollback(ID)
        self.assertEqual(rolled.version, "1.0.0")
        self.assertIn("1.0.0", str(mgr2.resolve(ID).entry))
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker():
            barrier.wait(timeout=5)
            try:
                results.append(mgr2.install(ID, "2.0.0", VARIANT))
            except Exception as exc:  # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(1 for r in results if r.already_active), 1)
        self.assertEqual(sum(1 for r in results if r.reused), 2)
        self.assertEqual(sum(1 for r in results if r.switched), 1)
        self.assertEqual(len(list((self.root / ID / "versions").iterdir())), 2)
        busy = C.ComponentManager(root=self.root, index=index2, tlh_version="0.4.0",
                                  platform="win32", arch="x64", fetch=StaticFetch(map2),
                                  lock_timeout=0.05)
        with mgr2.store.component_lock(ID, 1.0):
            with self.assertRaises(E.ComponentBusy):
                busy.install(ID, "2.0.0", VARIANT)
        self.assertCleanTemps()


class PythonPackageInstallCase(PackageInstallCase):
    def test_python_wheels_install_into_isolated_site_packages(self):
        main_path, main_bytes = self.wheel("archives/demo_pkg-1.0.0.whl", "demo-pkg", "1.0.0",
                                           "demo_pkg")
        dep_path, dep_bytes = self.wheel("archives/demo_dep-2.0.0.whl", "demo-dep", "2.0.0",
                                        "demo_dep")
        main_url = "https://example.invalid/demo_pkg-1.0.0.whl"
        dep_url = "https://example.invalid/demo_dep-2.0.0.whl"
        body = {
            "platform": "win32", "arch": "x64", "backend": "python",
            "url": main_url, "size": len(main_bytes), "sha256": sha256_bytes(main_bytes),
            "installType": "python-package",
            "entry": "site-packages/demo_pkg/__init__.py",
            "files": ["site-packages/demo_pkg/__init__.py",
                      "site-packages/demo_dep/__init__.py"],
            "command": ["python", "{entry}"], "stripComponents": 0,
            "installTo": "site-packages",
            "package": {"manager": "pypi", "name": "demo-pkg", "version": "1.0.0",
                        "integrity": sri(main_bytes)},
            "dependencies": [{"name": "demo-dep", "version": "2.0.0", "url": dep_url,
                              "size": len(dep_bytes), "sha256": sha256_bytes(dep_bytes),
                              "integrity": sri(dep_bytes), "installTo": "site-packages",
                              "stripComponents": 0}],
        }
        index = {"schemaVersion": 1, "components": [{
            "id": ID, "versions": [{"version": "1.0.0", "variants": {VARIANT: body}}]}]}
        mgr, _ = self.manager(index, {main_url: main_path, dep_url: dep_path})
        result = mgr.install(ID, "1.0.0", VARIANT)
        version_dir = Path(result.path)
        self.assertTrue((version_dir / "site-packages" / "demo_pkg" / "__init__.py").is_file())
        self.assertTrue((version_dir / "site-packages" / "demo_dep" / "__init__.py").is_file())
        self.assertTrue((version_dir / "site-packages" / "demo_pkg-1.0.0.dist-info"
                         / "METADATA").is_file())
        self.assertEqual(mgr.resolve(ID).command[0], "python")

    def test_python_identity_mismatch_fails_without_registration(self):
        main_path, main_bytes = self.wheel("archives/bad_pkg-1.0.0.whl", "demo-pkg", "1.0.0",
                                           "demo_pkg")
        dep_path, dep_bytes = self.wheel("archives/demo_dep-2.0.0.whl", "demo-dep", "2.0.0",
                                        "demo_dep")
        main_url = "https://example.invalid/bad_pkg-1.0.0.whl"
        dep_url = "https://example.invalid/demo_dep-2.0.0.whl"
        body = {
            "platform": "win32", "arch": "x64",
            "url": main_url, "size": len(main_bytes), "sha256": sha256_bytes(main_bytes),
            "installType": "python-package", "entry": "site-packages/demo_pkg/__init__.py",
            "command": ["python", "{entry}"], "stripComponents": 0, "installTo": "site-packages",
            "package": {"manager": "pypi", "name": "demo-pkg", "version": "9.9.9"},
            "dependencies": [{"name": "demo-dep", "version": "2.0.0", "url": dep_url,
                              "size": len(dep_bytes), "sha256": sha256_bytes(dep_bytes),
                              "installTo": "site-packages"}],
        }
        index = {"schemaVersion": 1, "components": [{
            "id": ID, "versions": [{"version": "1.0.0", "variants": {VARIANT: body}}]}]}
        mgr, _ = self.manager(index, {main_url: main_path, dep_url: dep_path})
        with self.assertRaises(E.InstallVerificationError):
            mgr.install(ID, "1.0.0", VARIANT)
        self.assertFalse((self.root / ID / "versions" / "1.0.0").exists())
        self.assertEqual(mgr.snapshot()["components"], {})
        self.assertCleanTemps()


class ZipModeAndSuggestionCase(PackageInstallCase):
    def test_zip_permission_only_mode_is_regular_file(self):
        archive = self.tmp / "mode.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            info = zipfile.ZipInfo("bin/tool.exe")
            info.create_system = 3
            info.external_attr = 0o600 << 16
            zf.writestr(info, b"MZ tool")
        dest = self.tmp / "out"
        stats = A.extract_zip(archive, dest)
        self.assertEqual(stats["files"], 1)
        self.assertEqual((dest / "bin" / "tool.exe").read_bytes(), b"MZ tool")

    def test_suggestion_never_writes_mcp_config_and_validates_roots(self):
        index, fetch_map = self.build_pair()
        mgr, _ = self.manager(index, fetch_map)
        mgr.install(ID, "1.0.0", VARIANT)
        self.assertEqual(mgr.mcp_suggestion(ID, roots=[])["entry"],
                         str(mgr.resolve(ID).entry))
        data_dir = self.tmp / "data"
        data_dir.mkdir()
        sentinel = data_dir / "mcp-servers.json"
        sentinel.write_text('{"servers":[]}', encoding="utf-8")
        mgr.mcp_suggestion(ID, roots=[])
        self.assertEqual(sentinel.read_text(encoding="utf-8"), '{"servers":[]}')
        file_root = self.tmp / "not-a-dir.txt"
        file_root.write_text("x", encoding="utf-8")
        with self.assertRaises(E.ComponentSpecError):
            mgr.mcp_suggestion(ID, [str(file_root)])
        with self.assertRaises(E.ComponentSpecError):
            mgr.mcp_suggestion(ID, ["relative/root"])
        override, override_map = self.build_pair("3.0.0")
        override_mgr, _ = self.manager(override, override_map)
        override_mgr.install(ID, "3.0.0", VARIANT,
                             post_install={"mcp-config": lambda ctx: None})
        version_dir = self.root / ID / "versions" / "3.0.0" / VARIANT
        self.assertFalse((version_dir / PKG.SUGGESTION_FILE).exists())


if __name__ == "__main__":
    unittest.main()
