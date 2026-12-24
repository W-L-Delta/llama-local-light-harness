# -*- coding: utf-8 -*-
"""审计 P2-1 回归：定时任务遵守 [shell] allow_commands / allow_cwd 白名单。

覆盖 2026-12-24 审计报告 P2-1：
* add 层：当前 allow_commands / allow_cwd 不允许 -> 拒绝并给明确 error/hint；
  允许 -> 正常登记；两项留空 -> 默认行为不变；
* 执行层：先登记（当时无白名单）后收紧 -> run_due 经真实 runner(scheduler_exec)
  复核被拒，写 schedule-refused 审计、不调用沙箱/宿主执行器；add 就会拒的命令，
  执行层同样会拦（纵深复核）；
* 默认：两个白名单都留空时 add / run_due 行为不变（仍然执行）。

全部用临时 DATA_DIR / 工作区 + 假 config.parse_conf + 假沙箱；不执行真实命令，
不真起 daemon 线程。
"""
import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import config  # noqa: E402
import tools_schedule  # noqa: E402
from core import auditlog, panelpaths, scheduler, scheduler_exec, shellguard  # noqa: E402

CONV = "conv-sched-wl-1"


class WhitelistTestBase(unittest.TestCase):
    """临时数据目录/工作区 + 可随时切换的假配置（模拟白名单宽松/收紧）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-sched-wl-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir()
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.ws2 = self.root / "ws2"
        self.ws2.mkdir()
        self.audit_file = self.root / "shell-audit.log"
        scheduler.stop_scheduler(timeout=2.0)
        self._old_runner = scheduler.set_runner(None)
        self._old_data_dir = panelpaths.DATA_DIR
        panelpaths.DATA_DIR = self.data_dir
        self.values = {}        # 当前 config.parse_conf() 的返回值（可随时改 = 改配置）
        self.parse_error = None  # 非 None 时模拟配置读取异常
        patches = [
            mock.patch.object(shellguard, "AUDIT_FILE", self.audit_file),
            mock.patch.object(auditlog, "log", lambda *a, **k: None),
            mock.patch.object(auditlog, "_complain", lambda *a, **k: None),
            mock.patch.object(config, "parse_conf", side_effect=self._parse_conf),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._restore)

    def _parse_conf(self, *args, **kwargs):
        del args, kwargs
        if self.parse_error is not None:
            raise self.parse_error
        return self.values

    def _restore(self):
        scheduler.stop_scheduler(timeout=2.0)
        scheduler.set_runner(self._old_runner)
        panelpaths.DATA_DIR = self._old_data_dir

    def allow(self, **shell):
        """设置当前 [shell] 白名单项（未给的键视为留空 = 不限制）。"""
        self.values = {"shell": dict(shell)}

    def add(self, command="echo hi", interval=60, **kw):
        conv = kw.pop("conv", CONV)
        workspace = kw.pop("workspace", str(self.ws))
        now = kw.pop("now", 1000.0)
        return scheduler.add_job(conv, workspace, command, interval, now=now, **kw)

    def add_ok(self, command="echo hi", interval=60, **kw):
        res = self.add(command, interval, **kw)
        self.assertTrue(res.get("ok"), res)
        return res["job"]

    def audit_events(self):
        if not self.audit_file.exists():
            return []
        lines = self.audit_file.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    @contextlib.contextmanager
    def fake_sandbox(self, result=None):
        """模拟已启用沙箱：记录 run_tool 调用；宿主 tools.run 一旦被调就视为失败。"""
        calls = []
        result = result if result is not None else {
            "ok": True, "tool": "run_command", "output": "exit=0\nran\n"}

        def _run_tool(name, args, workspace, level, **kwargs):
            del kwargs
            calls.append({"name": name, "args": args, "workspace": workspace, "level": level})
            return result

        with mock.patch.object(scheduler_exec.sandbox, "is_host_tool", return_value=True) as host, \
                mock.patch.object(scheduler_exec.sandbox, "run_tool", side_effect=_run_tool) as run, \
                mock.patch("tools.run", side_effect=AssertionError("不得执行宿主 tools.run")) as local_run:
            yield {"calls": calls, "host": host, "run": run, "local": local_run}


class ScheduleAddWhitelistTest(WhitelistTestBase):
    def test_add_rejected_when_command_not_allowed(self):
        self.allow(allow_commands="ls")
        res = self.add("curl -s http://example.test/data")
        self.assertFalse(res["ok"], res)
        self.assertIn("未登记", res["error"])
        self.assertIn("不在白名单", res["error"])
        self.assertIn("curl", res["error"])
        self.assertIn("allow_commands", res["hint"])
        self.assertIn("ls", res["hint"])
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws)), [])
        self.assertFalse(scheduler.scheduler_file().exists(), "被拒的 add 不应写调度文件")

    def test_add_rejection_is_visible_through_schedule_tool(self):
        self.allow(allow_commands="ls")
        out = tools_schedule._tool_schedule(
            {"action": "add", "_conv": CONV, "command": "curl -s http://example.test",
             "interval_sec": 60}, str(self.ws), "full")
        self.assertIsInstance(out, dict)
        self.assertFalse(out["ok"], out)
        self.assertIn("不在白名单", out["error"])
        self.assertIn("allow_commands", out["hint"])
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws)), [])

    def test_add_allowed_when_command_allowed(self):
        self.allow(allow_commands="echo, ls")
        job = self.add_ok("echo hi")
        self.assertEqual(job["command"], "echo hi")
        self.assertEqual(job["runs"], 0)
        job2 = self.add_ok("ls -la")
        self.assertEqual(job2["command"], "ls -la")
        self.assertEqual(len(scheduler.list_jobs(CONV, str(self.ws))), 2)
        # 逐段检查：第二段程序不在白名单也要拒
        bad = self.add("echo hi; curl -s http://example.test")
        self.assertFalse(bad["ok"], bad)
        self.assertIn("curl", bad["error"])
        # 命令替换无法静态判断程序名，白名单模式下拒绝
        sub = self.add("echo $(curl -s http://example.test)")
        self.assertFalse(sub["ok"], sub)
        self.assertEqual(len(scheduler.list_jobs(CONV, str(self.ws))), 2)

    def test_add_rejected_when_cwd_not_allowed(self):
        self.allow(allow_cwd=str(self.ws2))
        res = self.add("echo hi")
        self.assertFalse(res["ok"], res)
        self.assertIn("未登记", res["error"])
        self.assertIn("工作目录", res["error"])
        self.assertIn("allow_cwd", res["hint"])
        self.assertIn(str(self.ws2), res["hint"])
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws)), [])
        self.assertFalse(scheduler.scheduler_file().exists())

    def test_add_allowed_when_cwd_allowed(self):
        self.allow(allow_cwd=str(self.ws))
        self.add_ok("echo hi")
        self.assertEqual(len(scheduler.list_jobs(CONV, str(self.ws))), 1)
        # 允许父目录（工作区在其下）也算命中
        self.allow(allow_cwd=str(self.root))
        self.add_ok("echo hi", now=1001.0, max_runs=1)
        self.assertEqual(len(scheduler.list_jobs(CONV, str(self.ws))), 2)

    def test_legacy_allow_dirs_and_allow_cwd_precedence(self):
        # 旧键 allow_dirs：allow_cwd 留空时仍兼容（与 ctl 一致）
        self.allow(allow_dirs=str(self.ws))
        self.add_ok("echo legacy")
        # 显式配置 allow_cwd 时以它为准，旧键不再兜底
        self.allow(allow_cwd=str(self.ws2), allow_dirs=str(self.root))
        res = self.add("echo nope", now=1001.0)
        self.assertFalse(res["ok"], res)
        self.assertIn("工作目录", res["error"])
        self.assertEqual(len(scheduler.list_jobs(CONV, str(self.ws))), 1)

    def test_both_whitelists_must_pass(self):
        self.allow(allow_commands="echo", allow_cwd=str(self.ws2))
        res = self.add("echo hi")
        self.assertFalse(res["ok"], res)
        self.assertIn("工作目录", res["error"])
        self.allow(allow_commands="ls", allow_cwd=str(self.ws))
        res2 = self.add("echo hi", now=1001.0)
        self.assertFalse(res2["ok"], res2)
        self.assertIn("不在白名单", res2["error"])
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws)), [])

    def test_no_whitelist_keeps_default_allow(self):
        self.assertEqual(self.values, {})
        job = self.add_ok("curl -s http://example.test")
        self.assertEqual(job["command"], "curl -s http://example.test")
        # 显式空值同样视为不限制
        self.allow(allow_commands="", allow_cwd="")
        self.add_ok("curl -s http://example.test/2", now=1001.0)
        self.assertEqual(len(scheduler.list_jobs(CONV, str(self.ws))), 2)

    def test_unreadable_config_fails_closed_at_add(self):
        self.parse_error = RuntimeError("conf broken")
        res = self.add("echo hi")
        self.assertFalse(res["ok"], res)
        self.assertIn("白名单", res["error"])
        self.assertIn("conf broken", res["error"])
        self.assertIn("llama.conf", res["hint"])
        self.assertEqual(scheduler.list_jobs(CONV, str(self.ws)), [])
        self.assertFalse(scheduler.scheduler_file().exists())


class ScheduleRunWhitelistTest(WhitelistTestBase):
    def test_run_due_refuses_existing_job_after_allow_commands_tightened(self):
        cmd = "curl -s http://example.test/data"
        job = self.add_ok(cmd, now=1000.0, max_runs=3)  # 登记时没有白名单
        self.allow(allow_commands="echo, ls")           # 之后收紧
        scheduler.set_runner(scheduler_exec.run_scheduled_command)
        with self.fake_sandbox() as sandbox:
            res = scheduler.run_due(now=1060.0)
        self.assertEqual(len(res), 1, res)
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["exit"], -1)
        self.assertTrue(res[0]["counted"])
        self.assertEqual(sandbox["calls"], [])
        sandbox["host"].assert_not_called()
        sandbox["run"].assert_not_called()
        sandbox["local"].assert_not_called()
        cur = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(cur["id"], job["id"])
        self.assertEqual(cur["command"], cmd)
        # 与 runner 失败契约一致：调用过 runner（被拒）记一次失败尝试，按间隔再试
        self.assertEqual(cur["runs"], 1)
        self.assertFalse(cur["last_ok"])
        self.assertEqual(cur["last_exit"], -1)
        self.assertIn("不在白名单", cur["last_tail"])
        self.assertIn("curl", cur["last_tail"])
        self.assertIn("allow_commands", cur["last_tail"])
        self.assertEqual(cur["next_run_at"], 1120.0)
        self.assertFalse(cur["running"])
        # 未到下一次（next_run_at=1120）不会每个 tick 重复尝试/重复写审计
        with self.fake_sandbox() as sandbox_again:
            self.assertEqual(scheduler.run_due(now=1061.0), [])
        self.assertEqual(sandbox_again["calls"], [])
        self.assertEqual(len(self.audit_events()), 1)
        events = self.audit_events()
        self.assertEqual([e["event"] for e in events], ["schedule-refused"])
        refused = events[0]
        self.assertEqual(refused["tool"], "schedule")
        self.assertEqual(refused["reason"], "command-not-allowed")
        self.assertEqual(refused["command"], cmd)
        self.assertEqual(refused["workspace"], str(self.ws))
        self.assertIn("不在白名单", refused["error"])

    def test_run_due_refuses_existing_job_after_allow_cwd_tightened(self):
        self.add_ok("echo hi", now=1000.0)
        self.allow(allow_cwd=str(self.ws2))
        scheduler.set_runner(scheduler_exec.run_scheduled_command)
        with self.fake_sandbox() as sandbox:
            res = scheduler.run_due(now=1700.0)
        self.assertEqual(len(res), 1, res)
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["exit"], -1)
        self.assertEqual(sandbox["calls"], [])
        sandbox["run"].assert_not_called()
        events = self.audit_events()
        self.assertEqual([e["event"] for e in events], ["schedule-refused"])
        self.assertEqual(events[0]["reason"], "dir-not-allowed")
        self.assertIn("工作目录", events[0]["error"])
        cur = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(cur["runs"], 1)
        self.assertFalse(cur["last_ok"])
        self.assertIn("工作目录", cur["last_tail"])
        self.assertIn("allow_cwd", cur["last_tail"])

    def test_run_due_allows_whitelisted_and_refuses_other_jobs(self):
        echo_job = self.add_ok("echo hi", now=1000.0, max_runs=1)
        bad_job = self.add_ok("curl -s http://example.test", now=1000.0)
        self.allow(allow_commands="echo")
        scheduler.set_runner(scheduler_exec.run_scheduled_command)
        with self.fake_sandbox() as sandbox:
            res = scheduler.run_due(now=1060.0)
        self.assertEqual(len(res), 2, res)
        by_id = {r["id"]: r for r in res}
        self.assertTrue(by_id[echo_job["id"]]["ok"], by_id)
        self.assertEqual(by_id[echo_job["id"]]["exit"], 0)
        self.assertFalse(by_id[bad_job["id"]]["ok"])
        self.assertEqual(by_id[bad_job["id"]]["exit"], -1)
        self.assertEqual(len(sandbox["calls"]), 1)
        self.assertEqual(sandbox["calls"][0]["args"], {"command": "echo hi"})
        self.assertEqual(sandbox["calls"][0]["workspace"], str(self.ws))
        sandbox["local"].assert_not_called()
        events = self.audit_events()
        self.assertIn("schedule-start", [e["event"] for e in events])
        self.assertIn("schedule-run", [e["event"] for e in events])
        refused = [e for e in events if e["event"] == "schedule-refused"]
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["command"], "curl -s http://example.test")
        self.assertEqual(refused[0]["reason"], "command-not-allowed")
        jobs = {j["id"]: j for j in scheduler.list_jobs(CONV, str(self.ws))}
        self.assertEqual(jobs[echo_job["id"]]["runs"], 1)
        self.assertTrue(jobs[echo_job["id"]]["last_ok"])
        self.assertEqual(jobs[bad_job["id"]]["runs"], 1)
        self.assertFalse(jobs[bad_job["id"]]["last_ok"])
        self.assertIn("不在白名单", jobs[bad_job["id"]]["last_tail"])

    def test_run_due_without_whitelist_executes_normally(self):
        self.add_ok("curl -s http://example.test", now=1000.0)
        # self.values 保持 {}：allow_commands / allow_cwd 都留空 = 不限制
        scheduler.set_runner(scheduler_exec.run_scheduled_command)
        with self.fake_sandbox() as sandbox:
            res = scheduler.run_due(now=1060.0)
        self.assertEqual(len(res), 1, res)
        self.assertTrue(res[0]["ok"])
        self.assertEqual(res[0]["exit"], 0)
        self.assertEqual(len(sandbox["calls"]), 1)
        self.assertEqual(sandbox["calls"][0]["args"], {"command": "curl -s http://example.test"})
        sandbox["local"].assert_not_called()
        events = [e["event"] for e in self.audit_events()]
        self.assertEqual(events, ["schedule-start", "schedule-run"])
        cur = scheduler.list_jobs(CONV, str(self.ws))[0]
        self.assertEqual(cur["runs"], 1)
        self.assertTrue(cur["last_ok"])

    def test_execution_layer_rechecks_even_if_add_would_reject(self):
        self.allow(allow_commands="ls")
        # add 层已经拒绝
        self.assertFalse(self.add("curl -s http://example.test")["ok"])
        with self.fake_sandbox() as sandbox:
            code, out, ok = scheduler_exec.run_scheduled_command(
                "curl -s http://example.test", str(self.ws))
        self.assertEqual((code, ok), (-1, False))
        self.assertIn("不在白名单", out)
        self.assertEqual(sandbox["calls"], [])
        sandbox["host"].assert_not_called()
        sandbox["run"].assert_not_called()
        sandbox["local"].assert_not_called()
        events = self.audit_events()
        self.assertEqual([e["event"] for e in events], ["schedule-refused"])
        self.assertEqual(events[0]["reason"], "command-not-allowed")
        # 同一份配置下，白名单内的程序仍然可以执行
        with self.fake_sandbox() as sandbox2:
            code2, out2, ok2 = scheduler_exec.run_scheduled_command("ls -la", str(self.ws))
        self.assertEqual((code2, ok2), (0, True))
        self.assertEqual(len(sandbox2["calls"]), 1)
        self.assertEqual(sandbox2["calls"][0]["args"], {"command": "ls -la"})
        self.assertEqual([e["event"] for e in self.audit_events()][-2:], ["schedule-start", "schedule-run"])

    def test_execution_layer_refuses_workspace_outside_allow_cwd(self):
        self.allow(allow_cwd=str(self.ws2))
        with self.fake_sandbox() as sandbox:
            code, out, ok = scheduler_exec.run_scheduled_command("echo hi", str(self.ws))
        self.assertEqual((code, ok), (-1, False))
        self.assertIn("工作目录", out)
        self.assertEqual(sandbox["calls"], [])
        sandbox["run"].assert_not_called()
        events = self.audit_events()
        self.assertEqual([e["event"] for e in events], ["schedule-refused"])
        self.assertEqual(events[0]["reason"], "dir-not-allowed")

    def test_unreadable_config_fails_closed_at_run(self):
        self.parse_error = RuntimeError("conf broken")
        scheduler.set_runner(scheduler_exec.run_scheduled_command)
        with self.fake_sandbox() as sandbox:
            code, out, ok = scheduler_exec.run_scheduled_command("echo hi", str(self.ws))
        self.assertEqual((code, ok), (-1, False))
        self.assertIn("白名单", out)
        self.assertIn("conf broken", out)
        self.assertEqual(sandbox["calls"], [])
        sandbox["run"].assert_not_called()
        events = self.audit_events()
        self.assertEqual([e["event"] for e in events], ["schedule-refused"])
        self.assertEqual(events[0]["reason"], "policy-unreadable")


if __name__ == "__main__":
    unittest.main()
