# -*- coding: utf-8 -*-
"""SEC-05：grep 正则 ReDoS 硬超时（宿主进程走子进程）与正常行为回归。

宿主进程（sandbox=off / L0）里 `tools.run("grep", ...)` 不再在面板线程同步跑
`re.search`，而是把扫描交给 `python -I core/grep_scan.py` 子进程并设
`GREP_TIMEOUT` 硬超时；超时由 `subprocess.run` kill 子进程并返回可读 `_err`。
沙箱 worker 内仍进程内扫描（worker 自身已有 120 秒硬超时，不能再递归 spawn）。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import grep_scan  # noqa: E402
from core.panelhwinfo import decode_bytes as panel_decode_bytes  # noqa: E402
import tools  # noqa: E402
import tools_catalog  # noqa: E402
import tools_fs  # noqa: E402

WORKER = ROOT / "panel" / "core" / "sandbox" / "worker.py"


def _leftover_grep_scans():
    """列出还在跑 grep_scan.py 的进程 PID；当前平台无法探测时返回 None。"""
    if os.name == "nt":
        ps = shutil.which("powershell") or shutil.which("powershell.exe")
        if not ps:
            return None
        query = ("Get-CimInstance Win32_Process | Where-Object { "
                 "$_.Name -like 'python*' -and $_.CommandLine -like '*grep_scan.py*' } "
                 "| Select-Object -ExpandProperty ProcessId")
        try:
            done = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", query],
                                  capture_output=True, text=True, timeout=20,
                                  creationflags=tools_catalog.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode != 0:
            return None
        return [line.strip() for line in done.stdout.splitlines() if line.strip().isdigit()]
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    pids = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if b"grep_scan.py" in raw:
            pids.append(entry.name)
    return pids


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="grep-fix-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


class GrepTimeoutTest(_TmpCase):
    def test_pathological_regex_times_out_without_hanging(self):
        (self.tmp / "evil.txt").write_text("normal line\n" + "a" * 30 + "!\n", encoding="utf-8")
        (self.tmp / "normal.txt").write_text("needle here\n", encoding="utf-8")
        started = time.monotonic()
        out = tools.run("grep", {"pattern": "(a+)+$"}, "read", str(self.tmp))
        elapsed = time.monotonic() - started
        self.assertFalse(out["ok"], out)
        self.assertEqual(out["tool"], "grep")
        self.assertIn("超时", out["error"])
        self.assertIn("灾难性回溯", out["error"])
        self.assertIn(f"{tools_fs.GREP_TIMEOUT} 秒", out["error"])
        self.assertIn("hint", out)
        self.assertLessEqual(
            elapsed, tools_fs.GREP_TIMEOUT + 3.0,
            f"grep 超时返回耗时 {elapsed:.2f}s，超过硬超时预算 {tools_fs.GREP_TIMEOUT}s + 3s",
        )
        # subprocess.run(timeout=...) 会 kill 并 wait 子进程；返回后不应残留 grep_scan 进程。
        leftovers = _leftover_grep_scans()
        if leftovers is not None:
            self.assertEqual(leftovers, [], f"超时后仍有 grep_scan 子进程残留：{leftovers}")
        # 面板还活着：同进程里下一次普通 grep 仍能正常返回。
        again = tools.run("grep", {"pattern": "needle"}, "read", str(self.tmp))
        self.assertTrue(again["ok"], again)
        self.assertIn("normal.txt:1: needle here", again["output"])


class GrepBehaviorTest(_TmpCase):
    def test_normal_keyword_and_regex_keep_exact_output(self):
        (self.tmp / "notes.txt").write_text("alpha needle\nbeta\n", encoding="utf-8")
        (self.tmp / "other.txt").write_text("nothing here\n", encoding="utf-8")
        out = tools.run("grep", {"pattern": "needle"}, "read", str(self.tmp))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["output"],
                         "命中 1 处，扫描 2 个文件\nnotes.txt:1: alpha needle")
        regex = tools.run("grep", {"pattern": r"b(et|e)t?a?", "include": "*.txt"},
                          "read", str(self.tmp))
        self.assertTrue(regex["ok"], regex)
        self.assertIn("notes.txt:2: beta", regex["output"])
        none = tools.run("grep", {"pattern": "zzz-not-there"}, "read", str(self.tmp))
        self.assertTrue(none["ok"], none)
        self.assertEqual(none["output"], "（没有命中；扫描了 2 个文件）")

    def test_hidden_sandbox_dir_and_include_filter(self):
        (self.tmp / "visible.md").write_text("needle visible\n", encoding="utf-8")
        (self.tmp / "skip.txt").write_text("needle skipped by include\n", encoding="utf-8")
        hidden = self.tmp / ".tlh-sandbox-abc123"
        hidden.mkdir()
        (hidden / "secret.md").write_text("needle hidden\n", encoding="utf-8")
        out = tools.run("grep", {"pattern": "needle", "include": "*.md"}, "read", str(self.tmp))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["output"],
                         "命中 1 处，扫描 1 个文件\nvisible.md:1: needle visible")
        self.assertNotIn("secret.md", out["output"])

    def test_hit_cap_is_still_200_with_limit_notice(self):
        body = "".join(f"hit {i}\n" for i in range(205))
        (self.tmp / "cap.txt").write_text(body, encoding="utf-8")
        out = tools.run("grep", {"pattern": "hit", "include": "cap.txt"},
                        "read", str(self.tmp))
        self.assertTrue(out["ok"], out)
        lines = out["output"].splitlines()
        self.assertEqual(lines[0], "命中 200 处，扫描 1 个文件（已达上限，缩小 pattern 或 include 再看）")
        self.assertEqual(len(lines), 201)
        self.assertEqual(lines[1], "cap.txt:1: hit 0")
        self.assertEqual(lines[-1], "cap.txt:200: hit 199")

    def test_file_limit_and_scanned_counting_unchanged(self):
        for i in range(4):
            (self.tmp / f"f{i}.txt").write_text("x match\n", encoding="utf-8")
        # 与旧循环一致：scanned 先 +1，超过 max_files 才 break，所以上限 2 时报 3。
        result = grep_scan.scan(self.tmp, "match", include="*.txt", max_files=2)
        self.assertEqual(result["scanned"], 3)
        self.assertEqual(len(result["hits"]), 2)
        self.assertFalse(result["full"])

    def test_limit_defaults_match_authoritative_constants(self):
        self.assertEqual(grep_scan.MAX_READ_BYTES, tools_catalog.MAX_READ_BYTES)
        self.assertEqual(grep_scan.MAX_GREP_HITS, tools_catalog.MAX_GREP_HITS)
        self.assertEqual(grep_scan.MAX_FILES, 3000)
        self.assertEqual(grep_scan.SANDBOX_TMP_PREFIX, tools_fs.SANDBOX_TMP_PREFIX)

    def test_gbk_and_utf8_decode_matches_panelhwinfo(self):
        samples = [
            "纯 UTF-8 中文".encode("utf-8"),
            "第二行：GBK 内容".encode("gbk"),
            b"\xff\xfe\x00bad-bytes",
            b"",
        ]
        for raw in samples:
            self.assertEqual(grep_scan.decode_bytes(raw), panel_decode_bytes(raw), raw)
        (self.tmp / "gbk.txt").write_bytes("第一行\n第二行：GBK 内容\n".encode("gbk"))
        out = tools.run("grep", {"pattern": "GBK 内容", "include": "*.txt"},
                        "read", str(self.tmp))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["output"],
                         "命中 1 处，扫描 1 个文件\ngbk.txt:2: 第二行：GBK 内容")
        self.assertNotIn("\ufffd", out["output"])

    def test_invalid_regex_message_is_unchanged_and_does_not_spawn(self):
        with mock.patch.object(tools_fs.subprocess, "run",
                               side_effect=AssertionError("非法正则应在宿主进程编译阶段就返回")):
            out = tools.run("grep", {"pattern": "("}, "read", str(self.tmp))
        self.assertFalse(out["ok"], out)
        self.assertTrue(out["error"].startswith("正则写错了："), out["error"])
        self.assertIn("missing ), unterminated subpattern", out["error"])
        self.assertIn("先搜普通关键字", out["hint"])

    def test_broken_child_output_is_an_error_not_success(self):
        bad = subprocess.CompletedProcess([], 0, stdout=b'{"ok": true, "hits": [', stderr=b"")
        with mock.patch.object(tools_fs.subprocess, "run", return_value=bad):
            out = tools.run("grep", {"pattern": "x"}, "read", str(self.tmp))
        self.assertFalse(out["ok"], out)
        self.assertIn("无法解析", out["error"])
        crashed = subprocess.CompletedProcess([], 3, stdout=b"", stderr=b"boom")
        with mock.patch.object(tools_fs.subprocess, "run", return_value=crashed):
            out2 = tools.run("grep", {"pattern": "x"}, "read", str(self.tmp))
        self.assertFalse(out2["ok"], out2)
        self.assertIn("exit=3", out2["error"])
        self.assertIn("boom", out2["error"])
        partial = subprocess.CompletedProcess(
            [], 0, stdout=b'{"ok": true, "hits": "oops", "scanned": 1, "full": false}', stderr=b"")
        with mock.patch.object(tools_fs.subprocess, "run", return_value=partial):
            out3 = tools.run("grep", {"pattern": "x"}, "read", str(self.tmp))
        self.assertFalse(out3["ok"], out3)
        self.assertIn("格式不对", out3["error"])


class GrepSourceGuardTest(unittest.TestCase):
    def test_tool_grep_never_calls_regex_search_in_panel_process(self):
        src = (ROOT / "panel" / "tools_fs.py").read_text(encoding="utf-8")
        self.assertNotIn("rx.search", src)
        self.assertIn("timeout=GREP_TIMEOUT", src)
        self.assertIn("subprocess.run(", src)
        self.assertIn('"-I"', src)
        self.assertIn("TLH_SANDBOX_PLUGIN", src)
        self.assertTrue((ROOT / "panel" / "core" / "grep_scan.py").is_file())


class WorkerPathTest(_TmpCase):
    def setUp(self):
        super().setUp()
        (self.tmp / "note.txt").write_text("worker needle\n", encoding="utf-8")

    def _assert_in_process_ok(self):
        with mock.patch.object(tools_fs.subprocess, "run",
                               side_effect=AssertionError("worker 分支不应再递归 spawn 子进程")):
            out = tools.run("grep", {"pattern": "worker needle"}, "read", str(self.tmp))
        self.assertTrue(out["ok"], out)
        self.assertIn("note.txt:1: worker needle", out["output"])

    def test_host_process_is_not_treated_as_worker(self):
        with mock.patch.dict(os.environ, {"TLH_SANDBOX_PLUGIN": ""}):
            self.assertFalse(tools_fs._in_sandbox_worker())

    def test_linux_worker_env_marker_uses_in_process_scan(self):
        with mock.patch.dict(os.environ, {"TLH_SANDBOX_PLUGIN": "core.sandbox.linux"}):
            self.assertTrue(tools_fs._in_sandbox_worker())
            self._assert_in_process_ok()

    def test_windows_worker_main_path_uses_in_process_scan(self):
        # Windows adapter 的 worker 环境没有 TLH_SANDBOX_PLUGIN，靠 __main__ 路径识别。
        with mock.patch.dict(os.environ, {"TLH_SANDBOX_PLUGIN": ""}), \
             mock.patch.object(sys.modules["__main__"], "__file__", str(WORKER), create=True):
            self.assertTrue(tools_fs._in_sandbox_worker())
            self._assert_in_process_ok()

    def test_real_worker_script_answers_grep_request(self):
        with tempfile.TemporaryDirectory(prefix="grep-real-worker-") as d:
            Path(d, "w.txt").write_text("worker needle\n", encoding="utf-8")
            req = json.dumps({
                "name": "grep", "args": {"pattern": "needle"},
                "permission": "read", "workspace": d,
            }, ensure_ascii=False).encode("utf-8") + b"\n"
            env = dict(os.environ)
            env.pop("TLH_SANDBOX_PLUGIN", None)
            done = subprocess.run(
                [sys.executable, "-I", "-B", str(WORKER)], input=req, capture_output=True,
                timeout=60, env=env, creationflags=tools_catalog.CREATE_NO_WINDOW)
            self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
            result = json.loads(done.stdout.decode("utf-8"))
            self.assertTrue(result.get("ok"), result)
            self.assertIn("w.txt:1: worker needle", result["output"])


if __name__ == "__main__":
    unittest.main()
