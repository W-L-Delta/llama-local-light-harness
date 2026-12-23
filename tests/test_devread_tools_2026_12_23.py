# -*- coding: utf-8 -*-
"""tools_devread 自测：env_info / diff_view / search_codebase（全部只读、无网络）。"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools_devread as devread  # noqa: E402
from tools_catalog import CREATE_NO_WINDOW  # noqa: E402


def _hit_rows(output: str) -> list[str]:
    """搜索结果里带 ``> `` 前缀的就是命中行；上下文行以两个空格开头。"""
    return [line for line in output.splitlines() if line.startswith("> ")]


class EnvInfoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="devread-env-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = str(Path(self._tmp.name) / "ws")
        Path(self.ws).mkdir()
        devread._CACHE.clear()
        self.addCleanup(devread._CACHE.clear)

    def test_probes_found_tools_with_fixed_arguments(self):
        found = {
            "python": r"C:\Tools\python.exe",
            "git": r"C:\Git\bin\git.exe",
            "node": r"C:\Program Files\nodejs\node.exe",
        }
        versions = {
            r"C:\Tools\python.exe": (b"Python 3.14.5\r\n", b""),
            r"C:\Git\bin\git.exe": (b"", b"git version 2.51.0.windows.1\n"),
            r"C:\Program Files\nodejs\node.exe": (b"v22.11.0\n", b"noise line\n"),
        }
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((list(cmd), kwargs))
            out, err = versions[cmd[0]]
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=err)

        with mock.patch.object(devread.shutil, "which",
                               side_effect=lambda name: found.get(name)), \
                mock.patch.object(devread.subprocess, "run", side_effect=fake_run):
            out = devread._tool_env_info({}, self.ws, "read")

        self.assertIsInstance(out, str)
        self.assertIn("OS: ", out)
        self.assertIn("架构: ", out)
        self.assertIn(self.ws, out)
        self.assertIn("Python 3.14.5", out)          # 取第一行并去掉 \r
        self.assertIn(r"[C:\Tools\python.exe]", out)
        self.assertIn("git version 2.51.0.windows.1", out)
        self.assertIn("v22.11.0", out)
        self.assertNotIn("noise line", out)          # 只保留第一条非空行
        missing = out.split("未找到: ", 1)[1]
        for label in ("npm", "pwsh", "powershell", "uv", "pip", "docker", "cargo", "go", "make"):
            self.assertIn(label, missing)
        self.assertNotIn("python", missing)
        self.assertEqual(len(calls), 3)
        for cmd, kwargs in calls:
            self.assertEqual(cmd, [cmd[0], "--version"])
            self.assertEqual(kwargs.get("timeout"), 3)
            self.assertTrue(kwargs.get("capture_output"))
            self.assertEqual(kwargs.get("creationflags"), CREATE_NO_WINDOW)
            self.assertNotIn("shell", kwargs)

    def test_probe_failure_is_isolated(self):
        found = {"python": "C:/slow/python.exe", "node": "C:/bad/node.exe",
                 "git": "C:/Git/git.exe"}

        def fake_run(cmd, **kwargs):
            exe = cmd[0]
            if exe.endswith("python.exe"):
                raise subprocess.TimeoutExpired(cmd, 3)
            if exe.endswith("node.exe"):
                raise OSError("cannot spawn")
            return subprocess.CompletedProcess(cmd, 1, stdout=b"",
                                               stderr=b"git version 2.0\nfatal: noise\n")

        with mock.patch.object(devread.shutil, "which",
                               side_effect=lambda name: found.get(name)), \
                mock.patch.object(devread.subprocess, "run", side_effect=fake_run):
            out = devread._tool_env_info({}, self.ws, "read")

        self.assertIsInstance(out, str)
        self.assertIn("OS: ", out)
        self.assertIn("探测超时 3s", out)
        self.assertIn("探测失败：OSError", out)
        self.assertIn("git version 2.0", out)
        self.assertIn("退出码 1", out)
        self.assertNotIn("fatal: noise", out)
        self.assertIn("未找到: ", out)

    def test_probe_decodes_gbk_output(self):
        found = {"powershell": "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"}
        gbk = "无法识别参数 --version".encode("gbk")
        with mock.patch.object(devread.shutil, "which",
                               side_effect=lambda name: found.get(name)), \
                mock.patch.object(devread.subprocess, "run",
                                  return_value=subprocess.CompletedProcess(
                                      ["x"], 1, stdout=b"", stderr=gbk)):
            out = devread._tool_env_info({}, self.ws, "read")
        self.assertIn("无法识别参数 --version", out)
        self.assertIn("退出码 1", out)
        self.assertNotIn("\ufffd", out)

    def test_cache_ttl_and_clear(self):
        found = {"python": "C:/Tools/python.exe"}
        run = mock.Mock(return_value=subprocess.CompletedProcess(
            ["x"], 0, stdout=b"Python 3.14.5\n", stderr=b""))
        ticks = iter([100.0, 130.0, 160.5])

        with mock.patch.object(devread.shutil, "which",
                               side_effect=lambda name: found.get(name)), \
                mock.patch.object(devread.subprocess, "run", run), \
                mock.patch.object(devread.time, "monotonic", side_effect=lambda: next(ticks)):
            first = devread._tool_env_info({}, self.ws, "read")
            second = devread._tool_env_info({}, self.ws, "read")
            self.assertEqual(first, second)
            self.assertEqual(run.call_count, 1)      # 30s 内命中缓存
            third = devread._tool_env_info({}, self.ws, "read")
            self.assertEqual(run.call_count, 2)      # 60.5s 后过期重探
            self.assertEqual(third, first)

        with mock.patch.object(devread.shutil, "which",
                               side_effect=lambda name: found.get(name)), \
                mock.patch.object(devread.subprocess, "run", run):
            devread._CACHE.clear()
            devread._tool_env_info({}, self.ws, "read")
        self.assertEqual(run.call_count, 3)          # 清缓存后重新探测


class DiffViewTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="devread-diff-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        (self.ws / "a.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
        (self.ws / "b.txt").write_text("alpha\nBETA\ngamma\n", encoding="utf-8")

    def test_patch_preview_only_in_memory(self):
        path = self.ws / "a.txt"
        before = path.read_text(encoding="utf-8")
        patch = "@@ -1,3 +1,3 @@\n alpha\n-beta\n+BETA\n gamma\n"
        out = devread._tool_diff_view({"path": "a.txt", "patch": patch}, str(self.ws), "read")
        self.assertIsInstance(out, str)
        self.assertIn("未写盘", out)
        self.assertIn("--- a/a.txt", out)
        self.assertIn("+++ b/a.txt", out)
        self.assertIn("-beta", out)
        self.assertIn("+BETA", out)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_patch_error_returns_err_without_touching_file(self):
        path = self.ws / "a.txt"
        before = path.read_text(encoding="utf-8")
        patch = "@@ -1,3 +1,3 @@\n alpha\n-NOPE\n+BETA\n gamma\n"
        out = devread._tool_diff_view({"path": "a.txt", "patch": patch}, str(self.ws), "read")
        self.assertIsInstance(out, dict)
        self.assertFalse(out["ok"])
        self.assertEqual(out["tool"], "diff_view")
        self.assertIn("补丁无法应用", out["error"])
        self.assertIn("hint", out)
        empty = devread._tool_diff_view({"path": "a.txt", "patch": ""}, str(self.ws), "read")
        self.assertIsInstance(empty, dict)
        self.assertIn("补丁", empty["error"])
        dir_out = devread._tool_diff_view(
            {"path": ".", "patch": "@@ -0,0 +1,1 @@\n+x\n"}, str(self.ws), "read")
        self.assertIsInstance(dir_out, dict)
        self.assertIn("目录", dir_out["error"])
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_patch_context_default_and_clamping(self):
        lines = [f"line-{i:02d}" for i in range(1, 21)]
        (self.ws / "n.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        patch = "@@ -10,1 +10,1 @@\n-line-10\n+LINE-10\n"
        default = devread._tool_diff_view({"path": "n.txt", "patch": patch}, str(self.ws), "read")
        for shown in ("line-07", "line-13"):
            self.assertIn(shown, default)
        for hidden in ("line-06", "line-14"):
            self.assertNotIn(hidden, default)
        zero = devread._tool_diff_view(
            {"path": "n.txt", "patch": patch, "context": 0}, str(self.ws), "read")
        self.assertIn("LINE-10", zero)
        self.assertNotIn("line-09", zero)
        self.assertNotIn("line-11", zero)
        wide = devread._tool_diff_view(
            {"path": "n.txt", "patch": patch, "context": 99}, str(self.ws), "read")
        self.assertIn("line-01", wide)               # context 夹到 10
        self.assertIn("line-20", wide)

    def test_create_patch_preview_for_missing_file(self):
        patch = "@@ -0,0 +1,2 @@\n+one\n+two\n"
        out = devread._tool_diff_view({"path": "new.txt", "patch": patch}, str(self.ws), "read")
        self.assertIsInstance(out, str)
        self.assertIn("/dev/null", out)
        self.assertIn("+one", out)
        self.assertIn("+two", out)
        self.assertIn("未写盘", out)
        self.assertFalse((self.ws / "new.txt").exists())

    def test_missing_file_without_create_patch_errors(self):
        patch = "@@ -1,1 +1,1 @@\n-a\n+b\n"
        out = devread._tool_diff_view({"path": "nope.txt", "patch": patch}, str(self.ws), "read")
        self.assertIsInstance(out, dict)
        self.assertIn("不存在", out["error"])
        self.assertIn("hint", out)

    def test_other_mode_and_a_b_aliases(self):
        res = devread._tool_diff_view({"path": "a.txt", "other": "b.txt"}, str(self.ws), "read")
        self.assertIsInstance(res, str)
        self.assertIn("-beta", res)
        self.assertIn("+BETA", res)
        self.assertIn("a.txt", res)
        self.assertIn("b.txt", res)
        alias = devread._tool_diff_view({"a": "a.txt", "b": "b.txt"}, str(self.ws), "read")
        self.assertEqual(alias, res)
        same = devread._tool_diff_view({"a": "a.txt", "b": "a.txt"}, str(self.ws), "read")
        self.assertIn("没有差异", same)

    def test_other_mode_missing_bad_utf8_and_too_large(self):
        out = devread._tool_diff_view({"path": "a.txt", "other": "missing.txt"},
                                      str(self.ws), "read")
        self.assertIsInstance(out, dict)
        self.assertIn("不存在", out["error"])
        (self.ws / "bad.txt").write_bytes(b"hello \xff world\n")
        bad = devread._tool_diff_view({"path": "a.txt", "other": "bad.txt"},
                                      str(self.ws), "read")
        self.assertIsInstance(bad, dict)
        self.assertIn("UTF-8", bad["error"])
        (self.ws / "big.txt").write_text("x" * 400001, encoding="utf-8")
        big = devread._tool_diff_view({"path": "a.txt", "other": "big.txt"},
                                      str(self.ws), "read")
        self.assertIsInstance(big, dict)
        self.assertIn("太大", big["error"])
        big_patch = devread._tool_diff_view(
            {"path": "big.txt", "patch": "@@ -1,1 +1,1 @@\n-x\n+y\n"}, str(self.ws), "read")
        self.assertIsInstance(big_patch, dict)
        self.assertIn("太大", big_patch["error"])

    def test_incomplete_args_return_err_with_hint(self):
        for args in ({}, {"path": "a.txt"}, {"other": "b.txt"},
                     {"patch": "@@ -1,1 +1,1 @@\n-a\n+b\n"}):
            out = devread._tool_diff_view(args, str(self.ws), "read")
            self.assertIsInstance(out, dict, args)
            self.assertFalse(out["ok"])
            self.assertEqual(out["tool"], "diff_view")
            self.assertIn("hint", out)

    def test_outside_path_requires_full_level(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("alpha\nbeta\n", encoding="utf-8")
        with self.assertRaises(PermissionError):
            devread._tool_diff_view({"path": "../outside.txt", "other": "a.txt"},
                                    str(self.ws), "read")
        patch = "@@ -1,2 +1,2 @@\n alpha\n-beta\n+BETA\n"
        out = devread._tool_diff_view({"path": "../outside.txt", "patch": patch},
                                      str(self.ws), "full")
        self.assertIsInstance(out, str)
        self.assertIn("+BETA", out)
        self.assertEqual(outside.read_text(encoding="utf-8"), "alpha\nbeta\n")

    def test_output_line_and_char_caps(self):
        old = "\n".join(f"old-line-{i:04d}" for i in range(300)) + "\n"
        new = "\n".join(f"new-line-{i:04d}" for i in range(300)) + "\n"
        (self.ws / "old.txt").write_text(old, encoding="utf-8")
        (self.ws / "new.txt").write_text(new, encoding="utf-8")
        out = devread._tool_diff_view(
            {"path": "old.txt", "other": "new.txt", "context": 0}, str(self.ws), "read")
        self.assertIn("已截断", out)
        self.assertIn("最多显示 400 行", out)
        self.assertLessEqual(len(out.splitlines()), 410)

        long_old = "\n".join("o" * 120 + f"-{i:03d}" for i in range(150)) + "\n"
        long_new = "\n".join("n" * 120 + f"-{i:03d}" for i in range(150)) + "\n"
        (self.ws / "lo.txt").write_text(long_old, encoding="utf-8")
        (self.ws / "ln.txt").write_text(long_new, encoding="utf-8")
        out2 = devread._tool_diff_view(
            {"path": "lo.txt", "other": "ln.txt", "context": 0}, str(self.ws), "read")
        self.assertIn("已截断", out2)
        self.assertLess(len(out2), 12000)


class SearchCodebaseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="devread-search-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()

    def write(self, rel, content):
        path = self.ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def search(self, query="needle", **kwargs):
        args = {"query": query}
        args.update(kwargs)
        return devread._tool_search_codebase(args, str(self.ws), "read")

    def test_query_validation_and_bad_regex(self):
        self.write("a.py", "hello ( world\n")
        for args in ({}, {"query": ""}, {"query": "   "}):
            out = devread._tool_search_codebase(args, str(self.ws), "read")
            self.assertIsInstance(out, dict)
            self.assertFalse(out["ok"])
            self.assertIn("query", out["error"])
        normal = self.search("(")                     # 普通模式把 ( 当字面量，不报正则错
        self.assertIsInstance(normal, str)
        self.assertIn("hello ( world", normal)
        self.assertEqual(len(_hit_rows(normal)), 1)
        self.assertIn("提示：", self.search("not-there"))
        bad = self.search("(", regex=True)
        self.assertIsInstance(bad, dict)
        self.assertIn("正则", bad["error"])
        self.assertIn("hint", bad)
        self.assertIsInstance(self.search("[a-", regex=True), dict)
        self.assertIsInstance(self.search("(", regex="false"), str)

    def test_multi_term_same_line_and_default_context(self):
        self.write("a.py", "def Needle(x):\n    return NEEDLE\n")
        self.write("b.py", "needle here\nreturn there\n")
        out = self.search("needle return")
        self.assertIsInstance(out, str)
        self.assertIn("a.py（1 处命中）", out)
        self.assertNotIn("b.py", out)
        hits = _hit_rows(out)
        self.assertEqual(len(hits), 1)
        self.assertIn("return NEEDLE", hits[0])
        self.assertIn("def Needle(x):", out)         # context 默认 1
        self.assertTrue(any(line.startswith("  ") and "def Needle" in line
                            for line in out.splitlines()))
        self.assertIn("共 1 处命中", out)
        all_hits = self.search("needle")
        self.assertEqual(len(_hit_rows(all_hits)), 3)
        self.assertIn("a.py（2 处命中）", all_hits)
        self.assertIn("b.py（1 处命中）", all_hits)

    def test_case_sensitive_normal_mode(self):
        self.write("bar.txt", "NEEDLE here\nneedle here\nneedle again\n")
        out = self.search("needle", case_sensitive=True)
        hits = _hit_rows(out)
        self.assertEqual(len(hits), 2)
        self.assertTrue(all("NEEDLE" not in line for line in hits))
        none = self.search("Needle", case_sensitive=True)
        self.assertIn("没有命中", none)
        insensitive = self.search("needle")
        self.assertEqual(len(_hit_rows(insensitive)), 3)

    def test_regex_mode_and_case_sensitivity(self):
        self.write("foo.py", "def compute():\n    return 1\n")
        self.write("bar.txt", "NEEDLE here\nneedle here\n")
        out = self.search(r"def \w+\(\)", regex=True)
        self.assertIn("foo.py（1 处命中）", out)
        self.assertNotIn("bar.txt", out)
        self.assertIn("def compute()", out)
        insensitive = self.search("NEEDLE", regex=True)
        self.assertEqual(len(_hit_rows(insensitive)), 2)
        sensitive = self.search("NEEDLE", regex=True, case_sensitive=True)
        hits = _hit_rows(sensitive)
        self.assertEqual(len(hits), 1)
        self.assertIn("NEEDLE here", hits[0])

    def test_include_matches_basename_or_relative_path(self):
        self.write("src/alpha.py", "needle alpha\n")
        self.write("src/alpha.txt", "needle alpha\n")
        self.write("docs/guide.md", "needle docs\n")
        self.write("guide.md", "needle root\n")
        py = self.search("needle", include="*.py")
        self.assertIn("src/alpha.py", py)
        for miss in ("alpha.txt", "guide.md"):
            self.assertNotIn(miss, py)
        rel_md = self.search("needle", include="docs/*.md")
        self.assertIn("docs/guide.md", rel_md)
        self.assertNotIn("needle root", rel_md)
        self.assertEqual(len(_hit_rows(rel_md)), 1)
        md = self.search("needle", include="*.md")
        self.assertIn("docs/guide.md（1 处命中）", md)
        self.assertIn("guide.md（1 处命中）", md)
        self.assertNotIn("needle alpha", md)
        self.assertEqual(len(_hit_rows(md)), 2)

    def test_context_windows_and_clamping(self):
        body = "".join(f"content-{i:02d}\n" for i in range(1, 31))
        body = body.replace("content-15\n", "content-15 needle\n")
        self.write("lines.txt", body)
        out = self.search(context=2)
        hits = _hit_rows(out)
        self.assertEqual(len(hits), 1)
        self.assertIn("content-15 needle", hits[0])
        for shown in ("content-13", "content-14", "content-16", "content-17"):
            self.assertIn(shown, out)
        for hidden in ("content-12", "content-18"):
            self.assertNotIn(hidden, out)
        wide = self.search(context=99)               # context 夹到 3
        for shown in ("content-12", "content-18"):
            self.assertIn(shown, wide)
        for hidden in ("content-11", "content-19"):
            self.assertNotIn(hidden, wide)
        zero = self.search(context=0)
        self.assertEqual(len(_hit_rows(zero)), 1)
        for hidden in ("content-14", "content-16"):
            self.assertNotIn(hidden, zero)

    def test_overlapping_context_windows_are_merged(self):
        lines = [f"content-{i:02d}" for i in range(1, 21)]
        lines[9] = "content-10 needle"
        lines[11] = "content-12 needle"
        self.write("merge.txt", "\n".join(lines) + "\n")
        out = self.search(context=2)
        self.assertEqual(len(_hit_rows(out)), 2)
        for no in range(8, 15):
            self.assertEqual(out.count(f"content-{no:02d}"), 1, f"line {no} 应只出现一次")
        for no in (7, 15):
            self.assertNotIn(f"content-{no:02d}", out)

    def test_ordering_by_relevance(self):
        self.write("needle.py", "import os\n\ndef needle():\n    pass\n")
        self.write("notes.md", "needle one\nneedle two\nneedle three\n")
        out = self.search("needle")
        self.assertLess(out.index("needle.py（1 处命中）"),
                        out.index("notes.md（3 处命中）"))

        self.write("phrase.txt", "filler\n\nfiller\nalpha beta\nfiller\n")
        self.write("scattered.txt", "beta alpha\nbeta alpha\nbeta alpha\n")
        out2 = self.search("alpha beta")
        self.assertLess(out2.index("phrase.txt（1 处命中）"),
                        out2.index("scattered.txt（3 处命中）"))

        self.write("late.txt", "\n".join(["filler"] * 9 + ["zebra"]) + "\n")
        self.write("b.txt", "zebra\n")
        self.write("a.txt", "zebra\n")
        self.write("early.txt", "zebra\n")
        out3 = self.search("zebra")
        order = [out3.index(name) for name in ("a.txt", "b.txt", "early.txt", "late.txt")]
        self.assertEqual(order, sorted(order))

    def test_skip_ignored_dirs_binary_and_large_files(self):
        self.write("ok.txt", "needle in root\n")
        for folder in (".git", "node_modules", "__pycache__", ".venv", "venv",
                       "dist", "build", ".mypy_cache", ".pytest_cache"):
            self.write(f"{folder}/x.py", "needle hidden\n")
        self.write("src/node_modules/y.js", "needle hidden\n")
        self.write(".tlh-sandbox-abc/z.py", "needle hidden\n")
        self.write("binary.bin", b"\x00needle\x00")
        self.write("bad_utf8.txt", b"needle \xff\xfe\n")
        self.write("big.txt", "needle\n" + "a" * (512 * 1024))
        out = self.search("needle")
        self.assertIsInstance(out, str)
        self.assertIn("ok.txt（1 处命中）", out)
        self.assertEqual(len(_hit_rows(out)), 1)
        self.assertIn("扫描 1 个文本文件", out)
        for name in ("x.py", "y.js", "z.py", "binary.bin", "bad_utf8.txt",
                     "big.txt", "hidden"):
            self.assertNotIn(name, out)

    def test_path_scope_and_outside_permission(self):
        self.write("inside/a.txt", "needle inside\n")
        self.write("inside/sub/b.txt", "needle nested\n")
        self.write("out/c.txt", "needle outside\n")
        outside = self.tmp / "outside.txt"
        outside.write_text("needle secret\n", encoding="utf-8")
        scoped = self.search(path="inside")
        self.assertIn("a.txt（1 处命中）", scoped)
        self.assertIn("sub/b.txt（1 处命中）", scoped)
        self.assertNotIn("c.txt", scoped)
        only = self.search(path="inside/a.txt")
        self.assertIn("a.txt（1 处命中）", only)
        self.assertNotIn("b.txt", only)
        missing = self.search(path="nope")
        self.assertIsInstance(missing, dict)
        self.assertIn("不存在", missing["error"])
        with self.assertRaises(PermissionError):
            self.search(path="../outside.txt")
        full = devread._tool_search_codebase(
            {"query": "needle", "path": "../outside.txt"}, str(self.ws), "full")
        self.assertIsInstance(full, str)
        self.assertIn("needle secret", full)
        self.assertEqual(outside.read_text(encoding="utf-8"), "needle secret\n")

    def test_max_results_clamping_and_reported_counts(self):
        self.write("many.txt", "".join(f"needle line {i:03d}\n" for i in range(100)))
        out = self.search(context=0, max_results=5)
        self.assertEqual(len(_hit_rows(out)), 5)
        self.assertIn("命中 100 处 / 1 个文件", out)
        self.assertIn("只展示前 5 处 / 1 个文件", out)
        self.assertIn("输出已截断", out)
        one = self.search(context=0, max_results=0)          # 夹到 1
        self.assertEqual(len(_hit_rows(one)), 1)
        self.assertIn("max_results=1", one)
        eighty = self.search(context=0, max_results=999)     # 夹到 80
        self.assertEqual(len(_hit_rows(eighty)), 80)
        self.assertIn("max_results=80", eighty)
        self.assertLessEqual(len(eighty), devread.SEARCH_OUTPUT_LIMIT)

    def test_long_line_clip_and_char_budget(self):
        self.write("long.txt", "needle " + "x" * 2000 + "\n")
        clipped = self.search(context=0)
        rows = _hit_rows(clipped)
        self.assertEqual(len(rows), 1)
        self.assertLess(len(rows[0]), 540)
        self.assertTrue(rows[0].endswith("…"))
        self.assertNotIn("x" * 600, clipped)

        wide = "".join(f"needle {'a' * 600}-{i:02d}\n" for i in range(60))
        self.write("wide.txt", wide)
        out = self.search(path="wide.txt", context=0, max_results=80)
        self.assertIsInstance(out, str)
        self.assertLessEqual(len(out), devread.SEARCH_OUTPUT_LIMIT)
        self.assertIn("输出已截断", out)
        self.assertIn("命中 60 处", out)
        shown = _hit_rows(out)
        self.assertGreater(len(shown), 0)
        self.assertLess(len(shown), 60)
        self.assertIn(f"只展示前 {len(shown)} 处", out)


if __name__ == "__main__":
    unittest.main()
