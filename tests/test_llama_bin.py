# -*- coding: utf-8 -*-
"""llama.cpp 可执行文件切换：路径解析、版本、受控扫描、路由、脚本与聊天设置守卫。"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import llama_bin, pickfile  # noqa: E402
from api import get_routes, post_routes, post_sys  # noqa: E402

CHAT_SETTINGS = (ROOT / "web" / "assets" / "chat" / "events-settings.js").read_text(encoding="utf-8")
CHAT_I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")
CHAT_CSS = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
PS1 = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")
SH = (ROOT / "scripts" / "start-llama.sh").read_text(encoding="utf-8") if (ROOT / "scripts" / "start-llama.sh").exists() else ""
EXAMPLE = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8")
RESERVED = (ROOT / "panel" / "modelcards_build.py").read_text(encoding="utf-8")
PICK_CS = (ROOT / "chat-app" / "src" / "PickFile.cs").read_text(encoding="utf-8-sig")


def _find_powershell():
    found = shutil.which("powershell")
    if found:
        return found
    cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(cand) if cand.exists() else ""


def _find_bash():
    found = shutil.which("bash")
    # Windows 装了 WSL 后 System32\\bash.exe 是 WSL 启动器，不能拿来跑仓库里的 Git Bash 测试。
    if found and "system32" not in found.lower():
        return found
    cands = []
    git = shutil.which("git")
    if git:
        g = Path(git).resolve()
        cands += [g.parent / "bash.exe", g.parent.parent / "usr" / "bin" / "bash.exe",
                  g.parent.parent / "bin" / "bash.exe"]
    cands.append(Path(r"C:\Program Files\Git\usr\bin\bash.exe"))
    for cand in cands:
        if cand.exists():
            return str(cand)
    return ""


def _make(path: Path, executable=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    if executable and os.name != "nt":
        path.chmod(0o755)
    return path


class _H:
    def __init__(self):
        self.sent = None

    def _json(self, body, code=200):
        self.sent = ("json", body, code)
        return self.sent

    def _error(self, msg, code=400):
        self.sent = ("error", msg, code)
        return self.sent


class ServerPathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="llama-bin-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        llama_bin._VERSION_CACHE.clear()

    def test_validate_requires_existing_executable(self):
        exe = _make(self.tmp / "llama-server.exe")
        bad = self.tmp / "llama-server.txt"
        bad.write_bytes(b"")
        ok = llama_bin.validate_server_exe(str(exe), root=self.tmp, is_win=True)
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["path"], str(exe))
        out = llama_bin.validate_server_exe(str(bad), root=self.tmp, is_win=True)
        self.assertFalse(out["ok"])
        self.assertIn(".exe", out["error"])
        out = llama_bin.validate_server_exe(str(self.tmp / "missing.exe"), root=self.tmp, is_win=True)
        self.assertFalse(out["ok"])
        self.assertIn("找不到", out["error"])
        self.assertFalse(llama_bin.validate_server_exe("", root=self.tmp, is_win=True)["ok"])

    def test_validate_rejects_directory(self):
        """S-03：目录（哪怕名字像 llama-server.exe）必须拒绝，不能通过存在性检查。"""
        as_dir = self.tmp / "llama-server.exe"
        as_dir.mkdir()
        out = llama_bin.validate_server_exe(str(as_dir), root=self.tmp, is_win=True)
        self.assertFalse(out["ok"])
        self.assertIn("常规文件", out["error"])
        self.assertIn("目录", out["error"])
        # POSIX 侧同样拒目录
        posix_dir = self.tmp / "llama-server"
        posix_dir.mkdir()
        out = llama_bin.validate_server_exe(str(posix_dir), root=self.tmp, is_win=False)
        self.assertFalse(out["ok"])
        self.assertIn("常规文件", out["error"])

    def test_validate_requires_llama_server_basename(self):
        """S-03：任意可执行文件（evil.exe）不再能作为 server_exe。"""
        evil = _make(self.tmp / "evil.exe")
        out = llama_bin.validate_server_exe(str(evil), root=self.tmp, is_win=True)
        self.assertFalse(out["ok"])
        self.assertIn("llama-server 开头", out["error"])
        # 允许带后缀变体，但必须是 llama-server* + .exe
        variant = _make(self.tmp / "llama-server-cuda.exe")
        self.assertTrue(llama_bin.validate_server_exe(str(variant), root=self.tmp, is_win=True)["ok"])
        if os.name != "nt":
            evil_sh = _make(self.tmp / "evil", executable=True)
            out = llama_bin.validate_server_exe(str(evil_sh), root=self.tmp, is_win=False)
            self.assertFalse(out["ok"])
            self.assertIn("llama-server 开头", out["error"])

    def test_relative_path_is_resolved_against_root(self):
        exe = _make(self.tmp / "bin" / "custom" / "llama-server.exe")
        rel = str(Path("bin") / "custom" / "llama-server.exe")
        out = llama_bin.validate_server_exe(rel, root=self.tmp, is_win=True)
        self.assertTrue(out["ok"])
        self.assertEqual(Path(out["path"]).resolve(), exe.resolve())
        self.assertEqual(out["raw"], rel)

    def test_linux_executable_bit(self):
        if os.name == "nt":
            self.skipTest("Windows 上没有 POSIX 执行位")
        exe = _make(self.tmp / "llama-server", executable=False)
        out = llama_bin.validate_server_exe(str(exe), root=self.tmp, is_win=False)
        self.assertFalse(out["ok"])
        self.assertIn("不可执行", out["error"])
        exe.chmod(0o755)
        self.assertTrue(llama_bin.validate_server_exe(str(exe), root=self.tmp, is_win=False)["ok"])

    def test_posix_suffix_whitelist(self):
        if os.name == "nt":
            self.skipTest("只在 POSIX 验证无后缀/.bin 白名单")
        plain = _make(self.tmp / "llama-server", executable=True)
        binned = _make(self.tmp / "llama-server.bin", executable=True)
        self.assertTrue(llama_bin.validate_server_exe(str(plain), root=self.tmp, is_win=False)["ok"])
        self.assertTrue(llama_bin.validate_server_exe(str(binned), root=self.tmp, is_win=False)["ok"])
        for name in ("llama-server.exe", "llama-server-v1.2", "llama-server.txt"):
            bad = _make(self.tmp / name, executable=True)
            out = llama_bin.validate_server_exe(str(bad), root=self.tmp, is_win=False)
            self.assertFalse(out["ok"], name)
            self.assertIn(".bin", out["error"], name)

    def test_auto_uses_backend_preference_then_order(self):
        vk = _make(self.tmp / "bin" / "vulkan" / "llama-server.exe")
        cu = _make(self.tmp / "bin" / "cuda" / "llama-server.exe")
        got = llama_bin.auto_server_exe({"gpu": {"backend": "vulkan"}}, root=self.tmp, is_win=True)
        self.assertEqual(got, vk)
        got = llama_bin.auto_server_exe({"gpu": {"backend": ""}}, root=self.tmp, is_win=True)
        self.assertEqual(got, cu)

    def test_server_info_reports_file_and_running_version(self):
        exe = _make(self.tmp / "llama-server.exe")
        values = {"llama": {"server_exe": str(exe)}, "server": {"port": 8080}}
        with mock.patch.object(llama_bin, "probe_version",
                               return_value={"version": "1.1.1-dev (build 13171, commit 88405c1af)",
                                             "raw": "", "error": ""}):
            info = llama_bin.server_info(values, root=self.tmp, is_win=True, probe=True,
                                         http_get=lambda url: {"build_info": "b13171-88405c1af"})
        self.assertTrue(info["ok"])
        self.assertEqual(info["source"], "config")
        self.assertTrue(info["exists"])
        self.assertTrue(info["executable"])
        self.assertTrue(info["running"])
        self.assertEqual(info["running_version"], "b13171-88405c1af")
        self.assertTrue(info["matches_running"])
        self.assertEqual(info["version"], "1.1.1-dev (build 13171, commit 88405c1af)")

    def test_server_info_default_does_not_probe(self):
        """S-03：默认 probe=False，GET /api/llama 只读状态，不执行配置的 exe。"""
        exe = _make(self.tmp / "llama-server.exe")
        values = {"llama": {"server_exe": str(exe)}, "server": {"port": 8080}}
        with mock.patch.object(llama_bin, "probe_version") as probe, \
             mock.patch.object(llama_bin.subprocess, "run") as run:
            info = llama_bin.server_info(values, root=self.tmp, is_win=True,
                                         http_get=lambda url: {})
        probe.assert_not_called()
        run.assert_not_called()
        self.assertEqual(info["version"], "")
        self.assertEqual(info["version_raw"], "")
        self.assertTrue(info["executable"])
        self.assertEqual(info["error"], "")

    def test_server_info_reports_directory_not_executable(self):
        as_dir = self.tmp / "llama-server.exe"
        as_dir.mkdir()
        values = {"llama": {"server_exe": str(as_dir)}, "server": {"port": 8080}}
        with mock.patch.object(llama_bin, "probe_version") as probe:
            info = llama_bin.server_info(values, root=self.tmp, is_win=True,
                                         http_get=lambda url: {})
        probe.assert_not_called()
        self.assertTrue(info["exists"], "目录确实存在")
        self.assertFalse(info["executable"])
        self.assertIn("常规文件", info["error"])
        self.assertIn("目录", info["error"])

    def test_server_info_strict_config_does_not_fall_back_to_auto(self):
        auto = _make(self.tmp / "bin" / "cuda" / "llama-server.exe")
        missing = self.tmp / "custom" / "missing.exe"
        values = {"llama": {"server_exe": str(missing)}, "gpu": {"backend": "cuda"}}
        info = llama_bin.server_info(values, root=self.tmp, is_win=True,
                                     probe=False, http_get=lambda url: {})
        self.assertEqual(info["source"], "config")
        self.assertFalse(info["exists"])
        self.assertIn("找不到", info["error"])
        self.assertNotEqual(Path(info["path"] or ""), auto)
        self.assertEqual(Path(info["path"]), missing)

    def test_server_info_auto_not_found(self):
        info = llama_bin.server_info({}, root=self.tmp, is_win=True,
                                     probe=False, http_get=lambda url: {})
        self.assertEqual(info["source"], "auto")
        self.assertFalse(info["exists"])
        self.assertEqual(info["path"], "")
        self.assertIn("没有找到", info["error"])

    def test_pool_mode_uses_a_running_pool_instance(self):
        exe = _make(self.tmp / "llama-server.exe")
        values = {"llama": {"server_exe": str(exe)}, "server": {"port": 8080},
                  "pool": {"enabled": "true", "models": "base", "port_base": "18081"}}
        with mock.patch.object(llama_bin, "probe_version",
                               return_value={"version": "1.1.1-dev (build 13171, commit 88405c1af)",
                                             "raw": "", "error": ""}):
            info = llama_bin.server_info(
                values, root=self.tmp, is_win=True, probe=True,
                http_get=lambda url: {"build_info": "b13171-88405c1af"}
                if ":18081/props" in url else {})
        self.assertTrue(info["running"])
        self.assertEqual(info["running_version"], "b13171-88405c1af")
        self.assertTrue(info["matches_running"])

    def test_matches_running_compares_build_and_commit(self):
        self.assertTrue(llama_bin._matches_running(
            "1.1.1-dev (build 13171, commit 88405c1af)", "b13171-88405c1af"))
        self.assertFalse(llama_bin._matches_running(
            "1.1.1-dev (build 13171, commit 88405c1af)", "b13000-0000000aa"))
        self.assertFalse(llama_bin._matches_running(
            "1.1.1-dev (build 13171, commit 88405c1af)", "b13171-0000000aa"))
        self.assertIsNone(llama_bin._matches_running("", "b13171-88405c1af"))


class VersionProbeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="llama-ver-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        llama_bin._VERSION_CACHE.clear()

    def test_probe_parses_and_caches(self):
        exe = _make(self.tmp / "llama-server.exe")
        done = SimpleNamespace(stdout=b"version: 9.9.9 (build 123, commit abcdef0)\nbuilt with test\n",
                               stderr=b"")
        with mock.patch.object(llama_bin.subprocess, "run", return_value=done) as run:
            first = llama_bin.probe_version(exe, is_win=True)
            second = llama_bin.probe_version(exe, is_win=True)
        self.assertEqual(first["version"], "9.9.9 (build 123, commit abcdef0)")
        self.assertEqual(second["version"], first["version"])
        self.assertEqual(run.call_count, 1)

    def test_probe_timeout_and_missing_output(self):
        exe = _make(self.tmp / "llama-server.exe")
        with mock.patch.object(llama_bin.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired(["x"], 5)):
            out = llama_bin.probe_version(exe, is_win=True)
        self.assertIn("超时", out["error"])
        with mock.patch.object(llama_bin.subprocess, "run",
                               return_value=SimpleNamespace(stdout=b"", stderr=b"")):
            out = llama_bin.probe_version(exe, is_win=True)
        self.assertFalse(out["version"])
        self.assertIn("没有输出", out["error"])

    def test_probe_refuses_non_executable(self):
        bad = _make(self.tmp / "llama-server.txt", executable=False)
        with mock.patch.object(llama_bin.subprocess, "run") as run:
            out = llama_bin.probe_version(bad, is_win=True)
        self.assertIn("不可执行", out["error"])
        run.assert_not_called()

    def test_probe_refuses_wrong_basename_or_directory(self):
        """S-03：探测本身也只执行合法的 llama-server* 常规文件。"""
        evil = _make(self.tmp / "evil.exe")
        as_dir = self.tmp / "llama-server-dir.exe"
        as_dir.mkdir()
        with mock.patch.object(llama_bin.subprocess, "run") as run:
            out = llama_bin.probe_version(evil, is_win=True)
            self.assertFalse(out["version"])
            self.assertIn("llama-server 开头", out["error"])
            out = llama_bin.probe_version(as_dir, is_win=True)
            self.assertFalse(out["version"])
            self.assertIn("不可执行", out["error"])
        run.assert_not_called()


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="llama-scan-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_scan_controlled_locations_without_executing(self):
        a = _make(self.tmp / "bin" / "cuda-b12531-backup" / "llama-server.exe")
        b = _make(self.tmp / "bin" / "cuda" / "llama-server.exe")
        cur = _make(self.tmp / "versions" / "b13000" / "llama-server.exe")
        _make(self.tmp / "bin" / "cuda" / "not-llama.exe")
        with mock.patch.object(llama_bin.subprocess, "run") as run:
            out = llama_bin.scan_candidates({"llama": {"server_exe": str(cur)}},
                                           root=self.tmp, is_win=True)
        run.assert_not_called()
        paths = {c["path"] for c in out}
        self.assertEqual(paths, {str(a), str(b), str(cur)})
        labels = {c["label"] for c in out}
        self.assertIn(str(Path("bin") / "cuda" / "llama-server.exe"), labels)


class LlamaRouteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="llama-route-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.exe = _make(self.tmp / "llama-server.exe")
        self.h = _H()
        llama_bin._VERSION_CACHE.clear()

    def test_get_routes(self):
        calls = []

        def info(**kw):
            calls.append(kw)
            return {"ok": True, "configured": "", "path": str(self.exe), "version": "x"}

        A = SimpleNamespace(llama_info=info,
                            llama_scan=lambda: [{"path": str(self.exe)}])
        out = get_routes.get_llama_info(self.h, "/api/llama", {}, A)
        self.assertEqual(out[0], "json")
        self.assertEqual(out[1]["path"], str(self.exe))
        self.assertEqual(calls, [{"probe": False}], "GET /api/llama 必须显式不带 probe")
        out = get_routes.get_llama_scan(self.h, "/api/llama/scan", {}, A)
        self.assertEqual(out[1]["candidates"][0]["path"], str(self.exe))
        self.assertIn("/api/llama", get_routes.ROUTES)
        self.assertIn("/api/llama/scan", get_routes.ROUTES)

    def _A(self, old="", info=None, values=None):
        updates, backups, info_calls = [], [], []
        values = values if values is not None else ({"llama": {"server_exe": old}} if old else {})

        def llama_info(**kw):
            info_calls.append(kw)
            return dict(info or {"ok": True, "configured": str(self.exe), **kw})

        return SimpleNamespace(
            parse_conf=lambda: values,
            cfg_get=lambda vals, sec, key, default="": (vals.get(sec) or {}).get(key, default),
            validate_server_exe=lambda raw: llama_bin.validate_server_exe(raw, root=self.tmp, is_win=True),
            backup_conf=lambda: backups.append(1),
            update_conf=lambda upd: updates.append(upd),
            llama_info=llama_info,
            log=lambda msg: None,
        ), updates, backups, info_calls

    def test_save_and_clear(self):
        A, updates, backups, calls = self._A()
        out = post_sys.post_llama_server_exe(self.h, "/api/llama/server-exe",
                                             {"path": str(self.exe)}, A)
        self.assertEqual(out[0], "json")
        self.assertTrue(out[1]["ok"])
        self.assertTrue(out[1]["changed"])
        self.assertEqual(updates[0], {"llama": {"server_exe": str(self.exe)}})
        self.assertEqual(len(backups), 1)
        self.assertEqual(calls, [{"probe": False}], "保存接口只写配置，不探测版本")

        A, updates, backups, calls = self._A(old=str(self.exe))
        out = post_sys.post_llama_server_exe(self.h, "/api/llama/server-exe",
                                             {"path": str(self.exe)}, A)
        self.assertFalse(out[1]["changed"])
        self.assertEqual(updates, [])
        self.assertEqual(backups, [])
        self.assertEqual(calls, [{"probe": False}])

        A, updates, backups, calls = self._A(old=str(self.exe))
        out = post_sys.post_llama_server_exe(self.h, "/api/llama/server-exe",
                                             {"path": ""}, A)
        self.assertTrue(out[1]["changed"])
        self.assertEqual(updates[0], {"llama": {"server_exe": ""}})

    def test_save_rejects_bad_or_missing_path(self):
        A, updates, backups, _ = self._A()
        evil = _make(self.tmp / "evil.exe")
        as_dir = self.tmp / "llama-server-dir.exe"
        as_dir.mkdir()
        for payload in ({"path": str(self.tmp / "missing.exe")},
                        {"path": str(self.tmp / "llama-server.txt")},
                        {"path": str(evil)},
                        {"path": str(as_dir)},
                        {}):
            out = post_sys.post_llama_server_exe(self.h, "/api/llama/server-exe", payload, A)
            self.assertEqual(out[0], "error", payload)
        self.assertEqual(updates, [])
        self.assertEqual(backups, [])
        self.assertIn("/api/llama/server-exe", post_routes.ROUTES)
        self.assertIn("/api/llama/probe", post_routes.ROUTES)
        self.assertNotIn("post_15_tools_check", dir(post_sys))
        self.assertNotIn("post_15b_tools_confirm_request", dir(post_sys))

    def test_get_route_never_executes_configured_exe(self):
        """S-03 行为级：真走后端 server_info，GET 路不能调用 subprocess.run。"""
        values = {"llama": {"server_exe": str(self.exe)}, "server": {"port": 8080}}
        A = SimpleNamespace(
            llama_info=lambda **kw: llama_bin.server_info(
                values, root=self.tmp, is_win=True, http_get=lambda url: {}, **kw))
        with mock.patch.object(llama_bin.subprocess, "run") as run:
            out = get_routes.get_llama_info(self.h, "/api/llama", {}, A)
        run.assert_not_called()
        self.assertEqual(out[1]["version"], "")
        self.assertTrue(out[1]["executable"])

    def test_probe_route_executes_once_and_parses_version(self):
        """S-03 行为级：只有 POST /api/llama/probe 才执行一次 `--version`。"""
        values = {"llama": {"server_exe": str(self.exe)}, "server": {"port": 8080}}
        A = SimpleNamespace(
            llama_info=lambda **kw: llama_bin.server_info(
                values, root=self.tmp, is_win=True, http_get=lambda url: {}, **kw))
        done = SimpleNamespace(
            stdout=b"version: 9.9.9 (build 123, commit abcdef0)\n", stderr=b"")
        with mock.patch.object(llama_bin.subprocess, "run", return_value=done) as run:
            out = post_routes.post_llama_probe(self.h, "/api/llama/probe", {}, A)
        self.assertEqual(out[0], "json")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args[0][0], [str(self.exe), "--version"])
        self.assertEqual(out[1]["version"], "9.9.9 (build 123, commit abcdef0)")

    def test_scan_route_never_executes(self):
        A = SimpleNamespace(llama_scan=lambda: [{"path": str(self.exe)}])
        with mock.patch.object(llama_bin.subprocess, "run") as run:
            get_routes.get_llama_scan(self.h, "/api/llama/scan", {}, A)
        run.assert_not_called()


class PickServerKindTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pick-server-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.exe = _make(self.tmp / "llama-server.exe")
        self.h = _H()

    def test_kind_and_windows_filter(self):
        self.assertIn("server", pickfile.KINDS)
        self.assertIn("server", pickfile.TITLES)
        run = SimpleNamespace(returncode=0, stdout=(str(self.exe) + "\n").encode("utf-8"),
                              stderr=b"")
        with mock.patch.object(pickfile, "IS_WIN", True), \
             mock.patch.object(pickfile.shutil, "which", return_value="powershell.exe"), \
             mock.patch.object(pickfile.subprocess, "run", return_value=run) as spy:
            out = pickfile.pick_file("server", self.tmp, "t")
        self.assertTrue(out["ok"])
        env = spy.call_args[1]["env"]
        self.assertIn("*.exe", env["TLH_PICK_FILTER"])
        self.assertNotIn("*.gguf", env["TLH_PICK_FILTER"])

    def test_route_accepts_server_kind(self):
        A = SimpleNamespace(
            PICK_FILE_KINDS=pickfile.KINDS,
            pick_file=lambda kind, start_dir="", title="": {"ok": True, "path": str(self.exe)},
            validate_server_exe=lambda raw: llama_bin.validate_server_exe(raw, root=self.tmp, is_win=True),
        )
        out = post_sys.post_pick_file(self.h, "/api/pick-file", {"kind": "server"}, A)
        self.assertEqual(out[0], "json")
        self.assertTrue(out[1]["ok"])
        self.assertEqual(out[1]["path"], str(self.exe))

    def test_route_rejects_non_exe_as_server(self):
        bad = self.tmp / "llama-server.txt"
        bad.write_bytes(b"")
        A = SimpleNamespace(
            PICK_FILE_KINDS=pickfile.KINDS,
            pick_file=lambda kind, start_dir="", title="": {"ok": True, "path": str(bad)},
            validate_server_exe=lambda raw: llama_bin.validate_server_exe(raw, root=self.tmp, is_win=True),
        )
        out = post_sys.post_pick_file(self.h, "/api/pick-file", {"kind": "server"}, A)
        self.assertEqual(out[0], "error")

    def test_route_rejects_wrong_basename_and_directory(self):
        """S-03：pick-file kind=server 与 server-exe 用同一校验（拒非 llama-server*/目录）。"""
        evil = _make(self.tmp / "evil.exe")
        as_dir = self.tmp / "llama-server-dir.exe"
        as_dir.mkdir()

        def _call(path):
            A = SimpleNamespace(
                PICK_FILE_KINDS=pickfile.KINDS,
                pick_file=lambda kind, start_dir="", title="": {"ok": True, "path": str(path)},
                validate_server_exe=lambda raw: llama_bin.validate_server_exe(
                    raw, root=self.tmp, is_win=True),
            )
            return post_sys.post_pick_file(self.h, "/api/pick-file", {"kind": "server"}, A)

        out = _call(evil)
        self.assertEqual(out[0], "error")
        self.assertIn("llama-server 开头", out[1])
        out = _call(as_dir)
        self.assertEqual(out[0], "error")
        self.assertIn("文件不存在", out[1])
        self.assertFalse(as_dir.is_file())


class LauncherScriptTest(unittest.TestCase):
    def test_scripts_and_config_include_server_exe(self):
        self.assertIn("Read-Ini $ConfPath", PS1)
        self.assertIn("'llama' 'server_exe'", PS1)
        self.assertIn("Resolve-Rel $ServerExeRaw", PS1)
        self.assertIn("-PrintServer", PS1)
        self.assertIn("配置的 [llama] server_exe 不存在或不是文件", PS1)
        if SH:
            self.assertIn("gv llama server_exe", SH)
            self.assertIn("配置的 [llama] server_exe 不可用", SH)
            self.assertIn("--print-server", SH)
        self.assertIn("[llama]", EXAMPLE)
        self.assertIn("server_exe =", EXAMPLE)
        self.assertIn('"llama"', RESERVED)

    @unittest.skipUnless(os.name == "nt" and _find_powershell(), "需要 Windows PowerShell")
    def test_windows_print_server_explicit_and_missing(self):
        conf = self.tmp_conf = Path(tempfile.mkdtemp(prefix="llama-ps-"))
        self.addCleanup(lambda: shutil.rmtree(conf, ignore_errors=True))
        # 启动器侧只要求常规文件 + .exe（不做 basename 限制），但这里用 llama-server*
        # 命名与 API 校验口径保持一致，避免将来收紧时互相打脸。
        exe = _make(conf / "llama-server-custom.exe")
        cfg = conf / "llama.conf.ini"
        cfg.write_text("[llama]\nserver_exe = %s\n" % exe, encoding="utf-8")
        ps = _find_powershell()
        proc = subprocess.run([ps, "-NoProfile", "-ExecutionPolicy", "Bypass",
                               "-File", str(ROOT / "scripts" / "start-llama.ps1"),
                               "-PrintServer", "-ConfOverride", str(cfg)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=60, cwd=str(ROOT))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(Path(proc.stdout.strip()), exe)

        cfg.write_text("[llama]\nserver_exe = %s\n" % (conf / "llama-server-missing.exe"), encoding="utf-8")
        proc = subprocess.run([ps, "-NoProfile", "-ExecutionPolicy", "Bypass",
                               "-File", str(ROOT / "scripts" / "start-llama.ps1"),
                               "-PrintServer", "-ConfOverride", str(cfg)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=60, cwd=str(ROOT))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("找不到 llama-server.exe", proc.stderr)

    @unittest.skipUnless(os.name != "nt" and _find_bash() and SH, "需要 POSIX bash 与 Linux 启动器")
    def test_bash_print_server_strict(self):
        bash = _find_bash()
        tmp = Path(tempfile.mkdtemp(prefix="llama-sh-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        exe = _make(tmp / "custom" / "llama-server", executable=True)
        conf = tmp / "llama.conf.ini"
        conf.write_text("[llama]\nserver_exe = %s\n" % exe, encoding="utf-8")
        env = dict(os.environ, LLAMA_CPP_ROOT=str(tmp), LLAMA_PANEL_CONF=str(conf))
        proc = subprocess.run([bash, str(ROOT / "scripts" / "start-llama.sh"),
                               "--print-server"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60,
                              cwd=str(ROOT), env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), str(exe))

        auto = _make(tmp / "bin" / "cuda" / "llama-server", executable=True)
        conf.write_text("[gpu]\nbackend = cuda\n[llama]\nserver_exe = /tmp/missing-llama\n",
                        encoding="utf-8")
        proc = subprocess.run([bash, str(ROOT / "scripts" / "start-llama.sh"),
                               "--print-server"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60,
                              cwd=str(ROOT), env=env)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("配置的 [llama] server_exe 不可用", proc.stderr)
        self.assertNotEqual(proc.stdout.strip(), str(auto))


class ChatSettingsGuardTest(unittest.TestCase):
    def test_settings_has_llama_block_and_handlers(self):
        for needle in ("sLlamaExe", "sPickLlama", "sScanLlama", "sUseLlamaScan",
                       "sSaveLlama", "sSaveRestartLlama", "sLlamaHint",
                       'window.pickFile("server"', "/api/llama/server-exe",
                       "/api/llama/probe", "/api/llama/scan", "/api/restart"):
            self.assertIn(needle, CHAT_SETTINGS)
        for key in ("llama.cpp 可执行文件", "留空 = 自动探测", "保存并重启",
                    "文件版本：{version}", "正在重启 llama-server…"):
            self.assertIn(key, CHAT_I18N)
        self.assertIn("kind == \"server\"", PICK_CS)
        self.assertIn("*.exe", PICK_CS)
        self.assertIn(".fld .rowline[hidden]{display:none}", CHAT_CSS)

    def test_version_probe_is_explicit_post(self):
        """S-03 前端守卫：打开设置/保存后/重启后都显式 POST probe；不再用 GET 触发执行。"""
        self.assertIn('apiPost("/api/llama/probe", {})', CHAT_SETTINGS)
        self.assertNotIn('apiGet("/api/llama")', CHAT_SETTINGS)
        self.assertGreaterEqual(CHAT_SETTINGS.count('apiPost("/api/llama/probe", {})'), 3,
                                "打开设置、保存后、重启后应各有一处显式探测")
        self.assertGreaterEqual(CHAT_SETTINGS.count("probeLlamaInfo("), 2)
        # 保存仍走 server-exe（只校验+写配置），保存并重启仍走 /api/restart
        self.assertIn("/api/llama/server-exe", CHAT_SETTINGS)
        self.assertIn("/api/restart", CHAT_SETTINGS)
        # 「保存并重启」按钮与提示保留
        self.assertIn("sSaveRestartLlama", CHAT_SETTINGS)
        self.assertIn("保存并重启", CHAT_SETTINGS)


if __name__ == "__main__":
    unittest.main()
