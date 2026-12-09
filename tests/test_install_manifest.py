# -*- coding: utf-8 -*-
"""E 的防漂移守卫：两套安装器必须读同一份资产清单，不许各自硬编码。

背景（§11.5）：setup.ps1 与 scripts/setup-linux.sh 是两种语言的两套实现，
但做的是同一件事。以前各写各的资产正则，已经漂移过一次
（per_page 30 vs 15、后端枚举不同）。现在规则在 scripts/llama-assets.json，
这里确保它一直是一份、而且两边真的在用它。
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "scripts" / "llama-assets.json"
PS1 = ROOT / "setup.ps1"
SH = ROOT / "scripts" / "setup-linux.sh"
DOC = ROOT / "docs" / "INSTALL.md"


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(MANIFEST.read_text(encoding="utf-8-sig"))

    def test_required_keys(self):
        for key in ("api", "backends", "aux"):
            self.assertIn(key, self.data, f"清单缺少 {key}")
        self.assertIn("win", self.data["backends"])
        self.assertIn("linux", self.data["backends"])

    def test_no_dead_defaults_key(self):
        """审计 P3-6：`defaults` 曾是一份没人读的死数据（两端各自实现探测）。
        要么两端真读，要么删掉；这里钉住「不许再放回来当装饰」。"""
        self.assertNotIn("defaults", self.data)

    def test_api_points_at_llama_cpp(self):
        self.assertIn("api.github.com", self.data["api"])
        self.assertIn("ggml-org/llama.cpp", self.data["api"])

    def test_patterns_are_valid_regex(self):
        pats = []
        for os_name, backends in self.data["backends"].items():
            for name, spec in backends.items():
                pats.append((f"{os_name}/{name}", spec["pattern"]))
        for name, spec in self.data["aux"].items():
            pats.append((f"aux/{name}", spec["pattern"]))
        self.assertTrue(pats, "清单里一条规则都没有")
        for name, pat in pats:
            try:
                re.compile(pat)
            except re.error as exc:  # noqa: PERF203
                self.fail(f"{name} 的正则不合法：{pat} ({exc})")

    def test_patterns_match_real_asset_names(self):        # 用真实的 llama.cpp 资产名当夹具，避免正则写歪了还没人发现
        win = self.data["backends"]["win"]
        self.assertTrue(re.search(win["cuda"]["pattern"],
                                  "llama-b6123-bin-win-cuda-12.4-x64.zip"))
        self.assertTrue(re.search(win["vulkan"]["pattern"],
                                  "llama-b6123-bin-win-vulkan-x64.zip"))
        linux = self.data["backends"]["linux"]
        self.assertTrue(re.search(linux["cuda"]["pattern"],
                                  "llama-b6123-bin-ubuntu-cuda-12.4-x64.tar.gz"))
        self.assertTrue(re.search(linux["cpu"]["pattern"],
                                  "llama-b6123-bin-ubuntu-x64.tar.gz"))
        # 真实资产名带构建号：cudart-llama-b<build>-bin-win-cuda-<ver>-x64.zip
        self.assertTrue(re.search(self.data["aux"]["cudart"]["pattern"],
                                  "cudart-llama-b12681-bin-win-cuda-13.5-x64.zip"))
        # Linux 的 CUDA 也要 cudart（名字取自 scripts/llama-bin-hashes.txt）
        self.assertEqual(self.data["backends"]["linux"]["cuda"].get("aux"), "cudart_linux")
        self.assertTrue(re.search(self.data["aux"]["cudart_linux"]["pattern"],
                                  "cudart-llama-b12681-bin-ubuntu-cuda-13.5-x64.tar.gz"))

class InstallersUseManifestTest(unittest.TestCase):
    def scripts(self):
        """setup-linux.sh 是 Linux-only 文件（main 分支上不存在），这里要能跳过去。"""
        return [p for p in (PS1, SH) if p.exists()]

    def test_scripts_exist(self):
        self.assertTrue(PS1.exists(), "setup.ps1 不见了")
        self.assertTrue(self.scripts(), "两个安装器一个都找不到")

    def test_both_scripts_reference_the_manifest(self):
        for path in self.scripts():
            text = path.read_text(encoding="utf-8")
            self.assertIn("llama-assets.json", text,
                          f"{path.name} 没有引用共享资产清单")

    def test_no_hardcoded_asset_patterns_left(self):
        # 这些片段一旦重新出现在脚本里，说明又有人绕开清单直接写正则
        plan = {PS1: ("-bin-win-cuda-", "-bin-win-vulkan-"),
                SH: ("-bin-ubuntu-cuda-", "-bin-ubuntu-vulkan-", "-bin-ubuntu-rocm-")}
        for path, needles in plan.items():
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            for needle in needles:
                self.assertNotIn(needle, text,
                                 f"{path.name} 里还有硬编码资产名 {needle}")

    def test_no_hardcoded_release_api_left(self):
        api = "api.github.com/repos/ggml-org/llama.cpp/releases"
        for path in self.scripts():
            self.assertNotIn(api, path.read_text(encoding="utf-8"),
                             f"{path.name} 里还有写死的 release API")


class InstallDocTest(unittest.TestCase):
    def test_doc_exists_and_states_packages_stay_split(self):
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("llama-assets.json", text)
        self.assertIn("仍然分开", text, "文档必须写明发行包不合并")


if __name__ == "__main__":
    unittest.main()
