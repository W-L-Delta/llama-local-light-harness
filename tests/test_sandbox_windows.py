# -*- coding: utf-8 -*-
"""Windows 沙箱适配器：AppContainer 边界、C: 别名 cwd、子进程继承。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

if sys.platform == "win32":
    from core.sandbox.contract import RunSpec
    from core.sandbox.win import WindowsBackend


@unittest.skipUnless(sys.platform == "win32", "Windows AppContainer is Windows-only")
class WindowsSandboxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = WindowsBackend()
        cls.probe = cls.backend.probe()
        if not cls.probe.features.get("fs_isolation"):
            raise unittest.SkipTest("AppContainer 不可用：" + str(cls.probe.reasons))
        # 用仓库所在盘的临时目录，覆盖“工作区在 D:/ 数据盘”的路径。
        cls.root = Path(tempfile.mkdtemp(prefix=".tlh-sandbox-win-", dir=str(ROOT)))
        cls.ws = cls.root / "ws"
        cls.ws.mkdir()
        (cls.ws / "inside.txt").write_text("inside sandbox\n", encoding="utf-8")
        cls.ws2 = cls.root / "ws2"
        cls.ws2.mkdir()
        (cls.ws2 / "other.txt").write_text("other workspace\n", encoding="utf-8")
        cls.outside = cls.root / "outside"
        cls.outside.mkdir()
        (cls.outside / "secret.txt").write_text("outside secret\n", encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        root = getattr(cls, "root", None)
        if root:
            shutil.rmtree(root, ignore_errors=True)

    def _run(self, tool, args, permission="full", level="L2"):
        return self.backend.run(RunSpec(
            tool=tool, args=args, workspace=str(self.ws), permission=permission,
            sandbox_level=level, timeout=60))

    def test_probe_reports_appcontainer(self):
        self.assertTrue(self.probe.features["fs_isolation"])
        self.assertTrue(self.probe.features["net_isolation"])
        self.assertEqual(self.probe.backend, "windows_appcontainer")

    def test_inside_read_write_shell(self):
        r = self._run("read", {"path": "inside.txt"}, "read")
        self.assertTrue(r.get("ok"), r)
        self.assertIn("inside sandbox", str(r.get("output")))

        r = self._run("write", {"path": "written.txt", "content": "written 你好"}, "write")
        self.assertTrue(r.get("ok"), r)
        self.assertEqual((self.ws / "written.txt").read_text(encoding="utf-8"), "written 你好")

        # shell cwd 在系统盘别名；外部命令（cmd/powershell）也要能跑。
        # 不用 PowerShell 的 Get-Location：Windows Server 2022 的
        # Windows PowerShell 5.1 在 AppContainer 下会因 C:\ 根不可读而丢模块
        # （PowerShell #27253；Windows 11 26H2/build 26300+ 已修），cmd.exe 更稳。
        r = self._run("shell", {"command": "cmd.exe /c cd; cmd.exe /c echo child-ok"})
        self.assertTrue(r.get("ok"), r)
        out = str(r.get("output"))
        self.assertIn("C:\\TLH-Sandbox", out)
        self.assertIn("child-ok", out)

        # cwd 在 C: 别名，但绝对的工作区路径仍应可用（真实工作区 ACL 仍在）。
        p = str(self.ws / "inside.txt").replace("'", "''")
        r = self._run("shell", {"command": "cmd.exe /c type \"%s\"" % p})
        self.assertIn("inside sandbox", str(r.get("output")), r)

    def test_outside_read_write_blocked(self):
        r = self._run("read", {"path": str(self.outside / "secret.txt")}, "full")
        self.assertFalse(r.get("ok"), r)

        target = self.outside / "escaped.txt"
        target.unlink(missing_ok=True)
        r = self._run("write", {"path": str(target), "content": "escaped"}, "full")
        self.assertFalse(r.get("ok"), r)
        self.assertFalse(target.exists())

    def test_other_workspace_blocked(self):
        # 两个工作区各有一个 AppContainer profile；别名根目录的 ACL 不能把 SID
        # 传播到别的 workspace 目标（否则沙箱之间会互相读）。
        r = self.backend.run(RunSpec(
            tool="read", args={"path": "other.txt"}, workspace=str(self.ws2),
            permission="read", sandbox_level="L2", timeout=60))
        self.assertTrue(r.get("ok"), r)
        r = self._run("read", {"path": str(self.ws2 / "other.txt")}, "full")
        self.assertFalse(r.get("ok"), r)
        target = self.ws2 / "cross-write.txt"
        target.unlink(missing_ok=True)
        r = self._run("write", {"path": str(target), "content": "cross"}, "full")
        self.assertFalse(r.get("ok"), r)
        self.assertFalse(target.exists())

    def test_child_process_cannot_write_outside(self):
        target = self.outside / "child-escape.txt"
        target.unlink(missing_ok=True)
        script = self.ws / "child_escape.py"
        script.write_text(
            "from pathlib import Path\n"
            "Path(%r).write_text('escaped')\n" % str(target), encoding="utf-8")
        r = self._run("shell", {"command": '"%s" "%s"' % (sys.executable, script)})
        self.assertTrue(r.get("ok"), r)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
