# -*- coding: utf-8 -*-
"""TLH 自更新助手内核测试：SemVer/检查/暂存幂等/健康回滚/previous 回滚/状态序列化。

全部使用 tmp 组件根、tmp 安装根、本地 zip 与假索引/假下载器；不联网、不启动进程、
不执行任何被更新代码，也不真正替换安装根里的文件。
"""
import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core import component_errors as E  # noqa: E402
from core import components as C  # noqa: E402
from core.component_model import detect_platform, infer_variant  # noqa: E402
from core.update_assistant import (  # noqa: E402
    UpdateAssistant, UpdateAssistantError, UpdatePlanError, compare_semver, parse_semver,
    semver_key,
)

PLATFORM, ARCH = detect_platform()
VARIANT = f"{PLATFORM}-{ARCH}-cpu"
OTHER_VARIANT = "linux-x64-cpu" if PLATFORM != "linux" else "win-x64-cpu"
ID = "tlh"
LINK_VARIANT = f"{PLATFORM}-{ARCH}-link"
BASE_FILES = ("bin/tlh.exe", "panel/app.py")


def make_index(versions, *, recommended=None, component_id=ID):
    component = {"id": component_id, "name": "TLH", "category": "app", "versions": versions}
    if recommended:
        component["recommended"] = recommended
    return {"schemaVersion": 1, "components": [component]}


def variant_spec(archive=None, *, variant=VARIANT, install_type="archive",
                 entry="bin/tlh.exe", files=BASE_FILES, post_install=(),
                 requires=None, url=None, mirrors=()):
    inferred = infer_variant(variant) or ("", "")
    spec = {
        "platform": inferred[0], "arch": inferred[1], "backend": inferred[2],
        "installType": install_type, "entry": entry, "files": list(files),
        "command": ["{entry}"], "postInstall": list(post_install),
        "requires": dict(requires or {}), "mirrors": list(mirrors),
    }
    if install_type == "link-only":
        spec.update({"url": url or "", "size": 0, "sha256": ""})
    else:
        data = Path(archive).read_bytes()
        spec.update({
            "url": url or f"https://example.invalid/{Path(archive).name}",
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        })
    return spec


def version_entry(version, variants, *, notes="", released_at=""):
    return {"version": version, "releasedAt": released_at, "notes": notes, "variants": variants}


class FakeFetch:
    def __init__(self, mapping, calls, fail=()):
        self.mapping = dict(mapping)
        self.calls = calls
        self.fail = set(fail)

    def __call__(self, url, dest, *, max_bytes, cancel):
        self.calls.append(url)
        if url in self.fail or url not in self.mapping:
            raise RuntimeError("offline fetch in test")
        data = Path(self.mapping[url]).read_bytes()
        Path(dest).write_bytes(data)
        return len(data)


class TlhUpdateCase(unittest.TestCase):
    """公共夹具：tmp 目录、本地 zip、可注入管理器/下载器；本身不含测试方法。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-update-assistant-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.archives = self.tmp / "archives"
        self.archives.mkdir()
        self.components = self.tmp / "components"
        self.install_root = self.tmp / "install"
        (self.install_root / "panel" / "data").mkdir(parents=True)
        (self.install_root / "bin").mkdir()
        (self.install_root / "bin" / "tlh.exe").write_bytes(b"old-exe")
        (self.install_root / "panel" / "app.py").write_bytes(b"old-app")
        (self.install_root / "panel" / "data" / "keep.json").write_bytes(b"keep-data")
        self.fetch_calls = []
        self.post_install_calls = []

    # ---- 夹具 ----
    def zip_archive(self, name, entries):
        path = self.archives / name
        with zipfile.ZipFile(path, "w") as zf:
            for rel, data in entries.items():
                info = zipfile.ZipInfo(rel)
                info.create_system = 3
                mode = 0o755 if rel.endswith((".exe", ".sh")) else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                zf.writestr(info, data)
        return path

    def tlh_archive(self, name, tag):
        entries = {"bin/tlh.exe": f"{tag}-exe".encode(), "panel/app.py": f"{tag}-app".encode()}
        if tag == "new":
            entries.update({
                "web/index.html": b"new-web",
                "panel/data/keep.json": b"new-data-must-not-apply",
                "__pycache__/junk.pyc": b"pyc",
            })
        return self.zip_archive(name, entries)

    def manager_for(self, index, mapping, *, fail_urls=()):
        self.fetch = FakeFetch(mapping, self.fetch_calls, fail_urls)
        self.manager = C.ComponentManager(
            root=self.components, index=index, tlh_version="0.3.1",
            platform=PLATFORM, arch=ARCH, fetch=self.fetch,
            post_install={"evil": lambda ctx: self.post_install_calls.append(ctx.version)},
            lock_timeout=5.0,
        )
        self.assistant = UpdateAssistant(manager=self.manager, install_root=self.install_root,
                                         health_check=None)
        return self.manager, self.assistant

    def standard_fixture(self, *, with_post=False, with_bad=False):
        old = self.tlh_archive("tlh-1.0.0.zip", "old")
        new = self.tlh_archive("tlh-1.1.0.zip", "new")
        mapping = {}
        versions = []
        for version, archive, notes in (("1.0.0", old, "old"), ("1.1.0", new, "new")):
            spec = variant_spec(archive)
            mapping[spec["url"]] = archive
            versions.append(version_entry(version, {VARIANT: spec}, notes=notes))
        fail = set()
        if with_bad:
            bad = self.tlh_archive("tlh-1.2.0.zip", "bad")
            spec = variant_spec(bad)
            mapping[spec["url"]] = bad
            fail.add(spec["url"])
            versions.append(version_entry("1.2.0", {VARIANT: spec}, notes="bad download"))
        if with_post:
            post = self.tlh_archive("tlh-1.3.0.zip", "post")
            spec = variant_spec(post, post_install=["evil"])
            mapping[spec["url"]] = post
            versions.append(version_entry("1.3.0", {VARIANT: spec}, notes="postInstall"))
        index = make_index(versions, recommended={"version": "1.1.0", "variant": VARIANT})
        self.old_archive, self.new_archive = old, new
        self.manager_for(index, mapping, fail_urls=fail)
        return index, mapping

    def install_old(self):
        return self.manager.install(ID, "1.0.0", VARIANT)


class SemVerAndCheckTests(TlhUpdateCase):
    def test_check_links_follow_configured_mirror_order(self):
        good = self.tlh_archive("tlh-0.4.0.zip", "new")
        m1 = "https://gh-proxy.com/tlh.zip"
        m2 = "https://gh-proxy.org/tlh.zip"
        index = make_index([version_entry(
            "0.4.0", {VARIANT: variant_spec(good, mirrors=[m1, m2])})])
        self.manager_for(index, {})
        with mock.patch.dict(os.environ, {"TLH_COMPONENTS_MIRROR_ORDER": "gh-proxy.org"}):
            result = self.assistant.check("0.3.1", index)
        self.assertEqual(result["latest"]["links"][VARIANT]["mirrors"], [m2, m1])
        self.assertEqual(result["latest"]["variants"][0]["mirrors"], [m2, m1])

    def test_semver_ordering_and_non_version_tags(self):
        self.assertEqual(compare_semver("0.4.0", "0.3.10"), 1)
        self.assertEqual(compare_semver("1.0.0", "1.0.0-rc.1"), 1)
        self.assertEqual(compare_semver("1.0.0-rc.2", "1.0.0-rc.10"), -1)
        self.assertEqual(compare_semver("1.0.0-alpha", "1.0.0-alpha.1"), -1)
        self.assertEqual(compare_semver("1.0.0+build.1", "1.0.0"), 0)
        self.assertEqual(compare_semver("v0.5.0", "0.5.0"), 0)
        empty_index = {"schemaVersion": 1, "components": []}
        public = UpdateAssistant(root=self.components, index=empty_index,
                                 install_root=self.install_root)
        self.assertIsInstance(public, UpdateAssistant)
        for tag in ("latest", "nightly", "0.4", "01.2.3", "release-1.2.3", "1.0.0-01", ""):
            self.assertIsNone(parse_semver(tag), tag)
        with self.assertRaises(UpdateAssistantError):
            semver_key("nightly")

    def test_check_returns_candidates_links_notes_and_compatibility(self):
        good = self.tlh_archive("tlh-0.4.0.zip", "new")
        variants = {
            VARIANT: variant_spec(good, mirrors=["https://mirror.invalid/tlh.zip"]),
            OTHER_VARIANT: variant_spec(good, variant=OTHER_VARIANT),
            f"{PLATFORM}-{ARCH}-post": variant_spec(
                good, variant=f"{PLATFORM}-{ARCH}-post", post_install=["generate-config"]),
        }
        versions = [
            version_entry("0.3.0", {VARIANT: variant_spec(good)}),
            version_entry("0.3.1", {VARIANT: variant_spec(good)}),
            version_entry("0.3.10", {VARIANT: variant_spec(good)}),
            version_entry("0.4.0", variants, notes="new release", released_at="2027-01-02"),
            version_entry("0.4.0-rc.1", {VARIANT: variant_spec(good)}, notes="rc"),
            version_entry("latest", {VARIANT: variant_spec(good)}),
            version_entry("nightly", {VARIANT: variant_spec(good)}),
        ]
        index = make_index(versions, recommended={"version": "0.4.0", "variant": VARIANT})
        self.manager_for(index, {})
        result = self.assistant.check("0.3.1", index)
        self.assertTrue(result["ok"])
        self.assertTrue(result["updateAvailable"])
        self.assertFalse(result["networkUsed"])
        self.assertEqual(self.fetch_calls, [])
        self.assertEqual(result["ignoredTags"], ["latest", "nightly"])
        self.assertEqual([item["version"] for item in result["candidates"]],
                         ["0.4.0", "0.4.0-rc.1", "0.3.10"])
        latest = result["latest"]
        self.assertEqual(latest["version"], "0.4.0")
        self.assertEqual(latest["notes"], "new release")
        self.assertEqual(latest["releasedAt"], "2027-01-02")
        self.assertTrue(latest["compatible"])
        self.assertEqual(latest["compatibleVariants"], [VARIANT])
        self.assertEqual(latest["links"][VARIANT]["url"],
                         f"https://example.invalid/{good.name}")
        self.assertEqual(latest["links"][VARIANT]["mirrors"],
                         ["https://mirror.invalid/tlh.zip"])
        by_name = {item["name"]: item for item in latest["variants"]}
        self.assertTrue(by_name[VARIANT]["compatible"])
        self.assertFalse(by_name[OTHER_VARIANT]["compatible"])
        self.assertTrue(by_name[OTHER_VARIANT]["reasons"])
        self.assertFalse(by_name[f"{PLATFORM}-{ARCH}-post"]["compatible"])
        self.assertTrue(any("postInstall" in reason
                            for reason in by_name[f"{PLATFORM}-{ARCH}-post"]["reasons"]))

    def test_check_no_update_returns_empty_and_accepts_index_objects(self):
        archive = self.tlh_archive("tlh-1.0.0.zip", "old")
        versions = [version_entry("1.0.0", {VARIANT: variant_spec(archive)})]
        for tag in ("latest", "nightly"):
            versions.append(version_entry(tag, {VARIANT: variant_spec(archive)}))
        index = make_index(versions)
        self.manager_for(index, {})
        from core.component_index import ComponentIndex
        for candidate_index in (index, ComponentIndex.from_dict(index)):
            result = self.assistant.check("9.9.9", candidate_index)
            self.assertFalse(result["updateAvailable"])
            self.assertEqual(result["candidates"], [])
            self.assertIsNone(result["latest"])
            self.assertIsNone(result["bestCompatible"])
        latest_old = self.assistant.check("1.0.0", index)
        self.assertFalse(latest_old["updateAvailable"])

    def test_check_marks_missing_component_requirement_incompatible(self):
        archive = self.tlh_archive("tlh-1.1.0.zip", "new")
        variants = {
            VARIANT: variant_spec(archive, requires={"components": {"llama.cpp": ">=1.0"}}),
        }
        index = make_index([version_entry("1.1.0", variants, notes="needs runtime")])
        self.manager_for(index, {})
        result = self.assistant.check("1.0.0", index)
        variant = result["latest"]["variants"][0]
        self.assertFalse(variant["compatible"])
        self.assertTrue(any("llama.cpp" in reason for reason in variant["reasons"]))
        self.assertIsNone(result["bestCompatible"])

    def test_check_rejects_non_semver_current_version(self):
        index = make_index([version_entry("1.0.0", {VARIANT: variant_spec(
            self.tlh_archive("tlh-1.0.0.zip", "old"))})])
        self.manager_for(index, {})
        with self.assertRaises(UpdateAssistantError):
            self.assistant.check("latest", index)


class StageAndRollbackTests(TlhUpdateCase):
    def test_stage_switches_active_without_touching_install_root(self):
        self.standard_fixture()
        before = self.manager.snapshot(ID)
        self.assertIsNone(before["components"].get(ID))
        self.install_old()
        result = self.assistant.stage("1.1.0", VARIANT)
        self.assertTrue(result["ok"])
        self.assertTrue(result["staged"])
        self.assertEqual(result["status"], "staged")
        self.assertEqual(result["healthStatus"], "pending")
        self.assertTrue(result["healthPending"])
        self.assertEqual(result["active"], {"version": "1.1.0", "variant": VARIANT})
        self.assertEqual(result["previousActive"], {"version": "1.0.0", "variant": VARIANT})
        self.assertTrue(result["switched"])
        self.assertTrue(result["installed"])
        self.assertFalse(result["alreadyActive"])
        staged_dir = self.components / ID / "versions" / "1.1.0" / VARIANT
        self.assertTrue((staged_dir / "bin" / "tlh.exe").is_file())
        self.assertEqual((staged_dir / "bin" / "tlh.exe").read_bytes(), b"new-exe")
        # 运行中的安装根一个字节都没变
        self.assertEqual((self.install_root / "bin" / "tlh.exe").read_bytes(), b"old-exe")
        self.assertEqual((self.install_root / "panel" / "app.py").read_bytes(), b"old-app")
        self.assertEqual((self.install_root / "panel" / "data" / "keep.json").read_bytes(),
                         b"keep-data")
        self.assertFalse((self.install_root / "web" / "index.html").exists())
        self.assertEqual(len(self.fetch_calls), 2)
        # 侧车记录位于组件根下，不在 panel/data
        sidecar = self.components / ".update-assistant" / f"{ID}.json"
        self.assertTrue(sidecar.is_file())
        record = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "staged")
        self.assertEqual(record["healthStatus"], "pending")
        self.assertEqual(record["staged"]["version"], "1.1.0")
        self.assertFalse((self.install_root / "panel" / "data" / "tlh.json").exists())

    def test_stage_same_active_target_is_idempotent(self):
        self.standard_fixture()
        self.install_old()
        first = self.assistant.stage("1.1.0", VARIANT)
        record_first = self.assistant.status()["staged"]
        fetch_count = len(self.fetch_calls)
        second = self.assistant.stage("1.1.0", VARIANT)
        record_second = self.assistant.status()["staged"]
        self.assertTrue(first["alreadyActive"] is False)
        self.assertTrue(second["alreadyActive"])
        self.assertFalse(second["switched"])
        self.assertFalse(second["installed"])
        self.assertTrue(second["healthPending"])
        self.assertEqual(second["active"], {"version": "1.1.0", "variant": VARIANT})
        self.assertEqual(second["previousActive"], {"version": "1.0.0", "variant": VARIANT})
        self.assertEqual(len(self.fetch_calls), fetch_count)
        self.assertEqual(record_second["stagedAt"], record_first["stagedAt"])
        self.assertEqual(record_second["status"], "staged")
        versions = sorted(p.name for p in (self.components / ID / "versions").iterdir())
        self.assertEqual(versions, ["1.0.0", "1.1.0"])

    def test_stage_failure_keeps_old_active(self):
        self.standard_fixture(with_bad=True)
        self.install_old()
        self.assistant.stage("1.1.0", VARIANT)
        with self.assertRaises(E.ComponentError):
            self.assistant.stage("1.2.0", VARIANT)
        state = self.assistant.status()
        self.assertEqual(state["active"], {"version": "1.1.0", "variant": VARIANT})
        self.assertEqual(state["previous"], {"version": "1.0.0", "variant": VARIANT})
        self.assertEqual(state["staged"]["staged"]["version"], "1.1.0")
        self.assertEqual(state["staged"]["healthStatus"], "pending")
        self.assertFalse((self.components / ID / "versions" / "1.2.0").exists())
        self.assertEqual((self.install_root / "bin" / "tlh.exe").read_bytes(), b"old-exe")

    def test_stage_rejects_post_install_and_does_not_run_code(self):
        self.standard_fixture(with_post=True)
        self.install_old()
        with self.assertRaises(UpdateAssistantError):
            self.assistant.stage("1.3.0", VARIANT)
        self.assertEqual(self.post_install_calls, [])
        self.assertEqual(self.assistant.status()["active"],
                         {"version": "1.0.0", "variant": VARIANT})
        self.assertFalse((self.components / ID / "versions" / "1.3.0").exists())

    def test_stage_link_only_uses_link_and_plan_is_state_only(self):
        old = self.tlh_archive("tlh-1.0.0.zip", "old")
        link_spec = variant_spec(None, variant=LINK_VARIANT, install_type="link-only",
                                 url="", files=BASE_FILES)
        versions = [
            version_entry("1.0.0", {VARIANT: variant_spec(old)}),
            version_entry("2.0.0", {LINK_VARIANT: link_spec}),
        ]
        index = make_index(versions)
        mapping = {variant_spec(old)["url"]: old}
        self.manager_for(index, mapping)
        self.install_old()
        external = self.tmp / "external-tlh"
        (external / "bin").mkdir(parents=True)
        (external / "bin" / "tlh.exe").write_bytes(b"external-exe")
        (external / "bin" / "tlh.exe").chmod(0o755)
        (external / "panel").mkdir()
        (external / "panel" / "app.py").write_bytes(b"external-app")
        result = self.assistant.stage("2.0.0", LINK_VARIANT, path=str(external))
        self.assertEqual(result["installType"], "link-only")
        self.assertEqual(result["active"], {"version": "2.0.0", "variant": LINK_VARIANT})
        self.assertEqual(Path(result["stagedPath"]).resolve(), external.resolve())
        self.assertFalse((self.components / ID / "versions" / "2.0.0").exists())
        plan = self.assistant.apply_after_exit(self.install_root)["plan"]
        self.assertEqual(plan["installType"], "link-only")
        self.assertEqual(plan["mode"], "state-only")
        self.assertEqual(plan["files"], [])
        self.assertIsNone(plan["restart"])
        from core.update_assistant_plan import validate_plan
        info = validate_plan(plan)
        self.assertEqual(info["mode"], "state-only")
        self.assertEqual(len(info["files"]), 0)

    def test_health_missing_check_does_not_claim_health(self):
        self.standard_fixture()
        self.install_old()
        self.assistant.stage("1.1.0", VARIANT)
        result = self.assistant.verify_health("1.1.0")
        self.assertFalse(result["ok"])
        self.assertFalse(result["healthy"])
        self.assertFalse(result["checked"])
        self.assertFalse(result["rolledBack"])
        self.assertEqual(result["code"], "health_check_missing")
        state = self.assistant.status()
        self.assertEqual(state["active"], {"version": "1.1.0", "variant": VARIANT})
        self.assertEqual(state["health"]["status"], "unverified")
        self.assertFalse(state["health"]["healthy"])

    def test_health_success_updates_sidecar_without_switching(self):
        self.standard_fixture()
        self.install_old()
        self.assistant.stage("1.1.0", VARIANT)
        seen = {}

        def check(ctx):
            seen["version"] = ctx.version
            seen["variant"] = ctx.variant
            seen["install_type"] = ctx.install_type
            return {"ok": True, "healthy": True}

        result = self.assistant.verify_health("1.1.0", check)
        self.assertTrue(result["ok"])
        self.assertTrue(result["healthy"])
        self.assertTrue(result["checked"])
        self.assertFalse(result["rolledBack"])
        self.assertEqual(seen, {"version": "1.1.0", "variant": VARIANT, "install_type": "archive"})
        state = self.assistant.status()
        self.assertEqual(state["active"], {"version": "1.1.0", "variant": VARIANT})
        self.assertEqual(state["health"]["status"], "healthy")
        self.assertTrue(state["health"]["verified"])
        zero_arg = self.assistant.verify_health("1.1.0", lambda: True)
        self.assertTrue(zero_arg["healthy"])

    def test_health_failure_rolls_back_to_previous(self):
        self.standard_fixture()
        self.install_old()
        self.assistant.stage("1.1.0", VARIANT)
        result = self.assistant.verify_health("1.1.0", lambda: False)
        self.assertFalse(result["ok"])
        self.assertFalse(result["healthy"])
        self.assertTrue(result["rolledBack"])
        self.assertEqual(result["code"], "health_check_failed")
        state = self.assistant.status()
        self.assertEqual(state["active"], {"version": "1.0.0", "variant": VARIANT})
        self.assertEqual(state["previous"], {"version": "1.1.0", "variant": VARIANT})
        self.assertEqual(state["staged"]["status"], "rolled-back")
        self.assertEqual(state["staged"]["healthStatus"], "failed")
        self.assertEqual(state["staged"]["rolledBackFrom"]["version"], "1.1.0")

    def test_health_callback_exception_is_failure_and_rolls_back(self):
        self.standard_fixture()
        self.install_old()
        self.assistant.stage("1.1.0", VARIANT)

        def explode():
            raise RuntimeError("health boom")

        result = self.assistant.verify_health("1.1.0", explode)
        self.assertFalse(result["healthy"])
        self.assertTrue(result["rolledBack"])
        self.assertIn("RuntimeError", result["error"])
        self.assertEqual(self.assistant.status()["active"]["version"], "1.0.0")
        self.assertEqual(self.assistant.status()["previous"]["version"], "1.1.0")

    def test_health_mismatched_active_does_not_rollback(self):
        self.standard_fixture()
        self.install_old()
        result = self.assistant.verify_health("9.9.9", lambda: True)
        self.assertFalse(result["ok"])
        self.assertFalse(result["checked"])
        self.assertFalse(result["rolledBack"])
        self.assertEqual(result["code"], "active_version_mismatch")
        self.assertEqual(self.assistant.status()["active"]["version"], "1.0.0")

    def test_rollback_previous_and_explicit_missing_errors(self):
        self.standard_fixture()
        with self.assertRaises(E.ComponentNotInstalled):
            self.assistant.rollback()
        self.install_old()
        with self.assertRaises(E.NoPreviousVersion):
            self.assistant.rollback()
        self.assistant.stage("1.1.0", VARIANT)
        result = self.assistant.rollback()
        self.assertTrue(result["ok"])
        state = self.assistant.status()
        self.assertEqual(state["active"], {"version": "1.0.0", "variant": VARIANT})
        self.assertEqual(state["previous"], {"version": "1.1.0", "variant": VARIANT})
        self.assertEqual(state["staged"]["status"], "rolled-back")
        self.assertEqual(result["active"], state["active"])

    def test_status_serializable_and_missing_component_is_explicit(self):
        self.standard_fixture()
        fresh = self.assistant.status()
        self.assertTrue(fresh["ok"])
        self.assertFalse(fresh["installed"])
        self.assertEqual(fresh["state"], "not_installed")
        self.assertIsNone(fresh["active"])
        self.assertFalse(fresh["pinned"])
        self.assertFalse(fresh["verified"])
        self.assertEqual(fresh["health"]["status"], "missing")
        self.assertEqual(fresh["code"], "component_not_installed")
        with self.assertRaises(E.ComponentNotInstalled):
            self.assistant.status(strict=True)
        self.install_old()
        self.assistant.stage("1.1.0", VARIANT)
        state = self.assistant.status()
        for key in ("active", "previous", "pinned", "verified", "staged",
                    "stagedMatchesActive", "health", "snapshot", "installedVersions"):
            self.assertIn(key, state)
        self.assertTrue(state["installed"])
        self.assertTrue(state["pinned"] is False)
        self.assertTrue(state["stagedMatchesActive"])
        self.assertEqual(state["health"]["status"], "pending")
        text = json.dumps(state, ensure_ascii=False)
        self.assertIn("1.1.0", text)
        self.assertIn(ID, state["snapshot"]["components"])
        with self.assertRaises(E.ComponentSpecError):
            UpdateAssistant(manager=self.manager, component_id="bad id not valid")
        other = UpdateAssistant(manager=self.manager, component_id="llama.cpp",
                                install_root=self.install_root)
        self.assertFalse(other.status()["installed"])


if __name__ == "__main__":
    unittest.main()
