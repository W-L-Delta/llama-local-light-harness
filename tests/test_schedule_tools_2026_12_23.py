# -*- coding: utf-8 -*-
"""schedule 调度子系统（2026-12-23）：持久化固定命令、配额隔离、到期执行与注入 runner。

全部用临时 DATA_DIR / 临时工作区 + fake runner + 同步 run_due；不执行真实命令，不真起长线程
（只有 start/stop 幂等用例短暂起停一次 daemon，且没有到期任务）。
"""
import json
import os
import re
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

import tools_schedule  # noqa: E402
from core import panelpaths, scheduler  # noqa: E402

CONV = "conv-sched-1"
OTHER = "conv-sched-2"


class ScheduleTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-sched-test-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir()
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.ws2 = self.root / "ws2"
        self.ws2.mkdir()
        scheduler.stop_scheduler(timeout=2.0)
        self._old_runner = scheduler.set_runner(None)
        self._old_data_dir = panelpaths.DATA_DIR
        panelpaths.DATA_DIR = self.data_dir
        self.calls = []
        self.addCleanup(self._restore)

    def _restore(self):
        scheduler.stop_scheduler(timeout=2.0)
        scheduler.set_runner(self._old_runner)
        panelpaths.DATA_DIR = self._old_data_dir

    def add(self, command="echo hi", interval=60, **kw):
        conv = kw.pop("conv", CONV)
        workspace = kw.pop("workspace", str(self.ws))
        now = kw.pop("now", 1000.0)
        return scheduler.add_job(conv, workspace, command, interval, now=now, **kw)

    def add_ok(self, command="echo hi", interval=60, **kw):
        res = self.add(command, interval, **kw)
        self.assertTrue(res.get("ok"), res)
        return res["job"]

    def fake_runner(self, result=(0, "ok\n", True)):
        def runner(command, workspace):
            self.calls.append((command, workspace))
            return result
        return runner


class ScheduleCoreTest(ScheduleTestBase):
    def test_add_list_roundtrip_and_persistence(self):
        cmd = 'echo "hello  world" && echo \'single quoted\''
        job = self.add_ok(cmd, 60, max_runs=3, name="问候")
        self.assertRegex(job["id"], r"^sch_[0-9a-f]{8}$")
        self.assertEqual(job["command"], cmd)
        self.assertEqual(job["interval_sec"], 60)
        self.assertEqual(job["max_runs"], 3)
        self.assertEqual(job["runs"], 0)
        self.assertFalse(job["paused"])
        self.assertFalse(job["running"])
        self.assertEqual(job["created_at"], 1000.0)
        self.assertEqual(job["next_run_at"], 1060.0)
        self.assertIsNone(job["last_ok"])
        self.assertEqual(job["history"], [])
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws)), [job])
        self.assertEqual(scheduler.list_jobs(OTHER, str(self.ws)), [])
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws2)), [])
        # 工作区尾部斜杠/等价写法视为同一个 workspace
        self.assertEqual(len(scheduler.list_jobs(CONV, str(self.ws) + os.sep)), 1)
        # 持久化：文件在动态 DATA_DIR 下，重新读仍是同一 job
        path = self.data_dir / "scheduler.json"
        self.assertEqual(scheduler.scheduler_file(), path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["v"], 1)
        self.assertEqual(len(raw["jobs"]), 1)
        self.assertEqual(raw["jobs"][0]["command"], cmd)
        self.assertEqual(raw["jobs"][0]["name"], "问候")
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws))[0]["id"], job["id"])

    def test_add_defaults_and_clamps(self):
        long_cmd = "echo " + "x" * 60
        job = self.add_ok(long_cmd, 60)
        self.assertEqual(job["name"], long_cmd[:40])
        self.assertEqual(job["max_runs"], 0)
        self.assertEqual(job["interval_sec"], 60)

        low = self.add(long_cmd, 5, max_runs=5000)
        self.assertTrue(low["ok"], low)
        self.assertEqual(low["job"]["interval_sec"], 30)
        self.assertEqual(low["job"]["max_runs"], 1000)
        self.assertEqual(low["job"]["next_run_at"], 1030.0)
        self.assertTrue(any("interval_sec" in n and "30" in n for n in low["notes"]))
        self.assertTrue(any("max_runs" in n and "1000" in n for n in low["notes"]))

        high = self.add(long_cmd, 10**9, max_runs=-5)
        self.assertTrue(high["ok"], high)
        self.assertEqual(high["job"]["interval_sec"], 86400)
        self.assertEqual(high["job"]["max_runs"], 0)

    def test_add_validation_errors(self):
        ws = str(self.ws)
        self.assertFalse(scheduler.add_job("", ws, "echo hi", 60)["ok"])
        self.assertFalse(scheduler.add_job(CONV, "", "echo hi", 60)["ok"])
        self.assertFalse(scheduler.add_job(CONV, str(self.root / "missing"), "echo hi", 60)["ok"])
        for cmd in ("", "   ", "a" * 2001, ["echo"], "echo \x00 hi"):
            res = scheduler.add_job(CONV, ws, cmd, 60)
            self.assertFalse(res["ok"], (cmd, res))
        self.assertFalse(scheduler.add_job(CONV, ws, "echo hi", None)["ok"])
        self.assertFalse(scheduler.add_job(CONV, ws, "echo hi", "abc")["ok"])
        self.assertFalse(scheduler.add_job(CONV, ws, "echo hi", True)["ok"])  # bool 不当数字
        self.assertFalse(scheduler.add_job(CONV, ws, "echo hi", 60, max_runs="abc")["ok"])
        self.assertEqual(scheduler.list_jobs(CONV, ws), [])
        self.assertFalse(scheduler.scheduler_file().exists())

    def test_run_due_passes_registered_command_verbatim(self):
        cmd = 'echo  "two  spaces" \'single\' &&  echo done'
        self.add_ok(cmd, 60, now=1000.0)
        nl_cmd = "echo one\necho 'two  spaces'"
        self.add_ok(nl_cmd, 30, now=5000.0)
        seen = []

        def runner(command, workspace):
            seen.append((command, workspace))
            return (0, "first line\nsecond line\n", True)

        scheduler.set_runner(runner)
        self.assertEqual(scheduler.run_due(now=1059.9), [])
        self.assertEqual(seen, [])
        results = scheduler.run_due(now=1060.0)
        self.assertEqual(len(results), 1)
        self.assertEqual(seen, [(cmd, str(self.ws))])
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["exit"], 0)
        current = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(current["runs"], 1)
        self.assertEqual(current["last_run_at"], 1060.0)
        self.assertEqual(current["next_run_at"], 1120.0)
        self.assertTrue(current["last_ok"])
        self.assertEqual(current["last_exit"], 0)
        self.assertEqual(current["last_tail"], "first line\nsecond line\n")
        self.assertEqual(current["command"], cmd)
        self.assertEqual(len(current["history"]), 1)
        self.assertEqual(current["history"][0]["exit"], 0)
        self.assertTrue(current["history"][0]["ok"])
        self.assertEqual(scheduler.run_due(now=1061.0), [])  # 未到下一次
        scheduler.run_due(now=1120.0)
        self.assertEqual(len(seen), 2)
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws))[0]["runs"], 2)
        # 换行/多空格/引号原样交给 runner
        scheduler.run_due(now=5030.0)
        self.assertEqual(seen[-1], (nl_cmd, str(self.ws)))

    def test_max_runs_stops_and_keeps_job(self):
        job = self.add_ok("echo hi", 30, max_runs=2, now=1000.0)
        scheduler.set_runner(self.fake_runner())
        r1 = scheduler.run_due(now=1030.0)
        self.assertEqual([r["runs"] for r in r1], [1])
        cur = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(cur["next_run_at"], 1060.0)
        r2 = scheduler.run_due(now=1060.0)
        self.assertEqual([r["runs"] for r in r2], [2])
        cur = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(cur["runs"], 2)
        self.assertIsNone(cur["next_run_at"])
        self.assertTrue(cur["last_ok"])
        self.assertEqual(scheduler.run_due(now=1300.0), [])
        self.assertEqual(scheduler.run_due(now=10**9), [])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(scheduler.list_jobs(CONV, str(self.ws))), 1)
        self.assertFalse(scheduler.resume_job(job["id"], CONV, str(self.ws))["ok"])
        self.assertFalse(scheduler.pause_job(job["id"], CONV, str(self.ws))["ok"])
        self.assertTrue(scheduler.remove_job(job["id"], CONV, str(self.ws))["ok"])
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws)), [])

    def test_pause_resume_recomputes_next_run(self):
        job = self.add_ok("echo hi", 60, now=1000.0)
        scheduler.set_runner(self.fake_runner())
        self.assertTrue(scheduler.pause_job(job["id"], CONV, str(self.ws))["ok"])
        self.assertEqual(scheduler.run_due(now=2000.0), [])  # 已到期但暂停
        self.assertEqual(self.calls, [])
        paused = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertTrue(paused["paused"])
        self.assertEqual(paused["runs"], 0)
        again = scheduler.pause_job(job["id"], CONV, str(self.ws))
        self.assertTrue(again["ok"])
        self.assertFalse(again["changed"])
        resumed = scheduler.resume_job(job["id"], CONV, str(self.ws), now=3000.0)
        self.assertTrue(resumed["ok"])
        self.assertTrue(resumed["changed"])
        self.assertFalse(resumed["job"]["paused"])
        self.assertEqual(resumed["job"]["next_run_at"], 3060.0)
        self.assertEqual(scheduler.run_due(now=3059.0), [])  # 不补跑暂停期间错过的
        self.assertEqual(scheduler.run_due(now=3060.0)[0]["runs"], 1)
        cur = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(cur["next_run_at"], 3120.0)
        again2 = scheduler.resume_job(job["id"], CONV, str(self.ws), now=9999.0)
        self.assertTrue(again2["ok"])
        self.assertFalse(again2["changed"])
        self.assertEqual(again2["job"]["next_run_at"], 3120.0)  # 调度中 resume 不改时间

    def test_running_marker_prevents_overlap(self):
        self.add_ok("echo hi", 30, now=1000.0)
        scheduler.set_runner(self.fake_runner())
        path = scheduler.scheduler_file()
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["jobs"][0]["running"] = True
        path.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(scheduler.run_due(now=1030.0), [])  # 有 running 标记就不重入
        self.assertEqual(self.calls, [])
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["jobs"][0]["running"] = False
        path.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(len(scheduler.run_due(now=1030.0)), 1)
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws))[0]["runs"], 1)

    def test_cross_session_and_workspace_isolation(self):
        c1 = self.add_ok("echo c1", 60, conv=CONV, workspace=str(self.ws), now=1000.0)
        c2 = self.add_ok("echo c2", 60, conv=OTHER, workspace=str(self.ws), now=1001.0)
        w2 = self.add_ok("echo w2", 60, conv=CONV, workspace=str(self.ws2), now=1002.0)
        ws = str(self.ws)
        self.assertEqual([j["id"] for j in scheduler.list_jobs(CONV, ws)], [c1["id"]])
        self.assertEqual([j["id"] for j in scheduler.list_jobs(OTHER, ws)], [c2["id"]])
        self.assertEqual([j["id"] for j in scheduler.list_jobs(CONV, str(self.ws2))], [w2["id"]])
        for fn in (scheduler.pause_job, scheduler.resume_job, scheduler.remove_job):
            self.assertFalse(fn(c2["id"], CONV, ws)["ok"], fn.__name__)  # 别的会话
            self.assertFalse(fn(w2["id"], CONV, ws)["ok"], fn.__name__)  # 别的 workspace
        self.assertEqual(len(scheduler.list_jobs(OTHER, ws)), 1)
        self.assertEqual(len(scheduler.list_jobs(CONV, str(self.ws2))), 1)
        self.assertTrue(scheduler.remove_job(c1["id"], CONV, ws)["ok"])
        self.assertEqual(scheduler.list_jobs(CONV, ws), [])
        self.assertFalse(scheduler.remove_job(c1["id"], CONV, ws)["ok"])

    def test_quota_per_conv_and_global(self):
        ws = str(self.ws)
        for _ in range(scheduler.MAX_JOBS_PER_CONV):
            self.assertTrue(self.add(now=1000.0)["ok"])
        full = self.add(now=1000.0)
        self.assertFalse(full["ok"])
        self.assertIn("上限", full["error"])
        for _ in range(scheduler.MAX_JOBS_TOTAL - scheduler.MAX_JOBS_PER_CONV):
            self.assertTrue(self.add(conv=OTHER, now=1001.0)["ok"])
        global_full = self.add(conv="conv-third", now=1002.0)
        self.assertFalse(global_full["ok"])
        self.assertIn("总数", global_full["error"])
        victim = scheduler.list_jobs(CONV, ws)[0]
        self.assertTrue(scheduler.remove_job(victim["id"], CONV, ws)["ok"])
        self.assertTrue(self.add(conv="conv-third", now=1003.0)["ok"])
        out = tools_schedule._tool_schedule(
            {"action": "add", "_conv": "conv-fourth", "command": "echo hi", "interval_sec": 60},
            ws, "full")
        self.assertIsInstance(out, dict)
        self.assertFalse(out["ok"])
        self.assertIn("上限", out["error"])

    def test_runner_exception_isolation_and_history_cap(self):
        self.add_ok("bad", 30, now=1000.0)

        def boom(command, workspace):
            self.calls.append(command)
            raise RuntimeError("boom-xyz")

        scheduler.set_runner(boom)
        res = scheduler.run_due(now=1030.0)
        self.assertEqual(len(res), 1)
        self.assertFalse(res[0]["ok"])
        self.assertIsNone(res[0]["exit"])
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(job["runs"], 1)
        self.assertFalse(job["last_ok"])
        self.assertIsNone(job["last_exit"])
        self.assertIn("boom-xyz", job["last_tail"])
        self.assertIn("RuntimeError", job["last_tail"])
        self.assertEqual(job["next_run_at"], 1060.0)
        self.assertEqual(len(job["history"]), 1)
        # 下一次成功：异常没有打断后续调度
        scheduler.set_runner(lambda c, w: (0, "z" * 5000, True))
        res = scheduler.run_due(now=1060.0)
        self.assertTrue(res[0]["ok"])
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(job["runs"], 2)
        self.assertTrue(job["last_ok"])
        self.assertLessEqual(len(job["last_tail"]), scheduler.TAIL_LIMIT)
        self.assertTrue(job["last_tail"].endswith("z" * 20))
        for i in range(6):
            scheduler.run_due(now=1060.0 + 30 * (i + 1))
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(job["runs"], 8)
        self.assertEqual(len(job["history"]), 5)
        self.assertEqual([h["ok"] for h in job["history"]], [True] * 5)
        self.assertEqual(job["history"][-1]["at"], 1060.0 + 30 * 6)

    def test_runner_return_forms(self):
        self.add_ok("cmd", 30, now=1000.0)
        scheduler.set_runner(lambda c, w: {"exit_code": 3, "output": "bad thing", "ok": False})
        res = scheduler.run_due(now=1030.0)
        self.assertEqual((res[0]["exit"], res[0]["ok"]), (3, False))
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(job["last_exit"], 3)
        self.assertFalse(job["last_ok"])
        self.assertEqual(job["last_tail"], "bad thing")
        scheduler.set_runner(lambda c, w: {"exit": 0, "output_text": "dict ok"})
        scheduler.run_due(now=1060.0)
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertTrue(job["last_ok"])
        self.assertEqual(job["last_exit"], 0)
        self.assertEqual(job["last_tail"], "dict ok")
        scheduler.set_runner(lambda c, w: (2, "tuple fail", False))
        scheduler.run_due(now=1090.0)
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(job["last_exit"], 2)
        self.assertFalse(job["last_ok"])
        scheduler.set_runner(lambda c, w: (0, "two tuple"))  # 2 元组按 exit==0 推 ok
        scheduler.run_due(now=1120.0)
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertTrue(job["last_ok"])
        self.assertEqual(job["last_tail"], "two tuple")

    def test_no_runner_never_executes_host_shell(self):
        self.add_ok("echo should-not-run", 30, now=1000.0)
        guard = mock.Mock(side_effect=AssertionError("不应触碰宿主执行器"))
        with mock.patch.object(subprocess, "Popen", guard), mock.patch.object(os, "system", guard):
            res = scheduler.run_due(now=1030.0)
        self.assertEqual(len(res), 1)
        self.assertFalse(res[0]["ok"])
        self.assertFalse(res[0]["counted"])
        self.assertEqual(guard.call_count, 0)
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(job["runs"], 0)  # 未执行，不消耗 runs/max_runs
        self.assertFalse(job["last_ok"])
        self.assertIn("未配置执行器", job["last_tail"])
        self.assertEqual(job["next_run_at"], 1060.0)
        scheduler.set_runner(self.fake_runner())
        res = scheduler.run_due(now=1060.0)
        self.assertTrue(res[0]["ok"])
        self.assertTrue(res[0]["counted"])
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(job["runs"], 1)
        self.assertEqual(job["next_run_at"], 1090.0)

    def test_missing_workspace_skips_without_consuming_runs(self):
        self.add_ok("echo hi", 30, now=1000.0, max_runs=1)
        shutil.rmtree(self.ws)
        scheduler.set_runner(self.fake_runner())
        res = scheduler.run_due(now=1030.0)
        self.assertEqual(len(res), 1)
        self.assertFalse(res[0]["counted"])
        self.assertEqual(self.calls, [])
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(job["runs"], 0)
        self.assertFalse(job["last_ok"])
        self.assertIn("工作区", job["last_tail"])
        self.assertEqual(job["next_run_at"], 1060.0)
        self.ws.mkdir()
        scheduler.run_due(now=1060.0)
        self.assertEqual(len(self.calls), 1)
        job = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(job["runs"], 1)
        self.assertIsNone(job["next_run_at"])
        self.assertEqual(scheduler.run_due(now=2000.0), [])

    def test_corrupt_file_is_quarantined(self):
        path = self.data_dir / "scheduler.json"
        path.write_text("{not json", encoding="utf-8")
        with mock.patch.object(panelpaths, "log"):
            self.assertEqual(scheduler.list_jobs(CONV, str(self.ws)), [])
        backups = list(self.data_dir.glob("scheduler.json.bad-*"))
        self.assertEqual(len(backups), 1)
        job = self.add_ok("echo after corrupt", 30, now=1000.0)
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws))[0]["id"], job["id"])

    def test_start_stop_idempotent_and_stale_running_reset(self):
        self.assertTrue(scheduler.stop_scheduler(timeout=2.0))  # 未启动也返回 True
        self.assertFalse(scheduler.is_running())
        self.assertTrue(scheduler.start_scheduler())
        try:
            self.assertTrue(scheduler.is_running())
            self.assertFalse(scheduler.start_scheduler())  # 幂等：已运行返回 False
        finally:
            self.assertTrue(scheduler.stop_scheduler(timeout=3.0))
        self.assertFalse(scheduler.is_running())
        self.assertTrue(scheduler.stop_scheduler(timeout=1.0))
        # 上次进程崩溃残留的 running=True 在启动时被清掉，且不会误执行
        job = self.add_ok("echo hi", 30, now=1000.0)
        path = scheduler.scheduler_file()
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["jobs"][0]["running"] = True
        raw["jobs"][0]["next_run_at"] = time.time() + 3600
        path.write_text(json.dumps(raw), encoding="utf-8")
        self.assertTrue(scheduler.start_scheduler())
        try:
            current = scheduler.list_jobs(CONV, str(self.ws))[0]
            self.assertFalse(current["running"])
            self.assertEqual(current["runs"], 0)
            self.assertEqual(current["id"], job["id"])
        finally:
            self.assertTrue(scheduler.stop_scheduler(timeout=3.0))


class ScheduleToolTest(ScheduleTestBase):
    def test_tool_add_list_pause_resume_remove_flow(self):
        ws = str(self.ws)
        out = tools_schedule._tool_schedule(
            {"action": "add", "_conv": CONV, "command": 'echo "hi there"', "interval_sec": 30,
             "max_runs": 1, "name": "say hi"}, ws, "full")
        self.assertIsInstance(out, str)
        match = re.search(r"^id: (sch_[0-9a-f]{8})$", out, re.M)
        self.assertIsNotNone(match, out)
        jid = match.group(1)
        self.assertIn("say hi", out)
        self.assertIn('echo "hi there"', out)
        self.assertIn("不会立即执行", out)
        listed = tools_schedule._tool_schedule({"action": "list", "_conv": CONV}, ws, "full")
        self.assertIn(jid, listed)
        self.assertIn("每 30 秒", listed)
        self.assertIn("0/1", listed)
        self.assertIn("say hi", listed)
        self.assertIn('echo "hi there"', listed)
        other_list = tools_schedule._tool_schedule({"action": "list", "_conv": OTHER}, ws, "full")
        self.assertNotIn(jid, other_list)
        self.assertIn("没有定时任务", other_list)
        for act in ("pause", "resume", "remove"):
            bad = tools_schedule._tool_schedule({"action": act, "_conv": OTHER, "id": jid}, ws, "full")
            self.assertIsInstance(bad, dict)
            self.assertFalse(bad["ok"])
        paused = tools_schedule._tool_schedule({"action": "pause", "_conv": CONV, "id": jid}, ws, "full")
        self.assertIsInstance(paused, str)
        self.assertIn("暂停", paused)
        self.assertTrue(scheduler.list_jobs(CONV, ws)[0]["paused"])
        self.assertIn("已暂停", tools_schedule._tool_schedule({"action": "list", "_conv": CONV}, ws, "full"))
        scheduler.set_runner(self.fake_runner())
        due = scheduler.list_jobs(CONV, ws)[0]["next_run_at"]
        self.assertEqual(scheduler.run_due(now=due + 100), [])
        self.assertEqual(self.calls, [])
        resumed = tools_schedule._tool_schedule({"action": "resume", "_conv": CONV, "id": jid}, ws, "full")
        self.assertIsInstance(resumed, str)
        self.assertIn("恢复", resumed)
        job = scheduler.list_jobs(CONV, ws)[0]
        self.assertFalse(job["paused"])
        self.assertEqual(len(scheduler.run_due(now=job["next_run_at"])), 1)
        done_list = tools_schedule._tool_schedule({"action": "list", "_conv": CONV}, ws, "full")
        self.assertIn("已完成", done_list)
        self.assertIn("1/1", done_list)
        done_resume = tools_schedule._tool_schedule({"action": "resume", "_conv": CONV, "id": jid}, ws, "full")
        self.assertIsInstance(done_resume, dict)
        self.assertFalse(done_resume["ok"])
        removed = tools_schedule._tool_schedule({"action": "remove", "_conv": CONV, "id": jid}, ws, "full")
        self.assertIsInstance(removed, str)
        self.assertIn("已删除", removed)
        self.assertIn("没有定时任务", tools_schedule._tool_schedule(
            {"action": "list", "_conv": CONV}, ws, "full"))

    def test_tool_validation_errors(self):
        ws = str(self.ws)
        cases = [
            ({"action": "add", "_conv": CONV, "command": "echo hi", "interval_sec": 60,
              "cwd": "sub"}, "cwd"),
            ({"action": "add", "command": "echo hi", "interval_sec": 60}, "会话"),
            ({"action": "add", "_conv": CONV, "command": "", "interval_sec": 60}, "command"),
            ({"action": "add", "_conv": CONV, "command": "echo hi"}, "interval_sec"),
            ({"action": "bogus", "_conv": CONV}, "action"),
            ({}, "action"),
            ({"action": "remove", "_conv": CONV}, "id"),
            ({"action": "pause", "_conv": CONV, "id": "sch_00000000"}, "找不到"),
        ]
        for args, needle in cases:
            res = tools_schedule._tool_schedule(args, ws, "full")
            self.assertIsInstance(res, dict, args)
            self.assertFalse(res["ok"], args)
            self.assertIn(needle, res["error"] + res.get("hint", ""), args)
        self.assertFalse(tools_schedule._tool_schedule(
            {"action": "list", "_conv": CONV}, ws, "read")["ok"])
        self.assertFalse(tools_schedule._tool_schedule(
            {"action": "list", "_conv": CONV}, "", "full")["ok"])

    def test_tool_cannot_modify_command_through_other_actions(self):
        ws = str(self.ws)
        job = self.add_ok("echo original", 60, now=1000.0)
        for action in ("pause", "resume", "list", "remove"):
            tools_schedule._tool_schedule(
                {"action": action, "_conv": CONV, "id": job["id"], "command": "echo hacked",
                 "interval_sec": 5, "max_runs": 99}, ws, "full")
            listed = scheduler.list_jobs(CONV, ws)
            if listed:
                self.assertEqual(listed[0]["command"], "echo original")
                self.assertEqual(listed[0]["interval_sec"], 60)
                self.assertEqual(listed[0]["max_runs"], 0)
        scheduler.set_runner(self.fake_runner())
        self.assertEqual(scheduler.run_due(now=1059.0), [])
        self.assertEqual(self.calls, [])

    def test_tool_add_with_default_name_and_no_immediate_run(self):
        ws = str(self.ws)
        cmd = "echo " + "y" * 50
        out = tools_schedule._tool_schedule(
            {"action": "add", "_conv": CONV, "command": cmd, "interval_sec": 60}, ws, "full")
        self.assertIsInstance(out, str)
        match = re.search(r"^id: (sch_[0-9a-f]{8})$", out, re.M)
        self.assertIsNotNone(match, out)
        job = scheduler.list_jobs(CONV, ws)[0]
        self.assertEqual(job["name"], cmd[:40])
        self.assertEqual(job["command"], cmd)
        now = time.time()
        scheduler.set_runner(self.fake_runner())
        self.assertEqual(scheduler.run_due(now=now), [])  # add 后不立即跑
        self.assertEqual(self.calls, [])
        self.assertEqual(len(scheduler.run_due(now=job["next_run_at"])), 1)
        self.assertEqual(self.calls[0][0], cmd)


if __name__ == "__main__":
    unittest.main()
