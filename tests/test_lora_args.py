# -*- coding: utf-8 -*-
"""LoRA 参数层：构建解析、能力探测、argv 生成、旧式 extra_args 解析与冲突检查。"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.lora_args import (  # noqa: E402
    RUNTIME_SCALE_MIN_BUILD, LoraArgsError, build_number, conflict_check,
    help_capabilities, launch_args, normalize_scale, parse_build,
    parse_extra_loras, probe_help, runtime_scale_allowed, scale_text,
)


def fake_help_exe(tmp: Path, text: str, name: str = "llama-server"):
    if os.name == "nt":
        p = tmp / (name + ".cmd")
        lines = ["@echo off"] + ["echo " + ln for ln in text.splitlines()]
        p.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
        return p
    p = tmp / name
    p.write_text("#!/bin/sh\ncat <<'EOF'\n" + text + "\nEOF\n", encoding="utf-8")
    p.chmod(0o755)
    return p


class BuildParseTest(unittest.TestCase):
    def test_running_build_info(self):
        self.assertEqual(parse_build("b13880-abcdef1234"), (13880, "abcdef1234"))
        self.assertEqual(build_number("b12410"), 12410)

    def test_version_text(self):
        self.assertEqual(build_number("version: 13880 (abcdef)\nbuilt with cc"), 13880)
        self.assertEqual(build_number("build 13880 (commit abcdef)"), 13880)
        self.assertIsNone(build_number("custom backend"))
        self.assertIsNone(build_number(""))

    def test_runtime_scale_threshold(self):
        self.assertEqual(RUNTIME_SCALE_MIN_BUILD, 12410)
        self.assertTrue(runtime_scale_allowed("b13880-abc"))
        self.assertTrue(runtime_scale_allowed("b12410-abc"))
        self.assertFalse(runtime_scale_allowed("b12409-abc"))
        self.assertFalse(runtime_scale_allowed("b6112-abc"))
        self.assertFalse(runtime_scale_allowed(""))
        self.assertFalse(runtime_scale_allowed("unknown build"))


class HelpCapabilityTest(unittest.TestCase):
    def test_exact_flags(self):
        caps = help_capabilities("--lora FNAME\n--lora-scaled FNAME:SCALE,...\n"
                                 "--lora-init-without-apply")
        self.assertTrue(caps["lora"])
        self.assertTrue(caps["lora_scaled"])
        self.assertTrue(caps["lora_init_without_apply"])

    def test_scaled_only_does_not_imply_plain_lora(self):
        caps = help_capabilities("--lora-scaled FNAME:SCALE,...")
        self.assertTrue(caps["lora_scaled"])
        self.assertFalse(caps["lora"])

    def test_no_lora_flags(self):
        caps = help_capabilities("--model FNAME\n--ctx-size N")
        self.assertFalse(caps["any_lora"])


class ProbeHelpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-args-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_probe_supported_build(self):
        exe = fake_help_exe(self.tmp, "build 13880 (commit abc)\n--lora FNAME\n"
                                      "--lora-scaled FNAME:SCALE,...")
        out = probe_help(exe)
        self.assertTrue(out["caps"]["lora_scaled"])
        self.assertEqual(out["build"], 13880)

    def test_probe_unsupported_errors_actionably(self):
        exe = fake_help_exe(self.tmp, "usage: llama-server --model FNAME")
        with self.assertRaises(LoraArgsError) as ctx:
            probe_help(exe)
        self.assertIn("不支持 LoRA", str(ctx.exception))
        self.assertIn("升级", str(ctx.exception))

    def test_probe_missing_exe_errors(self):
        with self.assertRaises(LoraArgsError):
            probe_help(self.tmp / "nope.exe")

    def test_probe_empty_path_errors(self):
        with self.assertRaises(LoraArgsError):
            probe_help("")


class LaunchArgsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-args-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.a = self.tmp / "a.gguf"
        self.b = self.tmp / "b.gguf"
        self.c = self.tmp / "c.gguf"
        for p in (self.a, self.b, self.c):
            p.write_bytes(b"x")

    def _spec(self, p, scale=1.0):
        return {"id": "lora_" + p.stem, "name": p.name, "path": str(p), "scale": scale}

    def test_no_specs_returns_empty_without_help(self):
        self.assertEqual(launch_args([], caps=None), [])

    def test_lora_scaled_order_and_scales(self):
        specs = [self._spec(self.a, 0), self._spec(self.b, 2), self._spec(self.c, 0.5)]
        args = launch_args(specs, caps={"lora": True, "lora_scaled": True})
        self.assertEqual(args[0], "--lora-scaled")
        self.assertEqual(args[1], "%s:0,%s:2,%s:0.5"
                         % (os.path.abspath(self.a), os.path.abspath(self.b),
                            os.path.abspath(self.c)))
        self.assertEqual(len(args), 2)

    def test_lora_only_build_accepts_all_ones(self):
        specs = [self._spec(self.a, 1), self._spec(self.b, 1.0)]
        args = launch_args(specs, caps={"lora": True, "lora_scaled": False})
        self.assertEqual(args, ["--lora", "%s,%s" % (os.path.abspath(self.a),
                                                    os.path.abspath(self.b))])

    def test_lora_only_build_rejects_non_unit_scale(self):
        specs = [self._spec(self.a, 0.5)]
        with self.assertRaises(LoraArgsError) as ctx:
            launch_args(specs, caps={"lora": True, "lora_scaled": False})
        self.assertIn("--lora-scaled", str(ctx.exception))

    def test_missing_file_is_error(self):
        specs = [{"id": "lora_x", "name": "x.gguf", "path": str(self.tmp / "gone.gguf"),
                  "scale": 1.0}]
        with self.assertRaises(LoraArgsError) as ctx:
            launch_args(specs, caps={"lora": True, "lora_scaled": True})
        self.assertIn("x.gguf", str(ctx.exception))
        self.assertIn("不存在", str(ctx.exception))

    def test_unknown_or_empty_path_is_error(self):
        with self.assertRaises(LoraArgsError):
            launch_args([{"id": "lora_x", "name": "x", "path": "", "scale": 1.0}],
                        caps={"lora": True, "lora_scaled": True})

    def test_comma_in_path_is_rejected_with_actionable_error(self):
        bad = self.tmp / "a,b.gguf"
        bad.write_bytes(b"x")
        with self.assertRaises(LoraArgsError) as ctx:
            launch_args([{"id": "x", "name": "a,b.gguf", "path": str(bad), "scale": 1}],
                        caps={"lora": True, "lora_scaled": True})
        self.assertIn("逗号", str(ctx.exception))

    def test_path_with_spaces_stays_one_argv_token(self):
        spaced = self.tmp / "my lora.gguf"
        spaced.write_bytes(b"x")
        args = launch_args([{"id": "x", "name": "my lora.gguf", "path": str(spaced),
                             "scale": 0.5}], caps={"lora": True, "lora_scaled": True})
        self.assertEqual(len(args), 2)
        self.assertEqual(args[1], "%s:0.5" % os.path.abspath(spaced))

    def test_scale_validation(self):
        self.assertEqual(normalize_scale("0"), 0.0)
        self.assertEqual(normalize_scale("2"), 2.0)
        self.assertEqual(normalize_scale(0.555), 0.56)
        self.assertEqual(scale_text(0), "0")
        self.assertEqual(scale_text(2), "2")
        self.assertEqual(scale_text(0.5), "0.5")
        for bad in (-0.01, 2.01, "nan", "x", None):
            with self.assertRaises(LoraArgsError):
                normalize_scale(bad)

    def test_no_lora_capability_is_error(self):
        with self.assertRaises(LoraArgsError) as ctx:
            launch_args([self._spec(self.a, 1)], caps={"lora": False, "lora_scaled": False})
        self.assertIn("不支持 LoRA", str(ctx.exception))


class ExtraLoraParseTest(unittest.TestCase):
    def test_plain_lora_multiple_paths(self):
        out = parse_extra_loras("--lora a.gguf,b.gguf --verbose")
        self.assertEqual([(e["path"], e["scale"]) for e in out["entries"]],
                         [("a.gguf", 1.0), ("b.gguf", 1.0)])
        self.assertEqual(out["flags"], ["--lora"])
        self.assertFalse(out["untrusted"])

    def test_lora_scaled_paths_and_scales(self):
        out = parse_extra_loras("--lora-scaled a.gguf:0.5,b.gguf:2")
        self.assertEqual([(e["path"], e["scale"]) for e in out["entries"]],
                         [("a.gguf", 0.5), ("b.gguf", 2.0)])
        self.assertEqual(out["flags"], ["--lora-scaled"])

    def test_windows_drive_colon_is_not_scale_separator(self):
        out = parse_extra_loras(r"--lora-scaled C:\dir\a.gguf:0.25")
        self.assertFalse(out["untrusted"])
        self.assertEqual(out["entries"][0]["path"], r"C:\dir\a.gguf")
        self.assertEqual(out["entries"][0]["scale"], 0.25)

    def test_init_without_apply_recognized(self):
        out = parse_extra_loras("--lora a.gguf --lora-init-without-apply")
        self.assertTrue(out["init_without_apply"])
        self.assertIn("--lora-init-without-apply", out["flags"])
        self.assertFalse(out["untrusted"])

    def test_missing_values_are_untrusted(self):
        for text in ("--lora", "--lora-scaled"):
            out = parse_extra_loras(text)
            self.assertTrue(out["untrusted"], text)
            self.assertTrue(out["errors"], text)

    def test_bad_scale_and_unknown_flag_are_untrusted(self):
        for text in ("--lora-scaled a.gguf:xx", "--lora-scaled a.gguf:0.5,",
                     "--lora-scaled a.gguf:nan", "--lora-unknown x",
                     "--lora-init-without-apply=1"):
            out = parse_extra_loras(text)
            self.assertTrue(out["untrusted"], text)

    def test_unrelated_extra_is_ignored(self):
        out = parse_extra_loras("--no-warmup --verbose --ctx-size 8192")
        self.assertFalse(out["has_lora"])
        self.assertFalse(out["untrusted"])
        self.assertEqual(out["entries"], [])

    def test_equals_form_is_parseable(self):
        out = parse_extra_loras("--lora=a.gguf --lora-scaled=b.gguf:0.5")
        self.assertFalse(out["untrusted"])
        self.assertEqual([(e["path"], e["scale"]) for e in out["entries"]],
                         [("a.gguf", 1.0), ("b.gguf", 0.5)])


class ConflictCheckTest(unittest.TestCase):
    def test_structured_plus_extra_conflicts_without_rewriting(self):
        text = "--lora C:/x.gguf --verbose"
        out = conflict_check([{"id": "lora_abc", "name": "a"}], text)
        self.assertTrue(out["conflict"])
        self.assertTrue(out["blocked"])
        self.assertIn("lora_abc", out["message"])
        self.assertIn("迁移", out["message"])
        self.assertEqual(text, "--lora C:/x.gguf --verbose", "不得自动改写 extra_args")

    def test_structured_only_no_conflict(self):
        out = conflict_check([{"id": "lora_abc"}], "--no-warmup")
        self.assertFalse(out["conflict"])
        self.assertFalse(out["blocked"])

    def test_extra_only_wellformed_no_conflict(self):
        out = conflict_check([], "--lora a.gguf")
        self.assertFalse(out["conflict"])
        self.assertFalse(out["blocked"])

    def test_extra_only_untrusted_blocks_with_migration_hint(self):
        out = conflict_check([], "--lora-scaled a.gguf:oops")
        self.assertFalse(out["conflict"])
        self.assertTrue(out["blocked"])
        self.assertIn("迁移", out["message"])
        self.assertTrue(out["errors"])

    def test_init_flag_with_structured_conflicts(self):
        out = conflict_check([{"id": "lora_abc"}], "--lora-init-without-apply")
        self.assertTrue(out["conflict"])
        self.assertTrue(out["blocked"])


if __name__ == "__main__":
    unittest.main()
