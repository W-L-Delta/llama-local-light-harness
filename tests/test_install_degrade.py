# -*- coding: utf-8 -*-
"""守卫：安装器的「失败降级」契约（L-05）。

两个安装器都必须做到：**第 2 步拿不到 llama.cpp 时，不中断安装**——
配置、systemd 单元 / 计划任务、桌面入口 / 快捷方式照样装好，最后用非零退出码
提示「还差二进制」。用户实测时网络不通，旧版直接退出，结果连桌面图标都没有。

唯一例外（R-12）：SHA-256 校验失败（主包或 cudart）必须**立即中止整个安装**，
不写配置 / systemd 单元 / 桌面入口；Linux 用专用退出码 3，Windows 走未捕获异常。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "scripts" / "setup-linux.sh"
WIN = ROOT / "setup.ps1"
DOC = ROOT / "docs" / "INSTALL.md"


@unittest.skipUnless(LINUX.exists(), "main 分支没有 Linux 安装脚本")
class LinuxInstallerTest(unittest.TestCase):
    def setUp(self):
        self.text = LINUX.read_text(encoding="utf-8")

    def test_has_skip_download_flag(self):
        self.assertIn("--skip-download", self.text)
        self.assertIn("SKIP_DOWNLOAD", self.text)

    def test_download_failure_does_not_abort(self):
        # 下载段整体放进子 shell（`( ... ) || {`），里面的 die 只结束子 shell
        self.assertIn("  (\n  command -v jq", self.text, "下载段应包在子 shell 里")
        self.assertIn("  ) || {", self.text, "子 shell 失败要降级而不是退出")
        self.assertIn("BIN_READY=0", self.text)

    def test_hash_mismatch_aborts_whole_script(self):
        # R-12：SHA-256 失败（API digest 或仓库白名单；主包或 cudart）用 die_integrity → exit 3，
        # 外层 `( ... ) || { ... }` 看到 3 就整脚本中止，不再走「配置/systemd/桌面照装」的降级路径。
        self.assertIn("die_integrity() {", self.text)
        self.assertIn('die_integrity "SHA-256 不匹配', self.text)
        self.assertIn('die_integrity "SHA-256 与仓库白名单不一致', self.text)
        self.assertNotIn('die "SHA-256', self.text, "SHA 失败不能再走普通 die（会被子 shell 吞成降级）")
        self.assertIn('if [ "$rc" = "3" ]; then', self.text)
        self.assertIn("exit 3", self.text)
        self.assertIn("SHA-256 完整性校验失败：已中止整个安装", self.text)
        # 普通 die / 下载失败 / 缺摘要仍按降级契约走 BIN_READY=0 + 末尾 exit 2
        self.assertIn("BIN_READY=0", self.text)

    def test_exit_codes_documented(self):
        # 退出码写进 --help 能看到的文件头注释：0 成功 / 1 参数依赖 / 2 降级 / 3 完整性
        self.assertIn("退出码：", self.text)
        self.assertIn("3  完整性校验失败", self.text)
        self.assertIn("整脚本立即中止", self.text)

    def test_ends_with_nonzero_when_binary_missing(self):
        self.assertIn("exit 2", self.text)


class WindowsInstallerTest(unittest.TestCase):
    def setUp(self):
        self.text = WIN.read_text(encoding="utf-8")

    def test_download_failure_throws_instead_of_dying(self):
        self.assertNotIn('Die "下载失败（所有源都不可用）', self.text)
        self.assertIn('throw "下载失败（所有源都不可用）', self.text)

    def test_step2_catches_and_counts_failure(self):
        self.assertIn("$_.Exception.Message -like '下载失败*'", self.text)
        self.assertIn("$fail++", self.text)

    def test_step2_query_failure_also_degrades(self):
        # R-03：API 查询走镜像 helper，查询失败抛「查询失败*」，和下载失败一样降级
        self.assertIn("$_.Exception.Message -like '查询失败*'", self.text)
        self.assertIn("$_.Exception.Message -like '近 30 个版本*'", self.text)
        self.assertIn("function Invoke-MirrorQuery", self.text)
        self.assertIn("Invoke-MirrorQuery -Url $api -Label 'llama.cpp 版本列表'", self.text)
        self.assertNotIn("Invoke-RestMethod -Uri $api", self.text,
                         "release API 不能再直连：-Mirror 也要作用于查询")
        # 与 Invoke-WithMirror 相同的尝试顺序/超时，失败消息以「查询失败」开头
        self.assertIn("$p.TrimEnd('/') + '/' + $Url", self.text)
        self.assertIn("-TimeoutSec $TimeoutSec", self.text)
        self.assertIn('throw "查询失败（所有源都不可用）：$lastErr"', self.text)

    def test_integrity_and_rule_failures_stay_fatal(self):
        # 降级白名单只吞网络类错误；其余异常走 else { throw }，清单/规则问题用 Die
        self.assertIn("} else {\n            throw\n        }", self.text)
        for needle in (
            'throw "SHA-256 与仓库白名单不一致',
            'throw "SHA-256 与 GitHub API 的 digest 不一致',
            'Die "缺少 scripts\\llama-assets.json',
            'Die "资产清单里缺少 api（release 查询地址）"',
            'Die "资产清单里没有 win/$Backend 的规则"',
            'Die "资产清单里 win/$Backend 的正则不合法',
            'Die "资产清单里缺少 aux/cudart 的规则',
            'Die "资产清单里 aux/cudart 的正则不合法',
        ):
            self.assertIn(needle, self.text, f"完整性/规则类失败必须保持致命：{needle}")

    def test_nuget_failure_degrades_and_skips_build(self):
        # R-03：NuGet 查询/下载/解压失败不 Die：warn + $fail++，WebView2 标记未就绪，
        # 跳过 C# 编译，配置与保活启动器继续；最后仍以非零退出
        self.assertIn("TLH_NUGET_INDEX", self.text)
        self.assertIn("Invoke-MirrorQuery -Url $nuget -Label 'NuGet WebView2 版本'", self.text)
        self.assertNotIn("Invoke-RestMethod -Uri $nuget", self.text)
        self.assertIn("WebView2 托管库没准备好", self.text)
        catch_at = self.text.index("WebView2 托管库没准备好")
        self.assertIn("$fail++", self.text[catch_at:catch_at + 400])
        self.assertIn("$wvReady = $false", self.text)
        # 第 4 步在 WebView2 未就绪时跳过编译，而不是 Die
        self.assertIn("} elseif (-not $wvReady) {", self.text)
        self.assertIn("WebView2 托管库未就绪，跳过编译 chat-app\\tlh.exe", self.text)
        # NuGet 失败不能早于配置/自检步骤退出
        self.assertLess(self.text.index("WebView2 托管库没准备好"),
                        self.text.index('Step 5 "生成配置文件"'))
        self.assertIn('Step 6 "自检"', self.text)
        self.assertIn("if ($fail -gt 0) { exit 1 }", self.text)

    def test_webview2_signature_failure_stays_fatal(self):
        # 签名失败必须用 Die（exit 不会被 step 3 的 catch 捕获），不能改成 throw 被降级
        self.assertIn("Get-AuthenticodeSignature", self.text)
        self.assertIn('Die ("WebView2 签名校验失败', self.text)
        self.assertNotIn('throw "WebView2 签名校验失败', self.text)

    def test_ends_with_nonzero_when_failed(self):
        self.assertRegex(self.text, r"if \(\$fail -gt 0\) \{ exit 1 \}")


class ContractDocTest(unittest.TestCase):
    def test_contract_mentions_degradation(self):
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("降级", text, "安装契约里要写明「下载失败不中断」")
        self.assertIn("SHA-256", text)


if __name__ == "__main__":
    unittest.main()
