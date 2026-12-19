# -*- coding: utf-8 -*-
"""Tuner.start 并发竞态（2026-12-19 审计 #2）。

start() 的检查与 running 置位必须在同一个临界区；否则两个并发请求都能通过检查，
各自启动一个 tlh-tuner 线程。这里用一个“准备阶段会卡住”的 parse_conf 复现窗口。
"""
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuner, tuner_runner  # noqa: E402


class TunerStartRaceTest(unittest.TestCase):
    def _patches(self, parse):
        fake_job = mock.Mock()
        fake_job.snapshot.return_value = {"running": False}
        return [
            mock.patch("core.jobrunner.JOB", fake_job),
            mock.patch.object(tuner_runner, "parse_conf", parse),
            mock.patch("models.all_roles", lambda values: {"base": {}}),
            mock.patch.object(tuner_runner, "build_models",
                              lambda values: {"base": {"exists": True}}),
            mock.patch.object(tuner_runner, "_search_flags_in_extra", lambda values, role: []),
        ]

    def test_second_start_rejected_while_first_is_preparing(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def slow_parse():
            calls.append(1)
            entered.set()
            release.wait(5)
            return {}

        t = tuner.Tuner()
        t._run = lambda role, opts: None       # 不启动真实精调；只验证槽位/线程创建
        patches = self._patches(slow_parse)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        tuner_patch = mock.patch.object(tuner, "TUNER", t)
        tuner_patch.start()
        self.addCleanup(tuner_patch.stop)
        results = []

        def first():
            try:
                # 走实际 API 控制器（post_18b_tune_start → A.tune_start → tune_start）
                results.append(("ok", tuner.tune_start("base")))
            except BaseException as exc:  # noqa: BLE001 - 线程异常带回主线程断言
                results.append(("err", type(exc).__name__, str(exc)))

        th = threading.Thread(target=first, daemon=True)
        th.start()
        self.assertTrue(entered.wait(2), "第一个 start 没进入准备阶段")
        try:
            with self.assertRaises(tuner.TuneBusy):
                tuner.tune_start("base")
            self.assertEqual(len(calls), 1, "第二个请求不应再进入 parse_conf")
            self.assertTrue(t.snapshot().get("running"))
        finally:
            release.set()
            th.join(3)
        self.assertFalse(th.is_alive(), "第一个 start 没有返回")
        self.assertEqual(results[0][0], "ok", results)
        self.assertTrue(results[0][1]["state"].get("running"))

    def test_validation_failure_rolls_back_slot(self):
        t = tuner.Tuner()
        t._run = lambda role, opts: None
        patches = self._patches(lambda: {})
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with self.assertRaises(tuner.TuneError):
            t.start("missing")
        snap = t.snapshot()
        self.assertFalse(snap.get("running"), "校验失败后必须释放占位，不能永久 running")
        self.assertEqual(snap.get("phase"), "idle")
        started = t.start("base")
        self.assertTrue(started.get("running"), "回滚后应能正常开始下一次精调")


if __name__ == "__main__":
    unittest.main()
