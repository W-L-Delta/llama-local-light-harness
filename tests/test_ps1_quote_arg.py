# -*- coding: utf-8 -*-
"""PowerShell Quote-Arg：按 CommandLineToArgvW 规则转义引号前与结尾的连续反斜杠。"""
import base64
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "start-llama-common.ps1"
B = "\\"

CASES = [
    "plain",
    "D:" + B + "models" + B,
    "D:" + B + "my models" + B,
    "a b",
    'a"b',
    "a" + B + '"b',
    "a" + B,
    "a" + B * 2,
    "a" + B * 3,
    "a" + B * 2 + '"b',
    "a" + B * 3 + '"b',
    "tail " + B,
    "tail " + B * 2,
    "tail " + B * 3,
    "a " + B * 2 + '"b' + B,
    "trail space ",
    " leading",
    "中文 路径" + B,
    "D:" + B + "模型 目录" + B,
    "C:" + B + "Program Files" + B + "App" + B + "x.gguf",
    'say "hi"',
    "tab\there",
]

# 关键矩阵的直接字面期望（不依赖参考实现）。
LITERAL = {
    "plain": "plain",
    "D:" + B + "models" + B: "D:" + B + "models" + B,
    "D:" + B + "my models" + B: '"D:' + B + "my models" + B * 2 + '"',
    "a b": '"a b"',
    'a"b': '"a' + B + '"b"',
    "a" + B + '"b': '"a' + B * 3 + '"b"',
    "a" + B * 2: "a" + B * 2,
    "a" + B * 3: "a" + B * 3,
    "a" + B * 2 + '"b': '"a' + B * 5 + '"b"',
    "tail " + B: '"tail ' + B * 2 + '"',
    "tail " + B * 2: '"tail ' + B * 4 + '"',
    "tail " + B * 3: '"tail ' + B * 6 + '"',
}

DRIVER = "\n".join([
    "param([string]$In, [string]$Out, [string]$Helper)",
    ". $Helper",
    "$values = @(Get-Content -LiteralPath $In -Encoding ASCII | ForEach-Object {",
    "    [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($_))",
    "})",
    "$results = @(foreach ($v in $values) {",
    "    $q = Quote-Arg $v",
    "    [System.Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes([string]$q))",
    "})",
    "[System.IO.File]::WriteAllLines($Out, [string[]]$results, (New-Object System.Text.UTF8Encoding($false)))",
    "",
])


def expected_quote(value: str) -> str:
    """MS C runtime / CommandLineToArgvW 规则下的期望输出。"""
    if not any(ch in ' \t"' for ch in value):
        return value
    out: list[str] = []
    slashes = 0
    for ch in value:
        if ch == "\\":
            slashes += 1
        elif ch == '"':
            out.append("\\" * (slashes * 2 + 1) + '"')
            slashes = 0
        else:
            out.append("\\" * slashes + ch)
            slashes = 0
    out.append("\\" * (slashes * 2))
    return '"' + "".join(out) + '"'


def _argvw(cmdline: str) -> list[str]:
    """调用 Windows 原生 CommandLineToArgvW 解析命令行（仅 win32）。"""
    argc = ctypes.c_int(0)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.CommandLineToArgvW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    argv = shell32.CommandLineToArgvW(cmdline, ctypes.byref(argc))
    if not argv:
        raise OSError("CommandLineToArgvW 解析失败")
    try:
        return [argv[i] for i in range(argc.value)]
    finally:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(ctypes.cast(argv, ctypes.c_void_p))


def _find_shells() -> list[tuple[str, str]]:
    found = []
    ps = shutil.which("powershell")
    if not ps:
        cand = (Path(os.environ.get("SystemRoot", r"C:\Windows"))
                / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
        ps = str(cand) if cand.exists() else ""
    if ps:
        found.append(("Windows PowerShell", ps))
    pw = shutil.which("pwsh")
    if pw:
        found.append(("PowerShell 7", pw))
    return found


@unittest.skipUnless(HELPER.is_file(), "缺少 scripts/start-llama-common.ps1")
class Ps1QuoteArgTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shells = _find_shells()
        if not cls.shells:
            raise unittest.SkipTest("本机没有 powershell / pwsh")
        cls.tmp = Path(tempfile.mkdtemp(prefix="ps1-quote-"))
        cls.driver = cls.tmp / "driver.ps1"
        cls.driver.write_bytes(b"\xef\xbb\xbf" + DRIVER.replace("\n", "\r\n").encode("ascii"))
        cls.in_file = cls.tmp / "values.txt"
        cls.in_file.write_text(
            "\n".join(base64.b64encode(c.encode("utf-8")).decode("ascii") for c in CASES),
            encoding="ascii")
        cls._cache: dict[str, list[str]] = {}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, "tmp", None) or "", ignore_errors=True)

    def _outputs(self) -> dict[str, list[str]]:
        if not self._cache:
            for idx, (label, shell) in enumerate(self.shells):
                out_file = self.tmp / f"out-{idx}.txt"
                proc = subprocess.run(
                    [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.driver),
                     "-In", str(self.in_file), "-Out", str(out_file), "-Helper", str(HELPER)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
                self.assertEqual(proc.returncode, 0,
                                 f"{label} 执行失败：{proc.stderr[-800:]}")
                lines = out_file.read_text(encoding="ascii").splitlines()
                self.assertEqual(len(lines), len(CASES), label)
                self._cache[label] = [base64.b64decode(x).decode("utf-8") for x in lines]
        return self._cache

    def test_expected_matrix_self_check(self):
        for value, want in LITERAL.items():
            self.assertIn(value, CASES)
            self.assertEqual(expected_quote(value), want, repr(value))

    def test_quote_arg_matches_commandline_rules(self):
        for label, got in self._outputs().items():
            for value, actual in zip(CASES, got, strict=True):
                with self.subTest(shell=label, value=value):
                    self.assertEqual(actual, expected_quote(value))
                    if value in LITERAL:
                        self.assertEqual(actual, LITERAL[value])

    def test_list2cmdline_parity(self):
        for label, got in self._outputs().items():
            for value, actual in zip(CASES, got, strict=True):
                # list2cmdline 对「只含引号、不含空白」的值不加大引号，编码仍等价；
                # 其余情形（无引号、或含空白需要外层引号）输出应逐字符一致。
                if '"' not in value or " " in value or "\t" in value:
                    with self.subTest(shell=label, value=value):
                        self.assertEqual(actual, subprocess.list2cmdline([value]))

    @unittest.skipUnless(sys.platform == "win32", "CommandLineToArgvW 只在 Windows 上可用")
    def test_output_roundtrips_through_commandlinetoargvw(self):
        for label, got in self._outputs().items():
            with self.subTest(shell=label):
                argv = _argvw("exe " + " ".join(got))
                self.assertEqual(argv[1:], CASES)


if __name__ == "__main__":
    unittest.main()
