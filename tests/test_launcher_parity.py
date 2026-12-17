# -*- coding: utf-8 -*-
"""两端启动器一致性：同一份 conf 必须产出同一串 llama-server argv。

背景：Windows 的 start-llama.ps1 和 Linux 的 start-llama.sh 各自拼参数，
曾经漂移过（ctx 默认 8192 vs 32768、cache-type 默认 q8_0 vs 不传、extra 顺序相反）。
现在两边都提供只读的 `-PrintArgs` / `--print-args`，这里直接用真脚本对比。

只在既有 PowerShell 又有 bash 的机器上跑（Windows）；其它平台跳过。
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from _retry import retry
from _gguf import build
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CONF = """[models]
active = base

[model]
model = {model}

[server]
host = 127.0.0.1
port = 18080
threads = 8
parallel = 2
jinja = true

[gpu]
n_gpu_layers = 20
ctx_size = 16384
cache_type_k = Q4_0
cache_type_v = q4_0
flash_attn = off

[extra]
args = --no-warmup --verbose
"""


def _find_bash() -> str:
    found = shutil.which("bash")
    # Windows 装了 WSL 后 System32\\bash.exe 是 WSL 启动器，不能拿来跑仓库里的 Git Bash 测试。
    if found and "system32" not in found.lower():
        return found
    cands = []
    git = shutil.which("git")
    if git:
        g = Path(git).resolve()
        # <git>\cmd\git.exe、<git>\bin\git.exe 两种布局都要覆盖
        cands += [g.parent / "bash.exe",
                  g.parent.parent / "usr" / "bin" / "bash.exe",
                  g.parent.parent / "bin" / "bash.exe"]
    cands.append(Path(r"C:\Program Files\Git\usr\bin\bash.exe"))
    for cand in cands:
        if cand.exists():
            return str(cand)
    return ""


def _find_powershell() -> str:
    found = shutil.which("powershell")
    if found:
        return found
    cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(cand) if cand.exists() else ""


@unittest.skipUnless(_find_bash() and _find_powershell()
                     and (ROOT / "scripts" / "start-llama.sh").exists(),
                     "需要 bash + PowerShell，且当前分支带 Linux 启动器")
class LauncherParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="launcher-parity-"))
        model = cls.tmp / "m.gguf"
        model.write_text("not-a-real-model", encoding="ascii")
        cls.conf = cls.tmp / "c.ini"
        # 正斜杠路径：bash 与 PowerShell 都会原样返回，避免格式差异干扰对比
        cls.conf.write_text(CONF.format(model=str(model).replace("\\", "/")), encoding="utf-8")
        cls.bash = _find_bash()
        cls.pwsh = _find_powershell()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, cmd):
        env = dict(os.environ)
        git_usr = str(Path(self.bash).parent) if self.bash.lower().endswith("bash.exe") else ""
        if git_usr:
            env["PATH"] = git_usr + os.pathsep + env.get("PATH", "")
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, f"命令失败: {cmd}\nstderr={proc.stderr[-800:]}")
        return proc.stdout.split()

    def test_bash_prints_args(self):
        tokens = self._run([self.bash, "scripts/start-llama.sh",
                            "--conf", str(self.conf), "--print-args"])
        self.assertIn("--ctx-size", tokens)
        self.assertIn("16384", tokens)

    def test_powershell_prints_args(self):
        tokens = self._run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                            "-File", "scripts/start-llama.ps1",
                            "-PrintArgs", "-ConfOverride", str(self.conf)])
        self.assertIn("--ctx-size", tokens)
        self.assertIn("16384", tokens)

    @retry(times=2, delay=2.0)
    def test_both_sides_agree(self):
        sh = self._run([self.bash, "scripts/start-llama.sh",
                        "--conf", str(self.conf), "--print-args"])
        ps = self._run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", "scripts/start-llama.ps1",
                        "-PrintArgs", "-ConfOverride", str(self.conf)])
        self.assertEqual(sh, ps, "两端 argv 不一致 —— 同一份 conf 必须产出同一串参数")

    def _mtp_conf(self, with_file=True, draft_lines=""):
        model = self.tmp / "m.gguf"
        mtp = self.tmp / "mtp.gguf"
        if with_file:
            mtp.write_text("draft", encoding="ascii")
        conf = self.tmp / ("mtp-" + ("on" if with_file else "missing") + ".ini")
        text = CONF.format(model=str(model).replace("\\", "/"))
        extra = ("\n" + draft_lines.strip()) if draft_lines.strip() else ""
        text = text.replace("[gpu]", "[gpu]\nmtp = true\nmtp_model = "
                            + str(mtp).replace("\\", "/") + extra)
        conf.write_text(text, encoding="utf-8")
        return conf

    @retry(times=2, delay=2.0)
    def test_mtp_args_match_and_present(self):
        conf = self._mtp_conf()
        sh = self._run([self.bash, "scripts/start-llama.sh",
                        "--conf", str(conf), "--print-args"])
        ps = self._run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", "scripts/start-llama.ps1",
                        "-PrintArgs", "-ConfOverride", str(conf)])
        self.assertEqual(sh, ps, "MTP 参数两端必须一致")
        for tokens in (sh, ps):
            self.assertIn("draft-mtp", tokens)
            self.assertIn("--spec-draft-model", tokens)
            self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "2")
            self.assertNotIn("--threads-draft", tokens)
            self.assertNotIn("--spec-draft-n-min", tokens)

    @retry(times=2, delay=2.0)
    def test_mtp_draft_params_match_and_are_emitted(self):
        conf = self._mtp_conf(draft_lines=(
            "draft_threads = 4\n"
            "draft_threads_batch = 5\n"
            "draft_n_max = 4\n"
            "draft_n_min = 1\n"
        ))
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "MTP 草稿参数两端必须逐字一致")
        for tokens in (sh, ps):
            self.assertEqual(tokens[tokens.index("--threads-draft") + 1], "4")
            self.assertEqual(tokens[tokens.index("--threads-batch-draft") + 1], "5")
            self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "4")
            self.assertEqual(tokens[tokens.index("--spec-draft-n-min") + 1], "1")

    @retry(times=2, delay=2.0)
    def test_missing_mtp_file_is_skipped_on_both_sides(self):
        conf = self._mtp_conf(with_file=False)
        sh = self._run([self.bash, "scripts/start-llama.sh",
                        "--conf", str(conf), "--print-args"])
        ps = self._run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", "scripts/start-llama.ps1",
                        "-PrintArgs", "-ConfOverride", str(conf)])
        self.assertEqual(sh, ps)
        self.assertNotIn("draft-mtp", sh, "草稿文件不存在时应跳过 MTP")

    def _tb_conf(self, server="", card=""):
        text = CONF.format(model=str(self.tmp / "m.gguf").replace("\\", "/"))
        if server:
            text = text.replace("[server]\n", "[server]\nthreads_batch = %s\n" % server)
        if card:
            text = text.replace("[gpu]\n", "[gpu]\nthreads_batch = %s\n" % card)
        conf = self.tmp / ("tb-%s-%s.ini" % (server or "0", card or "0"))
        conf.write_text(text, encoding="utf-8")
        return conf

    def _both(self, conf):
        sh = self._run([self.bash, "scripts/start-llama.sh",
                        "--conf", str(conf), "--print-args"])
        ps = self._run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", "scripts/start-llama.ps1",
                        "-PrintArgs", "-ConfOverride", str(conf)])
        return sh, ps

    @retry(times=2, delay=2.0)
    def test_threads_batch_from_server_matches(self):
        sh, ps = self._both(self._tb_conf(server="6"))
        self.assertEqual(sh, ps, "threads_batch 两端必须逐字一致")
        for tokens in (sh, ps):
            self.assertEqual(tokens[tokens.index("--threads-batch") + 1], "6")

    @retry(times=2, delay=2.0)
    def test_card_threads_batch_overrides_server(self):
        sh, ps = self._both(self._tb_conf(server="6", card="3"))
        self.assertEqual(sh, ps, "卡段覆盖时两端也必须一致")
        self.assertEqual(sh.count("--threads-batch"), 1)
        self.assertEqual(sh[sh.index("--threads-batch") + 1], "3")

    def test_empty_threads_batch_is_not_emitted(self):
        sh, ps = self._both(self._tb_conf())
        self.assertNotIn("--threads-batch", sh)
        self.assertNotIn("--threads-batch", ps)

    def _conf_with(self, name, server_lines="", card_lines=""):
        text = CONF.format(model=str(self.tmp / "m.gguf").replace("\\", "/"))
        if server_lines:
            text = text.replace("[server]\n", "[server]\n" + server_lines)
        if card_lines:
            text = text.replace("[gpu]\n", "[gpu]\n" + card_lines)
        conf = self.tmp / (name + ".ini")
        conf.write_text(text, encoding="utf-8")
        return conf

    @retry(times=2, delay=2.0)
    def test_batch_and_ubatch_flags_match(self):
        conf = self._conf_with("batch", server_lines="batch_size = 1024\nubatch_size = 256\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "-b/-ub 两端必须逐字一致")
        for tokens in (sh, ps):
            self.assertEqual(tokens[tokens.index("--batch-size") + 1], "1024")
            self.assertEqual(tokens[tokens.index("--ubatch-size") + 1], "256")

    @retry(times=2, delay=2.0)
    def test_card_batch_overrides_server(self):
        conf = self._conf_with("batch-card",
                               server_lines="batch_size = 1024\nubatch_size = 256\n",
                               card_lines="batch_size = 512\nubatch_size = 128\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "卡段覆盖 -b/-ub 时两端也必须一致")
        for tokens in (sh, ps):
            self.assertEqual(tokens[tokens.index("--batch-size") + 1], "512")
            self.assertEqual(tokens[tokens.index("--ubatch-size") + 1], "128")

    @retry(times=2, delay=2.0)
    def test_cont_batching_off_matches(self):
        conf = self._conf_with("cont-off", server_lines="cont_batching = false\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "连续批处理关闭时两端必须一致")
        self.assertIn("--no-cont-batching", sh)
        self.assertIn("--no-cont-batching", ps)

    def test_batch_defaults_are_absent(self):
        sh, ps = self._both(self._conf_with("batch-default"))
        for flag in ("--batch-size", "--ubatch-size", "--no-cont-batching"):
            self.assertNotIn(flag, sh, flag)
            self.assertNotIn(flag, ps, flag)

    @retry(times=2, delay=2.0)
    def test_card_threads_override(self):
        conf = self._conf_with("threads-card", card_lines="threads = 3\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "按卡 threads 两端必须一致")
        for tokens in (sh, ps):
            self.assertEqual(tokens[tokens.index("--threads") + 1], "3")

    def test_server_threads_used_without_override(self):
        sh, ps = self._both(self._conf_with("threads-default"))
        for tokens in (sh, ps):
            self.assertEqual(tokens[tokens.index("--threads") + 1], "8")

    @retry(times=2, delay=2.0)
    def test_utf8_bom_conf_is_parsed_the_same(self):
        """Windows 编辑器可能把 conf 存成带 BOM 的 UTF-8：两端必须读到同一个角色。"""
        model = str(self.tmp / "m.gguf").replace("\\", "/")
        text = CONF.format(model=model)
        text = text.replace("active = base", "active = qwen4")
        text = text.replace("[model]\n", "[model]\nqwen4 = %s\n" % model)
        text = text.replace("[gpu]\n", "[qwen4]\nctx_size = 8192\n[gpu]\n")
        conf = self.tmp / "bom.ini"
        conf.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "带 UTF-8 BOM 的 conf，两端必须一致")
        self.assertEqual(sh[sh.index("--ctx-size") + 1], "8192")

    @retry(times=2, delay=2.0)
    def test_engram_ssd_flags_match(self):
        conf = self._conf_with("engram-ssd", card_lines="engram_mode = ssd\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "Engram ssd 参数两端必须一致")
        for tokens in (sh, ps):
            i = tokens.index("--load-mode")
            self.assertEqual(tokens[i + 1], "mmap")
            i = tokens.index("--lazy-mode")
            self.assertEqual(tokens[i + 1], "on")
            self.assertIn("per_layer_token_embd=CPU", tokens)

    @retry(times=2, delay=2.0)
    def test_engram_ram_flags_match(self):
        conf = self._conf_with("engram-ram", card_lines="engram_mode = ram\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "Engram ram 参数两端必须一致")
        for tokens in (sh, ps):
            self.assertEqual(tokens[tokens.index("--lazy-mode") + 1], "off")
            self.assertIn("per_layer_token_embd=CPU", tokens)

    @retry(times=2, delay=2.0)
    def test_engram_vram_uses_cuda_target_with_lazy_off(self):
        conf = self._conf_with("engram-vram", card_lines="engram_mode = vram\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "Engram vram 参数两端必须一致")
        for tokens in (sh, ps):
            self.assertIn("per_layer_token_embd=CUDA0", tokens)
            self.assertNotIn("--load-mode", tokens)
            # W3-10 真机：vram 必须关 lazy，否则表还在 CPU_Mapped，显存不涨
            self.assertEqual(tokens[tokens.index("--lazy-mode") + 1], "off")

    @retry(times=2, delay=2.0)
    def test_engram_external_table_adds_ple(self):
        table = self.tmp / "external-engram.gguf"
        table.write_bytes(build([("per_layer_token_embd.weight", [128, 64], 20)]))
        conf = self._conf_with(
            "engram-ple",
            card_lines="engram_mode = ssd\nengram_path = %s\n" % str(table).replace("\\", "/"))
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "外置表 --ple 两端必须一致")
        for tokens in (sh, ps):
            self.assertIn("--ple", tokens)
            self.assertEqual(tokens[tokens.index("--ple") + 1], str(table).replace("\\", "/"))

    @retry(times=2, delay=2.0)
    def test_extra_args_keeps_handwritten_engram_flags(self):
        conf = self._conf_with(
            "engram-dup",
            card_lines="engram_mode = ssd\n"
                       "extra_args = --lazy-mode off -ot per_layer_token_embd=CUDA0\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "手写优先时两端必须一致")
        for tokens in (sh, ps):
            self.assertEqual(tokens.count("--lazy-mode"), 1)
            self.assertEqual(tokens.count("-ot"), 1)
            self.assertIn("per_layer_token_embd=CUDA0", tokens)
            self.assertNotIn("per_layer_token_embd=CPU", tokens)
            self.assertIn("--load-mode", tokens)      # 没手写的仍然生成

    @retry(times=2, delay=2.0)
    def test_offload_flags_match(self):
        conf = self._conf_with(
            "offload",
            card_lines="no_kv_offload = true\nmlock = true\nno_mmap = true\nn_cpu_moe = 7\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "卸载参数两端必须一致")
        for tokens in (sh, ps):
            for flag in ("--no-kv-offload", "--mlock", "--no-mmap"):
                self.assertIn(flag, tokens)
            self.assertEqual(tokens[tokens.index("--n-cpu-moe") + 1], "7")
            self.assertNotIn("--cpu-moe", tokens)

    @retry(times=2, delay=2.0)
    def test_moe_cache_flags_match(self):
        conf = self._conf_with(
            "moe-cache",
            card_lines="moe_cache_mib = 6000\nmoe_cache_cpu_share = 0.5\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "MoE 缓存参数两端必须逐字一致")
        for tokens in (sh, ps):
            self.assertEqual(tokens[tokens.index("--moe-cache-mib") + 1], "6000")
            self.assertEqual(tokens[tokens.index("--moe-cache-cpu-share") + 1], "0.5")

    @retry(times=2, delay=2.0)
    def test_handwritten_moe_cache_wins(self):
        conf = self._conf_with(
            "moe-cache-dup",
            card_lines="moe_cache_mib = 6000\n"
                       "extra_args = --moe-cache-mib 1000 --moe-cache-cpu-share 0.9\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps)
        for tokens in (sh, ps):
            self.assertEqual(tokens.count("--moe-cache-mib"), 1)
            self.assertEqual(tokens[tokens.index("--moe-cache-mib") + 1], "1000")
            self.assertEqual(tokens.count("--moe-cache-cpu-share"), 1)
            self.assertEqual(tokens[tokens.index("--moe-cache-cpu-share") + 1], "0.9")

    @retry(times=2, delay=2.0)
    def test_handwritten_n_cpu_moe_wins(self):
        conf = self._conf_with(
            "offload-dup",
            card_lines="n_cpu_moe = 7\n"
                       "extra_args = --n-cpu-moe 3\n")
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps)
        for tokens in (sh, ps):
            self.assertEqual(tokens.count("--n-cpu-moe"), 1)
            self.assertEqual(tokens[tokens.index("--n-cpu-moe") + 1], "3")

    # ---- B-01/B-02：自建卡不继承 base 专属旧键；base 保留 `[model]` 回落；与面板同口径 ----

    def _role_args(self, conf, role):
        sh = self._run([self.bash, "scripts/start-llama.sh",
                        "--conf", str(conf), "--instance-role", role, "--print-args"])
        ps = self._run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", "scripts/start-llama.ps1",
                        "-PrintArgs", "-ConfOverride", str(conf), "-InstanceRole", role])
        return sh, ps

    def _inheritance_conf(self):
        files = {}
        for name, data in (("base.gguf", b"base"), ("qwen4.gguf", b"qwen"),
                           ("base-mmproj.gguf", b"mm"), ("base-mtp.gguf", b"mtp")):
            p = self.tmp / name
            p.write_bytes(data)
            files[name] = p
        text = (
            "[models]\nactive = qwen4\n\n"
            "[model]\nmodel = {base}\nqwen4 = {qwen}\n"
            "mmproj = {mmproj}\nthink_max_tok = 123\n\n"
            "[vision]\nenabled = true\n\n"
            "[server]\nhost = 127.0.0.1\nport = 18080\nthreads = 8\nparallel = 2\njinja = true\n\n"
            "[gpu]\nn_gpu_layers = 20\nctx_size = 16384\ncache_type_k = Q4_0\ncache_type_v = q4_0\n"
            "flash_attn = off\nmtp = true\nmtp_model = {mtp}\n"
            "extra_args = --gpu-global-flag\nreasoning_format = deepseek\n\n"
            "[extra]\nargs = --no-warmup --verbose\n\n"
            "[qwen4]\nctx_size = 8192\n"
        ).format(base=files["base.gguf"].as_posix(), qwen=files["qwen4.gguf"].as_posix(),
                 mmproj=files["base-mmproj.gguf"].as_posix(), mtp=files["base-mtp.gguf"].as_posix())
        conf = self.tmp / "inheritance.ini"
        conf.write_text(text, encoding="utf-8")
        return conf, files

    @retry(times=2, delay=2.0)
    def test_custom_card_does_not_inherit_base_only_keys(self):
        """B-01/B-02：自建卡只读自己的卡段——不继承 base 的 mmproj/think_max/MTP/extra_args/reasoning_format。"""
        conf, _ = self._inheritance_conf()
        sh, ps = self._role_args(conf, "qwen4")
        self.assertEqual(sh, ps, "自建卡两端 argv 必须逐字一致")
        for tokens in (sh, ps):
            for flag in ("--mmproj", "--reasoning-budget", "--spec-type",
                         "--spec-draft-model", "--reasoning-format", "--gpu-global-flag"):
                self.assertNotIn(flag, tokens, "自建卡不应继承 base 的 " + flag)
            # base 卡的 [gpu] GPU 参数仍生效（BRIEF §2.1）；卡段覆盖照旧
            self.assertEqual(tokens[tokens.index("--n-gpu-layers") + 1], "20")
            self.assertEqual(tokens[tokens.index("--ctx-size") + 1], "8192")
            self.assertEqual(tokens[tokens.index("-fa") + 1], "on")
            self.assertIn("--no-warmup", tokens)

    @retry(times=2, delay=2.0)
    def test_base_card_keeps_legacy_model_fallback(self):
        """仅 base 卡保留旧式 `[model] mmproj` / `[model] think_max_tok` 回落；[gpu] MTP/extra_args 照常生效。"""
        conf, files = self._inheritance_conf()
        sh, ps = self._role_args(conf, "base")
        self.assertEqual(sh, ps, "base 两端 argv 必须逐字一致")
        for tokens in (sh, ps):
            self.assertEqual(tokens[tokens.index("--mmproj") + 1], files["base-mmproj.gguf"].as_posix())
            self.assertEqual(tokens[tokens.index("--reasoning-budget") + 1], "123")
            self.assertEqual(tokens[tokens.index("--spec-draft-model") + 1], files["base-mtp.gguf"].as_posix())
            self.assertEqual(tokens[tokens.index("--reasoning-format") + 1], "deepseek")
            self.assertIn("--gpu-global-flag", tokens)
            self.assertEqual(tokens[tokens.index("--ctx-size") + 1], "16384")

    def test_panel_matches_launchers_for_inheritance(self):
        """启动器与面板同口径：自建卡不回落、base 卡回落到 [model]（B-01/B-02）。"""
        import sys
        sys.path.insert(0, str(ROOT / "panel"))
        import config as panel_config
        import models as panel_models

        conf, files = self._inheritance_conf()
        cards = panel_models.build_models(panel_config.parse_conf(conf))
        base, custom = cards["base"], cards["qwen4"]
        # 自建卡：不继承 base 的 [model] mmproj / [model] think_max_tok / [gpu] mtp/extra_args
        self.assertEqual(custom["think_max_tok"], 0)
        self.assertFalse(custom["mtp"])
        self.assertEqual(custom["mmproj"], "")
        self.assertFalse(custom["vision_ok"])
        self.assertFalse(custom["vision"])
        self.assertEqual(custom["extra_args"], "")
        # base 卡：旧式 [model] 回落与启动器一致
        self.assertEqual(base["mmproj"], files["base-mmproj.gguf"].as_posix())
        self.assertEqual(base["think_max_tok"], 123)
        self.assertTrue(base["mtp"])
        self.assertEqual(base["extra_args"], "--gpu-global-flag")

    # ---- B-07：engram_mode 为空/未启用 = 禁用外置 Engram（不发 --ple；面板不计预算）----

    def _engram_table(self):
        table = self.tmp / "external-engram.gguf"
        table.write_bytes(build([("per_layer_token_embd.weight", [128, 64], 20)]))
        return table

    @retry(times=2, delay=2.0)
    def test_engram_without_mode_does_not_emit_ple(self):
        table = self._engram_table()
        conf = self._conf_with("engram-no-mode",
                               card_lines="engram_path = %s\n" % table.as_posix())
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "外置表 + 空 mode 两端必须一致")
        for tokens in (sh, ps):
            self.assertNotIn("--ple", tokens, "engram_mode 为空 = 不启用外置 Engram，不得发 --ple")
            self.assertNotIn("--load-mode", tokens)
            self.assertNotIn("--lazy-mode", tokens)
            self.assertNotIn("per_layer_token_embd=CPU", tokens)

    @retry(times=2, delay=2.0)
    def test_engram_unknown_mode_does_not_emit_ple(self):
        table = self._engram_table()
        conf = self._conf_with("engram-off-mode",
                               card_lines="engram_mode = none\nengram_path = %s\n" % table.as_posix())
        sh, ps = self._both(conf)
        self.assertEqual(sh, ps, "外置表 + 未知 mode 两端必须一致")
        for tokens in (sh, ps):
            self.assertNotIn("--ple", tokens, "未知 engram_mode = 未启用，不得发 --ple")

    def test_panel_engram_mode_gate_matches_launcher(self):
        import sys
        sys.path.insert(0, str(ROOT / "panel"))
        import config as panel_config
        import models as panel_models

        table = self._engram_table()
        off_conf = self._conf_with("engram-panel-off",
                                   card_lines="engram_path = %s\n" % table.as_posix())
        off = panel_models.build_models(panel_config.parse_conf(off_conf))["base"]
        self.assertFalse(off["engram_present"], "空 mode 外置表不计入预算（present=False）")
        self.assertFalse(off["engram_external"])
        self.assertEqual(off["engram_path"], "")
        self.assertEqual(off["engram_path_cfg"], table.as_posix())
        self.assertEqual(off["engram_mode"], "")

        on_conf = self._conf_with("engram-panel-on",
                                  card_lines="engram_mode = ssd\nengram_path = %s\n" % table.as_posix())
        on = panel_models.build_models(panel_config.parse_conf(on_conf))["base"]
        self.assertTrue(on["engram_external"])
        self.assertEqual(on["engram_mode"], "ssd")
        self.assertEqual(on["engram_path"], str(table))

    def test_shared_expectations(self):
        """把两年踩过的坑固化成断言：KV+fa 联动、q4_0 小写、extra 在后。"""
        for tokens in (
            self._run([self.bash, "scripts/start-llama.sh",
                       "--conf", str(self.conf), "--print-args"]),
        ):
            i = tokens.index("-fa")
            self.assertEqual(tokens[i + 1], "on", "KV 用了 q4_0 就必须自动开 flash-attn")
            k = tokens.index("--cache-type-k")
            self.assertEqual(tokens[k + 1], "q4_0", "cache-type 必须统一小写")
            self.assertEqual(tokens[-2:], ["--no-warmup", "--verbose"],
                             "[extra] args 必须排在最后")


def _bash_has_python3(bash):
    try:
        proc = subprocess.run([bash, "-c", "command -v python3"], capture_output=True,
                              text=True, timeout=30)
    except Exception:
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


@unittest.skipUnless(_find_bash() and (ROOT / "scripts" / "start-llama.sh").exists(),
                     "需要 bash 与 Linux 启动器")
class SwitchRoleBomTest(unittest.TestCase):
    """B-13：`start-llama.sh --<role>` 切角色要能处理带 UTF-8 BOM 的 conf。

    旧实现按 utf-8 读，`\\ufeff[models]` 匹配不到 `^\\s*\\[models\\]`，会在文件头再插一个
    [models]；切换后 sh 读新角色、面板/ps1 读旧 active。这里跑真脚本（无 llama-server，
    切换后启动阶段失败退出，但配置改写已完成），验证 BOM、单个 [models] 段与两端读取。
    """

    @classmethod
    def setUpClass(cls):
        cls.bash = _find_bash()
        if not _bash_has_python3(cls.bash):
            raise unittest.SkipTest("需要 bash 里可用的 python3（start-llama.sh 切角色用）")
        cls.pwsh = _find_powershell()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="launcher-switch-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_text("x", encoding="ascii")
        self.conf = self.tmp / "llama.conf.ini"

    def _write_conf(self, bom=False, crlf=False):
        nl = "\r\n" if crlf else "\n"
        text = nl.join([
            "[models]",
            "active = base",
            "",
            "[model]",
            "model = " + self.model.as_posix(),
            "qwen4 = " + self.model.as_posix(),
            "",
            "[gpu]",
            "ctx_size = 16384",
            "",
            "[qwen4]",
            "ctx_size = 8192",
            "",
            "[llama]",
            "server_exe = /nonexistent/llama-server",
            "",
            "[server]",
            "port = 45999",
            "",
        ])
        data = text.encode("utf-8")
        if bom:
            data = b"\xef\xbb\xbf" + data
        self.conf.write_bytes(data)

    def _run(self, args, timeout=120):
        env = dict(os.environ)
        env["LLAMA_CPP_ROOT"] = str(self.tmp)
        git_usr = str(Path(self.bash).parent) if self.bash.lower().endswith("bash.exe") else ""
        if git_usr:
            env["PATH"] = git_usr + os.pathsep + env.get("PATH", "")
        return subprocess.run([self.bash, "scripts/start-llama.sh"] + args,
                              cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=timeout)

    def test_switch_on_bom_conf_keeps_bom_and_single_models_section(self):
        self._write_conf(bom=True, crlf=True)
        self.assertTrue(self.conf.read_bytes().startswith(b"\xef\xbb\xbf"))
        proc = self._run(["--conf", str(self.conf), "--qwen4"])
        self.assertNotEqual(proc.returncode, 0, "没有 llama-server 时切换应在启动阶段失败")
        data = self.conf.read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"), "切换后必须保留原 BOM")
        self.assertEqual(data.count(b"\xef\xbb\xbf"), 1, "BOM 只能出现在文件开头")
        text = data.decode("utf-8-sig")
        self.assertEqual(len(re.findall(r"(?m)^\s*\[models\]", text)), 1,
                         "BOM conf 切换后不得出现重复 [models] 段")
        self.assertRegex(text, r"(?m)^active\s*=\s*qwen4\s*$")
        self.assertIn("\r\n", text, "原 CRLF 换行应保留")

        # 旧 bug 下 ps1/面板会读回旧 active=base；切换后两端都应读到 qwen4（ctx 8192）
        proc = self._run(["--conf", str(self.conf), "--print-args"])
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        tokens = proc.stdout.split()
        self.assertEqual(tokens[tokens.index("--ctx-size") + 1], "8192")
        if self.pwsh:
            ps = subprocess.run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                                 "-File", "scripts/start-llama.ps1",
                                 "-PrintArgs", "-ConfOverride", str(self.conf)],
                                cwd=str(ROOT), capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(ps.returncode, 0, ps.stderr[-500:])
            ptokens = ps.stdout.split()
            self.assertEqual(ptokens[ptokens.index("--ctx-size") + 1], "8192",
                             "ps1 必须读到切换后的 active=qwen4")

    def test_switch_without_bom_stays_without_bom(self):
        self._write_conf(bom=False, crlf=False)
        proc = self._run(["--conf", str(self.conf), "--qwen4"])
        self.assertNotEqual(proc.returncode, 0)
        data = self.conf.read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"), "原本没有 BOM 的 conf 不应被加上 BOM")
        text = data.decode("utf-8")
        self.assertEqual(len(re.findall(r"(?m)^\s*\[models\]", text)), 1)
        self.assertRegex(text, r"(?m)^active\s*=\s*qwen4\s*$")


if __name__ == "__main__":
    unittest.main()
