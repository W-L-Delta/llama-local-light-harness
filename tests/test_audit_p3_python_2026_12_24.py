# -*- coding: utf-8 -*-
"""审计 P3 Python 小项回归（2026-12-24）：P3-2/3/4/5/6/9。

* P3-2：后台命令/ Linux 沙箱在 wait 回收 PID 之前终止进程组（mock 验证 killpg 在 wait 前）；
  `_kill_process_tree` 对已回收进程不再 killpg；Linux waitid(WNOWAIT) 真实子进程验证。
* P3-3：`/api/reveal` 越界文件无论是否存在都只回 403；合法路径行为不变。
* P3-4：`agent/loop.py` 不再重复定义 TRIM_KEEP（只从 loop_messages 导入）。
* P3-5：`core/fetch.py` 的 web_fetch 不再有未使用的 direct_ok 局部变量（准入仍看 direct_seen）。
* P3-6：panel/tests/shell/scripts 的 Python 源码编译无 invalid escape sequence 警告。
* P3-9：attachments.read() 在 path_for 与 read_bytes 之间被 cleanup 删除时返回 None，API 回 404。
"""

import ast
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import attachments, loop as agent_loop, loop_messages  # noqa: E402
from api import get_routes, post_sys_files  # noqa: E402
from core import background_jobs, panelpaths  # noqa: E402
from core import platform as core_platform  # noqa: E402
from core.sandbox import linux as linux_sandbox  # noqa: E402
from core.sandbox.contract import RunSpec  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
RESULT_LINE = b'{"ok": true, "output": "ok"}\n'
SIGKILL = getattr(signal, "SIGKILL", 9)  # Windows 无 SIGKILL；模拟 POSIX 分支时统一用这个值


class BackgroundKillOrderTest(unittest.TestCase):
    """P3-2（background_jobs）：POSIX 正常退出/取消/超时都在 wait 之前 killpg。"""

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="tlh-p3-bg-"))
        self.addCleanup(lambda: shutil.rmtree(self.ws, ignore_errors=True))
        self.log_dir = self.ws / ".tlh-sandbox-bg-bg_auditp3"
        self.log_dir.mkdir(parents=True)
        self.flag = self.log_dir / background_jobs.CANCEL_FILE_NAME
        self.pid = 7654321

    @staticmethod
    def _close_fd(fd):
        try:
            os.close(fd)
        except OSError:
            pass

    def _run(self, events, *, is_win=False, cancel_after_spawn=False,
             wait_state=True, wait_result=0, timeout=10.0):
        flag = self.flag
        pid = self.pid
        read_r, read_w = os.pipe()
        os.close(read_w)
        self.addCleanup(lambda: self._close_fd(read_r))
        stdout_stub = SimpleNamespace(fileno=lambda: read_r, close=lambda: None)

        class FakeProc:
            def __init__(self, *a, **kw):
                self.pid = pid
                self.returncode = None
                self.stdout = stdout_stub
                events.append(("popen",))
                if cancel_after_spawn:
                    flag.write_text("1", encoding="ascii")

            def wait(self, timeout=None):
                events.append(("wait", timeout))
                self.returncode = wait_result
                return wait_result

            def kill(self):
                events.append(("kill",))

        def fake_killpg(p, sig):
            events.append(("killpg", p, sig))

        def fake_wait_exited(p, limit):
            events.append(("wait_exited", p.pid, limit))
            return wait_state

        class FakeThread:
            """pump 线程替身：start() 里同步跑 target（读已关闭写端的空管道，立即 EOF）。"""

            def __init__(self, target=None, *a, **kw):
                self.target = target

            def start(self):
                if self.target is not None:
                    self.target()

            def join(self, timeout=None):
                events.append(("join", timeout))

        patches = [
            mock.patch.object(core_platform, "IS_WIN", is_win),
            mock.patch.object(background_jobs.subprocess, "Popen", side_effect=FakeProc),
            mock.patch.object(background_jobs.threading, "Thread", FakeThread),
            mock.patch.object(background_jobs.os, "killpg", side_effect=fake_killpg, create=True),
            mock.patch.object(background_jobs.signal, "SIGKILL", SIGKILL, create=True),
            mock.patch.object(linux_sandbox, "wait_exited_unreaped",
                              side_effect=fake_wait_exited),
        ]
        for p in patches:
            p.start()
        try:
            return background_jobs.tool_run_command_bg(
                {"command": "echo hi", "_log_file": ".tlh-sandbox-bg-bg_auditp3/output.log",
                 "_timeout": timeout},
                str(self.ws), "full")
        finally:
            for p in reversed(patches):
                p.stop()

    def test_posix_normal_exit_kills_group_before_reaping(self):
        events = []
        r = self._run(events)
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r.get("exit_code"), 0, r)
        self.assertTrue(any(e[0] == "wait_exited" and e[1] == self.pid for e in events), events)
        self.assertIn(("killpg", self.pid, SIGKILL), events)
        kill_at = events.index(("killpg", self.pid, SIGKILL))
        wait_at = next(i for i, e in enumerate(events) if e[0] == "wait")
        wait_exited_at = next(i for i, e in enumerate(events) if e[0] == "wait_exited")
        self.assertLess(wait_exited_at, kill_at, events)
        self.assertLess(kill_at, wait_at, f"killpg 必须在 wait 回收前：{events}")
        waits = [e for e in events if e[0] == "wait"]
        self.assertEqual(len(waits), 1, f"回收后不能再次 wait/kill：{events}")

    def test_posix_cancel_kills_group_before_reaping(self):
        events = []
        r = self._run(events, cancel_after_spawn=True)
        self.assertTrue(r.get("cancelled"), r)
        kills = [i for i, e in enumerate(events) if e[0] == "killpg"]
        waits = [i for i, e in enumerate(events) if e[0] == "wait"]
        self.assertEqual(len(kills), 1, events)
        self.assertEqual(len(waits), 1, events)
        self.assertLess(kills[0], waits[0], f"取消路径必须先 killpg 再 wait：{events}")

    def test_posix_timeout_kills_group_before_reaping(self):
        events = []
        r = self._run(events, wait_state=False, timeout=0.001)
        self.assertTrue(r.get("timed_out"), r)
        kills = [i for i, e in enumerate(events) if e[0] == "killpg"]
        waits = [i for i, e in enumerate(events) if e[0] == "wait"]
        self.assertEqual(len(kills), 1, events)
        self.assertEqual(len(waits), 1, events)
        self.assertLess(kills[0], waits[0], f"超时路径必须先 killpg 再 wait：{events}")

    def test_posix_already_reaped_elsewhere_does_not_killpg(self):
        events = []
        r = self._run(events, wait_state=None)
        self.assertTrue(r.get("ok"), r)
        self.assertNotIn("killpg", [e[0] for e in events], events)
        self.assertEqual(len([e for e in events if e[0] == "wait"]), 1, events)

    def test_windows_path_keeps_plain_wait_without_killpg(self):
        events = []
        r = self._run(events, is_win=True)
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r.get("exit_code"), 0, r)
        self.assertNotIn("killpg", [e[0] for e in events], events)
        self.assertNotIn("wait_exited", [e[0] for e in events], events)
        self.assertEqual(len([e for e in events if e[0] == "wait"]), 1, events)


class BackgroundLinuxGrandchildRealTest(unittest.TestCase):
    """P3-2：真实 Linux 上 shell 正常退出后，残留孙进程仍会被收尾（行为不回退）。"""

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux 进程组语义（真实 killpg）")
    def test_normal_exit_cleans_up_leftover_grandchild(self):
        ws = Path(tempfile.mkdtemp(prefix="tlh-p3-bg-real-"))
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        (ws / "child.py").write_text(
            "import time\nfrom pathlib import Path\n"
            "while True:\n"
            "    Path('hb.txt').write_text(str(time.time()), encoding='utf-8')\n"
            "    time.sleep(0.05)\n", encoding="utf-8")
        (ws / "parent.py").write_text(
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, 'child.py'])\n"
            "time.sleep(0.4)\n"
            "print('parent-done', flush=True)\n", encoding="utf-8")
        cmd = f"{shlex.quote(sys.executable)} {shlex.quote('parent.py')}"
        started = time.time()
        r = background_jobs.tool_run_command_bg(
            {"command": cmd, "_log_file": ".tlh-sandbox-bg-bg_realtest/output.log",
             "_timeout": 15.0},
            str(ws), "full")
        elapsed = time.time() - started
        self.assertTrue(r.get("ok"), r)
        # 旧实现先 wait 再 pump.join(5s)：孙进程握着 stdout 会把返回拖到 5s 之后；
        # 现在退出后立刻 killpg，pump 马上 EOF。
        self.assertLess(elapsed, 4.5, f"残留孙进程拖住了收尾（{elapsed:.1f}s）")
        heartbeat = ws / "hb.txt"
        self.assertTrue(heartbeat.exists(), "孙进程没有写出心跳")
        frozen = heartbeat.read_bytes()
        time.sleep(0.5)
        self.assertEqual(heartbeat.read_bytes(), frozen,
                         "shell 正常退出后残留孙进程仍在写心跳（进程组未被收尾）")


class BackgroundKillTreeGuardTest(unittest.TestCase):
    """P3-2：已回收（returncode 非 None）的 proc 不再按 pid killpg。"""

    def test_already_reaped_proc_is_not_killpg_again(self):
        proc = SimpleNamespace(pid=12345, returncode=0, kill=mock.Mock())
        with mock.patch.object(core_platform, "IS_WIN", False), \
             mock.patch.object(background_jobs.os, "killpg", create=True) as killpg, \
             mock.patch.object(background_jobs.signal, "SIGKILL", SIGKILL, create=True):
            background_jobs._kill_process_tree(proc)
        killpg.assert_not_called()
        proc.kill.assert_not_called()

    def test_unreaped_proc_still_killpg(self):
        proc = SimpleNamespace(pid=12345, returncode=None, kill=mock.Mock())
        with mock.patch.object(core_platform, "IS_WIN", False), \
             mock.patch.object(background_jobs.os, "killpg", create=True) as killpg, \
             mock.patch.object(background_jobs.signal, "SIGKILL", SIGKILL, create=True):
            background_jobs._kill_process_tree(proc)
        killpg.assert_called_once_with(12345, SIGKILL)


class LinuxWaitIdRealTest(unittest.TestCase):
    """P3-2：真实子进程验证 wait_exited_unreaped 不回收、wait_code 才回收。"""

    @unittest.skipUnless(sys.platform.startswith("linux") and hasattr(os, "waitid"),
                         "需要 POSIX waitid（Linux）")
    def test_exit_is_observed_before_reap(self):
        proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
        self.addCleanup(self._reap_cleanup, proc)
        self.assertTrue(linux_sandbox.wait_exited_unreaped(proc, 10.0))
        self.assertIsNone(proc.returncode, "waitid(WNOWAIT) 不应提前回收子进程")
        self.assertEqual(linux_sandbox.wait_code(proc), 0)
        self.assertEqual(proc.returncode, 0)

    @unittest.skipUnless(sys.platform.startswith("linux") and hasattr(os, "waitid"),
                         "需要 POSIX waitid（Linux）")
    def test_timeout_returns_false_then_group_kill_reaps(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                start_new_session=True)
        self.addCleanup(self._reap_cleanup, proc)
        self.assertFalse(linux_sandbox.wait_exited_unreaped(proc, 0.05))
        self.assertIsNone(proc.returncode)
        os.killpg(proc.pid, signal.SIGKILL)
        self.assertNotEqual(linux_sandbox.wait_code(proc), 0)

    @staticmethod
    def _reap_cleanup(proc):
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass


class LinuxSandboxKillOrderTest(unittest.TestCase):
    """P3-2（sandbox/linux.py）：run() 先观察退出→killpg→wait 回收，不再用 communicate 提前回收。"""

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="tlh-p3-lin-"))
        self.addCleanup(lambda: shutil.rmtree(self.ws, ignore_errors=True))

    def _run(self, *, wait_state=True, result=RESULT_LINE, exit_code=0, timeout=5):
        events = []
        kwargs_seen = {}
        requests = []

        class FakePopen:
            def __init__(self, argv, **kw):
                self.pid = 998877
                self.returncode = None
                events.append(("popen", tuple(argv)))
                kwargs_seen.update(kw)
                requests.append(kw["stdin"].read())
                out = kw["stdout"]
                out.write(result)
                out.flush()

            def wait(self, timeout=None):
                events.append(("wait", timeout))
                self.returncode = exit_code
                return exit_code

            def kill(self):
                events.append(("kill",))
                self.returncode = -9

        def fake_kill_group(proc):
            events.append(("kill_group", proc.pid))

        def fake_wait_exited(proc, limit):
            events.append(("wait_exited", proc.pid, limit))
            return wait_state

        spec = RunSpec(tool="read_file", args={"path": "x"}, workspace=str(self.ws),
                       permission="read", sandbox_level="L1", timeout=timeout)
        with mock.patch.object(linux_sandbox.subprocess, "Popen", side_effect=FakePopen), \
             mock.patch.object(linux_sandbox, "_kill_group", side_effect=fake_kill_group), \
             mock.patch.object(linux_sandbox, "wait_exited_unreaped",
                               side_effect=fake_wait_exited):
            try:
                got = linux_sandbox.LinuxBackend().run(spec)
            except Exception as exc:  # noqa: BLE001 - 超时用例要检查异常
                got = exc
        return got, events, kwargs_seen, requests

    def test_normal_exit_kills_group_before_wait_and_uses_files_not_pipes(self):
        got, events, kw, requests = self._run()
        self.assertEqual(got, {"ok": True, "output": "ok"})
        kinds = [e[0] for e in events]
        self.assertEqual(kinds, ["popen", "wait_exited", "kill_group", "wait"], events)
        self.assertIs(kw.get("start_new_session"), True)
        self.assertIsNotNone(kw.get("stdin"))
        self.assertIsNotNone(kw.get("stdout"))
        self.assertIsNotNone(kw.get("stderr"))
        self.assertNotIn(subprocess.PIPE, (kw.get("stdin"), kw.get("stdout"), kw.get("stderr")))
        self.assertEqual(len(requests), 1, requests)
        self.assertIn(b'"name": "read_file"', requests[0])

    def test_timeout_kills_group_before_wait(self):
        got, events, _, _ = self._run(wait_state=False, timeout=5)
        self.assertIsInstance(got, linux_sandbox.SandboxError)
        self.assertIn("沙箱执行超时（5s）", str(got))
        self.assertEqual([e[0] for e in events],
                         ["popen", "wait_exited", "kill_group", "wait"], events)

    def test_worker_reaped_elsewhere_skips_kill_group(self):
        got, events, _, _ = self._run(wait_state=None)
        self.assertEqual(got, {"ok": True, "output": "ok"})
        self.assertEqual([e[0] for e in events], ["popen", "wait_exited", "wait"], events)


class _RevealHttp:
    def __init__(self):
        self.error = None
        self.ok = None
        self.sent = None

    def _error(self, msg, code):
        self.error = (msg, code)
        return code, {"error": msg}

    def _json(self, obj):
        self.ok = obj
        return 200, obj

    def _send(self, code, data, ctype, cache=None):
        self.sent = (code, data, ctype, cache)
        return self.sent


class RevealBoundaryOrderTest(unittest.TestCase):
    """P3-3：越界目标先做边界校验（403），不因文件是否存在而回 404。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tlh-p3-reveal-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.outside = self.tmp / "outside"
        self.ws.mkdir()
        self.outside.mkdir()
        self.inside_file = self.ws / "inside.txt"
        self.inside_file.write_text("in", encoding="utf-8")
        self.outside_file = self.outside / "secret.txt"
        self.outside_file.write_text("secret", encoding="utf-8")
        self.popen_calls = []
        self.A = SimpleNamespace(
            Path=Path,
            IS_WIN=True,
            tools_state=lambda: {"workspace": str(self.ws)},
            load_index=lambda: {},
            subprocess=SimpleNamespace(Popen=lambda *a, **kw: self.popen_calls.append(a)),
            log=lambda msg: None,
        )

    def _reveal(self, payload):
        h = _RevealHttp()
        got = post_sys_files.post_2_reveal(h, "/api/reveal", payload, self.A)
        return got, h

    def test_outside_existing_and_missing_are_indistinguishable_403(self):
        existing, h1 = self._reveal({"path": str(self.outside_file)})
        missing, h2 = self._reveal({"path": str(self.outside / "does-not-exist.txt")})
        self.assertEqual(existing[0], 403, existing)
        self.assertEqual(missing[0], 403, missing)
        self.assertEqual(existing[1].get("error"), missing[1].get("error"))
        self.assertIn("工作区", existing[1].get("error", ""))
        self.assertEqual(self.popen_calls, [])

    def test_outside_via_unconfigured_workspace_param_is_403_for_both(self):
        for raw in (self.outside_file, self.outside / "missing.txt"):
            got, _ = self._reveal({"path": str(raw), "workspace": str(self.outside)})
            self.assertEqual(got[0], 403, raw)
        self.assertEqual(self.popen_calls, [])

    def test_unknown_conv_is_404_before_file_existence(self):
        got, _ = self._reveal({"path": str(self.ws / "missing.txt"), "conv": "nope"})
        self.assertEqual(got[0], 404, got)
        self.assertIn("会话不存在", got[1].get("error", ""))

    def test_inside_existing_still_200_and_inside_missing_still_404(self):
        got, h = self._reveal({"path": str(self.inside_file)})
        self.assertEqual(got[0], 200, got)
        self.assertEqual(h.ok.get("path"), str(self.inside_file))
        self.assertEqual(len(self.popen_calls), 1)
        missing, _ = self._reveal({"path": str(self.ws / "missing.txt")})
        self.assertEqual(missing[0], 404, missing)
        self.assertIn("文件不存在", missing[1].get("error", ""))


class LoopTrimKeepTest(unittest.TestCase):
    """P3-4：TRIM_KEEP 只在 loop_messages 定义，loop.py 只导入一次、无本地重复赋值。"""

    def test_trim_keep_is_imported_once_and_not_redefined(self):
        source = (ROOT / "panel" / "agent" / "loop.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        assigned = [
            n for n in tree.body
            if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "TRIM_KEEP" for t in n.targets)
        ]
        self.assertEqual(assigned, [], "loop.py 不应再本地定义 TRIM_KEEP")
        imports = [
            n for n in tree.body
            if isinstance(n, ast.ImportFrom) and n.module == "agent.loop_messages"
        ]
        names = [a.name for n in imports for a in n.names]
        self.assertEqual(names.count("TRIM_KEEP"), 1, names)
        self.assertEqual(agent_loop.TRIM_KEEP, 400)
        self.assertEqual(loop_messages.TRIM_KEEP, 400)


class FetchDeadVariableTest(unittest.TestCase):
    """P3-5：web_fetch 里不再有未使用的 direct_ok 局部变量；准入仍绑定 direct_seen。"""

    def test_no_direct_ok_name_in_web_fetch(self):
        source = (ROOT / "panel" / "core" / "fetch.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        fn = next(n for n in tree.body
                  if isinstance(n, ast.FunctionDef) and n.name == "web_fetch")
        names = [n.id for n in ast.walk(fn) if isinstance(n, ast.Name)]
        self.assertNotIn("direct_ok", names, "direct_ok 是死变量，不应再赋值/读取")
        self.assertIn("direct_seen", names)
        self.assertIn("direct_ok=direct_seen", source,
                      "浏览器渲染兜底准入仍必须用 direct_seen")


class InvalidEscapeWarningTest(unittest.TestCase):
    """P3-6：源码编译不产生 invalid escape sequence 警告（win.py docstring 改 raw）。"""

    def test_python_sources_compile_without_invalid_escape_warnings(self):
        offenders = []
        for folder in ("panel", "tests", "shell", "scripts"):
            base = ROOT / folder
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*.py")):
                if "__pycache__" in path.parts:
                    continue
                rel = path.relative_to(ROOT).as_posix()
                src = path.read_text(encoding="utf-8-sig")
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    try:
                        compile(src, str(path), "exec")
                    except SyntaxError as exc:
                        offenders.append(f"{rel}: SyntaxError: {exc}")
                        continue
                for w in caught:
                    if "invalid escape sequence" in str(w.message):
                        offenders.append(f"{rel}:{w.lineno}: {w.message}")
        self.assertEqual(offenders, [], "存在无效转义警告：\n  " + "\n  ".join(offenders))

    def test_win_module_docstring_is_raw_and_keeps_alias_path(self):
        src = (ROOT / "panel" / "core" / "sandbox" / "win.py").read_text(encoding="utf-8")
        lines = src.splitlines()
        self.assertTrue(lines[1].lstrip().startswith('r"""'),
                        f"win.py 模块 docstring 应为 raw：{lines[1]!r}")
        self.assertIn(r"C:\TLH-Sandbox", src)
        self.assertTrue(lines[0].startswith("# -*- coding: utf-8 -*-"))


class AttachmentReadRaceTest(unittest.TestCase):
    """P3-9：attachments.read() 捕获 OSError 返回 None，GET /api/agent/attachment 回 404 而非 500。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tlh-p3-attach-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        patcher = mock.patch.object(panelpaths, "DATA_DIR", self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cleanup_between_path_for_and_read_bytes_returns_none(self):
        stored = attachments.save_bytes("x.png", PNG)
        target = attachments.path_for(stored.id)
        self.assertIsNotNone(target)
        real_path_for = attachments.path_for

        def path_for_then_cleanup(ident):
            got = real_path_for(ident)
            if got is not None and got.exists():
                got.unlink()  # 模拟 cleanup() 恰好在 path_for 与 read_bytes 之间删除文件
            return got

        with mock.patch.object(attachments, "path_for", side_effect=path_for_then_cleanup):
            self.assertIsNone(attachments.read(stored.id))
            self.assertIsNone(attachments.data_url(stored.id))
        self.assertFalse(target.exists())

    def test_permission_error_and_path_for_oserror_return_none(self):
        stored = attachments.save_bytes("x.png", PNG)

        class _Denied:
            def read_bytes(self):
                raise PermissionError("denied")

        with mock.patch.object(attachments, "path_for", return_value=_Denied()):
            self.assertIsNone(attachments.read(stored.id))
        with mock.patch.object(attachments, "path_for", side_effect=PermissionError("denied")):
            self.assertIsNone(attachments.read(stored.id))
            self.assertIsNone(attachments.data_url(stored.id))

    def test_attachment_route_404_on_read_race_and_200_normal(self):
        stored = attachments.save_bytes("x.png", PNG)
        real_path_for = attachments.path_for

        def path_for_then_cleanup(ident):
            got = real_path_for(ident)
            if got is not None and got.exists():
                got.unlink()
            return got

        raced = _RevealHttp()
        with mock.patch.object(attachments, "path_for", side_effect=path_for_then_cleanup):
            got = get_routes.get_agent_attachment(
                raced, "/api/agent/attachment", {"id": [stored.id]}, None)
        self.assertEqual(got[0], 404, got)
        self.assertIn("附件不存在或已过期", raced.error[0])
        self.assertIsNone(raced.sent)

        stored2 = attachments.save_bytes("y.png", PNG)
        ok = _RevealHttp()
        got2 = get_routes.get_agent_attachment(
            ok, "/api/agent/attachment", {"id": [stored2.id]}, None)
        self.assertEqual(got2[0], 200, got2)
        self.assertEqual(got2[1], PNG)
        self.assertEqual(got2[2], "image/png")
        self.assertEqual(got2[3], "private, max-age=3600")


if __name__ == "__main__":
    unittest.main()
