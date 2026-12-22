# -*- coding: utf-8 -*-
"""后台任务工具：run_in_background / read_output / stop_background / list_jobs 的限额、执行、取消、超时与隔离。"""

import os
import re
import shlex
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402
import trust  # noqa: E402
from core import background_jobs, sandbox  # noqa: E402
from core import approval  # noqa: E402


def _cmd(py_script: str) -> str:
    exe = sys.executable
    if os.name == "nt":
        return f'& "{exe}" {py_script}'
    return f"{shlex.quote(exe)} {shlex.quote(py_script)}"


class BackgroundToolsTest(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="tlh-bg-test-"))
        self._old_jobs = background_jobs.JOBS
        background_jobs.JOBS = background_jobs.BackgroundJobs()
        # 单元测试不依赖平台沙箱：把沙箱入口替换成显式 fallback（真实沙箱走另一条集成验证）。
        self._patch = mock.patch.object(sandbox, "run_tool",
                                        side_effect=self._local_sandbox)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.addCleanup(self._restore)

    def _restore(self):
        for j in list(background_jobs.JOBS._jobs.values()):
            if j.status == "running":
                try:
                    background_jobs.JOBS.stop(j.id, j.conv, wait_seconds=1.0)
                except Exception:  # noqa: BLE001
                    pass
        deadline = time.time() + 5
        while time.time() < deadline and any(
                j.status == "running" for j in background_jobs.JOBS._jobs.values()):
            time.sleep(0.05)
        background_jobs.JOBS = self._old_jobs
        shutil.rmtree(self.ws, ignore_errors=True)

    @staticmethod
    def _local_sandbox(name, args, workspace, permission, **kwargs):
        return tools.run(name, args, permission, workspace)

    def _start(self, script_text, conv="c1", timeout=0.5):
        (self.ws / "job.py").write_text(script_text, encoding="utf-8")
        r = tools.run("run_in_background", {"command": _cmd("job.py"), "_conv": conv},
                      "full", str(self.ws))
        self.assertTrue(r.get("ok"), r)
        m = re.search(r"job_id: (bg_[0-9a-f]+)", r.get("output", ""))
        self.assertIsNotNone(m, r)
        return m.group(1), r

    def _wait_status(self, job_id, statuses, timeout=10.0):
        job = background_jobs.JOBS._jobs[job_id]
        deadline = time.time() + timeout
        while time.time() < deadline and job.status not in statuses:
            time.sleep(0.05)
        return job.status

    def _read(self, job_id, offset=0, wait_ms=0, conv="c1"):
        return tools.run("read_output", {"job_id": job_id, "offset": offset,
                                         "wait_ms": wait_ms, "_conv": conv}, "read", str(self.ws))

    def test_levels_and_no_approval_counts(self):
        self.assertEqual(trust.TOOL_LIMITS["conservative"]["run_in_background"], 0)
        self.assertEqual(trust.TOOL_LIMITS["standard"]["run_in_background"], 1)
        self.assertEqual(trust.TOOL_LIMITS["lenient"]["run_in_background"], 3)
        self.assertEqual([trust.TOOL_LIMITS[x]["read_output"] for x in
                          ("conservative", "standard", "lenient")], [5, 15, 30])
        self.assertEqual([trust.TOOL_LIMITS[x]["view_image"] for x in
                          ("conservative", "standard", "lenient")], [4, 8, 12])
        self.assertEqual([trust.TOOL_LIMITS[x]["stop_background"] for x in
                          ("conservative", "standard", "lenient")], [2, 5, 10])
        self.assertEqual([trust.TOOL_LIMITS[x]["list_jobs"] for x in
                          ("conservative", "standard", "lenient")], [5, 15, 30])
        self.assertEqual(tools.TOOL_KIND["run_in_background"], "background")
        self.assertTrue(tools.BY_NAME["run_in_background"]["approval"])
        self.assertEqual(tools.BY_NAME["run_in_background"]["level"], "full")
        self.assertEqual(tools.BY_NAME["read_output"]["level"], "read")
        self.assertFalse(tools.BY_NAME["read_output"]["approval"])
        # 停止/列表都不执行新命令，只管理本会话 job：read 级、无审批，即使会话权限换了也能收尾。
        self.assertEqual(tools.BY_NAME["stop_background"]["level"], "read")
        self.assertFalse(tools.BY_NAME["stop_background"]["approval"])
        self.assertEqual(tools.TOOL_KIND["stop_background"], "background")
        self.assertEqual(tools.BY_NAME["list_jobs"]["level"], "read")
        self.assertFalse(tools.BY_NAME["list_jobs"]["approval"])
        self.assertIn("进程树", tools.BY_NAME["stop_background"]["desc"])
        self.assertIn("当前会话", tools.BY_NAME["list_jobs"]["desc"])
        self.assertIn("临时脚本", tools.BY_NAME["run_in_background"]["desc"])
        self.assertIn("write_file", tools.BY_NAME["run_in_background"]["desc"])
        self.assertIn("临时脚本", tools.BY_NAME["run_command"]["desc"])
        self.assertIn("script file", tools.DESC_EN["run_in_background"])
        self.assertEqual(approval._KIND_RISK["background"], "high")
        verdict = approval.check("c1", "stop_background", {"job_id": "bg_x"}, "read", "base", str(self.ws))
        self.assertFalse(verdict["needs_confirm"], "停止只管理本会话任务，不应再弹审批")
        self.assertEqual(verdict["risk"], "high")
        self.assertIn("后台任务", verdict["reason"])
        low = tools.run("run_in_background", {"command": "echo hi"}, "read", str(self.ws))
        self.assertFalse(low.get("ok"))
        self.assertIn("权限不足", low.get("error", ""))

    def test_incremental_output_cursor_and_exit_code(self):
        job_id, started = self._start(
            "import sys,time\nprint('first', flush=True)\ntime.sleep(0.7)\nprint('second')\nsys.exit(3)\n")
        self.assertIn(job_id, started["output"])
        first = self._read(job_id, wait_ms=5000)
        self.assertTrue(first.get("ok"), first)
        out = first["output"]
        self.assertIn("status: running", out)
        self.assertIn("first", out)
        m = re.search(r"next_offset: (\d+)", out)
        self.assertIsNotNone(m, out)
        nxt = int(m.group(1))
        # 读取后续增量，直到看到退出状态；每次只读新游标之后的文本。
        deadline = time.time() + 8
        acc, text, cursor = "", "", nxt
        while time.time() < deadline:
            text = self._read(job_id, offset=cursor, wait_ms=2000).get("output", "")
            acc += text
            n2 = re.search(r"next_offset: (\d+)", text)
            if n2:
                cursor = int(n2.group(1))
            if "status: exited" in text and cursor >= int(
                    re.search(r"output_chars: (\d+)", text).group(1)):
                break
            time.sleep(0.05)
        self.assertIn("second", acc, acc)
        # Windows PowerShell 会把外部程序的非零退出统一暴露为 1；只要非空、已退出即可。
        self.assertNotIn("exit_code: -", text, text)
        self.assertIn("status: exited", text, text)
        # 会话隔离：另一个会话拿同一个 id 读不到
        leak = self._read(job_id, conv="c2")
        self.assertFalse(leak.get("ok"))
        self.assertIn("不属于当前会话", leak.get("error", ""))

    def test_wait_ms_returns_when_new_output_arrives(self):
        job_id, _ = self._start(
            "import time\nprint('start', flush=True)\ntime.sleep(0.45)\nprint('later', flush=True)\n")
        first = self._read(job_id, offset=0, wait_ms=5000)
        self.assertIn("start", first["output"])
        nxt = int(re.search(r"next_offset: (\d+)", first["output"]).group(1))
        t0 = time.time()
        second = self._read(job_id, offset=nxt, wait_ms=5000)
        self.assertIn("later", second["output"])
        self.assertLess(time.time() - t0, 4.5)

    def test_output_is_capped_and_process_is_terminated(self):
        with mock.patch.object(background_jobs, "MAX_LOG_BYTES", 512):
            job_id, _ = self._start("import sys\nsys.stdout.write('x'*5000)\n")
            deadline = time.time() + 8
            job = background_jobs.JOBS._jobs[job_id]
            while time.time() < deadline and job.status == "running":
                time.sleep(0.05)
            self.assertEqual(job.status, "failed")
            self.assertIn("超过 512 字节", job.error)
            self.assertLessEqual(Path(job.log_path).stat().st_size, 900)

    def test_stop_background_cancels_job_idempotently_and_keeps_output(self):
        job_id, _ = self._start(
            "import time\nprint('before-stop', flush=True)\ntime.sleep(30)\n")
        first = self._read(job_id, offset=0, wait_ms=5000)
        self.assertIn("before-stop", first["output"])
        stopped = tools.run("stop_background", {"job_id": job_id, "_conv": "c1"},
                            "read", str(self.ws))
        self.assertTrue(stopped.get("ok"), stopped)
        self.assertIn("status: cancelled", stopped["output"], stopped)
        job = background_jobs.JOBS._jobs[job_id]
        self.assertEqual(job.status, "cancelled")
        self.assertGreater(job.finished_at, 0)
        after = self._read(job_id, offset=0)
        self.assertTrue(after.get("ok"), after)
        self.assertIn("before-stop", after["output"])
        self.assertIn("status: cancelled", after["output"])
        again = tools.run("stop_background", {"job_id": job_id, "_conv": "c1"},
                          "read", str(self.ws))
        self.assertTrue(again.get("ok"), again)
        self.assertIn("status: cancelled", again["output"])
        self.assertIn("已停止", again["output"])
        leak = tools.run("stop_background", {"job_id": job_id, "_conv": "c2"},
                         "read", str(self.ws))
        self.assertFalse(leak.get("ok"))
        self.assertIn("不属于当前会话", leak.get("error", ""))

    def test_stop_background_kills_child_process_tree(self):
        (self.ws / "child.py").write_text(
            "import time\nfrom pathlib import Path\n"
            "while True:\n"
            "    Path('heartbeat.txt').write_text(str(time.time()), encoding='utf-8')\n"
            "    time.sleep(0.1)\n", encoding="utf-8")
        parent = (
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, 'child.py'])\n"
            "print('tree-started', flush=True)\n"
            "time.sleep(30)\n"
        )
        job_id, _ = self._start(parent)
        heartbeat = self.ws / "heartbeat.txt"
        deadline = time.time() + 8
        while time.time() < deadline and not heartbeat.exists():
            time.sleep(0.05)
        self.assertTrue(heartbeat.exists(), "孩子进程没有写出心跳")
        self.assertIn("tree-started", self._read(job_id, offset=0, wait_ms=5000)["output"])
        stopped = tools.run("stop_background", {"job_id": job_id, "_conv": "c1"},
                            "read", str(self.ws))
        self.assertTrue(stopped.get("ok"), stopped)
        self.assertIn("status: cancelled", stopped["output"], stopped)
        frozen = heartbeat.read_text(encoding="utf-8")
        time.sleep(0.8)
        self.assertEqual(heartbeat.read_text(encoding="utf-8"), frozen,
                         "停止后孙进程仍在写心跳，说明只杀了 shell 父进程")

    def test_job_timeout_auto_kills_and_keeps_timeout_status(self):
        # 1.5 秒给 Windows 冷启动 Python/子进程留余量：脚本必须先写出 timeout-started，
        # 否则这里就变成在测启动速度而不是超时后的状态与输出保留。
        with mock.patch.object(background_jobs, "JOB_TIMEOUT", 1.5):
            job_id, _ = self._start(
                "import time\nprint('timeout-started', flush=True)\ntime.sleep(30)\n")
            status = self._wait_status(job_id, {"timeout", "failed", "exited", "cancelled"}, timeout=10)
        self.assertEqual(status, "timeout")
        job = background_jobs.JOBS._jobs[job_id]
        self.assertIn("超过 1.5 秒", job.error)
        self.assertIsNotNone(job.exit_code)
        after = self._read(job_id, offset=0)
        out = after["output"]
        self.assertIn("status: timeout", out)
        self.assertIn("timeout-started", out)
        self.assertEqual(sum(1 for j in background_jobs.JOBS._jobs.values()
                             if j.status == "running"), 0, "超时任务应退出活跃名额")

    def test_list_jobs_is_session_scoped_running_first_and_never_leaks(self):
        done_id, _ = self._start("print('quick-done')\n")
        self.assertEqual(self._wait_status(done_id, {"exited"}, timeout=8), "exited")
        run_id, _ = self._start("import time\ntime.sleep(30)\n")
        time.sleep(0.2)
        listed = tools.run("list_jobs", {"_conv": "c1"}, "read", str(self.ws))
        self.assertTrue(listed.get("ok"), listed)
        out = listed["output"]
        self.assertIn(run_id, out)
        self.assertIn(done_id, out)
        self.assertLess(out.index(run_id), out.index(done_id), "running 任务应排在已结束之前")
        self.assertRegex(out, r"%s \| status: running" % re.escape(run_id))
        self.assertRegex(out, r"%s \| status: exited" % re.escape(done_id))
        other = tools.run("list_jobs", {"_conv": "c2"}, "read", str(self.ws))
        self.assertTrue(other.get("ok"), other)
        self.assertIn("没有后台任务", other["output"])
        self.assertNotIn(run_id, other["output"])
        self.assertNotIn(done_id, other["output"])
        tools.run("stop_background", {"job_id": run_id, "_conv": "c1"}, "read", str(self.ws))

    def test_sandbox_internal_runner_is_not_a_model_tool(self):
        self.assertNotIn("run_command_bg", tools.BY_NAME)
        r = tools.run("run_command_bg", {"command": "x", "_log_file": "../escape.log"},
                      "full", str(self.ws))
        self.assertFalse(r.get("ok"))
        self.assertIn("非法", r.get("error", ""))


class BackgroundCleanupLimitsTest(unittest.TestCase):
    """后台任务：终态记录/日志数量上限、旧目录严格匹配、审计失败可见。"""

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="tlh-bg-clean-"))
        self.addCleanup(lambda: shutil.rmtree(self.ws, ignore_errors=True))
        self.jobs = background_jobs.BackgroundJobs()

    def _fake_finished(self, job_id, conv="c1", finished_at=0.0):
        log_dir = self.ws / (background_jobs.LOG_DIR_PREFIX + job_id)
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / background_jobs.LOG_FILE_NAME).write_text("x", encoding="utf-8")
        job = background_jobs.BackgroundJob(
            job_id, conv, "echo hi", str(self.ws),
            str(log_dir / background_jobs.LOG_FILE_NAME), str(log_dir),
            status="exited", finished_at=finished_at or time.time())
        self.jobs._jobs[job_id] = job
        return job

    def test_finished_records_and_log_dirs_are_capped(self):
        now = time.time()
        for i in range(background_jobs.MAX_FINISHED_TOTAL + 8):
            self._fake_finished(f"bg_{i:08x}", conv="c1" if i % 2 else "c2",
                                finished_at=now - i)
        self.jobs._prune_locked(now)
        self.assertLessEqual(len(self.jobs._jobs), background_jobs.MAX_FINISHED_TOTAL)
        for conv in ("c1", "c2"):
            count = sum(1 for j in self.jobs._jobs.values() if j.conv == conv)
            self.assertLessEqual(count, background_jobs.MAX_FINISHED_PER_CONV)
        live_dirs = {j.log_dir for j in self.jobs._jobs.values()}
        on_disk = {str(p) for p in self.ws.iterdir() if p.is_dir()}
        self.assertEqual(on_disk, live_dirs, "被淘汰终态记录的日志目录也要回收")

    def test_cleanup_old_dirs_only_removes_own_job_shape(self):
        now = time.time()
        old = now - background_jobs.KEEP_FINISHED_SECONDS - 60

        def mk(name, files):
            path = self.ws / name
            path.mkdir()
            for fname, content in files.items():
                (path / fname).write_text(content, encoding="utf-8")
            os.utime(path, (old, old))
            return path

        good = mk(".tlh-sandbox-bg-bg_deadbeef", {"output.log": "old", "cancel.flag": "1"})
        user = mk(".tlh-sandbox-bg-userdata", {"notes.txt": "mine"})
        lookalike = mk(".tlh-sandbox-bg-bg_NOTHEX", {"output.log": "old"})
        odd = mk(".tlh-sandbox-bg-bg_01234567", {"output.log": "old", "keep.txt": "mine"})
        fresh = mk(".tlh-sandbox-bg-bg_89abcdef", {"output.log": "new"})
        os.utime(fresh, (now, now))
        self.jobs._cleanup_old_dirs(str(self.ws), now)
        self.assertFalse(good.exists(), "严格命名的旧 TLH 任务目录应被回收")
        for path in (user, lookalike, odd, fresh):
            self.assertTrue(path.exists(), f"不该删：{path.name}")
        self.assertTrue((odd / "keep.txt").exists())

    def test_stop_audit_failure_is_visible(self):
        job = self._fake_finished("bg_0000aaaa", finished_at=time.time())
        job.status = "running"
        warnings = []
        with mock.patch.object(background_jobs, "_warn_audit", side_effect=warnings.append), \
                mock.patch("core.shellguard.audit",
                           return_value={"ok": False, "error": "disk full"}):
            res = self.jobs.stop(job.id, "c1", wait_seconds=0.05)
        self.assertTrue(res.get("ok"), res)
        self.assertTrue(warnings, "stop 审计失败必须可见（log/warning）")
        self.assertIn("disk full", warnings[0])

    def test_manager_shell_run_audit_failure_is_visible(self):
        job = self._fake_finished("bg_0000bbbb", finished_at=time.time())
        job.status = "running"
        job.finished_at = 0.0
        warnings = []
        with mock.patch.object(background_jobs, "_warn_audit", side_effect=warnings.append), \
                mock.patch("core.shellguard.audit",
                           return_value={"ok": False, "error": "audit unwritable"}), \
                mock.patch("core.sandbox.run_tool",
                           return_value={"ok": True, "exit_code": 0}):
            self.jobs._run(job)
        self.assertEqual(job.status, "exited")
        self.assertTrue(warnings, "manager 收尾审计失败必须可见")
        self.assertIn("audit unwritable", warnings[0])


if __name__ == "__main__":
    unittest.main()
