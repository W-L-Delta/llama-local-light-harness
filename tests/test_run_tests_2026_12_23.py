# -*- coding: utf-8 -*-
"""run_tests（2026-12-23 新工具）：自动识别、结构化结果、失败摘要、超时/非法 cwd、超时夹取。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402
import tools_testrun  # noqa: E402


class RunTestsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="rt-test-")
        self.ws = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, rel, text):
        p = self.ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def run_tests(self, **kw):
        return tools.run("run_tests", kw, "full", str(self.ws))

    def payload(self, r):
        self.assertTrue(r.get("ok"), r)
        return json.loads(r["output"])

    def test_passing_unittest_structured(self):
        self.write("tests/test_ok.py",
                   "import unittest\nclass T(unittest.TestCase):\n"
                   "    def test_a(self): self.assertEqual(1, 1)\n"
                   "    def test_b(self): self.assertTrue(True)\n")
        r = self.run_tests(cwd="tests")
        data = self.payload(r)
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["framework"], "unittest")
        self.assertEqual(data["exit_code"], 0)
        self.assertEqual(data["passed"], 2)
        self.assertIn("failed", data)
        self.assertEqual(data["failures"], [])
        self.assertIn("Ran 2 tests", data["output_excerpt"])

    def test_failing_unittest_reports_counts_and_failures(self):
        self.write("tests/test_mixed.py",
                   "import unittest\nclass T(unittest.TestCase):\n"
                   "    def test_ok(self): self.assertEqual(1, 1)\n"
                   "    def test_bad(self): self.assertEqual(1, 2)\n"
                   "    def test_err(self): raise RuntimeError('boom')\n")
        data = self.payload(self.run_tests(cwd="tests"))
        self.assertFalse(data["ok"], data)
        self.assertEqual(data["exit_code"], 1)
        self.assertEqual(data["passed"], 1)
        self.assertEqual(data["failed"], 1)
        self.assertEqual(data["errors"], 1)
        joined = " ".join(data["failures"])
        self.assertIn("test_bad", joined)
        self.assertIn("test_err", joined)
        self.assertNotIn("(failures=", joined)

    def test_explicit_command_used_verbatim(self):
        data = self.payload(self.run_tests(command="echo run-tests-explicit", cwd="."))
        self.assertEqual(data["framework"], "explicit")
        self.assertEqual(data["exit_code"], 0)
        self.assertIn("run-tests-explicit", data["output_excerpt"])

    def test_cwd_outside_workspace_refused(self):
        outside = tempfile.TemporaryDirectory(prefix="rt-out-")
        self.addCleanup(outside.cleanup)
        r = tools.run("run_tests", {"command": "echo hi", "cwd": outside.name}, "full", str(self.ws))
        self.assertFalse(r.get("ok"), r)
        self.assertIn("越出工作区", r.get("error", ""))
        r2 = tools.run("run_tests", {"command": "echo hi", "cwd": "nope"}, "full", str(self.ws))
        self.assertFalse(r2.get("ok"), r2)

    def test_no_tests_detected_is_error(self):
        r = self.run_tests()
        self.assertFalse(r.get("ok"), r)
        self.assertIn("没有识别到测试配置", r.get("error", ""))

    def test_timeout_returns_structured_timed_out(self):
        # 不真等 5 秒：mock facade 的 _run_shell 返回 timed_out=True
        with mock.patch.object(tools, "_run_shell", return_value=(-9, "begin output", True)):
            data = self.payload(self.run_tests(command="whatever", cwd=".", timeout_sec=5))
        self.assertFalse(data["ok"])
        self.assertTrue(data["timed_out"])
        self.assertIn("超时", data.get("hint", ""))
        self.assertIn("begin output", data["output_excerpt"])

    def test_timeout_is_clamped(self):
        seen = {}

        def fake(cmd, workspace, *, should_stop=None, cwd=None, timeout=None):
            seen["timeout"] = timeout
            return 0, "ok", False

        with mock.patch.object(tools, "_run_shell", side_effect=fake):
            self.payload(self.run_tests(command="x", cwd=".", timeout_sec=99999))
            self.assertEqual(seen["timeout"], 600)
            self.payload(self.run_tests(command="x", cwd=".", timeout_sec=1))
            self.assertEqual(seen["timeout"], 5)

    def test_detection_order_variants(self):
        self.assertEqual(tools_testrun.detect_test_command(str(self.ws))[0], "")
        # pytest config
        self.write("pytest.ini", "[pytest]\n")
        cmd, fw = tools_testrun.detect_test_command(str(self.ws))
        self.assertEqual(fw, "pytest")
        self.assertIn("-m pytest", cmd)
        # npm
        d2 = tempfile.TemporaryDirectory(prefix="rt-npm-")
        self.addCleanup(d2.cleanup)
        (Path(d2.name) / "package.json").write_text(
            json.dumps({"scripts": {"test": "jest"}}), encoding="utf-8")
        self.assertEqual(tools_testrun.detect_test_command(d2.name)[1], "npm")
        # npm 没有 test 脚本 → 不认
        (Path(d2.name) / "package.json").write_text(
            json.dumps({"scripts": {"test": "echo \"Error: no test specified\" && exit 1"}}), encoding="utf-8")
        self.assertEqual(tools_testrun.detect_test_command(d2.name)[0], "")
        # cargo / go
        d3 = tempfile.TemporaryDirectory(prefix="rt-cargo-")
        self.addCleanup(d3.cleanup)
        (Path(d3.name) / "Cargo.toml").write_text("[package]\nname='x'\n", encoding="utf-8")
        self.assertEqual(tools_testrun.detect_test_command(d3.name), ("cargo test", "cargo"))
        (Path(d3.name) / "Cargo.toml").unlink()
        (Path(d3.name) / "go.mod").write_text("module x\n", encoding="utf-8")
        self.assertEqual(tools_testrun.detect_test_command(d3.name), ("go test ./...", "go"))

    def test_py_cmd_uses_console_python_for_pythonw(self):
        # 面板由 pythonw.exe 启动时，`& pythonw.exe -m unittest` 输出会丢；_py_cmd 应切同目录 python.exe。
        class F:
            IS_WIN = True

        with mock.patch.object(tools_testrun, "_facade", return_value=F()), \
                mock.patch.object(tools_testrun.sys, "executable", r"C:\Py\pythonw.exe"), \
                mock.patch.object(tools_testrun.os.path, "isfile", return_value=True):
            self.assertEqual(tools_testrun._py_cmd("-m unittest discover -s tests"),
                             '& "C:\\Py\\python.exe" -m unittest discover -s tests')
        with mock.patch.object(tools_testrun, "_facade", return_value=F()), \
                mock.patch.object(tools_testrun.sys, "executable", r"C:\Py\pythonw.exe"), \
                mock.patch.object(tools_testrun.os.path, "isfile", return_value=False):
            self.assertIn("pythonw.exe", tools_testrun._py_cmd("-V"))

    def test_pytest_missing_hint_explicit_command(self):
        body = "C:\\Python314\\python.exe: No module named pytest"
        with mock.patch.object(tools, "_run_shell", return_value=(1, body, False)):
            data = self.payload(self.run_tests(command="python -m pytest tests -v", cwd="."))
        self.assertFalse(data["ok"])
        self.assertIn("pytest 未安装", data.get("hint", ""))
        self.assertIn("unittest", data.get("hint", ""))

    def test_pytest_missing_hint_auto_detected_config(self):
        self.write("pytest.ini", "[pytest]\n")
        self.write("test_x.py", "def test_a():\n    assert 1 == 1\n")
        with mock.patch.object(tools, "_run_shell", return_value=(1, "No module named pytest", False)):
            data = self.payload(self.run_tests())
        self.assertEqual(data["framework"], "pytest")
        self.assertIn("pytest 未安装", data.get("hint", ""))

    def test_other_failure_has_no_pytest_hint(self):
        with mock.patch.object(tools, "_run_shell", return_value=(1, "AssertionError: 1 != 2", False)):
            data = self.payload(self.run_tests(command="python -m unittest", cwd="."))
        self.assertFalse(data["ok"])
        self.assertNotIn("hint", data)

    def test_parse_counts_pytest_cargo_npm_go(self):
        p = tools_testrun._parse_counts(
            "=== 3 passed, 1 failed, 1 skipped in 0.12s ===\nFAILED tests/test_x.py::test_y\n"
            "FAILED tests/test_z.py::test_w - AssertionError", "pytest")
        self.assertEqual((p["passed"], p["failed"], p["skipped"]), (3, 1, 1))
        self.assertEqual(p["failures"], ["tests/test_x.py::test_y", "tests/test_z.py::test_w"])
        c = tools_testrun._parse_counts("test result: ok. 5 passed; 0 failed; 2 ignored;", "cargo")
        self.assertEqual((c["passed"], c["failed"], c["skipped"]), (5, 0, 2))
        n = tools_testrun._parse_counts("Tests:       2 failed, 7 passed, 9 total", "npm")
        self.assertEqual((n["passed"], n["failed"]), (7, 2))
        g = tools_testrun._parse_counts("--- FAIL: TestThing (0.01s)\nFAIL\tpkg\t0.1s", "go")
        self.assertEqual(g["failures"], ["TestThing"])


if __name__ == "__main__":
    unittest.main()
