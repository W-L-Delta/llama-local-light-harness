# -*- coding: utf-8 -*-
"""W4-25：Windows 外壳单实例的源码守卫。

真实双开行为在 Windows 上手工验证（第二次启动要让已有主窗口恢复/前置然后退出）；
这里钉住实现要点，避免以后把 Mutex 或唤醒逻辑删掉。Linux 上没有这个 WinForms 外壳。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHELL_SRC = ROOT / "chat-app" / "src"
PROGRAM = "\n".join(p.read_text(encoding="utf-8") for p in sorted(SHELL_SRC.glob("*.cs")))


class ShellSingleInstanceGuardTest(unittest.TestCase):
    def test_mutex_guards_the_main_entry(self):
        self.assertIn(r'@"Global\TLH.Shell"', PROGRAM)
        self.assertIn("new Mutex(", PROGRAM)
        self.assertIn("SingleInstance.TryAcquire()", PROGRAM)
        self.assertIn("SingleInstance.WakeExisting()", PROGRAM)
        self.assertIn("SingleInstance.Release()", PROGRAM)

    def test_check_precedes_application_run(self):
        main = PROGRAM[PROGRAM.index("private static void Main"):]
        self.assertLess(main.index("SingleInstance.TryAcquire()"),
                        main.index("Application.Run(new MainForm())"),
                        "单实例检查必须在创建主窗口前")
        self.assertIn("finally", main)

    def test_existing_window_is_restored_and_raised(self):
        self.assertIn("SetForegroundWindow", PROGRAM)
        self.assertIn("ShowWindowAsync", PROGRAM)
        self.assertIn("IsIconic", PROGRAM)
        self.assertIn("MainWindowHandle", PROGRAM)

    def test_architecture_documents_the_single_instance(self):
        doc = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
        self.assertIn("Global\\TLH.Shell", doc)
        self.assertIn("单实例", doc)


if __name__ == "__main__":
    unittest.main()
