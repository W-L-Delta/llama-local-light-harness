# -*- coding: utf-8 -*-
"""panel/lora_cli.py：启动器消费的 args/budget 输出与 fail-closed 行为。"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

import lora_cli  # noqa: E402
from _lora_testutil import fake_help_exe  # noqa: E402
from core import lora_store  # noqa: E402


class LoraCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-cli-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        lora_store.set_data_dir(self.tmp / "data")
        self.addCleanup(lora_store.set_data_dir, None)
        src = self.tmp / "src"
        src.mkdir()
        self.files = []
        self.ids = []
        for name, data in (("a.gguf", b"A" * 4096), ("b.gguf", b"B" * 2048)):
            p = src / name
            p.write_bytes(data)
            self.files.append(p)
            res = lora_store.import_paths([p])[0]
            self.assertTrue(res["ok"], res)
            self.ids.append(res["id"])
        self.id_a, self.id_b = self.ids
        self.exe = fake_help_exe(self.tmp, "build 13880 (commit abc)\n--lora FNAME\n"
                                          "--lora-scaled FNAME:SCALE,...")
        self.conf = self.tmp / "c.ini"
        self.write_conf()

    def write_conf(self, ids=None, scales=None, extra="", exe=None):
        ids = self.ids if ids is None else ids
        scales = scales if scales is not None else {self.id_a: 1.5, self.id_b: 0.0}
        text = (
            "[models]\nactive = base\n\n[model]\nmodel = m.gguf\n\n[server]\nport = 18080\n\n"
            "[gpu]\nlora_enabled = {ids}\nlora_scales = {scales}\n\n"
            "[extra]\nargs = {extra}\n"
        ).format(ids=",".join(ids),
                 scales=json.dumps(scales, sort_keys=True, separators=(",", ":")),
                 extra=extra)
        if exe is not None:
            text = text.replace("[server]\n", "[llama]\nserver_exe = %s\n\n[server]\n" % exe)
        self.conf.write_text(text, encoding="utf-8")

    def run_cli(self, args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = lora_cli.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_args_lines_in_enabled_order_with_zero_scale(self):
        code, out, err = self.run_cli([
            "args", "--conf", str(self.conf), "--role", "base",
            "--exe", str(self.exe), "--format", "lines"])
        self.assertEqual(code, 0, err)
        lines = [ln for ln in out.splitlines() if ln]
        self.assertEqual(lines[0], "--lora-scaled")
        specs = lora_store.enabled_specs(
            {"gpu": {"lora_enabled": ",".join(self.ids),
                     "lora_scales": json.dumps({self.id_a: 1.5, self.id_b: 0.0})}}, "base")
        expected = "%s:1.5,%s:0" % (specs[0]["path"], specs[1]["path"])
        self.assertEqual(lines[1], expected)
        self.assertEqual(len(lines), 2)

    def test_args_json_ok(self):
        code, out, err = self.run_cli([
            "args", "--conf", str(self.conf), "--role", "base",
            "--exe", str(self.exe), "--format", "json"])
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["role"], "base")
        self.assertEqual(data["lora"]["count"], 2)
        self.assertEqual(data["lora"]["total_bytes"], 6144)
        self.assertEqual(data["args"][0], "--lora-scaled")
        self.assertEqual(len(data["args"]), 2)

    def test_no_enabled_lora_returns_empty_without_exe(self):
        self.write_conf(ids=[], scales={})
        code, out, err = self.run_cli([
            "args", "--conf", str(self.conf), "--role", "base", "--exe", "",
            "--format", "lines"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "")
        code, out, err = self.run_cli([
            "budget", "--conf", str(self.conf), "--role", "base"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["lora"]["count"], 0)

    def test_unsupported_build_fails_closed(self):
        bad = fake_help_exe(self.tmp, "usage: llama-server --model FNAME", name="llama-bad")
        self.write_conf(exe=bad)
        code, out, err = self.run_cli([
            "args", "--conf", str(self.conf), "--role", "base", "--exe", str(bad),
            "--format", "lines"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("不支持 LoRA", err)

    def test_missing_adapter_file_fails_closed(self):
        spec = lora_store.enabled_specs(
            {"gpu": {"lora_enabled": self.id_a}}, "base")[0]
        Path(spec["path"]).unlink()
        self.write_conf(ids=[self.id_a], scales={self.id_a: 1.0})
        code, out, err = self.run_cli([
            "args", "--conf", str(self.conf), "--role", "base", "--exe", str(self.exe),
            "--format", "lines"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("不存在", err)
        self.assertIn("a.gguf", err)

    def test_structured_plus_extra_conflict_fails_closed(self):
        self.write_conf(extra="--lora %s" % self.files[0])
        code, out, err = self.run_cli([
            "args", "--conf", str(self.conf), "--role", "base", "--exe", str(self.exe),
            "--format", "lines"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("冲突", err)
        self.assertIn("迁移", err)

    def test_missing_conf_fails(self):
        code, out, err = self.run_cli([
            "args", "--conf", str(self.tmp / "nope.ini"), "--role", "base",
            "--exe", str(self.exe)])
        self.assertEqual(code, 2)
        self.assertIn("找不到配置文件", err)

    def test_only_lora_build_rejects_non_unit_scale(self):
        help_exe = fake_help_exe(self.tmp, "--lora FNAME", name="llama-plain")
        self.write_conf(scales={self.id_a: 0.5, self.id_b: 1.0})
        code, out, err = self.run_cli([
            "args", "--conf", str(self.conf), "--role", "base", "--exe", str(help_exe),
            "--format", "lines"])
        self.assertEqual(code, 2)
        self.assertIn("--lora-scaled", err)

    def test_extra_args_only_budget_is_not_an_error_for_args(self):
        # 结构化为空、旧式 extra_args 里有格式正确的 --lora：启动器不输出结构化参数，
        # 旧式参数由启动器原样追加（预算侧仍计入）。
        self.write_conf(ids=[], scales={}, extra="--lora %s" % self.files[0])
        code, out, err = self.run_cli([
            "args", "--conf", str(self.conf), "--role", "base", "--exe", "",
            "--format", "lines"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "")
        code, out, err = self.run_cli([
            "budget", "--conf", str(self.conf), "--role", "base"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["lora"]["total_bytes"], 4096)
        self.assertTrue(json.loads(out)["lora"]["has_extra_args_lora"])

    def test_malformed_extra_args_is_refused(self):
        self.write_conf(ids=[], scales={}, extra="--lora-scaled x.gguf:oops")
        code, out, err = self.run_cli([
            "budget", "--conf", str(self.conf), "--role", "base"])
        self.assertEqual(code, 2)
        self.assertIn("迁移", err)


if __name__ == "__main__":
    unittest.main()
