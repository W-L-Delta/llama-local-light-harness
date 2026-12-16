# -*- coding: utf-8 -*-
"""桌面入口：优先原生壳、失败退回浏览器，并且要真的装到桌面（2026-12-05）。

旧版 `Exec` 直接指向 `open-panel.sh`（永远只有浏览器），`setup-linux.sh` 也只写
`~/.local/share/applications`——GNOME 不把那里显示到桌面，删掉图标后就没了。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP_FILE = ROOT / "scripts" / "tlh.desktop"
SETUP_FILE = ROOT / "scripts" / "setup-linux.sh"
# main 分支没有这两个 Linux-only 文件：模块级读取要容错，否则还没走到 skipUnless 就 ImportError
SETUP = SETUP_FILE.read_text(encoding="utf-8") if SETUP_FILE.exists() else ""


@unittest.skipUnless(DESKTOP_FILE.exists(), "main 分支没有 Linux 桌面入口")
class DesktopEntryTest(unittest.TestCase):
    def setUp(self):
        self.desktop = DESKTOP_FILE.read_text(encoding="utf-8")
        self.wrapper = (ROOT / "scripts" / "open-tlh.sh").read_text(encoding="utf-8")

    def test_exec_points_to_wrapper(self):
        # P2-26：Exec 的整条路径要加双引号——安装目录含空格时无引号会被拆成多个参数。
        self.assertIn('Exec="@ROOT@/scripts/open-tlh.sh"', self.desktop)
        # TryExec 按 desktop 规范只接受路径（不是命令行），不能带引号。
        self.assertIn("TryExec=@ROOT@/scripts/open-tlh.sh", self.desktop)
        self.assertNotIn('TryExec="', self.desktop)
        self.assertIn("StartupWMClass=tlh", self.desktop)
        self.assertNotIn('Exec="@ROOT@/scripts/open-panel.sh"', self.desktop)

    def test_installer_substitution_keeps_exec_quoted(self):
        """setup-linux.sh 只把 @ROOT@ 换成真实路径，替换后 Exec 的引号必须还在。

        模板里加引号但安装脚本重写时把引号吃掉，装出来的桌面图标在
        「路径含空格」时依旧起不来——所以这里同时检查替换规则和替换产物。
        P2-27：替换必须用 python3 字面替换（sed 会被路径里的 & # \\ 破坏），
        但「替换后引号还在」的要求不变。
        """
        self.assertIn(
            'render_template "$ROOT/scripts/tlh.desktop" "$DESK_DIR/tlh.desktop" "@ROOT@" "$ROOT"',
            SETUP, "桌面条目必须用字面替换渲染（@ROOT@ → 真实路径），确认替换后 Exec 仍带引号")
        # desktop 的 % 是字段码：路径含 % 时仍要转义（固定规则，不涉及具体路径）
        self.assertIn("sed -i 's/%/\\\\%/g' \"$DESK_DIR/tlh.desktop\"", SETUP)
        exec_lines = [ln for ln in self.desktop.splitlines() if ln.startswith("Exec=")]
        self.assertEqual(len(exec_lines), 1, "桌面条目应只有一条 Exec")
        installed = exec_lines[0].replace("@ROOT@", "/opt/TL Harness")
        self.assertEqual(installed, 'Exec="/opt/TL Harness/scripts/open-tlh.sh"',
                         "路径含空格时安装产物仍须是带引号的整条路径")
        tryexec = [ln for ln in self.desktop.splitlines() if ln.startswith("TryExec=")][0]
        self.assertEqual(tryexec.replace("@ROOT@", "/opt/TL Harness"),
                         "TryExec=/opt/TL Harness/scripts/open-tlh.sh")

    def test_wrapper_prefers_shell_and_falls_back(self):
        self.assertIn("shell/tlh_shell.py", self.wrapper)
        self.assertIn("--check", self.wrapper)
        self.assertIn("open-panel.sh", self.wrapper)
        self.assertIn("pgrep -f", self.wrapper)

    def test_wrapper_starts_panel_before_shell(self):
        # 实测反馈：双击图标先弹壳、报“无法连接到网址”，必须开终端才连上。
        # 入口要先起面板（--no-open），再开壳；面板起不来才走浏览器。
        self.assertIn('open-panel.sh" --no-open', self.wrapper)
        self.assertIn("panel_up", self.wrapper)
        panel = (ROOT / "scripts" / "open-panel.sh").read_text(encoding="utf-8")
        self.assertIn("--no-open", panel)
        self.assertIn('if [ "$NO_OPEN" = 1 ]', panel)

    def test_shell_retries_after_load_failure(self):
        shell = (ROOT / "shell" / "tlh_shell.py").read_text(encoding="utf-8")
        self.assertIn("fail_tries", shell)
        self.assertIn("timeout_add_seconds", shell)

    def test_installer_puts_icon_on_desktop(self):
        self.assertIn("xdg-user-dir DESKTOP", SETUP)
        self.assertIn('mkdir -p "$DESKTOP_DIR"', SETUP)
        self.assertIn('cp -f "$DESK_DIR/tlh.desktop" "$DESKTOP_DIR/tlh.desktop"', SETUP)
        self.assertIn("metadata::trusted", SETUP)
        self.assertIn('chmod +x "$ROOT/scripts/open-tlh.sh"', SETUP)

    def test_icon_is_the_app_icon_not_terminal(self):
        # 实测反馈：桌面图标显示成终端界面。入口必须用仓库里的 app.png（由 app.ico 转出）
        self.assertIn("Icon=@ROOT@/web/assets/app.png", self.desktop)
        self.assertNotIn("Icon=utilities-terminal", self.desktop)
        self.assertTrue((ROOT / "web" / "assets" / "app.png").exists(),
                        "web/assets/app.png 不见了")


if __name__ == "__main__":
    unittest.main()
