# -*- coding: utf-8 -*-
"""panel.log 轮转（审计 P2-9）与日志路径隔离（B-19）。

B-19：
- `LLAMA_PANEL_LOG` 可覆盖日志文件（测试/多实例不污染仓库 `panel/panel.log`）；
- 所有 spawn `panel/app.py` 的测试必须设置该变量（静态守卫）；
- 未设置时保持原行为：`<panel>/panel.log`。
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import panelpaths  # noqa: E402


class LogRotateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel-log-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.log_file = self.tmp / "panel.log"
        patches = [
            mock.patch.object(panelpaths, "LOG_FILE", self.log_file),
            mock.patch("builtins.print"),          # log() 会同时 print，测试里别刷屏
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_rotates_instead_of_deleting(self):
        filler = "x" * 1024
        self.log_file.write_text(filler * 2100, encoding="utf-8")   # > 2MB
        panelpaths.log("hello")
        backup = self.tmp / "panel.log.1"
        self.assertTrue(backup.exists(), "超限要改名保留，不能 unlink")
        self.assertEqual(backup.stat().st_size, 2100 * 1024)
        self.assertIn("hello", self.log_file.read_text(encoding="utf-8"))

    def test_small_log_not_rotated(self):
        self.log_file.write_text("old\n", encoding="utf-8")
        panelpaths.log("new line")
        self.assertFalse((self.tmp / "panel.log.1").exists())
        self.assertIn("new line", self.log_file.read_text(encoding="utf-8"))

    def test_log_creates_missing_parent_dir(self):
        nested = self.tmp / "logs" / "sub" / "panel.log"
        with mock.patch.object(panelpaths, "LOG_FILE", nested):
            panelpaths.log("nested")
        self.assertIn("nested", nested.read_text(encoding="utf-8"))


def _log_file_from_subprocess(extra_env):
    env = dict(os.environ)
    env.pop("LLAMA_PANEL_LOG", None)
    env.update(extra_env)
    done = subprocess.run(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, sys.argv[1]); "
         "from core import panelpaths; print(panelpaths.LOG_FILE)",
         str(ROOT / "panel")],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    if done.returncode != 0:
        raise AssertionError("子进程导入 panelpaths 失败：" + done.stderr)
    return Path(done.stdout.strip())


class LogPathOverrideTest(unittest.TestCase):
    def test_env_overrides_log_file(self):
        target = Path(tempfile.gettempdir()) / "tlh-test-panel-custom.log"
        got = _log_file_from_subprocess({"LLAMA_PANEL_LOG": str(target)})
        self.assertEqual(got, target)

    def test_default_without_env_is_panel_dir_log(self):
        got = _log_file_from_subprocess({})
        self.assertEqual(got, ROOT / "panel" / "panel.log")

    def test_env_override_actually_writes_there(self):
        tmp = Path(tempfile.mkdtemp(prefix="panel-log-env-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        target = tmp / "sub" / "panel.log"
        env = dict(os.environ)
        env.update({"LLAMA_PANEL_LOG": str(target), "PYTHONIOENCODING": "utf-8"})
        done = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); "
             "from core import panelpaths; panelpaths.log('hello-from-env')",
             str(ROOT / "panel")],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("hello-from-env", target.read_text(encoding="utf-8"))


class InProcessTestLogGuardTest(unittest.TestCase):
    """B-19：进程内测试（未显式改 LOG_FILE/未设 env）不写仓库默认 panel.log。"""

    @staticmethod
    def _snapshot():
        out = {}
        for p in sorted((ROOT / "panel").glob("panel.log*")):
            st = p.stat()
            out[p.name] = (st.st_size, st.st_mtime_ns)
        return out

    def test_default_log_is_not_touched_under_unittest(self):
        before = self._snapshot()
        with mock.patch("builtins.print"):
            panelpaths.log("in-process-test-message-should-not-hit-repo-log")
        self.assertEqual(self._snapshot(), before,
                         "进程内测试写到了仓库 panel/panel.log（B-19 守卫失效）")
        # 显式 patch 到临时文件时仍然照常写（轮转/写入用例依赖）
        tmp = Path(tempfile.mkdtemp(prefix="panel-log-patch-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        target = tmp / "panel.log"
        with mock.patch.object(panelpaths, "LOG_FILE", target), mock.patch("builtins.print"):
            panelpaths.log("patched-target")
        self.assertIn("patched-target", target.read_text(encoding="utf-8"))


class SpawnedPanelLogIsolationTest(unittest.TestCase):
    """B-19 守卫：任何会 spawn `panel/app.py` 的测试都必须注入 LLAMA_PANEL_LOG。"""

    def test_every_panel_spawning_test_sets_log_env(self):
        offenders = []
        needle = 'str(ROOT / "panel" / "app.py")'
        for path in sorted((ROOT / "tests").glob("test_*.py")):
            text = path.read_text(encoding="utf-8", errors="replace")
            if needle not in text:
                continue
            if "LLAMA_PANEL_LOG" not in text:
                offenders.append(path.name)
        self.assertEqual(offenders, [],
                         "这些测试会 spawn panel/app.py 但没设 LLAMA_PANEL_LOG（会写仓库 panel.log）："
                         + ", ".join(offenders))


if __name__ == "__main__":
    unittest.main()
