# -*- coding: utf-8 -*-
"""P2 后端加固：fs_mkdir 目录边界 / fs_move 链接保护 / fs_list 回落与编码 / _guard。

这些测试直接调 app 里的函数（不起服务），临时目录用完即删。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import app  # noqa: E402
from core import panelfs  # noqa: E402
from core.sandbox.contract import SandboxError  # noqa: E402


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _decode_output(raw: bytes) -> str:
    """子进程输出在中文 Windows 上可能是 GBK（管道按 locale 编码）。"""
    data = raw or b""
    for encoding in ("utf-8", "gbk", "cp936"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


class FsMkdirBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel-p2-mkdir-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_normal_dir_allowed(self):
        target = self.tmp / "llama-workspaces"
        result = app.fs_mkdir(str(target))
        self.assertTrue(result["ok"])
        self.assertTrue(target.is_dir())

    def test_nested_workspace_allowed(self):
        target = self.tmp / "home" / "me" / "llama-workspaces"
        self.assertTrue(app.fs_mkdir(str(target))["ok"])
        self.assertTrue(target.is_dir())

    def test_relative_rejected(self):
        with self.assertRaises(ValueError):
            app.fs_mkdir("relative-dir")

    def test_empty_rejected(self):
        with self.assertRaises(ValueError):
            app.fs_mkdir("")

    def test_filesystem_root_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            app.fs_mkdir(str(Path(self.tmp.anchor)))
        self.assertIn("根目录", str(ctx.exception))

    def test_home_and_ancestors_rejected(self):
        home = self.tmp / "home" / "me"
        home.mkdir(parents=True)
        # 用假 home 测纯函数，避免依赖 / 修改真实家目录
        self.assertEqual(app._protected_path_reason(home / "llama-workspaces", home), "")
        self.assertIn("家目录", app._protected_path_reason(home, home))
        self.assertIn("家目录", app._protected_path_reason(home.parent, home))

    def test_system_dirs_rejected(self):
        if os.name == "nt":
            candidates = [
                Path(os.environ.get("SystemRoot") or r"C:\Windows"),
                Path(os.environ.get("ProgramFiles") or r"C:\Program Files"),
                Path(os.environ.get("ProgramData") or r"C:\ProgramData"),
            ]
            home = Path(os.environ.get("USERPROFILE") or str(self.tmp))
        else:
            candidates = [Path(x) for x in ("/etc", "/usr/bin", "/bin", "/boot", "/proc", "/sys", "/dev")]
            home = Path("/home/me")
        for candidate in candidates:
            self.assertTrue(app._protected_path_reason(candidate, home), candidate)

    def test_ui_root_paths_still_usable(self):
        # 需求：D:\llama-workspaces 与 /home/me/llama-workspaces 必须放行
        if os.name == "nt":
            home = Path("C:/Users/someone")
            self.assertEqual(app._protected_path_reason(Path("D:/llama-workspaces"), home), "")
            self.assertEqual(app._protected_path_reason(home / "llama-workspaces", home), "")
        else:
            home = Path("/home/me")
            self.assertEqual(app._protected_path_reason(Path("/home/me/llama-workspaces"), home), "")
            self.assertEqual(app._protected_path_reason(Path("/mnt/data/llama-workspaces"), home), "")


class FsMoveLinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel-p2-move-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.addCleanup(self._cleanup_link)
        self.real = self.tmp / "real-dir"
        self.real.mkdir()
        (self.real / "keep.txt").write_text("keep", encoding="utf-8")
        self.link = self.tmp / "link-dir"

    def _cleanup_link(self):
        try:
            if not os.path.lexists(self.link):
                return
            if os.name == "nt":
                # 只删 junction 本身（不跟随目标）；os.rmdir 对悬空 junction 同样有效。
                os.rmdir(self.link)
            else:
                os.unlink(self.link)
        except OSError:
            pass

    def _make_dir_link(self) -> bool:
        try:
            if os.name == "nt":
                # S-06：测试夹具也走 Win32 junction API，不再拼 `cmd /c mklink`
                # （与 panel/core/sandbox/win.py 的生产实现一致，避免测试残留误导）。
                from core.sandbox import win as sandbox_win
                sandbox_win._create_junction(str(self.link), str(self.real))
                return os.path.lexists(self.link) and sandbox_win._is_junction(self.link)
            os.symlink(str(self.real), str(self.link), target_is_directory=True)
            return True
        except (OSError, NotImplementedError, SandboxError):
            return False

    def test_symlink_source_rejected_and_target_kept(self):
        if not self._make_dir_link():
            self.fail("无法创建 symlink/junction，测试环境不支持")
        with self.assertRaises(ValueError) as ctx:
            app.fs_move(str(self.link), str(self.tmp / "moved"))
        message = str(ctx.exception)
        self.assertIn("符号链接", message)
        # 关键：真实目录没被搬走、链接还在（旧实现会 move 到 resolve 后的真实路径）
        self.assertTrue(self.real.is_dir())
        self.assertTrue((self.real / "keep.txt").is_file())
        self.assertTrue(os.path.lexists(self.link))
        self.assertFalse((self.tmp / "moved").exists())

    def test_dangling_target_rejected(self):
        if not self._make_dir_link():
            self.fail("无法创建 symlink/junction，测试环境不支持")
        # 删掉链接目标，让链接本身悬空（Windows junction 同样会变成悬空）
        shutil.rmtree(self.real)
        self.assertTrue(os.path.lexists(self.link))
        self.assertFalse(self.link.exists())
        src = self.tmp / "src-dir"
        src.mkdir()
        with self.assertRaises(ValueError):
            app.fs_move(str(src), str(self.link))
        self.assertTrue(src.is_dir())


class FsListCompatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel-p2-list-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_windows_path_falls_back_on_linux(self):
        # 在 Linux 上是真实场景；这里把 IS_WIN 临时改成 False 以跨平台验证逻辑。
        # fs_list 已搬到 core.panelfs，所以补丁必须打在归属模块上（改 app.IS_WIN 不生效）。
        old = panelfs.IS_WIN
        panelfs.IS_WIN = False
        try:
            data = app.fs_list(r"D:\llama-workspaces")
        finally:
            panelfs.IS_WIN = old
        self.assertTrue(data["fell_back"])
        self.assertEqual(Path(data["path"]), Path.home())
        self.assertIn("Windows", data.get("note", ""))
        self.assertEqual(data["requested"], r"D:\llama-workspaces")
        # 能被 JSON 正常序列化（render 时不会 UnicodeEncodeError）
        json.dumps(data, ensure_ascii=False).encode("utf-8")

    def test_missing_absolute_path_falls_back_home(self):
        data = app.fs_list(str(self.tmp / "does-not-exist"))
        self.assertTrue(data["fell_back"])
        self.assertEqual(Path(data["path"]), Path.home())

    def test_invalid_utf8_filename_is_json_safe(self):
        if os.name == "posix":
            bad = os.path.join(os.fsencode(str(self.tmp)), b"bad-\xff-name")
            os.mkdir(bad)
        data = app.fs_list(str(self.tmp))
        names = [entry["name"] for entry in data["entries"]]
        if os.name == "posix":
            self.assertTrue(any("bad-" in name for name in names), names)
        # 关键：整份结果必须可编码成 UTF-8 JSON，旧实现这里会 UnicodeEncodeError
        json.dumps(data, ensure_ascii=False).encode("utf-8")

    def test_json_method_sanitizes_lone_surrogates(self):
        class _H:
            sent = None

            def _send(self, status, body, content_type):
                self.sent = (status, body, content_type)

        handler = _H()
        payload = {"name": "bad\udcff-name", "nested": ["x\udcfe"], "n": 1}
        app.Handler._json(handler, payload, 200)
        status, body, content_type = handler.sent
        self.assertEqual(status, 200)
        self.assertIn("application/json", content_type)
        parsed = json.loads(body.decode("utf-8"))
        self.assertTrue(parsed["name"].startswith("bad"))
        self.assertEqual(parsed["n"], 1)


class GuardHostOriginTest(unittest.TestCase):
    class _Handler(app.Handler):     # 继承真实 Handler：_guard 读的是类属性
        def __init__(self, headers):
            self.headers = headers
            self.errors = []

        def _error(self, message, status=400):
            self.errors.append((message, status))

    def setUp(self):
        # 拆分后 _guard 在 httpbase.PanelHTTPBase 里，端口/绑定地址是 Handler 的类属性
        self._old_port = app.Handler.panel_port
        self._old_bind = app.Handler.bind_host
        app.Handler.panel_port = 18090
        app.Handler.bind_host = "127.0.0.1"
        self.addCleanup(self._restore)

    def _restore(self):
        app.Handler.panel_port = self._old_port
        app.Handler.bind_host = self._old_bind

    def _guard(self, **headers):
        handler = self._Handler(headers)
        return app.Handler._guard(handler), handler

    def test_loopback_host_ok(self):
        ok, handler = self._guard(Host="127.0.0.1:18090")
        self.assertTrue(ok, handler.errors)
        ok, handler = self._guard(Host="localhost:18090", Origin="http://localhost:18090")
        self.assertTrue(ok, handler.errors)

    def test_evil_host_rejected(self):
        ok, handler = self._guard(Host="evil.example:18090")
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 403)

    def test_lan_ip_host_rejected(self):
        ok, handler = self._guard(Host="192.168.1.20:18090")
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 403)

    def test_cross_origin_rejected(self):
        ok, handler = self._guard(Host="127.0.0.1:18090", Origin="http://evil.example")
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 403)

    def test_00host_not_whitelisted(self):
        # BIND_HOST 是只写不读的死全局；_guard 读的是 Handler.bind_host，
        # 以前改 app.BIND_HOST 这条用例根本没测到分支（审计 P2-12）。
        with mock.patch.object(app.Handler, "bind_host", "0.0.0.0"):
            ok, handler = self._guard(Host="0.0.0.0:18090")
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 403)
        # 反过来：回环 bind 时同一个 Host 必须放行（证明上面不是恒假）
        with mock.patch.object(app.Handler, "bind_host", "127.0.0.1"):
            ok, _ = self._guard(Host="127.0.0.1:18090")
        self.assertTrue(ok)

    def test_loopback_detection(self):
        self.assertTrue(app.is_loopback_host("127.0.0.1"))
        self.assertTrue(app.is_loopback_host("127.8.8.8"))
        self.assertTrue(app.is_loopback_host("::1"))
        self.assertTrue(app.is_loopback_host("localhost"))
        self.assertFalse(app.is_loopback_host("0.0.0.0"))
        self.assertFalse(app.is_loopback_host(""))
        self.assertFalse(app.is_loopback_host("192.168.1.2"))
        self.assertFalse(app.is_loopback_host("evil.example"))


class HostStartupGuardTest(unittest.TestCase):
    def test_reject_non_loopback_host_on_startup(self):
        tmp = Path(tempfile.mkdtemp(prefix="panel-p2-host-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        conf = tmp / "llama.conf.ini"
        conf.write_text("[server]\nport = 8080\n", encoding="utf-8")
        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(conf),
            "LLAMA_PANEL_DATA": str(tmp / "data"),
            # B-19：面板日志写临时目录，不污染仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(tmp / "panel-app.log"),
            # 明确子进程的 stdio 编码：GitHub runner 上曾经把中文写成 \uXXXX 转义，
            # 断言「回环」就永远失败。测试自己定编码，不依赖机器 locale。
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        })
        port = _free_port()
        done = subprocess.run(
            [sys.executable, str(ROOT / "panel" / "app.py"),
             "--port", str(port), "--host", "0.0.0.0"],
            env=env, cwd=str(ROOT), capture_output=True, timeout=90,
        )
        self.assertNotEqual(done.returncode, 0)
        text = _decode_output(done.stdout) + _decode_output(done.stderr)
        self.assertIn("回环", text)
        # 确认没有真的监听 0.0.0.0：端口上不应该有 HTTP 服务
        with self.assertRaises((urllib.error.URLError, ConnectionError, OSError)):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1.5)


if __name__ == "__main__":
    unittest.main()
