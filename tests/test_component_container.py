# -*- coding: utf-8 -*-
"""容器组件安装测试：固定镜像摘要、运行时探测、日志、失败清理、签名策略与回滚。"""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import component_errors as E  # noqa: E402
from core import components as C  # noqa: E402
from core.component_process import ProcessResult, ProcessTimeout  # noqa: E402

ID = "mcp.demo"
VARIANT = "win-x64-cpu"
DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
IMAGE_A = "example.invalid/demo@sha256:" + DIGEST_A
IMAGE_B = "example.invalid/demo@sha256:" + DIGEST_B


class FakeContainer:
    def __init__(self, present=None, version="Docker version 27.0.0"):
        self.present = dict(present or {})
        self.calls = []
        self.version = version
        self.pull_digest = {}
        self.inspect_digest = {}
        self.pull_failure = ""
        self.pull_timeout = False
        self.pull_cancel = None
        self.pull_hook = None

    def add(self, image, digest):
        self.present[image] = digest

    def __call__(self, argv, *, timeout, cancel, log_path, capture):
        self.calls.append(list(argv))
        if len(argv) == 2 and argv[1] == "--version":
            return ProcessResult(0, self.version)
        if argv[1:3] == ["image", "inspect"]:
            image = argv[-1]
            if image not in self.present:
                return ProcessResult(1, "Error: No such image: " + image)
            digest = self.inspect_digest.get(image, self.present[image])
            data = {"RepoDigests": [image.split("@", 1)[0] + "@sha256:" + digest],
                    "Size": 123456}
            return ProcessResult(0, json.dumps(data))
        if argv[1] == "pull":
            if self.pull_hook is not None:
                self.pull_hook()
            if self.pull_timeout:
                raise ProcessTimeout("pull timeout")
            if self.pull_cancel is not None:
                self.pull_cancel.set()
                raise E.InstallCancelled("cancelled")
            if self.pull_failure:
                return ProcessResult(1, self.pull_failure)
            digest = self.pull_digest.get(argv[-1], self.present.get(argv[-1]))
            if digest:
                self.present[argv[-1]] = digest
            return ProcessResult(0, "")
        if argv[1:3] == ["image", "rm"]:
            self.present.pop(argv[-1], None)
            return ProcessResult(0, "")
        return ProcessResult(0, "")


def container_index(digests, command=("serve",), signature=None, post_install=(),
                    pull_timeout=None, operation_timeout=None):
    versions = []
    for version, digest in digests.items():
        container = {"image": "example.invalid/demo@sha256:" + digest,
                     "command": list(command)}
        if signature is not None:
            container["signature"] = signature
        if pull_timeout is not None:
            container["pullTimeout"] = pull_timeout
        if operation_timeout is not None:
            container["operationTimeout"] = operation_timeout
        versions.append({"version": version, "variants": {VARIANT: {
            "platform": "win32", "arch": "x64", "installType": "container",
            "files": ["container.json"], "postInstall": list(post_install),
            "container": container,
        }}})
    return {"schemaVersion": 1, "components": [{
        "id": ID, "name": "Demo", "category": "mcp", "versions": versions}]}


class ContainerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-container-")
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "components"
        self.addCleanup(self._tmp.cleanup)

    def manager(self, index, fake, **over):
        which = over.pop("container_which", lambda name: "C:/fake/bin/" + name + ".exe")
        verifier = over.pop("container_verifier", None)
        root = over.pop("root", self.root)
        return C.ComponentManager(
            root=root, index=index, platform="win32", arch="x64",
            lock_timeout=5.0, container_which=which, container_exec=fake,
            container_verifier=verifier, **over)

    def test_spec_requires_pinned_image_matching_digest_and_known_runtime(self):
        base = {"installType": "container", "entry": ""}
        for container in (
                {"image": "example.invalid/demo:latest"},
                {"image": "example.invalid/demo@sha256:" + "z" * 64},
                {"image": IMAGE_A, "digest": DIGEST_B},
                {"image": IMAGE_A, "runtimes": ["containerd"]}):
            body = dict(base, container=container)
            raw = {"schemaVersion": 1, "components": [{
                "id": ID, "versions": [{"version": "1.0.0",
                                        "variants": {VARIANT: body}}]}]}
            with self.assertRaises(E.ComponentSpecError, msg=container):
                C.ComponentManager(root=self.root, index=raw, platform="win32",
                                   arch="x64", container_which=lambda name: "")
        raw = {"schemaVersion": 1, "components": [{
            "id": ID, "versions": [{"version": "1.0.0", "variants": {VARIANT: {
                "installType": "container", "sha256": DIGEST_A,
                "container": {"image": IMAGE_A, "runtimes": ["podman", "docker"]},
            }}}]}]}
        mgr = C.ComponentManager(root=self.root, index=raw, platform="win32", arch="x64",
                                 container_which=lambda name: "")
        spec = mgr.index.variant(ID, "1.0.0", VARIANT)
        self.assertEqual(spec.sha256, DIGEST_A)
        self.assertEqual(spec.container["digest"], DIGEST_A)
        self.assertEqual(spec.container["runtimes"], ["podman", "docker"])
        self.assertEqual(spec.container["signature"], {"policy": "digest"})

    def test_missing_runtime_fails_closed_without_state(self):
        fake = FakeContainer()
        mgr = self.manager(container_index({"1.0.0": DIGEST_A}), fake,
                           container_which=lambda name: "")
        with self.assertRaises(E.ContainerRuntimeUnavailable) as ctx:
            mgr.install(ID, "1.0.0", VARIANT)
        self.assertEqual(ctx.exception.code, "container_runtime_unavailable")
        self.assertEqual(ctx.exception.details.get("runtimes"),
                         [{"runtime": "docker", "reason": "未找到可执行文件"},
                          {"runtime": "podman", "reason": "未找到可执行文件"}])
        self.assertEqual(mgr.snapshot()["components"], {})
        self.assertFalse((self.root / ID).exists())
        self.assertEqual(fake.calls, [])

    def test_install_pulls_verifies_and_records_manifest_log_and_command(self):
        fake = FakeContainer()
        fake.pull_digest[IMAGE_A] = DIGEST_A
        mgr = self.manager(container_index({"1.0.0": DIGEST_A}, command=("serve", "--stdio")),
                           fake)
        lease = mgr._resource_lease
        with mock.patch.object(mgr, "_resource_lease", wraps=lease) as resource:
            result = mgr.install(ID, "1.0.0", VARIANT)
        self.assertTrue(result.installed)
        self.assertTrue(result.switched)
        self.assertTrue(result.verified)
        self.assertEqual(result.install_type, "container")
        manifest = json.loads((Path(result.path) / "container.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["image"], IMAGE_A)
        self.assertEqual(manifest["imageDigest"], "sha256:" + DIGEST_A)
        self.assertEqual(manifest["command"], ["docker", "run", "--rm", "--pull=never",
                                               IMAGE_A, "serve", "--stdio"])
        record = mgr.snapshot(ID)["components"][ID]["installed"]["1.0.0"][VARIANT]
        self.assertEqual(record["installType"], "container")
        self.assertEqual(record["sha256"], DIGEST_A)
        self.assertEqual(record["entry"], "container.json")
        self.assertEqual(record["command"], manifest["command"])
        self.assertEqual(record["source"]["runtime"], "docker")
        self.assertEqual(record["source"]["image"], IMAGE_A)
        self.assertEqual(record["source"]["signature"]["status"], "digest-only")
        self.assertEqual(record["size"], 123456)
        pulls = [call for call in fake.calls if call[1:2] == ["pull"]]
        self.assertEqual(len(pulls), 1)
        self.assertNotIn("--privileged", record["command"])
        self.assertFalse(any("-v" in call or "--volume" in call or "--mount" in call
                             for call in fake.calls))
        log = (self.root / record["source"]["log"]).read_text(encoding="utf-8")
        self.assertIn("pull " + IMAGE_A, log)
        self.assertIn("image inspect", log)
        self.assertTrue(resource.called)
        self.assertEqual(resource.call_args.args[1], "container")
        self.assertEqual(mgr.resolve(ID).command[0], "C:/fake/bin/docker.exe")
        resolved = mgr.resolve(ID)
        self.assertEqual(resolved.command[1:], ("run", "--rm", "--pull=never", IMAGE_A,
                                                "serve", "--stdio"))
        self.assertEqual(mgr.snapshot()["schemaVersion"], 1)
        self.assertTrue(any(e.get("event") == "install" and e.get("installType") == "container"
                            for e in mgr.store.read_audit()))
        for base in (self.root / ID / "versions" / "1.0.0", self.root / ID):
            self.assertEqual(list(base.glob(".tmp-*")) if base.is_dir() else [], [])

    def test_existing_image_reused_without_pull_and_second_install_is_idempotent(self):
        fake = FakeContainer({IMAGE_A: DIGEST_A})
        mgr = self.manager(container_index({"1.0.0": DIGEST_A}), fake)
        first = mgr.install(ID, "1.0.0", VARIANT)
        self.assertTrue(first.installed)
        self.assertEqual([call for call in fake.calls if call[1:2] == ["pull"]], [])
        again = mgr.install(ID, "1.0.0", VARIANT)
        self.assertFalse(again.installed)
        self.assertTrue(again.reused)
        self.assertTrue(again.already_active)
        self.assertEqual(len([call for call in fake.calls if call[1:2] == ["pull"]]), 0)
        self.assertEqual(len([call for call in fake.calls if call[1:3] == ["image", "inspect"]]), 2)

    def test_digest_mismatch_after_pull_cleans_image_and_keeps_state_empty(self):
        fake = FakeContainer()
        fake.pull_digest[IMAGE_A] = DIGEST_A
        mgr = self.manager(container_index({"1.0.0": DIGEST_A}), fake)
        fake.inspect_digest[IMAGE_A] = DIGEST_B
        with self.assertRaises(E.ContainerVerificationError):
            mgr.install(ID, "1.0.0", VARIANT)
        self.assertTrue(any(call[1:3] == ["image", "rm"] for call in fake.calls))
        self.assertNotIn(IMAGE_A, fake.present)
        self.assertEqual(mgr.snapshot()["components"], {})
        self.assertFalse((self.root / ID / "versions").exists())
        failed = [e for e in mgr.store.read_audit() if e.get("event") == "install-failed"]
        self.assertEqual(failed[-1].get("code"), "container_verification_failed")

    def test_post_install_failure_removes_new_directory_and_image(self):
        fake = FakeContainer()
        fake.pull_digest[IMAGE_A] = DIGEST_A
        index = container_index({"1.0.0": DIGEST_A}, post_install=["hook"])

        def boom(ctx):
            raise RuntimeError("post install failed")

        mgr = self.manager(index, fake)
        with self.assertRaises(E.PostInstallError):
            mgr.install(ID, "1.0.0", VARIANT, post_install={"hook": boom})
        self.assertNotIn(IMAGE_A, fake.present)
        self.assertTrue(any(call[1:3] == ["image", "rm"] for call in fake.calls))
        self.assertEqual(mgr.snapshot()["components"], {})
        self.assertFalse((self.root / ID / "versions" / "1.0.0").exists())
        self.assertEqual(list((self.root / "cache" / "parts").glob("*.part"))
                         if (self.root / "cache" / "parts").is_dir() else [], [])

    def test_signature_policy_required_fails_closed_without_verifier(self):
        fake = FakeContainer({IMAGE_A: DIGEST_A})
        index = container_index({"1.0.0": DIGEST_A},
                                signature={"policy": "required", "algorithm": "cosign",
                                           "identity": "repo", "issuer": "https://issuer"})
        mgr = self.manager(index, fake)
        with self.assertRaises(E.ContainerSignatureUnavailable):
            mgr.install(ID, "1.0.0", VARIANT)
        self.assertEqual(mgr.snapshot()["components"], {})
        self.assertEqual([call for call in fake.calls if call[1:2] == ["pull"]], [])
        seen = []

        def verifier(image, digest, policy):
            seen.append((image, digest, policy))
            return {"verified": True}

        fake2 = FakeContainer({IMAGE_A: DIGEST_A})
        mgr2 = self.manager(index, fake2, container_verifier=verifier)
        result = mgr2.install(ID, "1.0.0", VARIANT)
        self.assertEqual(seen, [(IMAGE_A, "sha256:" + DIGEST_A, index["components"][0][
            "versions"][0]["variants"][VARIANT]["container"]["signature"])])
        self.assertEqual(result.source["signature"]["status"], "verified")

        fake3 = FakeContainer({IMAGE_A: DIGEST_A})
        mgr3 = self.manager(index, fake3, container_verifier=lambda **kw: False,
                            root=self.tmp / "components3")
        with self.assertRaises(E.ContainerVerificationError):
            mgr3.install(ID, "1.0.0", VARIANT)
        self.assertEqual(mgr3.snapshot()["components"], {})
        self.assertTrue(any(e.get("event") == "install-failed"
                            for e in mgr3.store.read_audit()))

    def test_timeout_and_cancel_fail_without_registration(self):
        fake = FakeContainer()
        fake.pull_timeout = True
        mgr = self.manager(container_index({"1.0.0": DIGEST_A}), fake)
        with self.assertRaises(E.ContainerOperationError):
            mgr.install(ID, "1.0.0", VARIANT)
        self.assertEqual(mgr.snapshot()["components"], {})
        self.assertFalse((self.root / ID / "versions").exists())

        fake2 = FakeContainer()
        cancel = threading.Event()
        fake2.pull_cancel = cancel
        mgr2 = self.manager(container_index({"1.0.0": DIGEST_A}), fake2)
        with self.assertRaises(E.InstallCancelled):
            mgr2.install(ID, "1.0.0", VARIANT, cancel=cancel)
        self.assertEqual(mgr2.snapshot()["components"], {})
        self.assertFalse((self.root / ID / "versions").exists())

        fake3 = FakeContainer()
        mgr3 = self.manager(container_index({"1.0.0": DIGEST_A}), fake3)
        pre = threading.Event()
        pre.set()
        with self.assertRaises(E.InstallCancelled):
            mgr3.install(ID, "1.0.0", VARIANT, cancel=pre)
        self.assertEqual(fake3.calls, [])

    def test_rollback_switches_between_container_versions(self):
        fake = FakeContainer()
        index = container_index({"1.0.0": DIGEST_A, "2.0.0": DIGEST_B})
        mgr = self.manager(index, fake)
        fake.add(IMAGE_A, DIGEST_A)
        first = mgr.install(ID, "1.0.0", VARIANT)
        fake.add(IMAGE_B, DIGEST_B)
        second = mgr.install(ID, "2.0.0", VARIANT)
        self.assertTrue(second.switched)
        self.assertEqual(mgr.resolve(ID).version, "2.0.0")
        rolled = mgr.rollback(ID)
        self.assertEqual(rolled.version, "1.0.0")
        self.assertEqual(mgr.resolve(ID).version, "1.0.0")
        self.assertTrue((Path(first.path) / "container.json").is_file())
        self.assertTrue((Path(second.path) / "container.json").is_file())
        self.assertIn(IMAGE_A, fake.present)
        self.assertIn(IMAGE_B, fake.present)

    def test_container_status_reports_cli_version_and_missing_entries(self):
        fake = FakeContainer()
        fake.add(IMAGE_A, DIGEST_A)
        mgr = self.manager(container_index({"1.0.0": DIGEST_A}), fake,
                           container_which=lambda name: "C:/bin/docker.exe"
                           if name == "docker" else "")
        status = mgr.container_status()
        row = {item["name"]: item for item in status["runtimes"]}
        self.assertTrue(row["docker"]["available"])
        self.assertEqual(row["docker"]["version"], "Docker version 27.0.0")
        self.assertFalse(row["podman"]["available"])
        self.assertEqual(status["available"], ["docker"])
        self.assertEqual(status["default"], "docker")


if __name__ == "__main__":
    unittest.main()
