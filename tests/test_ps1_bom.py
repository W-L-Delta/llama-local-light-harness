# -*- coding: utf-8 -*-
"""守卫：PowerShell 脚本与 C# 源码必须带 UTF-8 BOM（D-12）。

Windows PowerShell 5.1 在没有 BOM 时按系统 ANSI（中文系统是 GBK）读脚本，
中文注释/字符串会被拆成乱码，某个字节恰好是 `"` 或 `}` 就直接语法错误、
脚本根本跑不起来（2026-12 重装时 setup.ps1 就是这样挂的）。

C# 同样受 `csc.exe` / 编辑器编码影响：D-12 实测 11 个 `.cs` 里 7 个没有 BOM
（本机 csc 能编译，但跨机器/编辑器容易读成 GBK）；现在 `.cs` 也统一要求 BOM。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOM = b"\xef\xbb\xbf"


def _files(pattern):
    for p in ROOT.rglob(pattern):
        if ".git" in p.parts:
            continue
        yield p


def ps1_files():
    return sorted(_files("*.ps1"))


def cs_files():
    return sorted(_files("*.cs"))


def _assert_bom(test, paths, label):
    bad = []
    for p in paths:
        if not p.read_bytes().startswith(BOM):
            bad.append(str(p.relative_to(ROOT)))
    test.assertEqual(bad, [], "这些 %s 缺 UTF-8 BOM（PowerShell 5.1 / 旧编辑器会读成乱码）：\n  " % label
                     + "\n  ".join(bad))


class Ps1BomTest(unittest.TestCase):
    def test_every_ps1_has_utf8_bom(self):
        files = ps1_files()
        self.assertGreaterEqual(len(files), 6, "没扫到 .ps1，检查 rglob 是否被环境跳过")
        _assert_bom(self, files, ".ps1")

    def test_files_are_valid_utf8(self):
        for p in ps1_files():
            p.read_bytes().decode("utf-8")   # 解析失败会直接抛 UnicodeDecodeError


class CsBomTest(unittest.TestCase):
    def test_every_cs_has_utf8_bom(self):
        files = cs_files()
        # D-12：chat-app/src 9 + chat-app/tests 1 + scripts/windowless-runner.cs 1 = 11 个既有文件；
        # 新增纯逻辑文件（WebMessage/PythonFinder）也一起要求。
        self.assertGreaterEqual(len(files), 11, "没扫到 .cs（基线 11 个），检查 rglob")
        _assert_bom(self, files, ".cs")

    def test_cs_files_are_valid_utf8(self):
        for p in cs_files():
            p.read_bytes().decode("utf-8")


if __name__ == "__main__":
    unittest.main()
