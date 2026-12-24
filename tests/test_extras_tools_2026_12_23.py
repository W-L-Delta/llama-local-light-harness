# -*- coding: utf-8 -*-
"""watch / template / notify 工具单元测试（TLH v0.3.1 / 工具集 v0.5 新工具批次，2026-12-23）。

全部用临时工作区与临时 DATA_DIR；系统通知一律 patch 掉，不真弹窗、不碰本机数据。
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools_extras  # noqa: E402
from core import notifications, panelpaths  # noqa: E402


class WatchToolTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir()

    def _write(self, rel, text="x"):
        # 先写工作区外的临时文件再 os.replace：避免 watch 恰好抓到 write_text 截断中的 0 字节中间态
        path = self.ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(self._tmp.name) / "staging.tmp"
        staging.write_text(text, encoding="utf-8")
        os.replace(staging, path)
        return path

    def _later(self, delay, fn):
        timer = threading.Timer(delay, fn)
        timer.daemon = True
        timer.start()
        self.addCleanup(timer.join, 3)
        return timer

    def _watch(self, args, level="read", **kw):
        return tools_extras._tool_watch(args, str(self.ws), level, **kw)

    def test_timeout_zero_immediate_and_wait_reports_timeout(self):
        self._write("a.txt", "hello")
        t0 = time.monotonic()
        out = self._watch({"timeout_ms": 0})
        self.assertIsInstance(out, str)
        self.assertIn("无变化", out)
        self.assertIn("timeout_ms=0", out)
        self.assertIn("观察 1 个文件", out)
        self.assertLess(time.monotonic() - t0, 2.0)
        t0 = time.monotonic()
        out = self._watch({"timeout_ms": 120, "poll_ms": 50})
        self.assertIn("无变化", out)
        self.assertIn("等待了", out)
        self.assertGreaterEqual(time.monotonic() - t0, 0.09)

    def test_detects_added_modified_deleted(self):
        # 每次 watch 只安排一个原子变更：watch 一旦发现变化就返回，多个顺序操作可能被拆到两次快照里
        self._write("keep.txt", "same")
        self._write("edit.txt", "old")
        self._write("gone.txt", "bye")
        self._write("sub/deep.txt", "deep")
        self._later(0.1, lambda: self._write("new.txt", "hello"))
        out = self._watch({"timeout_ms": 3000, "poll_ms": 40})
        self.assertIn("检测到 1 处变更", out)
        self.assertIn("[新增] new.txt  (5 B)", out)
        self._later(0.1, lambda: self._write("edit.txt", "old and longer"))
        out = self._watch({"timeout_ms": 3000, "poll_ms": 40})
        self.assertIn("检测到 1 处变更", out)
        self.assertIn("[修改] edit.txt  (3 B → 14 B)", out)
        self._later(0.1, lambda: (self.ws / "gone.txt").unlink())
        out = self._watch({"timeout_ms": 3000, "poll_ms": 40})
        self.assertIn("检测到 1 处变更", out)
        self.assertIn("[删除] gone.txt  (原 3 B)", out)
        self.assertNotIn("keep.txt", out)
        self.assertNotIn("deep.txt", out)

    def test_pattern_filters_files(self):
        self._write("a.py", "one")
        self._write("b.txt", "two")

        def mutate():
            self._write("a.py", "one-two")
            self._write("b.txt", "two-two")

        self._later(0.1, mutate)
        out = self._watch({"timeout_ms": 3000, "poll_ms": 40, "pattern": "*.py"})
        self.assertIn("[修改] a.py", out)
        self.assertNotIn("b.txt", out)

    def test_ignored_dirs_and_sandbox_tmp_are_skipped(self):
        self._write("src/app.py", "v1")
        self._write(".git/state.txt", "v1")
        self._write("node_modules/x.js", "v1")
        self._write("__pycache__/m.pyc", "v1")
        self._write(".tlh-sandbox-abc/scratch.txt", "v1")

        def mutate():
            self._write(".git/state.txt", "v2")
            self._write("node_modules/x.js", "v2")
            self._write("__pycache__/m.pyc", "v2")
            self._write(".tlh-sandbox-abc/scratch.txt", "v2")

        self._later(0.06, mutate)
        self.assertIn("无变化", self._watch({"timeout_ms": 240, "poll_ms": 40}))
        self._later(0.1, lambda: self._write("src/app.py", "v2"))
        out = self._watch({"timeout_ms": 3000, "poll_ms": 40})
        self.assertIn("检测到 1 处变更", out)
        self.assertIn("[修改] src/app.py  (2 B → 2 B)", out)

    def test_single_file_path(self):
        self._write("note.txt", "one")
        self._later(0.1, lambda: self._write("note.txt", "one two"))
        out = self._watch({"path": "note.txt", "timeout_ms": 3000, "poll_ms": 40})
        self.assertIn("检测到 1 处变更", out)
        self.assertIn("[修改] note.txt", out)

    def test_should_stop_cancels_immediately_and_mid_wait(self):
        self._write("a.txt", "x")
        t0 = time.monotonic()
        out = self._watch({"timeout_ms": 5000, "poll_ms": 100}, should_stop=lambda: True)
        self.assertIsInstance(out, dict)
        self.assertFalse(out["ok"])
        self.assertIn("已取消", out["error"])
        self.assertLess(time.monotonic() - t0, 1.0)
        t0 = time.monotonic()
        out = self._watch({"timeout_ms": 5000, "poll_ms": 200},
                          should_stop=lambda: time.monotonic() - t0 > 0.12)
        self.assertIsInstance(out, dict)
        self.assertFalse(out["ok"])
        self.assertIn("已取消", out["error"])
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_missing_and_outside_paths(self):
        res = self._watch({"path": "nope", "timeout_ms": 0})
        self.assertFalse(res["ok"])
        self.assertIn("不存在", res["error"])
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        (outside / "o.txt").write_text("x", encoding="utf-8")
        res = self._watch({"path": "../outside", "timeout_ms": 0}, level="read")
        self.assertFalse(res["ok"])
        self.assertIn("越界", res["error"])
        out = self._watch({"path": "../outside", "timeout_ms": 0}, level="full")
        self.assertIn("无变化", out)

    def test_clamp_and_bad_values(self):
        clamp = tools_extras._clamp_int
        for value, expected in [(999999, 30000), (-1, 0), ("abc", 5000), (None, 5000),
                                ("120.7", 120), (float("inf"), 5000)]:
            self.assertEqual(clamp(value, 5000, 0, 30000), expected)
        self._write("a.txt", "x")
        self.assertIn("无变化", self._watch({"timeout_ms": 0, "poll_ms": "bad"}))

    def test_file_cap_limits_observation(self):
        for i in range(6):
            self._write(f"f{i}.txt", "x")
        with mock.patch.object(tools_extras, "WATCH_MAX_FILES", 3):
            self.assertIn("只观察前 3 个", self._watch({"timeout_ms": 0}))
            self._later(0.08, lambda: self._write("f5.txt", "changed"))
            out = self._watch({"timeout_ms": 220, "poll_ms": 40})
            self.assertIn("无变化", out)
            self.assertIn("只观察前 3 个", out)
            self._later(0.08, lambda: self._write("f1.txt", "changed"))
            out = self._watch({"timeout_ms": 3000, "poll_ms": 40})
            self.assertIn("[修改] f1.txt", out)


class TemplateToolTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir()

    def _call(self, args, level="write"):
        return tools_extras._tool_template(args, str(self.ws), level)

    def test_list_has_at_least_three_local_templates(self):
        out = self._call({"action": "list"})
        self.assertIsInstance(out, str)
        self.assertGreaterEqual(len(tools_extras.TEMPLATE_NAMES), 3)
        for name in ("python-cli", "python-lib", "static-web"):
            self.assertIn(name, tools_extras.TEMPLATE_NAMES)
            self.assertIn(name, out)
        self.assertIn("main.py", out)
        self.assertIn("pyproject.toml", out)
        self.assertIn("index.html", out)
        self.assertIn("不联网", out)
        self.assertEqual(self._call({}), out)   # 默认 action=list

    def test_template_definitions_are_fixed_relative_paths(self):
        for name in tools_extras.TEMPLATE_NAMES:
            plan = tools_extras._template_plan(name)
            self.assertTrue(plan)
            for rel, data in plan:
                self.assertFalse(rel.startswith("/"))
                self.assertNotIn("..", rel.split("/"))
                self.assertNotIn(":", rel)
                self.assertNotIn("\\", rel)
                text = data.decode("utf-8")
                self.assertNotIn("pip install", text)
                self.assertNotIn("http://", text)
                self.assertNotIn("https://", text)
                if rel.endswith(".py"):
                    compile(text, rel, "exec")

    def _assert_created(self, name, dest_rel, expected):
        out = self._call({"action": "create", "name": name, "dest": dest_rel})
        self.assertIsInstance(out, str, out)
        dest = self.ws / dest_rel
        for rel in expected:
            path = dest / rel
            self.assertTrue(path.is_file(), rel)
            self.assertIn(f"- {rel}  ({path.stat().st_size} B)", out)
        return dest, out

    def _run_generated_tests(self, dest):
        # CI 的 Windows 默认 stdout 编码是 cp1252：模板的问候语含中文，用 UTF-8 子进程环境避免误报。
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                              cwd=str(dest), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30, env=env)
        self.assertEqual(done.returncode, 0, done.stderr[-800:])

    def test_create_python_cli(self):
        dest, out = self._assert_created("python-cli", "demo-cli",
                                         ["main.py", "tests/test_main.py", "README.md", "requirements.txt"])
        self.assertIn("python-cli", out)
        main = (dest / "main.py").read_text(encoding="utf-8")
        self.assertIn("def greet", main)
        self.assertIn("argparse", main)
        self._run_generated_tests(dest)

    def test_create_python_lib(self):
        dest, _ = self._assert_created("python-lib", "libs/demo-lib",
                                       ["pyproject.toml", "pkg/__init__.py", "tests/test_pkg.py", "README.md"])
        self.assertIn("[project]", (dest / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("def add", (dest / "pkg/__init__.py").read_text(encoding="utf-8"))
        self._run_generated_tests(dest)

    def test_create_static_web(self):
        dest, _ = self._assert_created("static-web", "site",
                                       ["index.html", "style.css", "app.js", "README.md"])
        html = (dest / "index.html").read_text(encoding="utf-8")
        self.assertIn("style.css", html)
        self.assertIn("app.js", html)

    def test_refuses_nonempty_dest_without_writing(self):
        dest = self.ws / "occupied"
        dest.mkdir()
        keep = dest / "README.md"
        keep.write_text("keep me", encoding="utf-8")
        res = self._call({"action": "create", "name": "python-cli", "dest": "occupied"})
        self.assertIsInstance(res, dict)
        self.assertFalse(res["ok"])
        self.assertIn("非空", res["error"])
        self.assertEqual(keep.read_text(encoding="utf-8"), "keep me")
        self.assertEqual(sorted(p.name for p in dest.iterdir()), ["README.md"])
        # 目标是一个已存在的文件 → 同样拒绝
        (self.ws / "taken").write_text("x", encoding="utf-8")
        res = self._call({"action": "create", "name": "static-web", "dest": "taken"})
        self.assertFalse(res["ok"])
        self.assertEqual((self.ws / "taken").read_text(encoding="utf-8"), "x")
        # 已存在的空目录 → 允许
        (self.ws / "empty").mkdir()
        out = self._call({"action": "create", "name": "static-web", "dest": "empty"})
        self.assertIsInstance(out, str)
        self.assertTrue((self.ws / "empty" / "index.html").is_file())

    def test_unknown_template_and_missing_args(self):
        res = self._call({"action": "create", "name": "nope", "dest": "x"})
        self.assertFalse(res["ok"])
        self.assertIn("未知模板", res["error"])
        self.assertIn("python-cli", res["hint"])
        self.assertFalse(self._call({"action": "create", "name": "python-cli"})["ok"])
        self.assertFalse(self._call({"action": "create", "dest": "x"})["ok"])
        self.assertFalse(self._call({"action": "bogus"})["ok"])

    def test_dest_cannot_escape_workspace_even_at_full(self):
        outside = Path(self._tmp.name) / "outside"
        for level in ("write", "full"):
            res = self._call({"action": "create", "name": "python-cli", "dest": "../outside"}, level)
            self.assertIsInstance(res, dict)
            self.assertFalse(res["ok"])
            self.assertIn("越界", res["error"])
            self.assertFalse(outside.exists())
            res = self._call({"action": "create", "name": "python-cli",
                              "dest": str(outside / "abs")}, level)
            self.assertFalse(res["ok"])
            self.assertFalse(outside.exists())

    def test_invalid_template_internal_paths_are_rejected(self):
        bad = {"evil": {"desc": "bad", "files": {"../escape.txt": "x"}},
               "evil2": {"desc": "b", "files": {"/abs.txt": "x"}},
               "evil3": {"desc": "b", "files": {"a.txt": "1", "a.TXT": "2"}}}
        with mock.patch.dict(tools_extras._TEMPLATES, bad):
            res = self._call({"action": "create", "name": "evil", "dest": "evil-out"})
            self.assertFalse(res["ok"])
            self.assertIn("模板内部路径非法", res["error"])
            self.assertIn("非法", self._call({"action": "create", "name": "evil2", "dest": "o2"})["error"])
            self.assertIn("重复", self._call({"action": "create", "name": "evil3", "dest": "o3"})["error"])
        self.assertFalse((self.ws / "evil-out").exists())
        self.assertFalse((self.ws.parent / "escape.txt").exists())

    def test_rollback_on_write_failure(self):
        original = tools_extras._write_new_file

        def flaky(path, data):
            if path.name == "b.txt":
                raise OSError("disk full (simulated)")
            original(path, data)

        tpl = {"two": {"desc": "two", "files": {"a.txt": "A", "sub/b.txt": "B"}}}
        with mock.patch.dict(tools_extras._TEMPLATES, tpl), \
                mock.patch.object(tools_extras, "_write_new_file", side_effect=flaky):
            res = self._call({"action": "create", "name": "two", "dest": "rolled"})
        self.assertFalse(res["ok"])
        self.assertIn("回滚", res["error"])
        self.assertFalse((self.ws / "rolled").exists())


class NotifyToolTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir()
        self.data = Path(self._tmp.name) / "data"
        self.data.mkdir()
        patcher = mock.patch.object(panelpaths, "DATA_DIR", self.data)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = [1_700_000_000.0]
        patcher = mock.patch.object(notifications, "_now", side_effect=lambda: self.clock[0])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.system_calls = []
        self._real_system_notify = notifications.system_notify   # setUp 里会 patch 掉，保留真实现测命令拼装

        def fake_system(title, message):
            self.system_calls.append((title, message))
            return True

        patcher = mock.patch.object(notifications, "system_notify", side_effect=fake_system)
        patcher.start()
        self.addCleanup(patcher.stop)
        notifications.reset_rate_limit()
        self.addCleanup(notifications.reset_rate_limit)
        self.addCleanup(notifications.wait_system_threads, 3.0)

    def _notify(self, conv="conv-a", message="训练完成", title=None):
        args = {"message": message, "_conv": conv}
        if title is not None:
            args["title"] = title
        return tools_extras._tool_notify(args, str(self.ws), "read")

    def _queue(self):
        return json.loads((self.data / "notifications.json").read_text(encoding="utf-8"))

    def test_enqueue_and_pop_pending(self):
        out = self._notify("conv-a", "训练完成", "构建")
        self.assertIsInstance(out, str)
        self.assertIn("已加入应用内通知队列", out)
        self.assertIn("构建", out)
        data = self._queue()
        self.assertEqual(data["v"], 1)
        self.assertEqual(len(data["items"]), 1)
        item = data["items"][0]
        self.assertEqual(set(item), {"id", "conv", "title", "message", "at"})
        self.assertEqual(item["conv"], "conv-a")
        self.assertEqual(item["title"], "构建")
        self.assertEqual(item["message"], "训练完成")
        self.assertEqual(item["at"], int(self.clock[0]))
        self.assertTrue(item["id"].startswith("nt-"))
        self.assertEqual(self.system_calls, [("构建", "训练完成")])   # 系统通知同步被调用（非阻塞在内部）
        self.assertEqual(notifications.pending("conv-a"), [item])
        self.assertEqual(notifications.pop_pending("conv-a"), [item])
        self.assertEqual(notifications.pop_pending("conv-a"), [])
        self.assertEqual(self._queue()["items"], [])
        self.assertEqual(notifications.pop_pending(""), [])

    def test_default_title_and_conv_isolation(self):
        self._notify("conv-a", "第一条")
        self._notify("conv-b", "第二条", "别的会话")   # 别的会话不受 conv-a 的 10 秒限频影响
        items = self._queue()["items"]
        self.assertEqual([i["conv"] for i in items], ["conv-a", "conv-b"])
        self.assertEqual(items[0]["title"], "TL Harness")
        self.assertEqual([i["message"] for i in notifications.pop_pending("conv-a")], ["第一条"])
        self.assertEqual(len(notifications.pending("conv-b")), 1)
        self.assertEqual(len(notifications.pop_pending("conv-b")), 1)
        self.assertEqual(self._queue()["items"], [])

    def test_pop_pending_limit_keeps_rest(self):
        for i in range(3):
            notifications.enqueue("conv-c", None, f"m{i}", at=100 + i)
        got = notifications.pop_pending("conv-c", limit=2)
        self.assertEqual([g["message"] for g in got], ["m0", "m1"])
        self.assertEqual(notifications.pop_pending("conv-c", limit=0), [])
        self.assertEqual([g["message"] for g in notifications.pending("conv-c")], ["m2"])
        self.assertEqual([g["message"] for g in notifications.pop_pending("conv-c")], ["m2"])

    def test_requires_conv(self):
        res = tools_extras._tool_notify({"message": "hi"}, str(self.ws), "read")
        self.assertIsInstance(res, dict)
        self.assertFalse(res["ok"])
        self.assertIn("_conv", res["error"])
        res = tools_extras._tool_notify({"message": "hi", "_conv": "   "}, str(self.ws), "read")
        self.assertFalse(res["ok"])
        self.assertFalse((self.data / "notifications.json").exists())
        notifications.wait_system_threads(2.0)
        self.assertEqual(self.system_calls, [])

    def test_message_and_title_validation(self):
        cases = [
            ({"message": ""}, "不能为空"),
            ({"message": "   "}, "不能为空"),
            ({"message": None}, "必须是字符串"),
            ({"message": 123}, "必须是字符串"),
            ({"message": "x" * 501}, "太长"),
            ({"message": "ok", "title": "t" * 81}, "太长"),
            ({"message": "ok", "title": 5}, "必须是字符串"),
        ]
        for extra, needle in cases:
            res = tools_extras._tool_notify({"_conv": "conv-v", **extra}, str(self.ws), "read")
            self.assertIsInstance(res, dict, (extra, res))
            self.assertFalse(res["ok"])
            self.assertIn(needle, res["error"])
            self.assertTrue(res.get("hint"))
        self.assertFalse((self.data / "notifications.json").exists())
        ok = tools_extras._tool_notify(
            {"_conv": "conv-v", "message": "x" * 500, "title": "t" * 80}, str(self.ws), "read")
        self.assertIsInstance(ok, str)
        self.clock[0] += 11
        self.assertIsInstance(
            tools_extras._tool_notify({"_conv": "conv-v", "message": "ok"}, str(self.ws), "read"), str)
        items = self._queue()["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(len(items[0]["message"]), 500)
        self.assertEqual(len(items[0]["title"]), 80)
        self.assertEqual(items[1]["title"], "TL Harness")

    def test_rate_limit_min_gap_and_per_minute(self):
        self.assertIsInstance(self._notify("conv-r", "m0"), str)
        self.clock[0] += 3
        self.assertAlmostEqual(notifications.rate_limit_remaining("conv-r"), 7.0, places=1)
        blocked = self._notify("conv-r", "m1")
        self.assertIsInstance(blocked, dict)
        self.assertFalse(blocked["ok"])
        self.assertIn("频繁", blocked["error"])
        self.assertIn("还需等 7.0 秒", blocked["error"])
        self.assertTrue(blocked.get("hint"))
        self.assertEqual(len(self._queue()["items"]), 1)
        for i in range(3):
            self.clock[0] += 11
            self.assertIsInstance(self._notify("conv-r", f"m{i + 1}"), str)
        self.assertEqual(len(self._queue()["items"]), 4)
        self.clock[0] += 11
        blocked = self._notify("conv-r", "m5")
        self.assertFalse(blocked["ok"])
        self.assertIn("频繁", blocked["error"])
        self.assertIn("还需等 13.0 秒", blocked["error"])
        self.assertEqual(len(self._queue()["items"]), 4)
        self.clock[0] += 16.1
        self.assertIsInstance(self._notify("conv-r", "m6"), str)
        self.assertEqual(len(self._queue()["items"]), 5)

    def test_queue_caps_at_50_per_conv_and_keeps_others(self):
        notifications.enqueue("other", None, "keep", at=1)
        for i in range(55):
            notifications.enqueue("conv-cap", None, f"m{i}", at=100 + i)
        pending = notifications.pending("conv-cap")
        self.assertEqual(len(pending), 50)
        self.assertEqual([p["message"] for p in pending], [f"m{i}" for i in range(5, 55)])
        self.assertEqual([p["message"] for p in notifications.pending("other")], ["keep"])
        self.assertEqual(len(notifications.pop_pending("conv-cap")), 50)
        self.assertEqual(len(notifications.pop_pending("other")), 1)

    def test_corrupt_queue_file_and_idle_poll(self):
        self.assertEqual(notifications.pop_pending("conv-idle"), [])   # 空闲轮询不建文件、不写盘
        self.assertFalse((self.data / "notifications.json").exists())
        (self.data / "notifications.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(notifications.pop_pending("conv-a"), [])   # 坏文件不抛、只读不写
        self.assertIsInstance(self._notify("conv-a", "恢复后"), str)
        self.assertEqual([g["message"] for g in notifications.pop_pending("conv-a")], ["恢复后"])
        self.assertEqual(self._queue(), {"v": 1, "items": []})

    def test_system_notify_runs_in_daemon_thread_without_blocking(self):
        started = threading.Event()
        release = threading.Event()
        seen = {}

        def slow_dispatch(title, message, timeout=None):
            seen.update(title=title, message=message, daemon=threading.current_thread().daemon)
            started.set()
            release.wait(3)
            return True

        with mock.patch.object(notifications, "_dispatch_system_notify", side_effect=slow_dispatch):
            t0 = time.monotonic()
            scheduled = self._real_system_notify("标题", "长任务完成")
            self.assertTrue(scheduled)
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertTrue(started.wait(2.0), "系统通知线程没有启动")
            self.assertFalse(release.is_set())
            release.set()
            notifications.wait_system_threads(3.0)
        self.assertEqual(seen["title"], "标题")
        self.assertEqual(seen["message"], "长任务完成")
        self.assertTrue(seen["daemon"])

    def test_system_notify_failure_does_not_affect_queue(self):
        def boom(title, message):
            raise RuntimeError("no desktop session")

        with mock.patch.object(notifications, "system_notify", side_effect=boom):
            out = self._notify("conv-fail", "仍然入队")
        self.assertIsInstance(out, str)
        self.assertIn("已加入应用内通知队列", out)
        self.assertEqual([g["message"] for g in notifications.pop_pending("conv-fail")], ["仍然入队"])
        # 真实 system_notify 连线程都起不来时也只返回 False、不抛
        with mock.patch.object(notifications, "spawn_system_notify", side_effect=RuntimeError("no threads")):
            self.assertFalse(self._real_system_notify("标题", "正文"))

    def test_enqueue_failure_releases_rate_and_skips_system_notify(self):
        with mock.patch.object(notifications, "enqueue", side_effect=OSError("disk full")):
            res = self._notify("conv-disk", "写不进去")
        self.assertIsInstance(res, dict)
        self.assertFalse(res["ok"])
        self.assertIn("写入通知队列失败", res["error"])
        self.assertEqual(notifications.rate_limit_remaining("conv-disk"), 0.0)
        notifications.wait_system_threads(2.0)
        self.assertEqual(self.system_calls, [])
        self.assertIsInstance(self._notify("conv-disk", "恢复"), str)

    def test_dispatch_system_notify_windows_uses_env_and_encoded_script(self):
        done = subprocess.CompletedProcess(["powershell.exe"], 0)
        with mock.patch.object(notifications.sys, "platform", "win32"), \
                mock.patch.object(notifications.shutil, "which", return_value="powershell.exe"), \
                mock.patch.object(notifications.subprocess, "run", return_value=done) as run:
            self.assertTrue(notifications._dispatch_system_notify("标题", "正文"))
        argv, kwargs = run.call_args[0][0], run.call_args[1]
        self.assertEqual(argv[0], "powershell.exe")
        self.assertIn("-EncodedCommand", argv)
        self.assertEqual(kwargs["timeout"], notifications.SYSTEM_TIMEOUT)
        self.assertEqual(kwargs["env"]["TLH_NOTIFY_TITLE"], "标题")
        self.assertEqual(kwargs["env"]["TLH_NOTIFY_MESSAGE"], "正文")
        script = base64.b64decode(argv[argv.index("-EncodedCommand") + 1]).decode("utf-16-le")
        self.assertIn("NotifyIcon", script)
        self.assertIn("ShowBalloonTip", script)
        self.assertNotIn("正文", script)   # 文本走环境变量，不进脚本，避免注入

    def test_dispatch_system_notify_failures_are_swallowed(self):
        boom = [subprocess.TimeoutExpired(["powershell"], 5), OSError("no such file"),
                RuntimeError("boom")]
        for exc in boom:
            with mock.patch.object(notifications.sys, "platform", "win32"), \
                    mock.patch.object(notifications.shutil, "which", return_value="powershell.exe"), \
                    mock.patch.object(notifications.subprocess, "run", side_effect=exc):
                self.assertFalse(notifications._dispatch_system_notify("标题", "正文"))
        nonzero = subprocess.CompletedProcess(["powershell.exe"], 1)
        with mock.patch.object(notifications.sys, "platform", "win32"), \
                mock.patch.object(notifications.shutil, "which", return_value="powershell.exe"), \
                mock.patch.object(notifications.subprocess, "run", return_value=nonzero):
            self.assertFalse(notifications._dispatch_system_notify("标题", "正文"))
        with mock.patch.object(notifications, "_dispatch_system_notify") as dispatch:
            self.assertFalse(self._real_system_notify("标题", "   "))
        dispatch.assert_not_called()

    def test_dispatch_system_notify_linux_command_and_missing_binary(self):
        done = subprocess.CompletedProcess(["notify-send"], 0)
        with mock.patch.object(notifications.sys, "platform", "linux"), \
                mock.patch.object(notifications.shutil, "which", return_value="/usr/bin/notify-send"), \
                mock.patch.object(notifications.subprocess, "run", return_value=done) as run:
            self.assertTrue(notifications._dispatch_system_notify("T", "M"))
        argv = run.call_args[0][0]
        self.assertEqual(argv[0], "/usr/bin/notify-send")
        self.assertIn("--", argv)
        self.assertEqual(argv[-2:], ["T", "M"])
        with mock.patch.object(notifications.sys, "platform", "linux"), \
                mock.patch.object(notifications.shutil, "which", return_value=None), \
                mock.patch.object(notifications.subprocess, "run") as run:
            self.assertFalse(notifications._dispatch_system_notify("T", "M"))
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
