# -*- coding: utf-8 -*-
"""资产选择规则（R-01/R-04）：主包正则要匹配真实上游资产名、不能误匹配 cudart-*；
Windows cudart 兼容当前上游的无 build 号命名与旧版 b<build> 命名；Windows 后端含 cpu/rocm。
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class LlamaAssetPatternTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((ROOT / "scripts" / "llama-assets.json").read_text(encoding="utf-8"))

    def pattern(self, platform, backend):
        return self.data["backends"][platform][backend]["pattern"]

    def test_main_patterns_match_real_assets_and_exclude_cudart(self):
        # b13331（2026-12-15）上游真实资产名
        cases = {
            ("win", "cuda"): ["llama-b13331-bin-win-cuda-12.4-x64.zip",
                              "llama-b13331-bin-win-cuda-13.5-x64.zip"],
            ("win", "vulkan"): ["llama-b13331-bin-win-vulkan-x64.zip"],
            ("win", "rocm"): ["llama-b13331-bin-win-rocm-10.0-x64.zip"],
            ("win", "cpu"): ["llama-b13331-bin-win-cpu-x64.zip"],
            ("linux", "cuda"): ["llama-b13331-bin-ubuntu-cuda-12.8-x64.tar.gz",
                                "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"],
            ("linux", "vulkan"): ["llama-b13331-bin-ubuntu-vulkan-x64.tar.gz"],
            ("linux", "rocm"): ["llama-b13331-bin-ubuntu-rocm-10.0-x64.tar.gz"],
            ("linux", "cpu"): ["llama-b13331-bin-ubuntu-x64.tar.gz"],
        }
        for (platform, backend), names in cases.items():
            pat = self.pattern(platform, backend)
            for main_name in names:
                self.assertTrue(re.search(pat, main_name),
                                f"{platform}/{backend} 匹配不到主包 {main_name}")
                self.assertFalse(
                    re.search(pat, "cudart-" + main_name),
                    f"{platform}/{backend} 会把 cudart 包误当主包：{pat}")

    def test_main_patterns_skip_arm64(self):
        # 上游同时发布 arm64 资产；x64 规则不能把它选进来（Windows 安装器只取 x64）
        cases = (
            ("win", "cuda", "llama-b13331-bin-win-cuda-13.5-arm64.zip"),
            ("win", "vulkan", "llama-b13331-bin-win-vulkan-arm64.zip"),
            ("win", "cpu", "llama-b13331-bin-win-cpu-arm64.zip"),
            ("linux", "cuda", "llama-b13331-bin-ubuntu-cuda-13.5-arm64.tar.gz"),
            ("linux", "vulkan", "llama-b13331-bin-ubuntu-vulkan-arm64.tar.gz"),
        )
        for platform, backend, name in cases:
            self.assertFalse(re.search(self.pattern(platform, backend), name),
                             f"{platform}/{backend} 误匹配 arm64：{name}")

    def test_aux_cudart_matches_real_and_legacy_names(self):
        pat = self.data["aux"]["cudart"]["pattern"]
        # 当前上游：没有 build 号（旧夹具带 b12681，掩盖过 REL-03）
        self.assertTrue(re.search(pat, "cudart-llama-bin-win-cuda-13.5-x64.zip"))
        self.assertTrue(re.search(pat, "cudart-llama-bin-win-cuda-12.4-x64.zip"))
        # 旧版/兼容：带 build 号（b12681 的 pin 仍应可用）
        self.assertTrue(re.search(pat, "cudart-llama-b12681-bin-win-cuda-13.5-x64.zip"))
        for not_cudart in (
            "llama-b13331-bin-win-cuda-13.5-x64.zip",
            "llama-b13331-bin-win-cpu-x64.zip",
            "llama-b13331-bin-win-vulkan-x64.zip",
            "cudart-llama-bin-win-cuda-13.5-arm64.zip",
        ):
            self.assertFalse(re.search(pat, not_cudart), f"win cudart 规则误匹配：{not_cudart}")

    def test_aux_cudart_linux_matches_with_and_without_build(self):
        pat = self.data["aux"]["cudart_linux"]["pattern"]
        # 当前上游带 build 号；正则同时兼容不带 build 号的写法
        self.assertTrue(re.search(pat, "cudart-llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"))
        self.assertTrue(re.search(pat, "cudart-llama-b13331-bin-ubuntu-cuda-12.8-x64.tar.gz"))
        self.assertTrue(re.search(pat, "cudart-llama-bin-ubuntu-cuda-13.5-x64.tar.gz"))
        for not_cudart in (
            "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz",
            "llama-b13331-bin-ubuntu-x64.tar.gz",
            "cudart-llama-b13331-bin-ubuntu-cuda-13.5-arm64.tar.gz",
        ):
            self.assertFalse(re.search(pat, not_cudart), f"linux cudart 规则误匹配：{not_cudart}")

    def test_windows_backend_matrix_includes_cpu_and_rocm(self):
        win = self.data["backends"]["win"]
        for backend in ("cuda", "vulkan", "cpu", "rocm"):
            self.assertIn(backend, win, f"Windows 后端矩阵缺 {backend}")
        self.assertEqual(win["cuda"].get("aux"), "cudart")
        for backend in ("cpu", "rocm"):
            self.assertNotIn("aux", win[backend], f"{backend} 不需要 cudart 辅助包")

    def test_cuda_version_is_extractable_for_pairing(self):
        """R-13：安装器从资产名里抽 CUDA 版本做配对，真实主包/cudart 名称都要能抽出且一致。"""
        def ver(name):
            return re.search(r"cuda-([0-9]+(?:\.[0-9]+)*)", name).group(1)

        pairs = [
            ("llama-b13331-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-12.4-x64.zip"),
            ("llama-b13331-bin-win-cuda-13.5-x64.zip", "cudart-llama-bin-win-cuda-13.5-x64.zip"),
            ("llama-b13331-bin-ubuntu-cuda-12.8-x64.tar.gz",
             "cudart-llama-b13331-bin-ubuntu-cuda-12.8-x64.tar.gz"),
            ("llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz",
             "cudart-llama-bin-ubuntu-cuda-13.5-x64.tar.gz"),
            ("llama-b12681-bin-ubuntu-cuda-13.5-x64.tar.gz",
             "cudart-llama-b12681-bin-ubuntu-cuda-13.5-x64.tar.gz"),
        ]
        for main, cudart in pairs:
            self.assertEqual(ver(main), ver(cudart), f"CUDA 版本抽不出来/不一致：{main} vs {cudart}")
            platform = "win" if "-win-" in main else "linux"
            self.assertTrue(re.search(self.pattern(platform, "cuda"), main))
            aux = self.data["backends"][platform]["cuda"]["aux"]
            self.assertTrue(re.search(self.data["aux"][aux]["pattern"], cudart))


if __name__ == "__main__":
    unittest.main()
