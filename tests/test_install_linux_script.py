# -*- coding: utf-8 -*-
"""守卫：install-linux.sh 更新后必须停在分支上（L-12），Linux 脚本语法可解析。

旧写法 `git checkout FETCH_HEAD` 会把 `~/llama-local` 变成 detached HEAD，
之后 `git pull` / `git status` 都提示 not on any branch，下次同步容易懵。

另外守住 P2 批的几条安装脚本约定（2026-12-06 审计）：
* 27：unit/desktop/conf 的路径替换必须走 python3 字面替换，不能再让 sed 吃 & # \\；
* 28：用户级单元目录统一 `${XDG_CONFIG_HOME:-$HOME/.config}`；
* 31：Vulkan 探测不能只认 Debian 的 /usr/lib/x86_64-linux-gnu；
* 32：--no-service 只跳 systemd，桌面入口照装；另有 --no-desktop；
* 33：语法检查覆盖 open-tlh.sh；CI 静态检查纳入 shell/。
"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bashutil import find_bash  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "scripts" / "install-linux.sh"
SCRIPTS = ("install-linux.sh", "setup-linux.sh", "start-llama.sh",
           "open-panel.sh", "open-tlh.sh")
SETUP_FILE = ROOT / "scripts" / "setup-linux.sh"
SETUP = SETUP_FILE.read_text(encoding="utf-8") if SETUP_FILE.exists() else ""


@unittest.skipUnless(LINUX.exists(), "main 分支没有 Linux 安装脚本")
class InstallLinuxTest(unittest.TestCase):
    def setUp(self):
        self.text = LINUX.read_text(encoding="utf-8")

    def test_update_lands_on_branch(self):
        self.assertIn('git -C "$DIR" checkout -q -B "$BRANCH" FETCH_HEAD', self.text)
        self.assertNotIn('git -C "$DIR" checkout -q FETCH_HEAD', self.text,
                         "不能再 checkout FETCH_HEAD，否则是 detached HEAD")

    def test_fetch_uses_ref(self):
        self.assertIn('git -C "$DIR" fetch origin "$REF" --depth 1', self.text)


class LinuxScriptSyntaxTest(unittest.TestCase):
    def test_bash_n(self):
        bash = find_bash()
        if not bash:
            self.skipTest("没有 bash，跳过 Linux 脚本语法检查")
        checked = 0
        for name in SCRIPTS:
            path = ROOT / "scripts" / name
            if not path.exists():
                continue
            proc = subprocess.run([bash, "-n", str(path)], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=60)
            self.assertEqual(proc.returncode, 0,
                             f"{name} 语法错误：{proc.stderr[-500:]}")
            checked += 1
        if not checked:
            self.skipTest("当前分支没有 Linux 脚本（main）")


@unittest.skipUnless(SETUP_FILE.exists(), "main 分支没有 Linux 安装脚本")
class SetupLinuxP2StaticTest(unittest.TestCase):
    """P2-27/28/31/32 的静态守卫：这些约定改回去就会重新出问题。"""

    def test_27_literal_rendering_not_sed(self):
        """路径替换必须用 python3 字面替换：sed 替换串里 & # \\ 会被当元字符。"""
        self.assertIn("render_template()", SETUP)
        self.assertIn('render_template "$ROOT/scripts/tlh-server.service"', SETUP)
        self.assertIn('render_template "$ROOT/scripts/tlh.desktop"', SETUP)
        self.assertIn('"@ROOT@" "$ROOT"', SETUP)
        # 旧 sed 直接把 ROOT/HOME 代进替换串的三处全部清掉
        self.assertNotIn('s#%h/llama-local#$ROOT#g', SETUP)
        self.assertNotIn('s#@ROOT@#$ROOT#g', SETUP)
        self.assertNotIn('s#^workspace .*#workspace  = $HOME/llama-workspace#', SETUP)
        # 配置生成也要走 python（HOME 里的 & # \\ 同样会写坏 conf）
        self.assertIn('python3 - "$SRC" "$CONF" "$HOME" "$BACKEND"', SETUP)

    def test_28_unit_dir_uses_xdg_config_home(self):
        self.assertIn('UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"', SETUP)
        self.assertNotIn('UNIT_DIR="$HOME/.config/systemd/user"', SETUP,
                         "XDG_CONFIG_HOME 设了却仍写 ~/.config：start-llama.sh/面板会找不到单元")

    def test_31_vulkan_probe_cross_distro(self):
        """不能只认 Debian 路径；Fedora/Arch 也要能识别，AMD/Intel 要有提示。"""
        self.assertIn("ldconfig -p", SETUP, "应优先用 ldconfig -p 探测（发行版无关）")
        self.assertIn("/usr/lib64/libvulkan.so*", SETUP, "Fedora 的 Vulkan 在 /usr/lib64")
        self.assertIn("/usr/lib/libvulkan.so*", SETUP, "Arch 的 Vulkan 在 /usr/lib")
        self.assertNotIn('ls /usr/lib/x86_64-linux-gnu/libvulkan.so*', SETUP,
                         "旧实现只认这一个 Debian 目录")
        # AMD / Intel 检测 + 装包提示（Fedora/Arch 包名）
        self.assertIn("HAS_INTEL", SETUP)
        self.assertIn("vulkan-radeon", SETUP)
        self.assertIn("vulkan-intel", SETUP)
        self.assertIn('检测到 $GPU_HINT 显卡', SETUP)

    def test_32_no_service_keeps_desktop(self):
        self.assertIn("INSTALL_SERVICE=1", SETUP)
        self.assertIn("INSTALL_DESKTOP=1", SETUP)
        self.assertIn("--no-service) INSTALL_SERVICE=0", SETUP)
        self.assertIn("--no-desktop) INSTALL_DESKTOP=0", SETUP)
        self.assertIn("按 --no-service 跳过 systemd 单元（桌面入口照装）", SETUP)
        self.assertIn("按 --no-desktop 跳过桌面入口", SETUP)
        self.assertIn("按 --no-service 没有安装 systemd 单元（桌面入口已安装）", SETUP)
        # 两段各自独立守门：桌面入口块不能被 INSTALL_SERVICE 一起挡掉
        desk_at = SETUP.index('if [ "$INSTALL_DESKTOP" = "1" ]; then')
        self.assertLess(SETUP.index('if [ "$INSTALL_SERVICE" = "1" ]; then'), desk_at)

    def test_32_help_lists_both_flags(self):
        """帮助 = 文件头注释块；加参数不用同步改行号，但必须真的列出来。"""
        self.assertIn("--no-service  只跳过 systemd 单元；桌面入口照装", SETUP)
        self.assertIn("--no-desktop  只跳过桌面入口；systemd 单元照装", SETUP)
        self.assertIn("awk 'NR > 1 && /^set -euo pipefail$/ {exit} NR > 1 {print}'", SETUP)


@unittest.skipUnless(SETUP_FILE.exists(), "main 分支没有 Linux 安装脚本")
class SetupLinuxCudartDigestTest(unittest.TestCase):
    """R-02：cudart 的 URL 与 digest 必须来自同一次 release JSON，并真的传给 verify。"""

    def test_cudart_digest_parsed_with_main_asset(self):
        self.assertIn('read -r TAG URL DIGEST CU_URL CU_DIGEST', SETUP)
        self.assertIn('"$PAT" "$AUX_PAT"', SETUP)
        # cudart 与主包从同一个 release 的 assets 里选
        self.assertIn('rel.get("assets", [])', SETUP)
        self.assertIn('aux = next((a for a in assets if re.search(aux_pat, a["name"])), None)', SETUP)

    def test_cudart_verify_gets_real_digest_not_dash(self):
        self.assertIn('verify "$TMP/cudart.tar.gz" "$(basename "$CU_URL")" "$CU_DIGEST"', SETUP)
        self.assertNotIn('verify "$TMP/cudart.tar.gz" "$(basename "$CU_URL")" "-"', SETUP)
        self.assertNotIn('CU_DIGEST="-"', SETUP)

    def test_pin_fallback_and_fail_closed_kept(self):
        self.assertIn('pin="$(awk -v n="$name" \'$1 == n { print $2; exit }\' "$HASH_PIN")"', SETUP)
        self.assertIn("白名单与 API digest 均缺失，拒绝安装未校验的包", SETUP)


@unittest.skipUnless((ROOT / ".github" / "workflows" / "ci.yml").exists(), "没有 CI 配置")
class CiStaticChecksTest(unittest.TestCase):
    """P2-33：CI 静态检查要覆盖 shell/（Linux-only GTK 外壳，不检查就等真机报错）。"""

    def setUp(self):
        self.text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    def test_ruff_covers_shell(self):
        self.assertIn("ruff check --select E9,F63,F7,F82 panel tests shell", self.text)

    def test_compileall_covers_shell(self):
        self.assertIn("python -m compileall -q panel tests shell", self.text)

    def test_bash_n_still_covers_scripts(self):
        self.assertIn("git ls-files '*.sh'", self.text)

    def test_lint_report_actually_checks_other_rules(self):
        # 2026-12-14：lint-report 必须显式放宽 select——否则沿用 pyproject 的硬错误四类，
        # 变成重复检查，其它 lint 一条都不会报。
        self.assertIn("ruff check --select E,F,W,I panel tests shell --statistics || true",
                      self.text)
        self.assertIn("ruff format --check panel tests shell || true", self.text)
        self.assertIn("continue-on-error: true", self.text)

    def test_blocking_ruff_set_stays_hard_errors_only(self):
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('select = ["E9", "F63", "F7", "F82"]', pyproject)


class BashLookupTest(unittest.TestCase):
    """P2-33：Windows 上 bash 不在 PATH 时要能回退到 Git for Windows 的安装目录。"""

    @unittest.skipUnless(find_bash(), "本机既没有 bash 也没有 Git Bash")
    def test_find_bash_returns_existing_path(self):
        bash = find_bash()
        self.assertTrue(Path(bash).exists(), f"find_bash 返回了不存在的路径：{bash}")
        proc = subprocess.run([bash, "-c", "echo ok"], capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(proc.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
