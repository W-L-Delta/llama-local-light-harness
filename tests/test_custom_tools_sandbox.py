# -*- coding: utf-8 -*-
"""自定义工具真实沙箱执行：只读档案（工作区只读/私有 TEMP/禁网）、内存配额与 workspace 档案。"""
import json
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from core import custom_tools_exec as ex  # noqa: E402
from core import sandbox  # noqa: E402
from core.custom_tools import CustomToolStore  # noqa: E402
from core.sandbox import audit as sandbox_audit  # noqa: E402

if sys.platform == "win32":
    try:
        from _sandbox_windows_base import _SandboxWindowsTestBase  # noqa: E402
    except ImportError:  # pragma: no cover - tests.* 方式加载
        from tests._sandbox_windows_base import _SandboxWindowsTestBase  # noqa: E402


RO_TOOL = (
    "import json, os, socket, sys\n"
    "from pathlib import Path\n"
    "out = {}\n"
    "try:\n"
    "    out['read'] = Path('inside.txt').read_text(encoding='utf-8').strip()\n"
    "except Exception as e:\n"
    "    out['read'] = 'ERR:' + type(e).__name__\n"
    "try:\n"
    "    Path('written.txt').write_text('x', encoding='utf-8')\n"
    "    out['write_ws'] = 'OK'\n"
    "except Exception as e:\n"
    "    out['write_ws'] = 'ERR:' + type(e).__name__\n"
    "try:\n"
    "    t = os.environ.get('TEMP') or os.environ.get('TMPDIR') or os.environ.get('TMP')\n"
    "    Path(os.path.join(t, 'priv.txt')).write_text('x', encoding='utf-8')\n"
    "    out['write_tmp'] = 'OK'\n"
    "except Exception as e:\n"
    "    out['write_tmp'] = 'ERR:' + type(e).__name__\n"
    "try:\n"
    "    s = socket.socket()\n"
    "    s.settimeout(1.0)\n"
    "    s.connect(('127.0.0.1', __PORT__))\n"
    "    s.close()\n"
    "    out['net'] = 'OK'\n"
    "except BaseException as e:\n"
    "    out['net'] = 'ERR:' + type(e).__name__\n"
    "print(json.dumps(out))\n"
)

MEM_TOOL = (
    "import json\n"
    "out = {}\n"
    "try:\n"
    "    x = bytearray(256 * 1024 * 1024)\n"
    "    out['alloc'] = 'OK'\n"
    "except BaseException as e:\n"
    "    out['alloc'] = 'ERR:' + type(e).__name__\n"
    "print(json.dumps(out))\n"
)

WRITE_TOOL = (
    "import json, sys\n"
    "from pathlib import Path\n"
    "args = json.load(sys.stdin)\n"
    "Path(args['path']).write_text('written', encoding='utf-8')\n"
    "print('written')\n"
)


class _RealSandboxCases:
    """在真实平台沙箱里跑 run_custom_tool；子类提供 workspace/store/base_dir。"""

    def _create(self, name, code, **extra):
        payload = {"name": name, "description": f"{name} 测试工具"}
        payload.update(extra)
        return self.store.create(payload, code)

    def _run(self, name, args=None, **kwargs):
        return ex.run_custom_tool(name, args or {}, str(self.workspace),
                                  store=self.store, **kwargs)

    def _with_listener(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(4.0)
        accepted = []

        def accept():
            try:
                conn, _addr = listener.accept()
                conn.close()
                accepted.append(True)
            except OSError:
                pass

        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        self.addCleanup(listener.close)
        return int(listener.getsockname()[1]), accepted, thread

    def test_readonly_blocks_workspace_write_and_network(self):
        port, accepted, thread = self._with_listener()
        self._create("ro", RO_TOOL.replace("__PORT__", str(port)))
        result = self._run("ro")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["sandbox_profile"], "readonly")
        self.assertEqual(result["isolation"]["filesystem"], "read_only")
        self.assertEqual(result["isolation"]["network"], "denied")
        self.assertTrue(result["isolation"]["memory_enforced"])
        payload = json.loads(result["stdout"].strip())
        self.assertIn(payload["read"], ("inside sandbox", "hello"), payload)
        self.assertEqual(payload["write_ws"].split(":")[0], "ERR", payload)
        self.assertEqual(payload["write_tmp"], "OK", payload)
        self.assertEqual(payload["net"].split(":")[0], "ERR", payload)
        self.assertFalse((self.workspace / "written.txt").exists())
        thread.join(timeout=5.0)
        self.assertEqual(accepted, [])
        self.assertEqual(result["audit"]["sandbox_profile"], "readonly")

    def test_memory_quota_is_enforced_by_platform(self):
        self._create("small", MEM_TOOL, memory_mb=128)
        self._create("large", MEM_TOOL, memory_mb=4096)
        small = self._run("small")
        large = self._run("large")
        self.assertTrue(small["ok"], small)
        self.assertTrue(large["ok"], large)
        self.assertEqual(json.loads(small["stdout"])["alloc"], "ERR:MemoryError")
        self.assertEqual(json.loads(large["stdout"])["alloc"], "OK")
        self.assertEqual(small["isolation"]["memory_mb"], 128)
        self.assertEqual(large["isolation"]["memory_mb"], 4096)

    def test_workspace_profile_still_writes(self):
        self._create("writer", WRITE_TOOL, params={
            "type": "object", "properties": {"path": {"type": "string"}},
        }, writes={"params": ["path"], "snapshot": False})
        result = self._run("writer", {"path": "out.txt"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["sandbox_profile"], "workspace")
        self.assertEqual(result["isolation"]["filesystem"], "workspace_write")
        self.assertIn("written", result["stdout"])
        self.assertEqual((self.workspace / "out.txt").read_text(encoding="utf-8"), "written")


if sys.platform == "win32":
    @unittest.skipUnless(sys.platform == "win32", "Windows AppContainer is Windows-only")
    class WindowsCustomToolSandboxTest(_RealSandboxCases, _SandboxWindowsTestBase):
        def setUp(self):
            super().setUp()
            self.base_dir = self.root / ("custom-" + self._testMethodName)
            self.base_dir.mkdir()
            self.workspace = self.ws
            sandbox.reset_probe_cache()
            self.addCleanup(sandbox.reset_probe_cache)
            patcher = mock.patch.object(
                config, "parse_conf",
                return_value={"sandbox": {"level": "L2", "ack": ""}})
            patcher.start()
            self.addCleanup(patcher.stop)
            self.audit_file = self.base_dir / "sandbox.log"
            audit_patch = mock.patch.object(sandbox_audit, "AUDIT_FILE", self.audit_file)
            audit_patch.start()
            self.addCleanup(audit_patch.stop)
            self.store = CustomToolStore(root=self.base_dir / "tools")

        def test_readonly_profile_is_reclaimed(self):
            from core.sandbox import win as win_mod
            from core.sandbox import win_profiles
            self._create("ro2", "print('x')\n")
            result = self._run("ro2")
            self.assertTrue(result["ok"], result)
            stats = win_mod.WindowsBackend().cleanup()
            self.assertGreaterEqual(int(stats.get("profiles_deleted") or 0), 1)
            self.assertFalse(stats.get("errors"), stats)
            self.assertEqual(win_profiles._read_state_file(type(self).state_file), {})

        def test_memory_limit_setup_failure_is_fail_closed(self):
            from core.sandbox import win as win_mod
            from core.sandbox.contract import RunSpec, SandboxError
            spec = RunSpec(tool="run_python", args={"code": "print('x')"},
                           workspace=str(self.workspace), permission="full",
                           sandbox_level="L2", timeout=30, profile="readonly",
                           memory_mb=128)
            with mock.patch.object(win_mod, "_set_job_memory", return_value=False):
                with self.assertRaises(SandboxError) as ctx:
                    win_mod.WindowsBackend().run(spec)
            self.assertIn("内存限制", str(ctx.exception))


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux Landlock/seccomp is Linux-only")
class LinuxCustomToolSandboxTest(_RealSandboxCases, unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-custom-sandbox-")
        self.addCleanup(self._tmp.cleanup)
        self.base_dir = Path(self._tmp.name)
        self.workspace = self.base_dir / "ws"
        self.workspace.mkdir()
        (self.workspace / "inside.txt").write_text("hello", encoding="utf-8")
        sandbox.reset_probe_cache()
        self.addCleanup(sandbox.reset_probe_cache)
        patcher = mock.patch.object(
            config, "parse_conf",
            return_value={"sandbox": {"level": "L2", "ack": ""}})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.audit_file = self.base_dir / "sandbox.log"
        audit_patch = mock.patch.object(sandbox_audit, "AUDIT_FILE", self.audit_file)
        audit_patch.start()
        self.addCleanup(audit_patch.stop)
        self.store = CustomToolStore(root=self.base_dir / "tools")


if __name__ == "__main__":
    unittest.main()
