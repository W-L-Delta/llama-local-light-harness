# -*- coding: utf-8 -*-
"""后台任务的进程回收（审计 P1-11）：超时 kill 之后必须 wait，否则僵尸/句柄泄漏。"""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import jobrunner  # noqa: E402


class _FakeProc:
    """超时场景：poll 一直 None，kill 之后返回 -1；记录 wait 有没有被调用。"""

    def __init__(self):
        self.killed = False
        self.waited = False

    def poll(self):
        return -1 if self.killed else None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.waited = True
        return -1


class JobRunnerTimeoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jobrunner-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_timeout_kills_and_reaps(self):
        fake = _FakeProc()
        with mock.patch.object(jobrunner, "PANEL_DIR", self.tmp), \
                mock.patch.object(jobrunner, "JOB_TIMEOUT", 0.01), \
                mock.patch.object(jobrunner.subprocess, "Popen", return_value=fake):
            runner = jobrunner.JobRunner()
            # 显式给 steps，别走 _plan()：这条用例只想测 _exec() 的超时分支。
            # 走 _plan() 的话，Linux 的 control_cmd() 会先调 unit_state()，那里用
            # subprocess.run()，而 run() 内部调用的 Popen 已经被上面这行补丁换成了
            # _FakeProc → TypeError（patch 打在全局 subprocess 模块上会漏出去）。
            self.assertTrue(runner.start("restart", steps=[["fake-launcher"]]))
            deadline = time.time() + 10
            while runner.running and time.time() < deadline:
                time.sleep(0.05)
        self.assertFalse(runner.running)
        self.assertTrue(fake.killed, "超时必须 kill")
        self.assertTrue(fake.waited, "kill 之后必须 wait，否则僵尸/句柄泄漏")
        self.assertEqual(runner.code, -1)

    def test_busy_runner_rejects_second_job(self):
        runner = jobrunner.JobRunner()
        with runner._lock:
            runner.running = True
        self.assertFalse(runner.start("restart"))
        with runner._lock:
            runner.running = False


class _OkProc:
    """立即成功的进程：用于验证 on_done 回调。"""

    def poll(self):
        return 0

    def kill(self):
        raise AssertionError("不该 kill 已结束的进程")

    def wait(self, timeout=None):
        return 0


class JobCallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jobrunner-cb-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_extra_flags_and_on_done(self):
        calls = {}
        seen = []

        def fake_popen(cmd, **kwargs):
            calls["flags"] = kwargs.get("creationflags")
            return _OkProc()

        with mock.patch.object(jobrunner, "PANEL_DIR", self.tmp), \
                mock.patch.object(jobrunner.subprocess, "Popen", side_effect=fake_popen):
            runner = jobrunner.JobRunner()
            self.assertTrue(runner.start("pool-instance", steps=[["echo"]],
                                         extra_flags=0x08000000,
                                         on_done=lambda code: seen.append(code)))
            deadline = time.time() + 10
            while runner.running and time.time() < deadline:
                time.sleep(0.05)
        self.assertEqual(seen, [0], "任务结束必须回调一次，且带退出码")
        self.assertTrue(calls["flags"] & 0x08000000, "extra_flags 要并进 creationflags")


class ResetFailedPlanTest(unittest.TestCase):
    def test_systemd_start_restart_gets_reset_failed_first(self):
        runner = jobrunner.JobRunner()
        cmd = ["systemctl", "--user", "restart", "tlh-server"]
        self.assertEqual(runner._with_reset(cmd), [
            ["sh", "-c", "systemctl --user reset-failed tlh-server.service >/dev/null 2>&1 || true"], cmd,
        ])
        sudo_cmd = ["sudo", "-n", "systemctl", "start", "tlh-server"]
        self.assertEqual(runner._with_reset(sudo_cmd), [
            ["sh", "-c", "sudo -n systemctl reset-failed tlh-server.service >/dev/null 2>&1 || true"], sudo_cmd,
        ])
        stop = ["systemctl", "--user", "stop", "tlh-server"]
        self.assertEqual(runner._with_reset(stop), [stop])
        fallback = ["bash", "scripts/start-llama.sh", "--restart"]
        self.assertEqual(runner._with_reset(fallback), [fallback])


if __name__ == "__main__":
    unittest.main()
