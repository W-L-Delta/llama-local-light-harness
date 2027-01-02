# -*- coding: utf-8 -*-
"""启动器 LoRA 接线：PS -PrintArgs、Linux common.sh 注入、无 LoRA 旧行为、fail-closed、精调 argv。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from _lora_testutil import fake_help_exe  # noqa: E402
from _launcher_parity import HAS_LAUNCHERS, _find_bash, _find_powershell  # noqa: E402
from core import lora_store  # noqa: E402

HELP_OK = "build 13880 (commit abc)\n--lora FNAME\n--lora-scaled FNAME:SCALE,..."
HELP_NO_LORA = "usage: llama-server --model FNAME"
LINUX_SH = ROOT / "scripts" / "start-llama.sh"


class LauncherLoraBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-launch-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.data = self.tmp / "data"
        lora_store.set_data_dir(self.data)
        self.addCleanup(lora_store.set_data_dir, None)
        src = self.tmp / "src"
        src.mkdir()
        self.files = []
        for name, data in (("a.gguf", b"A" * 4096), ("b.gguf", b"B" * 2048)):
            p = src / name
            p.write_bytes(data)
            self.files.append(p)
        self.ids = []
        for p in self.files:
            res = lora_store.import_paths([p])[0]
            self.assertTrue(res["ok"], res)
            self.ids.append(res["id"])
        self.id_a, self.id_b = self.ids
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(b"model")
        self.exe = fake_help_exe(self.tmp, HELP_OK)
        self.env = dict(os.environ)
        self.env["LLAMA_PANEL_DATA"] = str(self.data)
        bash = _find_bash()
        if bash:
            git_usr = str(Path(bash).parent) if bash.lower().endswith("bash.exe") else ""
            if git_usr:
                self.env["PATH"] = git_usr + os.pathsep + self.env.get("PATH", "")

    def write_conf(self, on=True, exe=None, extra="", name="c.ini", exe_ok=True,
                   sh_paths=False):
        exe = exe if exe is not None else (self.exe if exe_ok else self.tmp / "missing.exe")
        exe_text = str(exe).replace("\\", "/")
        if sh_paths and os.name == "nt" and len(exe_text) > 2 and exe_text[1] == ":":
            exe_text = "/" + exe_text[0].lower() + exe_text[2:]
        scales = {self.id_a: 1.5, self.id_b: 0.0}
        gpu = ""
        if on:
            gpu = ("lora_enabled = %s\nlora_scales = %s\n" % (
                ",".join(self.ids), json.dumps(scales, sort_keys=True, separators=(",", ":"))))
        text = (
            "[models]\nactive = base\n\n[model]\nmodel = {model}\n\n"
            "[llama]\nserver_exe = {exe}\n\n[server]\nhost = 127.0.0.1\nport = 18080\n\n"
            "[gpu]\nn_gpu_layers = 20\nctx_size = 16384\ncache_type_k = q4_0\n"
            "cache_type_v = q4_0\nflash_attn = off\n{gpu}\n"
            "[extra]\nargs = --no-warmup{extra}\n"
        ).format(model=self.model.as_posix(), exe=exe_text,
                 gpu=gpu, extra=(" " + extra) if extra else "")
        conf = self.tmp / name
        conf.write_text(text, encoding="utf-8")
        return conf

    def expected_specs(self):
        values = {"gpu": {
            "lora_enabled": ",".join(self.ids),
            "lora_scales": json.dumps({self.id_a: 1.5, self.id_b: 0.0},
                                      sort_keys=True, separators=(",", ":")),
        }}
        return lora_store.enabled_specs(values, "base")

    def run_ps(self, conf, timeout=120):
        ps = _find_powershell()
        if not ps:
            self.skipTest("需要 PowerShell")
        cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               "scripts/start-llama.ps1", "-PrintArgs", "-ConfOverride", str(conf)]
        return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=self.env,
                              timeout=timeout)

    def lines(self, text):
        return [ln for ln in str(text or "").replace("\r\n", "\n").split("\n") if ln.strip()]

    def expected_lora_tokens(self):
        specs = self.expected_specs()
        return ["--lora-scaled", "%s:1.5,%s:0" % (specs[0]["path"], specs[1]["path"])]


class PsLauncherLoraTest(LauncherLoraBase):
    def test_print_args_includes_lora_scaled_in_order(self):
        conf = self.write_conf(on=True)
        proc = self.run_ps(conf)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        tokens = self.lines(proc.stdout)
        expected = self.expected_lora_tokens()
        self.assertEqual(tokens[-2:], expected)
        self.assertEqual(tokens.count("--lora-scaled"), 1)

    def test_no_lora_keeps_old_behavior_without_exe(self):
        conf = self.write_conf(on=False, exe_ok=False)
        proc = self.run_ps(conf)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        tokens = self.lines(proc.stdout)
        self.assertNotIn("--lora-scaled", tokens)
        self.assertNotIn("--lora", tokens)
        self.assertIn("--no-warmup", tokens)

    def test_unsupported_build_fails_closed(self):
        bad = fake_help_exe(self.tmp, HELP_NO_LORA, name="llama-bad")
        conf = self.write_conf(on=True, exe=bad)
        proc = self.run_ps(conf)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("--lora-scaled", self.lines(proc.stdout))
        self.assertIn("不支持 LoRA", proc.stderr)

    def test_missing_adapter_file_fails_closed(self):
        spec = self.expected_specs()[0]
        Path(spec["path"]).unlink()
        conf = self.write_conf(on=True)
        proc = self.run_ps(conf)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("--lora-scaled", self.lines(proc.stdout))
        self.assertIn("不存在", proc.stderr)

    def test_extra_args_lora_conflict_fails_closed(self):
        conf = self.write_conf(on=True, extra="--lora %s" % self.files[0].as_posix())
        proc = self.run_ps(conf)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("冲突", proc.stderr)

    def test_legacy_extra_args_only_is_passed_through_without_helper(self):
        conf = self.write_conf(on=False, exe_ok=False,
                               extra="--lora %s" % self.files[0].as_posix())
        proc = self.run_ps(conf)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        tokens = self.lines(proc.stdout)
        self.assertIn("--lora", tokens)
        self.assertIn(self.files[0].as_posix(), tokens)


class LinuxCommonLoraTest(LauncherLoraBase):
    def run_bash(self, conf, timeout=120, exe=None):
        bash = _find_bash()
        if not bash:
            self.skipTest("需要 bash（Git Bash）")
        harness = self.tmp / "harness.sh"
        lines = [
            "#!/usr/bin/env bash",
            "set -uo pipefail",
            'ROOT="%s"' % str(ROOT).replace("\\", "/"),
            'CONF="%s"' % str(conf).replace("\\", "/"),
            'LOGS="%s"' % str(self.tmp / "logs").replace("\\", "/"),
            'PID_FILE="$LOGS/llama-server.pid"',
            'OUT_LOG="$LOGS/llama-server.log"',
            'ERR_LOG="$LOGS/llama-server.err.log"',
            'GUARD_LOG="$LOGS/guard.log"',
            'LOCK_FILE="$LOGS/.start.lock"',
            'CONFIG_HOME="%s"' % str(self.tmp / "config").replace("\\", "/"),
            'UNIT_NAME="tlh-server"',
            'UNIT_STAMP="$LOGS/.unit-stamp"',
            'UNIT_START_TIMEOUT=90',
            'UNIT_HEALTH_TIMEOUT=240',
            'WAIT_READY_TIMEOUT="${LLAMA_WAIT_READY_TIMEOUT:-240}"',
            'mkdir -p "$LOGS"',
            '. "$ROOT/scripts/start-llama-common.sh"',
        ]
        if exe is not None:
            lines.append('find_server() { printf "%s" "' + str(exe).replace("\\", "/") + '"; }')
        lines += [
            'build_args() { ARGS=(--model x --alias y); ROLE_NAME=base; }',
            'build_args',
            'printf "%s\\n" "${ARGS[@]}"',
        ]
        # 用正斜杠路径避免 msys 路径转换干扰；conf 里与 ROOT 都用绝对路径
        harness.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        return subprocess.run([bash, str(harness)], cwd=str(ROOT), capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=self.env, timeout=timeout)

    def test_common_hook_appends_lora_after_build_args(self):
        conf = self.write_conf(on=True, sh_paths=True)
        proc = self.run_bash(conf, exe=self.exe)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        tokens = self.lines(proc.stdout)
        self.assertEqual(tokens[:2], ["--model", "x"])
        self.assertEqual(tokens[-2:], self.expected_lora_tokens())
        self.assertEqual(tokens.count("--lora-scaled"), 1, tokens)

    def test_common_hook_no_lora_keeps_args_without_python_or_exe(self):
        conf = self.write_conf(on=False, exe_ok=False, sh_paths=True)
        proc = self.run_bash(conf)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.lines(proc.stdout), ["--model", "x", "--alias", "y"])

    def test_common_hook_unsupported_build_fails_closed(self):
        bad = fake_help_exe(self.tmp, HELP_NO_LORA, name="llama-bad")
        conf = self.write_conf(on=True, exe=bad, sh_paths=True)
        proc = self.run_bash(conf, exe=bad)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("--lora-scaled", self.lines(proc.stdout))
        self.assertIn("LoRA", proc.stderr + proc.stdout)


# 对照测试要在真实 POSIX 环境跑 Linux 启动器；linux 分支的 Windows CI 也有 start-llama.sh，
# 但 Git Bash 无法按 Linux 语义使用 Windows 的 .cmd 假引擎与 C:\ 路径，故仅在非 Windows 跑。
@unittest.skipUnless(HAS_LAUNCHERS and os.name != "nt",
                     "需要在 POSIX 下用 bash 实际运行 Linux 启动器（Windows 的 Git Bash 仅跑公共脚本注入测试）")
class LoraLauncherParityTest(LauncherLoraBase):
    def test_lora_args_match_between_ps_and_sh(self):
        conf = self.write_conf(on=True)
        bash = _find_bash()
        ps = _find_powershell()
        sh = subprocess.run([bash, "scripts/start-llama.sh", "--conf", str(conf),
                             "--print-args"], cwd=str(ROOT), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", env=self.env, timeout=120)
        psr = subprocess.run([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                              "scripts/start-llama.ps1", "-PrintArgs", "-ConfOverride",
                              str(conf)], cwd=str(ROOT), capture_output=True, text=True,
                             encoding="utf-8", errors="replace", env=self.env, timeout=120)
        self.assertEqual(sh.returncode, 0, sh.stderr)
        self.assertEqual(psr.returncode, 0, psr.stderr)
        self.assertEqual(self.lines(sh.stdout), self.lines(psr.stdout))
        self.assertEqual(self.lines(sh.stdout)[-2:], self.expected_lora_tokens())

    def test_tuner_candidate_argv_carries_same_lora(self):
        from core import tuner_conf
        conf = self.write_conf(on=True)
        argv = tuner_conf._write_candidate_argv("base", conf, 18090)
        self.assertEqual(argv[-2:], self.expected_lora_tokens())
        self.assertIn("--port", argv)
        self.assertEqual(argv[argv.index("--port") + 1], "18090")


if __name__ == "__main__":
    unittest.main()
