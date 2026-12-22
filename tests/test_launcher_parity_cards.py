# -*- coding: utf-8 -*-
"""启动器一致性（卡段覆盖 / 继承 / Engram / 卸载与 MoE 缓存，以及与面板同口径）。"""
import sys
import unittest

try:
    from _gguf import build
    from _launcher_parity import HAS_LAUNCHERS, ROOT, LauncherParityCase
    from _retry import retry
except ImportError:  # 从 repo 根以 tests.test_launcher_parity_cards 方式加载
    from tests._gguf import build
    from tests._launcher_parity import HAS_LAUNCHERS, ROOT, LauncherParityCase
    from tests._retry import retry


@unittest.skipUnless(HAS_LAUNCHERS, "需要 bash + PowerShell，且当前分支带 Linux 启动器")
class LauncherParityCardsTest(LauncherParityCase):
    """卡段/Engram/继承相关的 argv 一致性与面板同口径断言。"""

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

    def _engram_table(self):
        table = self.tmp / "external-engram.gguf"
        table.write_bytes(build([("per_layer_token_embd.weight", [128, 64], 20)]))
        return table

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


if __name__ == "__main__":
    unittest.main()
