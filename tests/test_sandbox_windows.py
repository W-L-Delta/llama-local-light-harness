# -*- coding: utf-8 -*-
"""Windows 沙箱适配器：AppContainer 边界、C: 别名 cwd、子进程继承、资源回收。

S-01 回归（test_zz_cleanup_lifecycle）覆盖本安装级状态记录、cleanup teardown、
cleanup 幂等与重建、启动清理按状态文件回收，以及「不动 host 已有 TLH profile」。
S-06 回归（test_ampersand_workspace_no_injection / test_junction_helpers_avoid_subprocess）
覆盖含 ``&`` 的工作区路径：别名 junction 必须走 Win32 API 精确指向完整工作区，
建/删 alias 不得调用 cmd.exe / mklink / rmdir（无命令注入、无额外文件/命令）。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

if sys.platform == "win32":
    import winreg

    from core import sandbox as sandbox_pkg
    from core.sandbox import engine as sandbox_engine
    from core.sandbox import win as win_mod
    from core.sandbox import win_alias, win_profiles
    from core.sandbox.contract import RunSpec
    from core.sandbox.win import WindowsBackend

    MAP_KEY = (r"Software\Classes\Local Settings\Software\Microsoft\Windows"
               r"\CurrentVersion\AppContainer\Mappings")
    TLH_PREFIXES = ("tlhsandbox", "tlhprobe")

    # 状态文件里故意混入的无关记录（测试 cleanup 只清本进程创建的 profile）。
    _FAKE_STATE_NAME = "TLHSandbox" + hashlib.sha256(b"unrelated-state-record").hexdigest()[:24]
    _FAKE_SID = "S-1-15-2-101-102-103-104-105-106-107"


def _mapping_entries():
    """独立读 HKCU AppContainer Mappings（不借被测模块的解析）。"""
    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MAP_KEY) as root:
            index = 0
            while True:
                try:
                    sid = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                moniker = ""
                try:
                    with winreg.OpenKey(root, sid) as sub:
                        moniker = str(winreg.QueryValueEx(sub, "Moniker")[0])
                except OSError:
                    pass
                out[str(sid)] = moniker
    except OSError:
        pass
    return out


def _tlh_mappings():
    return {sid: moniker for sid, moniker in _mapping_entries().items()
            if moniker.lower().startswith(TLH_PREFIXES)}


def _alias_junction_names():
    try:
        root = win_mod._alias_root()
        if not root.is_dir():
            return set()
        return {p.name for p in root.iterdir() if win_mod._is_junction(p)}
    except OSError:
        return set()


def _sid_in_acl(path, sid):
    """用 icacls 输出判断路径上是否还有该 SID 的 ACE（独立于被测 helper）。"""
    try:
        r = subprocess.run([win_mod._icacls(), str(path)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60,
                           creationflags=win_mod.CREATE_NO_WINDOW)
    except Exception:  # noqa: BLE001
        return False
    return sid in (r.stdout or "")


def _link_target(path):
    raw = os.readlink(path)
    for prefix in ("\\\\?\\", "\\??\\"):
        if raw.startswith(prefix):
            return raw[len(prefix):]
    return raw


@unittest.skipUnless(sys.platform == "win32", "Windows AppContainer is Windows-only")
class WindowsSandboxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 记录 host 现状：测试只允许动自己创建的 2 个 profile / alias。
        cls._host_mappings_before = set(_mapping_entries())
        cls._host_tlh_before = _tlh_mappings()
        cls._host_junctions_before = _alias_junction_names()
        cls._old_state_file = win_profiles.STATE_FILE

        cls.backend = WindowsBackend()
        cls.probe = cls.backend.probe()
        if not cls.probe.features.get("fs_isolation"):
            raise unittest.SkipTest("AppContainer 不可用：" + str(cls.probe.reasons))
        # 用仓库所在盘的临时目录，覆盖“工作区在 D:/ 数据盘”的路径。
        cls.root = Path(tempfile.mkdtemp(prefix=".tlh-sandbox-win-", dir=str(ROOT)))
        # 状态文件也放临时目录：绝不读写真实安装的 panel/data/sandbox-profiles.json。
        cls.state_file = cls.root / "sandbox-profiles.json"
        win_profiles.STATE_FILE = cls.state_file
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
        problems = []
        backend = getattr(cls, "backend", None)
        if backend is not None:
            try:
                stats = backend.cleanup()
                if stats.get("errors"):
                    problems.append("cleanup errors: " + "; ".join(
                        str(e) for e in stats["errors"]))
                if stats.get("profiles_failed"):
                    problems.append(f"cleanup failed profiles: {stats['profiles_failed']}")
            except Exception as exc:  # noqa: BLE001
                problems.append(f"tearDownClass cleanup 异常：{type(exc).__name__}: {exc}")

        # 1) host 在运行前已有的 TLH profile / alias 不能被误删（当前 host 基线为 0）。
        host_tlh = getattr(cls, "_host_tlh_before", None)
        if host_tlh is not None:
            now_tlh = _tlh_mappings()
            missing = set(host_tlh) - set(now_tlh)
            if missing:
                problems.append(f"误删 host 已有 TLH profile：{sorted(missing)}")
        all_before = getattr(cls, "_host_mappings_before", None)
        if all_before is not None:
            missing_all = set(all_before) - set(_mapping_entries())
            if missing_all:
                problems.append(f"误删 host 已有 AppContainer mapping：{sorted(missing_all)}")
        jbefore = getattr(cls, "_host_junctions_before", None)
        if jbefore is not None:
            missing_j = set(jbefore) - _alias_junction_names()
            if missing_j:
                problems.append(f"误删 host 已有 alias junction：{sorted(missing_j)}")

        # 2) 测试自己的 2 个 profile / alias 必须清零（只按测试路径推导，避免误伤
        #    同时段其它进程可能新建的 profile）。
        test_names = set()
        test_aliases = set()
        for attr in ("ws", "ws2", "ws_amp"):
            ws = getattr(cls, attr, None)
            if ws is not None:
                key = os.path.normcase(os.path.abspath(str(ws)))
                test_names.add(win_mod._profile_name(key).lower())
                test_aliases.add(hashlib.sha256(key.encode("utf-8")).hexdigest()[:24])
        monikers = {str(m).lower() for m in _mapping_entries().values()}
        leftover = test_names & monikers
        if leftover:
            problems.append(f"测试后仍残留 profile mapping：{sorted(leftover)}")
        leftover_alias = test_aliases & _alias_junction_names()
        if leftover_alias:
            problems.append(f"测试后仍残留 alias junction：{sorted(leftover_alias)}")
        state_file = getattr(cls, "state_file", None)
        if state_file and state_file.exists():
            try:
                records = json.loads(state_file.read_text(encoding="utf-8")).get("profiles") or {}
            except Exception as exc:  # noqa: BLE001
                problems.append(f"状态文件损坏：{type(exc).__name__}: {exc}")
                records = {}
            leftover_state = {n for n in records if n.lower() in test_names}
            if leftover_state:
                problems.append(f"状态文件残留测试记录：{sorted(leftover_state)}")

        root = getattr(cls, "root", None)
        if root:
            shutil.rmtree(root, ignore_errors=True)
        old_state = getattr(cls, "_old_state_file", None)
        if old_state is not None:
            win_profiles.STATE_FILE = old_state
        if problems:
            raise AssertionError("；".join(problems))

    def _run(self, tool, args, permission="full", level="L2"):
        return self.backend.run(RunSpec(
            tool=tool, args=args, workspace=str(self.ws), permission=permission,
            sandbox_level=level, timeout=60))

    def test_probe_reports_appcontainer(self):
        self.assertTrue(self.probe.features["fs_isolation"])
        self.assertTrue(self.probe.features["net_isolation"])
        self.assertEqual(self.probe.backend, "windows_appcontainer")

    def test_inside_read_write_shell(self):
        r = self._run("read_file", {"path": "inside.txt"}, "read")
        self.assertTrue(r.get("ok"), r)
        self.assertIn("inside sandbox", str(r.get("output")))

        r = self._run("write_file", {"path": "written.txt", "content": "written 你好"}, "write")
        self.assertTrue(r.get("ok"), r)
        self.assertEqual((self.ws / "written.txt").read_text(encoding="utf-8"), "written 你好")

        # shell cwd 在系统盘别名；外部命令（cmd/powershell）也要能跑。
        # 不用 PowerShell 的 Get-Location：Windows Server 2022 的
        # Windows PowerShell 5.1 在 AppContainer 下会因 C:\ 根不可读而丢模块
        # （PowerShell #27253；Windows 11 26H2/build 26300+ 已修），cmd.exe 更稳。
        r = self._run("run_command", {"command": "cmd.exe /c cd; cmd.exe /c echo child-ok"})
        self.assertTrue(r.get("ok"), r)
        out = str(r.get("output"))
        self.assertIn("C:\\TLH-Sandbox", out)
        self.assertIn("child-ok", out)

        # cwd 在 C: 别名，但绝对的工作区路径仍应可用（真实工作区 ACL 仍在）。
        p = str(self.ws / "inside.txt").replace("'", "''")
        r = self._run("run_command", {"command": "cmd.exe /c type \"%s\"" % p})
        self.assertIn("inside sandbox", str(r.get("output")), r)

    def test_outside_read_write_blocked(self):
        r = self._run("read_file", {"path": str(self.outside / "secret.txt")}, "full")
        self.assertFalse(r.get("ok"), r)

        target = self.outside / "escaped.txt"
        target.unlink(missing_ok=True)
        r = self._run("write_file", {"path": str(target), "content": "escaped"}, "full")
        self.assertFalse(r.get("ok"), r)
        self.assertFalse(target.exists())

    def test_other_workspace_blocked(self):
        # 两个工作区各有一个 AppContainer profile；别名根目录的 ACL 不能把 SID
        # 传播到别的 workspace 目标（否则沙箱之间会互相读）。
        r = self.backend.run(RunSpec(
            tool="read_file", args={"path": "other.txt"}, workspace=str(self.ws2),
            permission="read", sandbox_level="L2", timeout=60))
        self.assertTrue(r.get("ok"), r)
        r = self._run("read_file", {"path": str(self.ws2 / "other.txt")}, "full")
        self.assertFalse(r.get("ok"), r)
        target = self.ws2 / "cross-write.txt"
        target.unlink(missing_ok=True)
        r = self._run("write_file", {"path": str(target), "content": "cross"}, "full")
        self.assertFalse(r.get("ok"), r)
        self.assertFalse(target.exists())

    def test_child_process_cannot_write_outside(self):
        target = self.outside / "child-escape.txt"
        target.unlink(missing_ok=True)
        script = self.ws / "child_escape.py"
        script.write_text(
            "from pathlib import Path\n"
            "Path(%r).write_text('escaped')\n" % str(target), encoding="utf-8")
        r = self._run("run_command", {"command": '"%s" "%s"' % (sys.executable, script)})
        self.assertTrue(r.get("ok"), r)
        self.assertFalse(target.exists())

    # ---- S-06 回归：工作区路径含 & 时不得把路径拼进 cmd 命令行（无命令注入）。----
    def test_ampersand_workspace_no_injection(self):
        """含 ``&`` 的工作区：别名必须精确指向完整路径，且不执行任何 cmd 命令。

        无害 PoC：工作区为 ``<root>/a&b``（``&`` 后只有字符 ``b``，不是可执行命令）。
        旧实现 ``cmd /c mklink /J <alias> <ws>`` 会把无空格路径在 ``&`` 处切成命令：
        mklink 指向截断的 ``<root>/a``，并尝试执行 ``b``。新实现走 Win32 reparse
        point API，必须同时满足：
        1) junction 精确指向 ``a&b`` 完整路径，read/write/shell 正常；
        2) 预置的旧别名被安全清理并重建（清理路径也不经过 cmd）；
        3) 整个建 profile/别名流程只调用 icacls（无 cmd/mklink/rmdir）；
        4) 根目录不出现截断目标 ``a`` 或其它额外文件。
        """
        ws = self.root / "a&b"
        ws.mkdir()
        (ws / "inside.txt").write_text("amp workspace\n", encoding="utf-8")
        self.__class__.ws_amp = ws
        ws_key = os.path.normcase(os.path.abspath(str(ws)))
        alias = win_mod._alias_path(ws_key)

        # 预置一个指向别处的旧别名：走 _ensure_alias 的清理+重建路径。
        stale = self.root / "stale-target"
        stale.mkdir()
        alias_root = win_mod._alias_root()
        alias_root.mkdir(parents=True, exist_ok=True)
        win_mod._create_junction(str(alias), str(stale))
        self.assertTrue(win_mod._is_junction(alias))
        self.assertEqual(
            os.path.normcase(os.path.abspath(win_mod._junction_target(alias))),
            os.path.normcase(os.path.abspath(str(stale))))

        calls = []
        real_run = subprocess.run

        def spy(args, *a, **kw):
            if isinstance(args, (list, tuple)):
                calls.append([str(x) for x in args])
            else:
                calls.append([str(args)])
            return real_run(args, *a, **kw)

        def run(tool, args, permission):
            return self.backend.run(RunSpec(
                tool=tool, args=args, workspace=str(ws), permission=permission,
                sandbox_level="L2", timeout=60))

        with mock.patch.object(win_mod.subprocess, "run", spy):
            r = run("read_file", {"path": "inside.txt"}, "read")
            self.assertTrue(r.get("ok"), r)
            self.assertIn("amp workspace", str(r.get("output")))
            r = run("write_file", {"path": "amp-written.txt", "content": "amp ok"}, "write")
            self.assertTrue(r.get("ok"), r)
            r = run("run_command", {"command": "cmd.exe /c cd"}, "full")
            self.assertTrue(r.get("ok"), r)

        self.assertEqual((ws / "amp-written.txt").read_text(encoding="utf-8"), "amp ok")
        self.assertIn(str(alias), str(r.get("output")), "shell cwd 应为别名 junction")
        prof = win_mod._PROFILES.get(ws_key)
        self.assertIsNotNone(prof, "a&b 工作区未建 profile")
        self.assertEqual(prof.alias, str(alias))
        self.assertTrue(win_mod._is_junction(alias))
        self.assertEqual(
            os.path.normcase(os.path.abspath(win_mod._junction_target(alias))), ws_key,
            "junction 必须指向完整的 a&b 工作区（而不是 & 截断后的路径）")
        self.assertEqual(
            os.path.normcase(os.path.abspath(_link_target(alias))), ws_key)
        # 没有被截断出来的额外目录/文件；根目录只有 setUpClass + 本用例的已知条目。
        self.assertFalse((self.root / "a").exists(), "& 被当成命令分隔符：出现截断目标 a")
        self.assertEqual(
            sorted(p.name for p in self.root.iterdir()),
            sorted(["ws", "ws2", "outside", "a&b", "stale-target",
                    "sandbox-profiles.json"]),
            "含 & 路径建别名时产生了额外文件/目录")

        # 全程只允许 icacls（_grant），不得出现 cmd.exe / mklink / rmdir。
        self.assertTrue(calls, "预期有 icacls 授权调用")
        for args in calls:
            self.assertIn(os.path.basename(args[0]).lower(), ("icacls", "icacls.exe"), args)
            lowered = [x.lower() for x in args]
            self.assertNotIn("mklink", lowered, args)
            self.assertNotIn("rmdir", lowered, args)
            self.assertFalse(
                any(x.endswith("cmd.exe") or x == "cmd" for x in lowered), args)
        self.assertFalse(
            [c for c in calls if any("mklink" in x.lower() or "rmdir" in x.lower() for x in c)],
            "S-06：别名路径仍在调用 cmd/mklink/rmdir")

        # 收尾：只清本用例的 profile/alias/ACE（不跑 cleanup_all，不动 host）。
        sid = prof.sid
        self.assertIn(sid, _tlh_mappings())
        stats = self.backend.cleanup()
        self.assertEqual(stats.get("errors"), [], stats)
        self.assertGreaterEqual(stats.get("profiles_deleted", 0), 1, stats)
        self.assertNotIn(sid, _tlh_mappings())
        self.assertFalse(os.path.lexists(alias))
        self.assertNotIn(ws_key, win_mod._PROFILES)

    def test_junction_helpers_avoid_subprocess(self):
        """S-06 单元级：建/删 junction 走 Win32 API + os.rmdir，不调用任何外部命令。"""
        src = Path(win_alias.__file__).read_text(encoding="utf-8")
        self.assertNotIn('"mklink"', src, "S-06：别名创建不得再走 cmd mklink")
        self.assertNotIn('"/c"', src, "S-06：不得再通过 cmd /c 做别名操作")
        self.assertNotIn('"rmdir"', src, "S-06：旧别名清理不得再走 cmd rmdir")
        target = self.root / "unit-target&x"
        target.mkdir()
        alias_root = win_mod._alias_root()
        root_existed = alias_root.is_dir()
        alias_root.mkdir(parents=True, exist_ok=True)
        alias = alias_root / ("p2unit" + uuid.uuid4().hex[:18])
        try:
            # reparse data 里必须原样包含完整目标路径（& 不被转义/截断）。
            payload = win_mod._mount_point_reparse_data(str(target))
            self.assertIn(("\\??\\" + os.path.abspath(str(target))).encode("utf-16-le"),
                          payload)
            self.assertIn(os.path.abspath(str(target)).encode("utf-16-le"), payload)
            with mock.patch.object(
                    win_mod.subprocess, "run",
                    side_effect=AssertionError("建 junction 不得调用外部命令")):
                win_mod._create_junction(str(alias), str(target))
            self.assertTrue(win_mod._is_junction(alias))
            self.assertEqual(
                os.path.normcase(os.path.abspath(win_mod._junction_target(alias))),
                os.path.normcase(os.path.abspath(str(target))))
            with mock.patch.object(
                    win_mod.subprocess, "run",
                    side_effect=AssertionError("删 junction 不得调用外部命令")):
                removed, err = win_mod._remove_alias(str(alias))
            self.assertTrue(removed, err)
            self.assertFalse(os.path.lexists(alias))
            self.assertTrue(target.is_dir(), "删除 junction 不能影响目标目录")
        finally:
            if os.path.lexists(alias):
                try:
                    os.rmdir(alias)
                except OSError:
                    pass
            if not root_existed:
                try:
                    alias_root.rmdir()
                except OSError:
                    pass

    # ---- S-01 回归：名字以 zz 开头排在最后，复用前面用例建好的 profile，
    #      避免重复授权 Python 目录拖慢测试；单独运行本用例也能自建 profile。----
    def test_zz_cleanup_lifecycle(self):
        r = self._run("read_file", {"path": "inside.txt"}, "read")
        self.assertTrue(r.get("ok"), r)
        r = self.backend.run(RunSpec(
            tool="read_file", args={"path": "other.txt"}, workspace=str(self.ws2),
            permission="read", sandbox_level="L2", timeout=60))
        self.assertTrue(r.get("ok"), r)

        ws_key = os.path.normcase(os.path.abspath(str(self.ws)))
        ws2_key = os.path.normcase(os.path.abspath(str(self.ws2)))
        prof = win_mod._PROFILES.get(ws_key)
        prof2 = win_mod._PROFILES.get(ws2_key)
        self.assertIsNotNone(prof, "ws 未创建 profile")
        self.assertIsNotNone(prof2, "ws2 未创建 profile")
        sid, sid2 = prof.sid, prof2.sid
        for value in (sid, sid2):
            self.assertRegex(value, r"^S-1-15-2(?:-\d+){7}$")

        # 1) run 之后：mapping / alias / workspace + 共享目录 ACL / 状态记录都在。
        maps = _tlh_mappings()
        self.assertEqual(maps.get(sid, "").lower(), prof.name.lower())
        self.assertEqual(maps.get(sid2, "").lower(), prof2.name.lower())
        for item in (prof, prof2):
            self.assertTrue(os.path.lexists(item.alias), item.alias)
            self.assertTrue(win_mod._is_junction(item.alias), item.alias)
        self.assertEqual(
            os.path.normcase(os.path.abspath(_link_target(prof.alias))), ws_key)
        self.assertEqual(
            os.path.normcase(os.path.abspath(_link_target(prof2.alias))), ws2_key)

        # 共享授权点两个 SID 都有；workspace 只授给自己的 SID（按 workspace 隔离）。
        shared_acl = [win_mod.PANEL_DIR, win_mod.PANEL_DIR / "core",
                      win_mod.PANEL_DIR / "app.py",
                      win_mod.PANEL_DIR / "core" / "sandbox" / "win.py",
                      win_mod._alias_root(), *win_mod._python_dirs()]
        workspace_acl = [(self.ws, sid), (self.ws2, sid2)]
        for path in shared_acl:
            self.assertTrue(_sid_in_acl(path, sid), f"缺少 SID ACE: {path}")
            self.assertTrue(_sid_in_acl(path, sid2), f"缺少 SID ACE: {path}")
        for path, value in workspace_acl:
            self.assertTrue(_sid_in_acl(path, value), f"缺少 workspace SID ACE: {path}")
        self.assertTrue(_sid_in_acl(prof.alias, sid), "alias 上缺少 SID ACE")
        self.assertTrue(_sid_in_acl(prof2.alias, sid2), "alias 上缺少 SID ACE")
        self.assertFalse(_sid_in_acl(self.ws, sid2), "ws 不应有 ws2 的 SID ACE")
        self.assertFalse(_sid_in_acl(self.outside, sid), "outside 不应有 SID ACE")

        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertEqual(state.get("version"), win_mod.STATE_VERSION)
        records = state.get("profiles") or {}
        for item in (prof, prof2):
            rec = records.get(item.name)
            self.assertIsNotNone(rec, f"状态文件缺少 {item.name}")
            self.assertEqual(rec["sid"], item.sid)
            self.assertEqual(os.path.normcase(rec["workspace"]),
                             os.path.normcase(item.workspace))
            self.assertEqual(rec["alias"], item.alias)
            self.assertTrue(rec.get("created"))

        # 识别逻辑：只把 tlhsandbox/tlhprobe 前缀的 mapping 当 TLH profile。
        tlh_names = {p["name"].lower() for p in win_mod._tlh_registry_profiles()}
        self.assertIn(prof.name.lower(), tlh_names)
        self.assertIn(prof2.name.lower(), tlh_names)
        junction_links = {link for link, _t in win_mod._list_alias_junctions()}
        self.assertIn(prof.alias, junction_links)
        self.assertIn(prof2.alias, junction_links)
        self.assertTrue(set(self._host_junctions_before).issubset(_alias_junction_names()))

        # 2) 状态文件里混入一条无关记录：cleanup 只清本进程创建的两个。
        records = dict(records)
        records[_FAKE_STATE_NAME] = {
            "name": _FAKE_STATE_NAME, "sid": _FAKE_SID,
            "workspace": str(self.root / "not-a-real-workspace"),
            "alias": str(win_mod._alias_root() / ("f" * 24)),
            "created": "2026-01-01T00:00:00+00:00",
        }
        self.assertTrue(win_mod._write_state_file(records, self.state_file))
        self.assertTrue(set(self._host_tlh_before).issubset(_tlh_mappings()))

        # 3) cleanup()：回收 ws/ws2 的 profile / alias / ACE；保留无关状态记录与 host 历史 profile。
        stats = self.backend.cleanup()
        self.assertEqual(stats.get("errors"), [], stats)
        self.assertEqual(stats.get("profiles_failed"), 0, stats)
        self.assertGreaterEqual(stats.get("profiles_deleted", 0), 2, stats)
        self.assertEqual(stats.get("aliases_removed"), 2, stats)
        self.assertEqual(stats.get("state_entries_removed"), 2, stats)
        self.assertEqual(win_mod._PROFILES, {})

        maps_after = _tlh_mappings()
        self.assertNotIn(sid, maps_after)
        self.assertNotIn(sid2, maps_after)
        self.assertTrue(set(self._host_tlh_before).issubset(maps_after))
        state_after = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertEqual(set(state_after.get("profiles") or {}), {_FAKE_STATE_NAME})
        for item in (prof, prof2):
            self.assertFalse(os.path.lexists(item.alias), item.alias)
        for path in shared_acl:
            self.assertFalse(_sid_in_acl(path, sid), f"cleanup 后仍有 SID ACE: {path}")
            self.assertFalse(_sid_in_acl(path, sid2), f"cleanup 后仍有 SID ACE: {path}")
        for path, value in workspace_acl:
            self.assertFalse(_sid_in_acl(path, value), f"cleanup 后仍有 workspace ACE: {path}")
        self.assertFalse(_sid_in_acl(prof.alias, sid))
        self.assertFalse(_sid_in_acl(prof2.alias, sid2))
        jnow = _alias_junction_names()
        self.assertNotIn(Path(prof.alias).name, jnow)
        self.assertNotIn(Path(prof2.alias).name, jnow)
        self.assertTrue(set(self._host_junctions_before).issubset(jnow))

        # 4) 幂等：第二次 cleanup 无事可做、无错误。
        stats2 = self.backend.cleanup()
        self.assertEqual(stats2.get("profiles"), 0, stats2)
        self.assertEqual(stats2.get("errors"), [], stats2)
        self.assertEqual(win_mod._PROFILES, {})

        # 5) cleanup 后再次 run：profile / 别名 / ACL / 状态记录都能重建。
        r = self._run("read_file", {"path": "inside.txt"}, "read")
        self.assertTrue(r.get("ok"), r)
        prof_new = win_mod._PROFILES.get(ws_key)
        self.assertIsNotNone(prof_new)
        self.assertEqual(prof_new.sid, sid)
        self.assertIn(prof_new.sid, _tlh_mappings())
        self.assertTrue(os.path.lexists(prof_new.alias))
        self.assertTrue(_sid_in_acl(self.ws, prof_new.sid))
        state_rebuilt = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertIn(prof_new.name, state_rebuilt.get("profiles") or {})

        # 6) 模拟重启：进程内缓存清空，只剩状态文件；启动清理按 state 回收。
        win_mod._PROFILES.clear()
        startup = sandbox_pkg.cleanup_on_startup()
        self.assertEqual(startup.get("errors"), [], startup)
        self.assertGreaterEqual(startup.get("profiles_deleted", 0), 1, startup)
        self.assertNotIn(sid, _tlh_mappings())
        self.assertFalse(os.path.lexists(prof_new.alias))
        for path in shared_acl:
            self.assertFalse(_sid_in_acl(path, sid), f"启动清理后仍有 SID ACE: {path}")
        for path, value in workspace_acl:
            self.assertFalse(_sid_in_acl(path, value), f"启动清理后仍有 workspace ACE: {path}")
        state_final = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertEqual(state_final.get("profiles"), {})
        self.assertTrue(set(self._host_tlh_before).issubset(_tlh_mappings()))
        self.assertTrue(set(self._host_junctions_before).issubset(_alias_junction_names()))
        self.assertEqual(win_mod._PROFILES, {})

        # 7) 再启动清理一次：幂等；状态文件缺失时也是 no-op。
        startup2 = sandbox_pkg.cleanup_on_startup()
        self.assertEqual(startup2.get("profiles"), 0, startup2)
        self.assertEqual(startup2.get("errors"), [], startup2)
        with mock.patch.object(win_profiles, "STATE_FILE", self.root / "missing-state.json"):
            missing = sandbox_pkg.cleanup_on_startup()
        self.assertEqual(missing.get("profiles"), 0, missing)
        self.assertEqual(missing.get("errors"), [], missing)
        self.assertTrue(set(self._host_tlh_before).issubset(_tlh_mappings()))

        # 8) 平台钩子转发：不支持生命周期的 adapter 直接 no-op（不抛）。
        class _NoLifecycle:
            name = "no_lifecycle"

        self.assertEqual(sandbox_engine.cleanup_on_startup(backend=_NoLifecycle()),
                         {"supported": False})
        self.assertEqual(sandbox_engine.cleanup_on_exit(backend=_NoLifecycle()),
                         {"supported": False})


if __name__ == "__main__":
    unittest.main()
