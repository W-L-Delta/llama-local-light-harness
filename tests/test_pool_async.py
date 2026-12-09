# -*- coding: utf-8 -*-
"""常驻实例启停改成后台任务（审计 P1-10）。

旧实现 subprocess.run(timeout=280) 直接在 handler 线程里等：前端转圈最坏 280 秒、
keep-alive 连接占死，还能和 /api/restart 并发抢同一个端口。现在立即 202，
实测显存等收尾交给 JobRunner 的 on_done。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api import post_pool  # noqa: E402


class _H:
    def __init__(self):
        self.out = None

    def _json(self, payload, status=200):
        self.out = (payload, status)
        return self.out

    def _error(self, message, status=400):
        self.out = ({"error": message}, status)
        return self.out


def _app(start_ok=True):
    app = mock.Mock()
    app.parse_conf.return_value = {}
    app.pool_port_map.return_value = {}
    app.pool_instance_info.return_value = {}
    app.pool_cfg.return_value = {}
    app.pool_instance_cmd.return_value = ["start-llama.ps1", "--instance-start", "base"]
    app.port_in_use.return_value = False
    app.port_owner_hint.return_value = ""
    app.gpu_info.return_value = {"used_mb": 100}
    app.memory_info.return_value = {"used_gb": 2.0}
    app.load_vram_cache.return_value = {}
    app.IS_WIN = True
    app.JOB.start.return_value = start_ok
    return app


class PoolInstanceAsyncTest(unittest.TestCase):
    def test_start_returns_202_without_waiting(self):
        h, app = _H(), _app()
        post_pool.post_6_pool_instance(h, "", {"role": "base", "action": "start"}, app)
        payload, status = h.out
        self.assertEqual(status, 202)
        self.assertTrue(payload["queued"])
        self.assertEqual(payload["action"], "start")
        kwargs = app.JOB.start.call_args.kwargs
        self.assertEqual(kwargs["steps"], [["start-llama.ps1", "--instance-start", "base"]])
        # 面板重启不能把实例带走：必须带 DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB
        self.assertEqual(kwargs["extra_flags"] & 0x00000008, 0x00000008)
        self.assertEqual(kwargs["extra_flags"] & 0x01000000, 0x01000000)
        self.assertTrue(callable(kwargs["on_done"]))

    def test_busy_job_returns_409(self):
        h, app = _H(), _app(start_ok=False)
        post_pool.post_6_pool_instance(h, "", {"role": "base", "action": "start"}, app)
        self.assertEqual(h.out[1], 409)

    def test_on_done_records_measured_vram(self):
        h, app = _H(), _app()
        app.pool_port_map.return_value = {"base": 8081}
        post_pool.post_6_pool_instance(h, "", {"role": "base", "action": "start"}, app)
        on_done = app.JOB.start.call_args.kwargs["on_done"]
        app.gpu_info.return_value = {"used_mb": 900}
        app.memory_info.return_value = {"used_gb": 3.0}
        app.save_vram_cache.reset_mock()
        on_done(0)
        saved = app.save_vram_cache.call_args.args[0]
        self.assertEqual(saved["8081"], {"vram": 800, "ram": 1024})

    def test_on_done_ignores_failure(self):
        h, app = _H(), _app()
        post_pool.post_6_pool_instance(h, "", {"role": "base", "action": "start"}, app)
        on_done = app.JOB.start.call_args.kwargs["on_done"]
        on_done(1)
        app.save_vram_cache.assert_not_called()

    def test_stop_also_queues(self):
        h, app = _H(), _app()
        app.pool_instance_cmd.return_value = ["start-llama.ps1", "--instance-stop", "base"]
        post_pool.post_6_pool_instance(h, "", {"role": "base", "action": "stop"}, app)
        self.assertEqual(h.out[1], 202)
        self.assertEqual(h.out[0]["action"], "stop")

    def test_already_running_is_answered_synchronously(self):
        h, app = _H(), _app()
        app.pool_instance_info.return_value = {"base": {"running": True}}
        post_pool.post_6_pool_instance(h, "", {"role": "base", "action": "start"}, app)
        payload, status = h.out
        self.assertEqual(status, 200)
        self.assertNotIn("queued", payload)
        app.JOB.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
