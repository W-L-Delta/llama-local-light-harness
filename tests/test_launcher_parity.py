# -*- coding: utf-8 -*-
"""两端启动器一致性：同一份 conf 必须产出同一串 llama-server argv。

背景：Windows 的 start-llama.ps1 和 Linux 的 start-llama.sh 各自拼参数，
曾经漂移过（ctx 默认 8192 vs 32768、cache-type 默认 q8_0 vs 不传、extra 顺序相反）。
现在两边都提供只读的 `-PrintArgs` / `--print-args`，这里直接用真脚本对比。

只在既有 PowerShell 又有 bash 的机器上跑（Windows）；其它平台跳过。
卡段/Engram/继承相关用例见 test_launcher_parity_cards.py，角色切换见
test_launcher_parity_switch.py。
"""
import unittest

try:
    from _launcher_parity import CONF, HAS_LAUNCHERS, LauncherParityCase
    from _retry import retry
except ImportError:  # 从 repo 根以 tests.test_launcher_parity 方式加载
    from tests._launcher_parity import CONF, HAS_LAUNCHERS, LauncherParityCase
    from tests._retry import retry


@unittest.skipUnless(HAS_LAUNCHERS, "需要 bash + PowerShell，且当前分支带 Linux 启动器")
class LauncherParityTest(LauncherParityCase):
    """核心 argv：打印、通用参数、线程/批处理、MTP 与 BOM 读取。"""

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


if __name__ == "__main__":
    unittest.main()
