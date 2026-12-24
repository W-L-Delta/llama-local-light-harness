# -*- coding: utf-8 -*-
"""E 的防漂移守卫：两套安装器必须读同一份资产清单，不许各自硬编码。

背景（§11.5）：setup.ps1 与 scripts/setup-linux.sh 是两种语言的两套实现，
但做的是同一件事。以前各写各的资产正则，已经漂移过一次
（per_page 30 vs 15、后端枚举不同）。现在规则在 scripts/llama-assets.json，
这里确保它一直是一份、而且两边真的在用它。
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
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

    def test_no_dead_version_key(self):
        """DEAD-04：顶层 `version` 没有任何脚本/测试读取（只读 api/backends/aux），已删除。"""
        self.assertNotIn("version", self.data, "llama-assets.json 的 version 无消费者，不要再加回来")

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
        self.assertTrue(mentioned, "setup.ps1 里应该保留给操作者的 -Backend 提示")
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


def _find_powershell():
    """Windows PowerShell 或 pwsh；找不到就跳过 Windows 选版行为测试。"""
    for name in ("powershell", "pwsh"):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        cand = (Path(os.environ.get("SystemRoot", r"C:\Windows"))
                / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
        if cand.exists():
            return str(cand)
    return None


@unittest.skipUnless(SH.exists(), "setup-linux.sh 仅 linux 分支；main 无该文件")
class CudaPairingStaticTest(unittest.TestCase):
    """R-13：两个安装器都要按「主包 + 同 CUDA 版本 cudart」配对选版。"""

    def test_linux_pairs_by_cuda_version(self):
        text = SH.read_text(encoding="utf-8")
        self.assertIn('cuda_ver(main["name"])', text)
        self.assertIn('match = next((a for a in auxes if mv and cuda_ver(a["name"]) == mv), None)', text)
        self.assertIn("没有找到与主包同 CUDA 版本的 $AUX 包", text)

    def test_windows_pairs_by_cuda_version(self):
        text = PS1.read_text(encoding="utf-8")
        self.assertIn("function Get-CudaVersion", text)
        self.assertIn("function Select-LlamaRelease", text)
        self.assertIn("Select-LlamaRelease -Releases $releases -Pattern $pat -CudartPattern $cudartPat", text)
        self.assertIn("同 CUDA 版本 $(Get-CudaVersion $pkg.name) 配对", text)
        self.assertIn("没有找到与主包同 CUDA 版本的 cudart 运行库包", text)
        # 不能再各自独立取第一个匹配（旧 R-13 缺陷）
        self.assertNotIn("$rel.assets | Where-Object { $_.name -match $cudartPat } | Select-Object -First 1",
                         text, "cudart 不能独立于主包 CUDA 版本取第一个")


@unittest.skipUnless(_find_powershell(), "需要 PowerShell（Windows PowerShell 或 pwsh）")
class WindowsSelectionBehaviorTest(unittest.TestCase):
    """真跑 setup.ps1 里抽出来的 Get-CudaVersion/Select-LlamaRelease（不联网、不改系统）。"""

    @classmethod
    def setUpClass(cls):
        cls.pwsh = _find_powershell()
        cls.data = json.loads(MANIFEST.read_text(encoding="utf-8-sig"))
        cls.pat = cls.data["backends"]["win"]["cuda"]["pattern"]
        cls.aux_pat = cls.data["aux"]["cudart"]["pattern"]

    def _run_select(self, releases, cudart=True, pattern=None):
        text = PS1.read_text(encoding="utf-8-sig")
        m = re.search(r"function Get-CudaVersion.*?(?=\nfunction Invoke-WithMirror)", text, re.S)
        self.assertIsNotNone(m, "setup.ps1 里找不到 Get-CudaVersion/Select-LlamaRelease")
        tmp = Path(tempfile.mkdtemp(prefix="tlh-pair-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        harness = tmp / "select.ps1"
        harness.write_text(
            "param([string]$Fixture, [string]$Pattern, [string]$CudartPattern = '')\n"
            + m.group(0) + "\n"
            + "$releases = Get-Content -Raw -Encoding UTF8 -LiteralPath $Fixture | ConvertFrom-Json\n"
            + "$sel = Select-LlamaRelease -Releases $releases -Pattern $Pattern -CudartPattern $CudartPattern\n"
            + "if (-not $sel) { Write-Output 'NONE'; exit 0 }\n"
            + "Write-Output ('TAG=' + $sel.Release.tag_name)\n"
            + "Write-Output ('PKG=' + $sel.Package.name)\n"
            + "if ($sel.Cudart) { Write-Output ('CUDART=' + $sel.Cudart.name) } else { Write-Output 'CUDART=-' }\n",
            encoding="utf-8-sig")
        fixture = tmp / "releases.json"
        fixture.write_text(json.dumps(releases), encoding="utf-8")
        cmd = [self.pwsh, "-NoProfile"]
        if os.name == "nt":
            cmd += ["-ExecutionPolicy", "Bypass"]
        cmd += ["-File", str(harness), str(fixture), pattern or self.pat,
                self.aux_pat if cudart else ""]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = {}
        for line in proc.stdout.splitlines():
            if "=" in line:
                key, val = line.split("=", 1)
                result[key.strip()] = val.strip()
        return result

    @staticmethod
    def _asset(name):
        return {"name": name, "browser_download_url": "https://example.invalid/" + name}

    def test_same_release_multiple_cuda_versions_pair(self):
        main_124 = "llama-b13331-bin-win-cuda-12.4-x64.zip"
        main_135 = "llama-b13331-bin-win-cuda-13.5-x64.zip"
        cu_124 = "cudart-llama-bin-win-cuda-12.4-x64.zip"
        cu_135 = "cudart-llama-bin-win-cuda-13.5-x64.zip"
        releases = [{"tag_name": "b13331", "assets": [
            self._asset(main_124), self._asset(cu_135),
            self._asset(main_135), self._asset(cu_124)]}]
        got = self._run_select(releases)
        self.assertEqual(got.get("TAG"), "b13331")
        self.assertEqual(got.get("PKG"), main_124)
        self.assertEqual(got.get("CUDART"), cu_124,
                         "主包 CUDA 12.4 必须配同版本 cudart 12.4，不能拿 13.5 的运行库")

    def test_skips_release_without_same_version_cudart(self):
        new_main = "llama-b13332-bin-win-cuda-13.5-x64.zip"
        old_main = "llama-b13331-bin-win-cuda-12.8-x64.zip"
        old_cu = "cudart-llama-bin-win-cuda-12.8-x64.zip"
        releases = [
            {"tag_name": "b13332", "assets": [self._asset(new_main)]},
            {"tag_name": "b13331", "assets": [self._asset(old_main), self._asset(old_cu)]},
        ]
        got = self._run_select(releases)
        self.assertEqual(got.get("TAG"), "b13331", "应选第一个有完整配对的 release")
        self.assertEqual(got.get("PKG"), old_main)
        self.assertEqual(got.get("CUDART"), old_cu)

    def test_no_paired_release_degrades_to_first_main(self):
        main_135 = "llama-b13332-bin-win-cuda-13.5-x64.zip"
        cu_124 = "cudart-llama-bin-win-cuda-12.4-x64.zip"
        old_main = "llama-b13331-bin-win-cuda-12.8-x64.zip"
        releases = [
            {"tag_name": "b13332", "assets": [self._asset(main_135), self._asset(cu_124)]},
            {"tag_name": "b13331", "assets": [self._asset(old_main)]},
        ]
        got = self._run_select(releases)
        self.assertEqual(got.get("TAG"), "b13332")
        self.assertEqual(got.get("PKG"), main_135)
        self.assertEqual(got.get("CUDART"), "-", "没有同版本 cudart 时只装主包，不拿 12.4 凑数")

    def test_non_cuda_backend_takes_first_main(self):
        vulkan_pat = self.data["backends"]["win"]["vulkan"]["pattern"]
        releases = [
            {"tag_name": "b13332", "assets": [self._asset("llama-b13332-bin-win-vulkan-x64.zip")]},
            {"tag_name": "b13331", "assets": [self._asset("llama-b13331-bin-win-vulkan-x64.zip")]},
        ]
        got = self._run_select(releases, cudart=False, pattern=vulkan_pat)
        self.assertEqual(got.get("TAG"), "b13332")
        self.assertEqual(got.get("PKG"), "llama-b13332-bin-win-vulkan-x64.zip")
        self.assertEqual(got.get("CUDART"), "-")


if __name__ == "__main__":
    unittest.main()
