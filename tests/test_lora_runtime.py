# -*- coding: utf-8 -*-
"""运行时 LoRA 缩放同步：构建门槛、实例映射、未加载不生效、失败可见可重试。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import lora_runtime, lora_store  # noqa: E402
from core.lora_runtime import LoraSyncError, sync_for_turn  # noqa: E402

BASE = "/models"


class FakeHttp:
    def __init__(self, adapters, build="b13880-abcdef", props_error=None,
                 adapters_error=None, post_error=None, ignore_post=False):
        self.adapters = [dict(a) for a in adapters]
        self.build = build
        self.props_error = props_error
        self.adapters_error = adapters_error
        self.post_error = post_error
        self.ignore_post = ignore_post
        self.gets = []
        self.posts = []

    def get(self, url):
        self.gets.append(url)
        if url.endswith("/props"):
            if self.props_error is not None:
                raise self.props_error
            return {"build_info": self.build} if self.build is not None else {}
        if url.endswith("/lora-adapters"):
            if self.adapters_error is not None:
                raise self.adapters_error
            return [dict(a) for a in self.adapters]
        raise AssertionError("unexpected GET " + url)

    def post(self, url, payload):
        self.posts.append((url, payload))
        if self.post_error is not None:
            raise self.post_error
        if not self.ignore_post:
            for row in payload:
                for adapter in self.adapters:
                    if adapter["id"] == row["id"]:
                        adapter["scale"] = row["scale"]
        return []


def spec(name, scale, path=None):
    return {"id": "lora_" + name, "name": name + ".gguf",
            "path": path or "%s/%s.gguf" % (BASE, name), "scale": scale,
            "size": 4096, "file_exists": True}


def values(role="base", lora=True, pool=None, active="base"):
    section = "gpu" if role == "base" else role
    sections = {"models": {"active": active}, "server": {"port": "18080"},
                "model": {"qwen36": "q.gguf"}}
    if lora:
        sections[section] = {"lora_enabled": "lora_a"}
        sections["gpu"] = sections.get("gpu") or {"lora_enabled": "lora_a"}
    if pool is not None:
        sections["pool"] = {"enabled": "true", "models": "base,qwen36",
                            "ports": "base:18081,qwen36:18082"}
    return sections


def run(view_role, specs, fake, vals=None, build=None):
    vals = vals or values(view_role)
    with mock.patch.object(lora_store, "enabled_specs", return_value=specs):
        return sync_for_turn(SimpleNamespace(role=view_role), base=vals,
                             http_get=fake.get, http_post=fake.post)


class SuccessTest(unittest.TestCase):
    def test_13880_success_syncs_scale_and_verifies(self):
        fake = FakeHttp([{"id": 0, "path": BASE + "/a.gguf", "scale": 1.0}])
        out = run("base", [spec("a", 0.5)], fake)
        self.assertTrue(out["synced"])
        self.assertEqual(fake.posts, [("http://127.0.0.1:18080/lora-adapters",
                                       [{"id": 0, "scale": 0.5}])])
        self.assertEqual(out["changed"][0]["from"], 1.0)
        self.assertEqual(out["changed"][0]["to"], 0.5)
        self.assertEqual(out["build_number"], 13880)
        self.assertTrue(out["cache_safe"])
        self.assertIn("12410", out["cache_basis"])
        # 先 GET /props 再 GET 列表再 POST 再回读确认
        self.assertEqual(fake.gets, ["http://127.0.0.1:18080/props",
                                     "http://127.0.0.1:18080/lora-adapters",
                                     "http://127.0.0.1:18080/lora-adapters"])

    def test_scale_zero_two_and_fraction(self):
        for saved, initial in ((0, 1.0), (2, 1.0), (0.25, 1.0), (1.5, 0.0)):
            fake = FakeHttp([{"id": 7, "path": BASE + "/a.gguf", "scale": initial}])
            out = run("base", [spec("a", saved)], fake)
            self.assertTrue(out["synced"], saved)
            self.assertEqual(fake.posts[-1][1], [{"id": 7, "scale": float(saved)}])

    def test_build_12410_is_allowed(self):
        fake = FakeHttp([{"id": 0, "path": BASE + "/a.gguf", "scale": 1.0}],
                        build="b12410-abc")
        out = run("base", [spec("a", 0.5)], fake)
        self.assertTrue(out["synced"])

    def test_unchanged_scale_no_post(self):
        fake = FakeHttp([{"id": 0, "path": BASE + "/a.gguf", "scale": 1.0}])
        out = run("base", [spec("a", 1.0)], fake)
        self.assertFalse(out["synced"])
        self.assertEqual(out["reason"], "up_to_date")
        self.assertEqual(fake.posts, [])


class BuildGateTest(unittest.TestCase):
    def test_old_build_refused_without_post(self):
        fake = FakeHttp([{"id": 0, "path": BASE + "/a.gguf", "scale": 1.0}],
                        build="b12409-old")
        with self.assertRaises(LoraSyncError) as ctx:
            run("base", [spec("a", 0.5)], fake)
        self.assertEqual(ctx.exception.code, "build_too_old")
        self.assertFalse(ctx.exception.retryable)
        self.assertIn("升级", str(ctx.exception))
        self.assertEqual(fake.posts, [])
        self.assertFalse(any(u.endswith("/lora-adapters") for u in fake.gets))

    def test_unknown_build_refused(self):
        for build in (None, "", "custom backend"):
            fake = FakeHttp([{"id": 0, "path": BASE + "/a.gguf", "scale": 1.0}],
                            build=build)
            with self.assertRaises(LoraSyncError) as ctx:
                run("base", [spec("a", 0.5)], fake)
            self.assertEqual(ctx.exception.code, "build_unknown", build)
            self.assertEqual(fake.posts, [])


class NoInstanceTest(unittest.TestCase):
    def test_not_running_is_noop(self):
        fake = FakeHttp([], props_error=OSError("connection refused"))
        out = run("base", [spec("a", 0.5)], fake)
        self.assertFalse(out["attempted"])
        self.assertEqual(out["reason"], "no_instance")
        self.assertEqual(fake.posts, [])

    def test_no_enabled_lora_skips_http(self):
        fake = FakeHttp([])
        out = run("base", [], fake, vals=values("base", lora=False))
        self.assertFalse(out["attempted"])
        self.assertEqual(out["reason"], "no_lora_enabled")
        self.assertEqual(fake.gets, [])

    def test_non_active_single_role_is_noop(self):
        fake = FakeHttp([])
        vals = values("qwen36", active="base")
        out = run("qwen36", [spec("a", 0.5)], fake, vals=vals)
        self.assertFalse(out["attempted"])
        self.assertEqual(out["reason"], "not_active_role")
        self.assertEqual(fake.gets, [])

    def test_pool_role_not_member_is_noop(self):
        fake = FakeHttp([])
        vals = values("qwen36", pool=True)
        vals["pool"]["models"] = "base"
        vals["pool"]["ports"] = "base:18081"
        out = run("qwen36", [spec("a", 0.5)], fake, vals=vals)
        self.assertFalse(out["attempted"])
        self.assertEqual(out["reason"], "not_pool_member")
        self.assertEqual(fake.gets, [])


class PoolMappingTest(unittest.TestCase):
    def test_uses_role_specific_pool_port(self):
        fake = FakeHttp([{"id": 0, "path": BASE + "/a.gguf", "scale": 1.0}])
        out = run("qwen36", [spec("a", 0.5)], fake, vals=values("qwen36", pool=True))
        self.assertTrue(out["synced"])
        self.assertEqual(fake.gets[0], "http://127.0.0.1:18082/props")
        self.assertEqual(fake.posts[0][0], "http://127.0.0.1:18082/lora-adapters")

    def test_maps_by_path_and_uses_instance_id_order(self):
        adapters = [
            {"id": 0, "path": BASE + "/b.gguf", "scale": 1.0},
            {"id": 1, "path": BASE + "/a.gguf", "scale": 1.0},
        ]
        fake = FakeHttp(adapters)
        specs = [spec("a", 0.5), spec("b", 2.0)]
        out = run("base", specs, fake)
        self.assertTrue(out["synced"])
        # POST 使用运行实例返回的 id（b 是 0、a 是 1），不按保存顺序臆造索引
        self.assertEqual(fake.posts[0][1],
                         [{"id": 0, "scale": 2.0}, {"id": 1, "scale": 0.5}])
        self.assertEqual({c["id"]: c["path"] for c in out["changed"]},
                         {0: BASE + "/b.gguf", 1: BASE + "/a.gguf"})

    def test_loaded_id_from_get_not_enumerated_locally(self):
        # 实例返回的 id 可以是任意非连续值；必须原样使用
        fake = FakeHttp([{"id": 42, "path": BASE + "/a.gguf", "scale": 1.0}])
        out = run("base", [spec("a", 1.5)], fake)
        self.assertTrue(out["synced"])
        self.assertEqual(fake.posts[0][1], [{"id": 42, "scale": 1.5}])


class UnloadedTest(unittest.TestCase):
    def test_unloaded_enabled_not_changed_or_faked(self):
        adapters = [{"id": 0, "path": BASE + "/a.gguf", "scale": 1.0}]
        fake = FakeHttp(adapters)
        specs = [spec("a", 0.5), spec("b", 2.0)]
        out = run("base", specs, fake)
        self.assertTrue(out["synced"])
        self.assertEqual(fake.posts[0][1], [{"id": 0, "scale": 0.5}])
        self.assertEqual([u["name"] for u in out["unloaded"]], ["b.gguf"])
        self.assertTrue(out["needs_restart"])
        self.assertTrue(any("b.gguf" in m for m in out["messages"]))

    def test_all_unloaded_makes_no_post(self):
        fake = FakeHttp([])
        out = run("base", [spec("a", 0.5)], fake)
        self.assertFalse(out["synced"])
        self.assertEqual(fake.posts, [])
        self.assertTrue(out["needs_restart"])
        self.assertEqual(out["reason"], "up_to_date")

    def test_running_adapter_not_configured_is_untouched(self):
        adapters = [
            {"id": 0, "path": BASE + "/a.gguf", "scale": 1.0},
            {"id": 1, "path": BASE + "/extra.gguf", "scale": 1.0},
        ]
        fake = FakeHttp(adapters)
        out = run("base", [spec("a", 0.5)], fake)
        self.assertEqual(fake.posts[0][1], [{"id": 0, "scale": 0.5}])
        self.assertEqual(out["not_configured"][0]["path"], BASE + "/extra.gguf")

    def test_duplicate_loaded_path_is_refused(self):
        adapters = [
            {"id": 0, "path": BASE + "/a.gguf", "scale": 1.0},
            {"id": 1, "path": BASE + "/a.gguf", "scale": 1.0},
        ]
        fake = FakeHttp(adapters)
        with self.assertRaises(LoraSyncError) as ctx:
            run("base", [spec("a", 0.5)], fake)
        self.assertEqual(ctx.exception.code, "duplicate_adapter")
        self.assertEqual(fake.posts, [])


class FailureVisibilityTest(unittest.TestCase):
    def test_post_failure_visible_and_next_turn_retries(self):
        fake = FakeHttp([{"id": 0, "path": BASE + "/a.gguf", "scale": 1.0}],
                        post_error=RuntimeError("HTTP 500"))
        with self.assertRaises(LoraSyncError) as ctx:
            run("base", [spec("a", 0.5)], fake)
        self.assertEqual(ctx.exception.code, "post_failed")
        self.assertTrue(ctx.exception.retryable)
        self.assertIn("下一条", str(ctx.exception))
        self.assertEqual(len(fake.posts), 1)
        fake.post_error = None
        out = run("base", [spec("a", 0.5)], fake)
        self.assertTrue(out["synced"])

    def test_verify_mismatch_is_visible(self):
        fake = FakeHttp([{"id": 0, "path": BASE + "/a.gguf", "scale": 1.0}],
                        ignore_post=True)
        with self.assertRaises(LoraSyncError) as ctx:
            run("base", [spec("a", 0.5)], fake)
        self.assertEqual(ctx.exception.code, "verify_failed")
        self.assertEqual(len(fake.posts), 1)

    def test_adapters_get_failure_is_visible(self):
        fake = FakeHttp([], adapters_error=RuntimeError("HTTP 404"))
        with self.assertRaises(LoraSyncError) as ctx:
            run("base", [spec("a", 0.5)], fake)
        self.assertEqual(ctx.exception.code, "adapters_get_failed")
        self.assertIn("lora-adapters", str(ctx.exception))
        self.assertEqual(fake.posts, [])

    def test_adapters_bad_shape_is_visible(self):
        class BadList(FakeHttp):
            def get(self, url):
                self.gets.append(url)
                if url.endswith("/props"):
                    return {"build_info": "b13880-abc"}
                return {"not": "a list"}
        fake = BadList([])
        with self.assertRaises(LoraSyncError) as ctx:
            run("base", [spec("a", 0.5)], fake)
        self.assertEqual(ctx.exception.code, "adapters_bad_shape")

    def test_bad_adapter_scale_is_visible(self):
        fake = FakeHttp([{"id": 0, "path": BASE + "/a.gguf", "scale": "oops"}])
        with self.assertRaises(LoraSyncError) as ctx:
            run("base", [spec("a", 0.5)], fake)
        self.assertEqual(ctx.exception.code, "bad_adapter_list")


if __name__ == "__main__":
    unittest.main()
