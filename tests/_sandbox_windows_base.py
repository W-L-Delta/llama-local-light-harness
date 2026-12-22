# -*- coding: utf-8 -*-
"""Windows AppContainer 测试共享夹具（私有，不被 unittest discovery 直接收集）。

把 panel 代码克隆到临时目录并 patch 所有授权目标（PANEL_DIR / WORKER / PowerShell
目录），清理放 addCleanup；不再直接改仓库 ``panel`` 的 ACL。状态文件、临时工作区、
panel 副本都放同一个临时根目录，tearDownClass 校验后整体删除。唯一真实共享目标是
运行 worker 必需的 Python 运行时目录，每个用例结束由 cleanup 撤回 SID ACE。

`test_sandbox_windows.py`（既有 AppContainer/S-06/S-01 测试）与
`test_audit_security_sandbox_2026_12_23.py`（SEC-01 账本/回收回归）共用本夹具。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

if sys.platform == "win32":
    import winreg

    from core import sandbox as sandbox_pkg
    from core.sandbox import engine as sandbox_engine
    from core.sandbox import win as win_mod
    from core.sandbox import win_alias, win_cleanup, win_profiles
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
    class _SandboxWindowsTestBase(unittest.TestCase):
        """每个测试类独立：克隆 panel、隔离授权目标、host 基线、tearDown/addCleanup 校验。"""

        @classmethod
        def setUpClass(cls):
            # 记录 host 现状：测试只允许动自己创建的 profile / alias（及注册表里属于 TLH 的孤儿）。
            cls._host_mappings_before = set(_mapping_entries())
            cls._host_tlh_before = _tlh_mappings()
            cls._host_junctions_before = _alias_junction_names()
            cls._old_state_file = win_profiles.STATE_FILE
            cls._old_panel_dir = win_profiles.PANEL_DIR
            cls._old_win_panel_dir = win_mod.PANEL_DIR
            cls._old_worker = win_mod.WORKER
            cls._old_powershell_dirs = win_profiles._powershell_dirs
            cls._cleanup_problems = []

            cls.backend = WindowsBackend()
            cls.probe = cls.backend.probe()
            if not cls.probe.features.get("fs_isolation"):
                raise unittest.SkipTest("AppContainer 不可用：" + str(cls.probe.reasons))
            # 用仓库所在盘的临时目录，覆盖“工作区在 D:/ 数据盘”的路径。
            cls.root = Path(tempfile.mkdtemp(prefix=".tlh-sandbox-win-", dir=str(ROOT)))
            # 克隆 panel 代码到临时目录：_ensure_profile 只给这份副本加 ACE，清理时也只
            # 撤副本上的 ACE，不直接改仓库 panel 的 ACL（旧测试曾把 repo panel/*.py 弄脏）。
            cls.panel_copy = cls.root / "panel"
            shutil.copytree(
                ROOT / "panel", cls.panel_copy,
                ignore=shutil.ignore_patterns("data", "backups", "__pycache__",
                                              "*.pyc", "*.log", "*.log.*"))
            # 状态文件也放临时目录：绝不读写真实安装的 panel/data/sandbox-profiles.json。
            cls.state_file = cls.root / "sandbox-profiles.json"
            win_profiles.STATE_FILE = cls.state_file
            win_profiles.PANEL_DIR = cls.panel_copy
            win_mod.PANEL_DIR = cls.panel_copy
            # worker 也用副本里的：worker.py 按自身位置推导 PANEL_DIR 并导入副本的 tools。
            win_mod.WORKER = cls.panel_copy / "core" / "sandbox" / "worker.py"
            # 可选 PowerShell 7 授权不是本测试目标：置空，避免改真实 PowerShell 安装目录的 ACL。
            win_profiles._powershell_dirs = lambda: []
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
            problems = list(getattr(cls, "_cleanup_problems", []) or [])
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

            # 1) host 已有非 TLH AppContainer mapping / junction 不能被误删。TLH 自己的
            #    孤儿 profile 允许被 cleanup_stale 对账回收（这是本轮修复的行为）；测试
            #    不得留下新的 TLH profile。
            host_tlh = getattr(cls, "_host_tlh_before", None)
            if host_tlh is not None:
                new_tlh = set(_tlh_mappings()) - set(host_tlh)
                if new_tlh:
                    problems.append(f"测试后残留新的 TLH profile mapping：{sorted(new_tlh)}")
            all_before = getattr(cls, "_host_mappings_before", None)
            if all_before is not None:
                non_tlh_before = {sid for sid in all_before if sid not in (host_tlh or {})}
                missing_all = non_tlh_before - set(_mapping_entries())
                if missing_all:
                    problems.append(
                        f"误删 host 已有非 TLH AppContainer mapping：{sorted(missing_all)}")
            jbefore = getattr(cls, "_host_junctions_before", None)
            if jbefore is not None:
                missing_j = set(jbefore) - _alias_junction_names()
                if missing_j:
                    problems.append(f"误删 host 已有 alias junction：{sorted(missing_j)}")

            # 2) 测试自己的 profile / alias 必须清零（只按测试路径推导，避免误伤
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

            # 3) 仓库 panel 的 ACL 不能被测试改动（测试只用临时副本作为授权目标）。
            repo_panel = getattr(cls, "_old_panel_dir", None)
            if repo_panel is not None and (repo_panel / "app.py").exists():
                for name in ("ws", "ws2", "ws_amp"):
                    ws = getattr(cls, name, None)
                    if ws is None:
                        continue
                    sid = win_mod._profile_sid(
                        win_mod._profile_name(os.path.normcase(os.path.abspath(str(ws)))),
                        create=False)
                    if _sid_in_acl(repo_panel / "app.py", sid):
                        problems.append(f"仓库 panel 被测试写入了 SID ACE：{sid}")

            root = getattr(cls, "root", None)
            if root:
                shutil.rmtree(root, ignore_errors=True)
            try:
                if getattr(cls, "_old_state_file", None) is not None:
                    win_profiles.STATE_FILE = cls._old_state_file
                if getattr(cls, "_old_panel_dir", None) is not None:
                    win_profiles.PANEL_DIR = cls._old_panel_dir
                if getattr(cls, "_old_win_panel_dir", None) is not None:
                    win_mod.PANEL_DIR = cls._old_win_panel_dir
                if getattr(cls, "_old_worker", None) is not None:
                    win_mod.WORKER = cls._old_worker
                if getattr(cls, "_old_powershell_dirs", None) is not None:
                    win_profiles._powershell_dirs = cls._old_powershell_dirs
            finally:
                if problems:
                    raise AssertionError("；".join(problems))

        def setUp(self):
            # 每个用例结束（含失败/断言中断）都回收本进程建的 profile / 别名 / ACE，
            # 不再只依赖 tearDownClass —— 进程被杀时也不会把 SID 留在共享目标上。
            self.addCleanup(self._cleanup_after_test)

        def _cleanup_after_test(self):
            backend = getattr(type(self), "backend", None)
            if backend is None:
                return
            try:
                stats = backend.cleanup()
            except Exception as exc:  # noqa: BLE001
                type(self)._cleanup_problems.append(f"addCleanup cleanup 异常：{exc!r}")
                return
            for err in stats.get("errors") or []:
                type(self)._cleanup_problems.append(str(err))

        def _run(self, tool, args, permission="full", level="L2"):
            return self.backend.run(RunSpec(
                tool=tool, args=args, workspace=str(self.ws), permission=permission,
                sandbox_level=level, timeout=60))
else:
    class _SandboxWindowsTestBase(unittest.TestCase):
        """非 Windows：仅占位（测试类由 skipUnless 跳过）。"""
