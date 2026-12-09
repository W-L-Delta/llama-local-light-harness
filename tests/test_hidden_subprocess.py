# -*- coding: utf-8 -*-
"""控制台程序必须隐藏窗口（用户反馈：第一次打开控制台会闪一下命令窗口）。

面板由 pythonw 启动，没有控制台；此时 subprocess 起 powershell/tasklist 等
控制台程序，Windows 会新建一个控制台窗口并立刻消失。这里用 AST 扫描，
凡是 argv 里出现已知控制台程序的调用，必须带 creationflags。
"""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"
CONSOLE_PROGRAMS = {
    "powershell", "powershell.exe", "pwsh", "cmd", "cmd.exe", "wmic", "wmic.exe",
    "tasklist", "tasklist.exe", "nvidia-smi", "nvidia-smi.exe", "pdftotext",
    "schtasks", "schtasks.exe", "curl", "curl.exe", "reg", "reg.exe", "systeminfo",
}
CALLS = ("subprocess.run", "subprocess.Popen", "subprocess.check_output",
         "subprocess.call", "subprocess.check_call")


def _called_name(node):
    try:
        return ast.unparse(node.func)
    except Exception:  # noqa: BLE001
        return ""


class HiddenSubprocessTest(unittest.TestCase):
    def test_console_programs_are_hidden(self):
        bad = []
        for path in sorted(PANEL.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = _called_name(node)
                if not name.endswith(CALLS):
                    continue
                argv = []
                if node.args and isinstance(node.args[0], (ast.List, ast.Tuple)):
                    for elt in node.args[0].elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            argv.append(elt.value.lower())
                if not (set(argv) & CONSOLE_PROGRAMS):
                    continue
                kwargs = {kw.arg for kw in node.keywords}
                if "creationflags" not in kwargs:
                    bad.append(f"{path.relative_to(ROOT)}:{node.lineno} {name} {argv[:2]}")
        self.assertEqual(bad, [], "这些调用会让 Windows 闪出控制台窗口：\n" + "\n".join(bad))


if __name__ == "__main__":
    unittest.main()
