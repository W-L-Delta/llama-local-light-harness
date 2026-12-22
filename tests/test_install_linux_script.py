# -*- coding: utf-8 -*-
"""守卫：install-linux.sh 更新后必须停在分支上（L-12），Linux 脚本语法可解析。

旧写法 `git checkout FETCH_HEAD` 会把 `~/llama-local-light-harness` 变成 detached HEAD，
之后 `git pull` / `git status` 都提示 not on any branch，下次同步容易懵。

另外守住 P2 批的几条安装脚本约定（2026-12-06 审计）：
* 27：unit/desktop/conf 的路径替换必须走 python3 字面替换，不能再让 sed 吃 & # \\；
* 28：个人级单元目录统一 `${XDG_CONFIG_HOME:-$HOME/.config}`；
* 31：Vulkan 探测不能只认 Debian 的 /usr/lib/x86_64-linux-gnu；
* 32：--no-service 只跳 systemd，桌面入口照装；另有 --no-desktop；
* 33：语法检查覆盖 open-tlh.sh；CI 静态检查纳入 shell/。
"""
import re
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

    def test_default_dir_is_full_name_and_old_dir_migrates(self):
        self.assertIn('DIR="$HOME/llama-local-light-harness"', self.text)
        self.assertIn('OLD_DIR="$HOME/llama-local"', self.text)
        self.assertIn('mv "$OLD_DIR" "$DIR"', self.text)
        self.assertIn("TLH_DIR:-$LLAMA_DIR", self.text)
        self.assertIn("TLH_REF:-${LLAMA_REF:-$BRANCH}", self.text)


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
        self.assertIn('render_template "$ROOT/scripts/tlh-keepalive.service"', SETUP)
        self.assertIn('render_template "$ROOT/scripts/tlh-keepalive.timer"', SETUP)
        self.assertIn('render_template "$ROOT/scripts/tlh.desktop"', SETUP)
        self.assertIn('"@ROOT@" "$ROOT"', SETUP)
        # 旧 sed 直接把 ROOT/HOME 代进替换串的三处全部清掉
        self.assertNotIn('s#%h/llama-local-light-harness#$ROOT#g', SETUP)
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
        self.assertIn('read -r TAG URL DIGEST CU_URL CU_DIGEST PAIR_STATE MAIN_CUDA', SETUP)
        self.assertIn('"$PAT" "$AUX_PAT"', SETUP)
        # cudart 与主包从同一个 release 的 assets 里选
        self.assertIn('rel.get("assets", [])', SETUP)
        self.assertIn('auxes = [a for a in assets if re.search(aux_pat, a["name"])]', SETUP)

    def test_cudart_verify_gets_real_digest_not_dash(self):
        self.assertIn('verify "$TMP/cudart.tar.gz" "$(basename "$CU_URL")" "$CU_DIGEST"', SETUP)
        self.assertNotIn('verify "$TMP/cudart.tar.gz" "$(basename "$CU_URL")" "-"', SETUP)
        self.assertNotIn('CU_DIGEST="-"', SETUP)

    def test_pin_fallback_and_fail_closed_kept(self):
        self.assertIn('pin="$(awk -v n="$name" \'$1 == n { print $2; exit }\' "$HASH_PIN")"', SETUP)
        self.assertIn("白名单与 API digest 均缺失，拒绝安装未校验的包", SETUP)


@unittest.skipUnless(SETUP_FILE.exists(), "main 分支没有 Linux 安装脚本")
class SetupLinuxIntegrityAbortTest(unittest.TestCase):
    """R-12：SHA-256 不匹配必须整脚本中止（exit 3），不能被下载子 shell 吞成降级。"""

    def test_die_integrity_uses_exit_3(self):
        self.assertIn("die_integrity() { printf '    XX  %s\\n' \"$*\" >&2; exit 3; }", SETUP)

    def test_both_mismatch_paths_use_die_integrity(self):
        self.assertIn('die_integrity "SHA-256 不匹配', SETUP)
        self.assertIn('die_integrity "SHA-256 与仓库白名单不一致', SETUP)
        self.assertNotIn('die "SHA-256', SETUP, "SHA 失败不能走普通 die（exit 1 会被子 shell 吞掉）")

    def test_outer_handler_aborts_on_3(self):
        handler = SETUP[SETUP.index("  ) || {\n    rc=$?"):]
        self.assertIn('if [ "$rc" = "3" ]; then', handler)
        self.assertIn("exit 3", handler)
        # 只有在 rc != 3 时才走降级（BIN_READY=0）
        self.assertLess(handler.index("exit 3"), handler.index("BIN_READY=0"))

    def test_exit_codes_documented_in_header(self):
        self.assertIn("退出码：", SETUP)
        self.assertIn("3  完整性校验失败", SETUP)


@unittest.skipUnless(SETUP_FILE.exists(), "main 分支没有 Linux 安装脚本")
class SetupLinuxCudaPairingTest(unittest.TestCase):
    """R-13：按上游顺序选「主包+同 CUDA 版本 cudart」成对版本；无成对时退化告警。"""

    def test_pairs_by_cuda_version_from_asset_names(self):
        self.assertIn('re.search(r"cuda-([0-9]+(?:\\.[0-9]+)*)", name)', SETUP)
        self.assertIn('match = next((a for a in auxes if mv and cuda_ver(a["name"]) == mv), None)', SETUP)

    def test_prefers_paired_release_and_tracks_fallback(self):
        # 先记录第一个主包作退化兜底，但继续找成对版本；只有全找不到时才用 fallback。
        self.assertIn("fallback = (rel, mains[0])", SETUP)
        self.assertIn('"paired", mv', SETUP)
        self.assertIn('"nopair", cuda_ver(main["name"]) or "-"', SETUP)

    def test_no_pair_warns_explicitly(self):
        self.assertIn("没有找到与主包同 CUDA 版本的 $AUX 包", SETUP)
        self.assertIn("只安装主包", SETUP)


@unittest.skipUnless((ROOT / ".github" / "workflows" / "ci.yml").exists(), "没有 CI 配置")
class CiStaticChecksTest(unittest.TestCase):
    """P2-33：CI 静态检查要覆盖 shell/（Linux-only GTK 外壳，不检查就等真机报错）。"""

    def setUp(self):
        self.text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    def test_ruff_covers_shell(self):
        self.assertIn("ruff check --select E9,F63,F7,F82,F601,B panel tests shell", self.text)

    def test_ruff_blocking_set_includes_f601(self):
        # F-04/F601：重复字典键会静默覆盖前值，纳入阻断集（pyproject select 同步）；
        # 2026-12-19 起阻断集含 flake8-bugbear（B），CI 显式 select 必须与 pyproject 对齐。
        self.assertIn("--select E9,F63,F7,F82,F601,B", self.text)
        block = self.text[self.text.index("lint 只阻塞硬错误"):][:400]
        self.assertIn("F601", block)
        self.assertIn("bugbear", block)
        self.assertIn("B904", block)

    def test_actions_pinned_to_commit_sha(self):
        # R-15：不再用 checkout@v5 / setup-python@v6 这类移动 tag，统一钉 40 位 commit SHA
        refs = re.findall(r"uses:\s*([^\s#]+)", self.text)
        self.assertTrue(refs, "CI 里没有 uses:")
        for ref in refs:
            self.assertRegex(ref, r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$",
                             f"action 必须钉到 commit SHA：{ref}")
        self.assertNotRegex(self.text, r"uses:\s*actions/[a-z-]+@v\d",
                            "还有移动 tag 写法")

    def test_node_test_comment_not_stale_count(self):
        self.assertNotIn("7 个 node 测试", self.text, "CI 的 node 测试数量注释已过期")
        self.assertIn("tests/js/*.cjs", self.text)

    def test_node_version_has_global_websocket(self):
        # QA-01：真浏览器 smoke 需要全局 WebSocket（Node 21+ 才有），CI 统一用 Node 22；
        # Node 20 会让 smoke 全部 skip、CI 仍绿，所以不允许再出现 node-version: "20"。
        self.assertNotIn('node-version: "20"', self.text)
        versions = re.findall(r'^\s*node-version:\s*"([^"]+)"', self.text, re.M)
        self.assertEqual(versions, ["22", "22", "22", "22"])
        self.assertIn("WebSocket", self.text)

    def test_node_check_covers_js_mjs_cjs(self):
        # 本轮新增的 scripts/dev/smoke-*.mjs 与 tests/js/*.cjs、tests/_*.cjs 也要过语法检查。
        self.assertIn("git ls-files '*.js' '*.mjs' '*.cjs'", self.text)

    def test_nuget_dll_signature_is_verified(self):
        # R-15：CI 从 NuGet 恢复的三个 WebView2 DLL 要校验 Microsoft Authenticode 签名
        self.assertIn("Get-AuthenticodeSignature", self.text)
        self.assertIn("WebView2 DLL 签名校验失败", self.text)
        self.assertIn("Microsoft.Web.WebView2.Core.dll", self.text)
        self.assertIn("WebView2Loader.dll", self.text)

    def test_engram_env_is_explained(self):
        # TLH_TEST_ENGRAM 是 part1 文件路径而非开关；CI 无 fixture 故不设、2 条真实用例固定 skip
        self.assertIn("TLH_TEST_ENGRAM", self.text)
        self.assertIn("固定 skip", self.text)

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

    def test_blocking_ruff_set_covers_hard_errors_and_bugbear(self):
        # 2026-12-19 最终审计：在语法/未定义名等硬错误 + F601 基础上加入 flake8-bugbear（B）；
        # B904 是「except 内 raise 必须 from」的异常契约静态守卫，B905 zip strict 也已清存量。
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('select = ["E9", "F63", "F7", "F82", "F601", "B"]', pyproject)


class LinuxDevScriptsCleanupTest(unittest.TestCase):
    """DC-14/DC-15 脚本清理 + L12：旧脚本已删，保留的 dev 脚本不再指向旧布局/旧单元名。"""

    def test_dead_scripts_removed(self):
        for rel in ("scripts/update-linux.sh", "scripts/linux-doctor.sh",
                    "scripts/linux/26-update-ui.sh", "panel/start.cmd"):
            self.assertFalse((ROOT / rel).exists(), f"已确认无入口的旧脚本应删除：{rel}")
        for rel in ("tests/test_update_linux.py", "tests/test_update_ui_script.py"):
            self.assertFalse((ROOT / rel).exists(), f"被删脚本的测试应同步移除：{rel}")

    def test_dev_run_kept_because_referenced(self):
        # lead 裁决：dev-run.ps1 被 start-llama.ps1 提示引用且有测试，是活脚本，保留（不是死代码）
        self.assertTrue((ROOT / "scripts" / "dev-run.ps1").exists())
        self.assertTrue((ROOT / "tests" / "test_dev_run.py").exists())

    def test_check_server_uses_current_unit_and_ports(self):
        path = ROOT / "scripts" / "linux" / "06-check-server.sh"
        if not path.exists():
            self.skipTest("main 分支没有 Linux 开发自检脚本")
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("llama-panel", text, "v0.3 没有 llama-panel 单元（只有 tlh-server）")
        self.assertIn("systemctl --user status tlh-server", text)
        self.assertIn("conf_val server port 8080", text, "推理端口应读 conf [server] port")
        self.assertIn('PANEL_PORT="${LLAMA_PANEL_PORT:-8090}"', text)
        self.assertIn("http://127.0.0.1:${PANEL_PORT}/api/state", text)
        self.assertNotIn("127.0.0.1:8090", text, "面板端口不能写死")

    def test_run_sh_only_lists_existing_steps(self):
        path = ROOT / "scripts" / "linux" / "run.sh"
        if not path.exists():
            self.skipTest("main 分支没有 Linux 开发自检脚本")
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("26-update-ui", text, "26-update-ui.sh 已删，run.sh 的示例/说明要同步")
        self.assertIn("06-check-server.sh", text)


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
