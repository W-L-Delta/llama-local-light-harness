# -*- coding: utf-8 -*-
"""受控进程执行器：argv 列表、超时、取消、输出捕获与日志落盘。"""
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import component_errors as E  # noqa: E402
from core.component_process import ProcessTimeout, run_process  # noqa: E402


class ProcessCase(unittest.TestCase):
    def test_argv_list_captures_output_and_appends_log(self):
        with tempfile.TemporaryDirectory(prefix="tlh-process-") as tmp:
            log = Path(tmp) / "run.log"
            result = run_process(
                [sys.executable, "-c", "print('hello-process')"],
                timeout=10, log_path=log, capture=True)
            self.assertEqual(result.returncode, 0)
            self.assertIn("hello-process", result.output)
            self.assertIn("hello-process", log.read_text(encoding="utf-8"))
            second = run_process(
                [sys.executable, "-c", "print('second-line')"],
                timeout=10, log_path=log, capture=False)
            self.assertEqual(second.returncode, 0)
            self.assertEqual(second.output, "")
            text = log.read_text(encoding="utf-8")
            self.assertIn("hello-process", text)
            self.assertIn("second-line", text)

    def test_string_argv_is_rejected(self):
        with self.assertRaises(ValueError):
            run_process("echo not-allowed", timeout=1)
        with self.assertRaises(ValueError):
            run_process([], timeout=1)
        with self.assertRaises(ValueError):
            run_process([sys.executable, ""], timeout=1)
        with self.assertRaises(ValueError):
            run_process([sys.executable, "-c", "pass"], timeout=0)

    def test_timeout_terminates_process(self):
        with self.assertRaises(ProcessTimeout) as ctx:
            run_process([sys.executable, "-c",
                         "import time; time.sleep(10)"], timeout=0.3)
        self.assertEqual(ctx.exception.code, "process_timeout")

    def test_cancel_terminates_process(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(E.InstallCancelled):
            run_process([sys.executable, "-c",
                         "import time; time.sleep(10)"], timeout=10, cancel=cancel)

    def test_nonzero_exit_is_returned_for_caller_decision(self):
        result = run_process([sys.executable, "-c", "import sys; sys.exit(3)"], timeout=10)
        self.assertEqual(result.returncode, 3)


if __name__ == "__main__":
    unittest.main()
