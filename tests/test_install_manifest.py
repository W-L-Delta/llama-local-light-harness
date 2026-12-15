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
        # 上游 b13331（2026-12-15）的真实资产名；见审计 REL-03/REL-04/REL-05
        win = self.data["backends"]["win"]
        self.assertTrue(re.search(win["cuda"]["pattern"],
                                  "llama-b13331-bin-win-cuda-12.4-x64.zip"))
        self.assertTrue(re.search(win["vulkan"]["pattern"],
                                  "llama-b13331-bin-win-vulkan-x64.zip"))
        self.assertTrue(re.search(win["cpu"]["pattern"],
                                  "llama-b13331-bin-win-cpu-x64.zip"))
        self.assertTrue(re.search(win["rocm"]["pattern"],
                                  "llama-b13331-bin-win-rocm-10.0-x64.zip"))
        linux = self.data["backends"]["linux"]
        self.assertTrue(re.search(linux["cuda"]["pattern"],
                                  "llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"))
        self.assertTrue(re.search(linux["cpu"]["pattern"],
                                  "llama-b13331-bin-ubuntu-x64.tar.gz"))
        self.assertTrue(re.search(linux["rocm"]["pattern"],
                                  "llama-b13331-bin-ubuntu-rocm-10.0-x64.tar.gz"))
        # Windows cudart 当前上游**不带** build 号（旧夹具带 b12681，掩盖过 REL-03）；
        # 旧版名称仍要兼容（pin 表里还有 b12681）。
        cudart_win = self.data["aux"]["cudart"]["pattern"]
        self.assertTrue(re.search(cudart_win,
                                  "cudart-llama-bin-win-cuda-13.5-x64.zip"))
        self.assertTrue(re.search(cudart_win,
                                  "cudart-llama-b12681-bin-win-cuda-13.5-x64.zip"))
        self.assertFalse(re.search(cudart_win, "llama-b13331-bin-win-cuda-13.5-x64.zip"),
                         "win cudart 规则不能把 CUDA 主包当运行库")
        self.assertFalse(re.search(cudart_win, "llama-b13331-bin-win-cpu-x64.zip"),
                         "win cudart 规则不能命中 CPU 包")
        # Linux 的 CUDA 也要 cudart（当前上游带 build 号；正则也兼容不带）
        self.assertEqual(self.data["backends"]["linux"]["cuda"].get("aux"), "cudart_linux")
        cudart_linux = self.data["aux"]["cudart_linux"]["pattern"]
        self.assertTrue(re.search(cudart_linux,
                                  "cudart-llama-b13331-bin-ubuntu-cuda-13.5-x64.tar.gz"))
        self.assertTrue(re.search(cudart_linux,
                                  "cudart-llama-bin-ubuntu-cuda-13.5-x64.tar.gz"))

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
        plan = {PS1: ("-bin-win-cuda-", "-bin-win-vulkan-", "-bin-win-cpu-", "-bin-win-rocm-"),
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


class WindowsBackendMatrixTest(unittest.TestCase):
    """R-04：Windows 后端矩阵在清单、setup.ps1 的 ValidateSet 与提示里必须一致。"""

    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(MANIFEST.read_text(encoding="utf-8-sig"))
        cls.ps1 = PS1.read_text(encoding="utf-8")

    def _validate_set(self):
        m = re.search(r"\[ValidateSet\(([^)]+)\)\]", self.ps1)
        self.assertIsNotNone(m, "setup.ps1 里找不到 -Backend 的 ValidateSet")
        return set(re.findall(r"'([a-z0-9]+)'", m.group(1)))

    def test_validate_set_covers_manifest_backends(self):
        allowed = self._validate_set()
        self.assertIn("auto", allowed, "auto 仍应作为默认值")
        self.assertEqual(set(self.data["backends"]["win"]), allowed - {"auto"},
                         "setup.ps1 的 -Backend 与 llama-assets.json 的 win 后端不一致")
        for backend in ("cpu", "rocm"):
            self.assertIn(backend, allowed, f"Windows 后端 {backend} 没进 ValidateSet")

    def test_backend_hints_only_recommend_supported_values(self):
        # 旧版自检失败提示推荐了 ValidateSet 里没有的 -Backend cpu（REL-05）；
        # 现在提示里出现的每个 -Backend <值> 都必须是脚本真正接受的后端。
        allowed = self._validate_set()
        mentioned = set(re.findall(r"-Backend\s+([a-z][a-z0-9]*)", self.ps1))
        self.assertTrue(mentioned, "setup.ps1 里应该保留给用户的 -Backend 提示")
        bad = sorted(mentioned - allowed)
        self.assertEqual(bad, [], f"提示里推荐了不可用的后端：{bad}")
        self.assertIn("cpu", mentioned, "自检/告警应给出可用的 CPU 兜底提示")

    def test_selfcheck_failure_hint_names_valid_alternatives(self):
        start = self.ps1.index("llama-server 起不来")
        block = self.ps1[start:start + 600]
        self.assertIn("-Backend vulkan", block)
        self.assertIn("-Backend cpu", block)


class InstallDocTest(unittest.TestCase):
    def test_doc_exists_and_states_packages_stay_split(self):
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("llama-assets.json", text)
        self.assertIn("仍然分开", text, "文档必须写明发行包不合并")


if __name__ == "__main__":
    unittest.main()
