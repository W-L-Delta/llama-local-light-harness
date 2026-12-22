# -*- coding: utf-8 -*-
"""Linux 沙箱适配器：Landlock 文件边界、seccomp 网络/加固、子进程继承。

Windows 上没有 Linux syscall，所以整组在本机跳过；CI 的 ubuntu 会跑。
`_seccomp_program()` 的纯逻辑解释器测试在 `test_sandbox_seccomp.py`（Windows 也跑）。
"""
import errno
import shlex
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

if sys.platform.startswith("linux"):
    from core.sandbox.contract import RunSpec
    from core.sandbox.linux import LinuxBackend


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux Landlock/seccomp is Linux-only")
class LinuxSandboxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = LinuxBackend()
        cls.probe = cls.backend.probe()
        if not cls.probe.features.get("fs_isolation"):
            raise unittest.SkipTest("Landlock 不可用：" + str(cls.probe.reasons))
        # 没有 seccomp 时 L2 不可用；文件隔离仍可按 L1 测试。
        cls.level = "L2" if cls.probe.features.get("net_isolation") else "L1"
        cls.root = Path(tempfile.mkdtemp(prefix=".tlh-sandbox-linux-", dir=str(ROOT)))
        cls.ws = cls.root / "ws"
        cls.ws.mkdir()
        (cls.ws / "inside.txt").write_text("inside sandbox\n", encoding="utf-8")
        cls.outside = cls.root / "outside"
        cls.outside.mkdir()
        (cls.outside / "secret.txt").write_text("outside secret\n", encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        root = getattr(cls, "root", None)
        if root:
            shutil.rmtree(root, ignore_errors=True)

    def _run(self, tool, args, permission="full", level=None):
        return self.backend.run(RunSpec(
            tool=tool, args=args, workspace=str(self.ws), permission=permission,
            sandbox_level=level or self.level, timeout=60))

    def _shell(self, level, command):
        return self._run("run_command", {"command": command}, "full", level)

    def _py_socket_cmd(self):
        code = "import socket; socket.socket(); print('OPEN')"
        return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"

    def _raw_syscall_cmd(self, calls):
        """ctypes 直接发原始 syscall：每行输出 `<标签> <rc> <errno>`。

        `calls` 为 `[(标签, 号, 参数元组), ...]`；x32 号写 `0x40000000 | nr`。
        模板不进 shell（经 shlex.quote），避免引号问题。
        """
        entries = ", ".join(
            f"({label!r}, 0x{nr:x}, {tuple(args)!r})"
            for label, nr, args in calls
        )
        code = (
            "import ctypes\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "libc.syscall.restype = ctypes.c_long\n"
            f"for label, nr, args in [{entries}]:\n"
            "    vals = [ctypes.c_long(x) for x in (args + (0, 0, 0, 0, 0, 0))[:6]]\n"
            "    ctypes.set_errno(0)\n"
            "    rc = libc.syscall(ctypes.c_long(nr), *vals)\n"
            "    print(label, rc, ctypes.get_errno())\n"
        )
        return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"

    def _raw_syscalls(self, level, calls):
        result = self._shell(level, self._raw_syscall_cmd(calls))
        out = str(result.get("output") or "")
        self.assertTrue(out.startswith("exit=0"), out)
        labels = {label for label, _, _ in calls}
        got = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0] in labels:
                got[parts[0]] = (int(parts[1]), int(parts[2]))
        self.assertEqual(set(got), labels, out)
        return got

    def test_l2_seccomp_blocks_x32_ptrace_io_uring_process_vm(self):
        if not self.probe.features.get("net_isolation"):
            self.skipTest("seccomp 不可用，L2 不可用")
        calls = [
            ("getpid", 39, ()),
            ("x32_getpid", 0x40000000 | 39, ()),
            ("ptrace_traceme", 101, (0, 0, 0)),
            ("process_vm_readv", 310, (-1, 0, 0, 0, 0)),
            ("io_uring_setup", 425, (0, 0)),
            ("x32_socket", 0x40000000 | 41, (2, 1, 0)),
        ]
        got = self._raw_syscalls("L2", calls)
        self.assertGreater(got["getpid"][0], 0, got)  # 普通 syscall 照常
        for label in ("x32_getpid", "ptrace_traceme", "process_vm_readv",
                      "io_uring_setup", "x32_socket"):
            self.assertEqual(got[label], (-1, errno.EPERM), (label, got))

    def test_l3_seccomp_blocks_pidfd_and_process_madvise(self):
        if not self.probe.features.get("privilege_hardening"):
            self.skipTest("seccomp 加固不可用")
        calls = [
            ("getpid", 39, ()),
            ("x32_getpid", 0x40000000 | 39, ()),
            ("pidfd_open", 434, (0, 0)),
            ("pidfd_getfd", 438, (-1, 0, 0)),
            ("process_madvise", 440, (-1, 0, 0, 0, 0)),
        ]
        got = self._raw_syscalls("L3", calls)
        self.assertGreater(got["getpid"][0], 0, got)
        for label in ("x32_getpid", "pidfd_open", "pidfd_getfd", "process_madvise"):
            self.assertEqual(got[label], (-1, errno.EPERM), (label, got))

    def test_probe_reports_landlock(self):
        self.assertTrue(self.probe.features["fs_isolation"])
        self.assertEqual(self.probe.backend, "linux_landlock_seccomp")

    def test_inside_read_write_shell(self):
        r = self._run("read_file", {"path": "inside.txt"}, "read")
        self.assertTrue(r.get("ok"), r)
        self.assertIn("inside sandbox", str(r.get("output")))

        r = self._run("write_file", {"path": "written.txt", "content": "written 你好"}, "write")
        self.assertTrue(r.get("ok"), r)
        self.assertEqual((self.ws / "written.txt").read_text(encoding="utf-8"), "written 你好")

        r = self._shell(self.level, "echo hi-from-sandbox")
        self.assertTrue(r.get("ok"), r)
        self.assertIn("hi-from-sandbox", str(r.get("output")))

    def test_outside_read_write_blocked(self):
        r = self._run("read_file", {"path": str(self.outside / "secret.txt")}, "full")
        self.assertFalse(r.get("ok"), r)

        target = self.outside / "escaped.txt"
        target.unlink(missing_ok=True)
        r = self._run("write_file", {"path": str(target), "content": "escaped"}, "full")
        self.assertFalse(r.get("ok"), r)
        self.assertFalse(target.exists())

    def test_child_process_cannot_escape(self):
        target = self.outside / "child-escape.txt"
        target.unlink(missing_ok=True)
        code = f"from pathlib import Path; Path({str(target)!r}).write_text('x')"
        cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
        r = self._shell(self.level, cmd)
        self.assertTrue(r.get("ok"), r)
        self.assertFalse(target.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
    def test_network_l1_allowed_l2_blocked(self):
        if not self.probe.features.get("net_isolation"):
            self.skipTest("seccomp 不可用，L2 不可用")
        cmd = self._py_socket_cmd()
        r1 = self._shell("L1", cmd)
        out1 = str(r1.get("output") or "")
        self.assertIn("OPEN", out1, out1)
        self.assertTrue(out1.startswith("exit=0"), out1)

        r2 = self._shell("L2", cmd)
        out2 = str(r2.get("output") or "")
        # 注意：不能用 `assertNotIn("OPEN", out2)` —— traceback 会把源码里的
        # `print('OPEN')` 原样打出来；看退出码和 EPERM/PermissionError。
        self.assertTrue(out2.startswith("exit=1"), out2)
        self.assertIn("PermissionError", out2, out2)

    def test_l3_if_available(self):
        if not self.probe.features.get("privilege_hardening"):
            self.skipTest("seccomp 加固不可用")
        r = self._shell("L3", "echo l3-ok")
        self.assertTrue(r.get("ok"), r)
        self.assertIn("l3-ok", str(r.get("output")))
        r = self._run("read_file", {"path": "inside.txt"}, "read", "L3")
        self.assertTrue(r.get("ok"), r)
        self.assertIn("inside sandbox", str(r.get("output")))


if __name__ == "__main__":
    unittest.main()
