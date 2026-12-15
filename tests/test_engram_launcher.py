# -*- coding: utf-8 -*-
"""Engram 启动器参数（W3-06）的静态守卫。

真正的 argv 一致性在 `test_launcher_parity.py` 里跑（需要 bash + PowerShell）；
这里只保证两端都写了三条分支、`--ple` 和「extra_args 手写优先」，且位置在 extra 之前。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PS1 = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")
SH_PATH = ROOT / "scripts" / "start-llama.sh"
SH = SH_PATH.read_text(encoding="utf-8") if SH_PATH.exists() else ""


class EngramLauncherStaticTest(unittest.TestCase):
    def test_ps1_has_all_modes(self):
        self.assertIn("engram_mode", PS1)
        self.assertIn("--load-mode", PS1)
        self.assertIn("--lazy-mode", PS1)
        self.assertIn("per_layer_token_embd=CPU", PS1)
        self.assertIn("per_layer_token_embd=CUDA0", PS1)
        self.assertIn("--ple", PS1)
        # 手写优先：extra_args 里出现过的 flag 用一个 $handled 表跳过
        self.assertIn("$handled", PS1)
        self.assertIn("--override-tensor", PS1)

    def test_sh_has_all_modes(self):
        if not SH:
            self.skipTest("main 分支没有 scripts/start-llama.sh")
        self.assertIn("engram_mode", SH)
        self.assertIn("--load-mode", SH)
        self.assertIn("--lazy-mode", SH)
        self.assertIn("per_layer_token_embd=CPU", SH)
        self.assertIn("per_layer_token_embd=CUDA0", SH)
        self.assertIn("--ple", SH)
        self.assertIn("extra_has", SH)

    def test_engram_flags_come_before_extra_args(self):
        self.assertLess(PS1.index("per_layer_token_embd=CPU"),
                        PS1.index("foreach ($blob in @($extra, $extraRole))"))
        if SH:
            self.assertLess(SH.index("per_layer_token_embd=CPU"),
                            SH.index('ARGS+=("${_tmp[@]}")'))

    def test_vram_forces_lazy_off_before_override(self):
        # W3-10 真机：lazy 默认 on 时，-ot CUDA0 仍会落到 CPU_Mapped；vram 必须关 lazy
        self.assertIn("$argList.Add('--lazy-mode'); $argList.Add('off')", PS1)
        if SH:
            self.assertRegex(
                SH,
                r'vram\)\s*\n\s*\[ "\$handled_lazy" = 0 \] && ARGS\+=\(--lazy-mode off\)')


if __name__ == "__main__":
    unittest.main()
