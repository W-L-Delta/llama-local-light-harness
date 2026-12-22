# -*- coding: utf-8 -*-
"""安全加固 B（2026-12-23）：后台日志目录链接竞态、cleanup_stale 并发保护与小接口边界。

* 后台任务日志目录/日志文件被预建为 symlink/junction → 拒绝，不写工作区外；
  校验后目录被替换 / fd 与路径不是同一文件 → 拒绝且不截断原文件；正常任务仍照旧。
* `_cleanup_old_dirs` / `_prune_locked` 遇到链接目录只跳过，不递归删。
* `cleanup_stale` 保守过滤：本进程活跃、其它存活 pid、近期非本进程创建 → 跳过；
  旧孤儿（旧记录/旧别名/已退出进程）→ 照清；注册表-only 无时间信息 → 保守跳过。
"""
import os
import shlex
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import background_jobs, background_limits  # noqa: E402

if sys.platform == "win32":
    from core.sandbox import win as win_mod  # noqa: E402
    from core.sandbox import win_profiles  # noqa: E402

NOW = 1_800_000_000.0
OLD = NOW - 7200.0
RECENT = NOW - 60.0


def _cmd(py_script: str) -> str:
    exe = sys.executable
    if os.name == "nt":
        return f'& "{exe}" {py_script}'
    return f"{shlex.quote(exe)} {shlex.quote(py_script)}"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _make_dir_link(link: Path, target: Path) -> bool:
    """创建 Windows junction / POSIX 符号链接；平台不支持则返回 False。"""
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(str(target), str(link), target_is_directory=True)
        return True
    except (OSError, ImportError, AttributeError):
        return False


def _remove_link(link: Path) -> None:
    if not os.path.lexists(link):
        return
    try:
        os.rmdir(link)
    except OSError:
        try:
            os.unlink(link)
        except OSError:
            pass


class _LinkTempCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="tlh-bg-hard-"))
        self.addCleanup(self._cleanup_root)
        self._links: list[Path] = []
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.outside = self.root / "outside"
        self.outside.mkdir()

    def _cleanup_root(self):
        for link in reversed(self._links):
            _remove_link(link)
        shutil.rmtree(self.root, ignore_errors=True)

    def _link(self, link: Path, target: Path) -> bool:
        if not _make_dir_link(link, target):
            return False
        self._links.append(link)
        return True


class BackgroundLogPathHardeningTest(_LinkTempCase):
    def setUp(self):
        super().setUp()
        (self.ws / "job.py").write_text("print('bg-ok', flush=True)\n", encoding="utf-8")

    def _run(self, rel: str, timeout: float = 20.0):
        return background_jobs.tool_run_command_bg(
            {"command": _cmd("job.py"), "_log_file": rel, "_timeout": timeout},
            str(self.ws), "full")

    def test_normal_job_still_creates_log_dir_and_output(self):
        rel = ".tlh-sandbox-bg-bg_0123abcd/output.log"
        r = self._run(rel)
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r.get("exit_code"), 0, r)
        log = self.ws / ".tlh-sandbox-bg-bg_0123abcd" / "output.log"
        self.assertTrue(log.is_file())
        self.assertIn("bg-ok", log.read_text(encoding="utf-8"))

    def test_preexisting_junction_or_symlink_dir_is_refused(self):
        rel_dir = ".tlh-sandbox-bg-bg_deadbeef"
        link = self.ws / rel_dir
        outside_log = self.outside / "output.log"
        outside_log.write_bytes(b"KEEP-OUTSIDE\n")
        before = sorted(p.name for p in self.outside.iterdir())
        if not self._link(link, self.outside):
            self.skipTest("当前平台无法创建目录链接/junction")
        r = self._run(rel_dir + "/output.log")
        self.assertFalse(r.get("ok"), r)
        msg = str(r.get("error") or "")
        self.assertTrue("符号链接" in msg or "junction" in msg or "越界" in msg, msg)
        self.assertEqual(outside_log.read_bytes(), b"KEEP-OUTSIDE\n")
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), before)
        self.assertFalse((self.ws / "bg-ok").exists())

    def test_mocked_symlink_dir_is_refused_without_writing(self):
        d = self.ws / ".tlh-sandbox-bg-bg_cafebabe"
        d.mkdir()
        real = background_limits.is_link_path

        def fake(path):
            p = Path(path)
            if ".tlh-sandbox-bg-bg_cafebabe" in p.parts:
                return True
            return real(p)

        with mock.patch.object(background_limits, "is_link_path", side_effect=fake):
            r = self._run(".tlh-sandbox-bg-bg_cafebabe/output.log")
        self.assertFalse(r.get("ok"), r)
        self.assertIn("符号链接", str(r.get("error") or ""))
        self.assertFalse((d / "output.log").exists(), "拒绝后不得写出日志")

    def test_symlink_log_file_itself_is_refused(self):
        d = self.ws / ".tlh-sandbox-bg-bg_0badf00d"
        d.mkdir()
        target = d / "output.log"
        target.write_bytes(b"KEEP")
        real = background_limits.is_link_path

        def fake(path):
            p = Path(path)
            # CI Windows 的 TEMP 可能是 8.3 短路径，而调用方传进来的是 resolve() 后的长路径；
            # 两边都 resolve 再比较，避免仅因路径拼写不同而让 mock 失效。
            try:
                if p.resolve() == target.resolve():
                    return True
            except OSError:
                pass
            return real(p)

        with mock.patch.object(background_limits, "is_link_path", side_effect=fake):
            r = self._run(".tlh-sandbox-bg-bg_0badf00d/output.log")
        self.assertFalse(r.get("ok"), r)
        self.assertEqual(target.read_bytes(), b"KEEP")

    def test_open_log_detects_directory_swap_after_open_without_truncating(self):
        d = self.ws / ".tlh-sandbox-bg-bg_11112222"
        d.mkdir()
        log = d / "output.log"
        log.write_bytes(b"OLD-CONTENT")
        with mock.patch.object(background_limits, "_dir_identity",
                               side_effect=[(1, 1), (2, 2)]):
            with self.assertRaises(OSError):
                background_limits.open_log_no_follow(log, self.ws)
        self.assertEqual(log.read_bytes(), b"OLD-CONTENT", "复核失败时不得截断原文件")

    def test_open_log_rejects_junction_parent(self):
        link = self.ws / ".tlh-sandbox-bg-bg_33334444"
        (self.outside / "output.log").write_bytes(b"OUTSIDE")
        if not self._link(link, self.outside):
            self.skipTest("当前平台无法创建目录链接/junction")
        with self.assertRaises(OSError):
            background_limits.open_log_no_follow(link / "output.log", self.ws)
        self.assertEqual((self.outside / "output.log").read_bytes(), b"OUTSIDE")


class BackgroundCleanupLinkTest(_LinkTempCase):
    def setUp(self):
        super().setUp()
        self.jobs = background_jobs.BackgroundJobs()

    def test_cleanup_old_dirs_skips_junction_and_still_removes_real_old_dir(self):
        now = time.time()
        old = now - background_jobs.KEEP_FINISHED_SECONDS - 60
        link = self.ws / ".tlh-sandbox-bg-bg_deadbeef"
        (self.outside / "output.log").write_text("outside-data", encoding="utf-8")
        os.utime(self.outside, (old, old))
        good = self.ws / ".tlh-sandbox-bg-bg_01234567"
        good.mkdir()
        (good / "output.log").write_text("old", encoding="utf-8")
        os.utime(good, (old, old))
        if not self._link(link, self.outside):
            self.skipTest("当前平台无法创建目录链接/junction")
        self.jobs._cleanup_old_dirs(str(self.ws), now)
        self.assertTrue(os.path.lexists(link), "链接目录必须跳过，不能 rmtree")
        self.assertEqual((self.outside / "output.log").read_text(encoding="utf-8"),
                         "outside-data")
        self.assertFalse(good.exists(), "普通旧任务目录仍应被回收")

    def test_cleanup_old_dirs_skips_mocked_link(self):
        now = time.time()
        old = now - background_jobs.KEEP_FINISHED_SECONDS - 60
        for name in (".tlh-sandbox-bg-bg_aaaa0001", ".tlh-sandbox-bg-bg_aaaa0002"):
            d = self.ws / name
            d.mkdir()
            (d / "output.log").write_text("old", encoding="utf-8")
            os.utime(d, (old, old))
        real = background_limits.is_link_path

        def fake(path):
            if Path(path).name == ".tlh-sandbox-bg-bg_aaaa0001":
                return True
            return real(path)

        with mock.patch.object(background_limits, "is_link_path", side_effect=fake):
            self.jobs._cleanup_old_dirs(str(self.ws), now)
        self.assertTrue((self.ws / ".tlh-sandbox-bg-bg_aaaa0001").exists())
        self.assertFalse((self.ws / ".tlh-sandbox-bg-bg_aaaa0002").exists())

    def test_prune_locked_skips_linked_log_dir(self):
        now = time.time()
        old = now - background_jobs.KEEP_FINISHED_SECONDS - 60
        link = self.ws / ".tlh-sandbox-bg-bg_55556666"
        (self.outside / "output.log").write_text("outside-data", encoding="utf-8")
        if not self._link(link, self.outside):
            self.skipTest("当前平台无法创建目录链接/junction")
        job = background_jobs.BackgroundJob(
            "bg_55556666", "c1", "echo hi", str(self.ws),
            str(self.outside / "output.log"), str(link),
            status="exited", finished_at=old)
        self.jobs._jobs[job.id] = job
        self.jobs._prune_locked(now)
        self.assertNotIn(job.id, self.jobs._jobs)
        self.assertTrue(os.path.lexists(link), "淘汰终态记录时不得 rmtree 链接目录")
        self.assertTrue((self.outside / "output.log").exists())


@unittest.skipUnless(sys.platform == "win32", "Windows AppContainer is Windows-only")
class CleanupStaleFilterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tlh-stale-filter-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.old_alias = self.tmp / "old-alias"
        self.old_alias.mkdir()
        os.utime(self.old_alias, (OLD, OLD))
        self.new_alias = self.tmp / "new-alias"
        self.new_alias.mkdir()
        os.utime(self.new_alias, (RECENT, RECENT))

    @staticmethod
    def _name(ch: str) -> str:
        return "TLHSandbox" + ch * 24

    def _skip(self, **kw):
        args = dict(name=self._name("a"), sid="S-1-15-2-1", rec=None, alias="",
                    now=NOW, recent_seconds=600.0, active_names=set(),
                    active_sids=set(), owned_names=set(),
                    pid_alive=lambda _pid: False)
        args.update(kw)
        return win_profiles._skip_stale_profile(**args)

    def test_active_and_owned(self):
        name = self._name("a")
        self.assertEqual(self._skip(active_names={name.lower()}), "active")
        self.assertEqual(self._skip(active_sids={"S-1-15-2-1"}), "active")
        # 本进程创建（_CREATED_NAMES）→ 即使刚建也允许本进程清理
        rec = {"created": _iso(NOW - 1), "pid": os.getpid()}
        self.assertEqual(self._skip(rec=rec, owned_names={name.lower()}), "")
        # 没有本进程创建标记的近期记录 → 保守跳过
        self.assertEqual(self._skip(rec=rec), "recent")

    def test_recent_and_old_created_records(self):
        self.assertEqual(self._skip(rec={"created": _iso(RECENT)}), "recent")
        self.assertEqual(self._skip(rec={"created": _iso(OLD)}), "")
        self.assertEqual(self._skip(rec={"created": _iso(NOW + 999)}), "")
        # 旧格式记录没有 created/pid：按旧孤儿可清（有别名时看别名时间）
        self.assertEqual(self._skip(rec={}), "")
        self.assertEqual(self._skip(rec={}, alias=str(self.old_alias)), "")
        self.assertEqual(self._skip(rec={}, alias=str(self.new_alias)), "recent")

    def test_other_live_pid_is_skipped_but_dead_pid_orphan_is_cleaned(self):
        rec = {"created": _iso(OLD), "pid": 4242}
        self.assertEqual(self._skip(rec=rec, pid_alive=lambda p: p == 4242),
                         "owner-alive")
        self.assertEqual(self._skip(rec=rec, pid_alive=lambda _p: False), "")

    def test_registry_only_alias_time(self):
        name = self._name("b")
        self.assertEqual(self._skip(name=name, alias=str(self.new_alias)), "recent")
        self.assertEqual(self._skip(name=name, alias=str(self.old_alias)), "")
        self.assertEqual(self._skip(name=name, alias=""), "unknown-age")

    def test_created_timestamp_forms_and_malformed_fallback(self):
        zulu = _iso(OLD).replace("+00:00", "Z")
        self.assertEqual(self._skip(rec={"created": zulu}), "")
        self.assertEqual(self._skip(rec={"created": "not-a-date"},
                                    alias=str(self.new_alias)), "recent")
        self.assertEqual(self._skip(rec={"created": "not-a-date"},
                                    alias=str(self.old_alias)), "")

    def test_pid_alive_helper(self):
        import subprocess
        self.assertTrue(win_profiles._pid_alive(os.getpid()))
        self.assertFalse(win_profiles._pid_alive(0))
        self.assertFalse(win_profiles._pid_alive(-5))
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait(timeout=30)
        self.assertFalse(win_profiles._pid_alive(proc.pid),
                         "已退出子进程的 pid 不应被判为存活")

    def test_state_add_records_creator_pid(self):
        prof = win_profiles._Profile(
            name=self._name("p"), sid="S-1-15-2-77",
            workspace=str(self.tmp), alias=str(self.old_alias))
        captured: dict = {}

        def fake_write(records, path=None):
            captured.update(records)
            return True

        with mock.patch.object(win_profiles, "_read_state_file", return_value={}), \
                mock.patch.object(win_profiles, "_write_state_file", side_effect=fake_write):
            self.assertTrue(win_profiles._state_add(prof))
        rec = captured[prof.name]
        self.assertEqual(rec.get("pid"), os.getpid())
        self.assertTrue(rec.get("created"))

    def test_cleanup_stale_skips_concurrent_and_cleans_old_orphans(self):
        now = time.time()
        os.utime(self.old_alias, (now - 7200, now - 7200))
        os.utime(self.new_alias, (now - 30, now - 30))
        names = {ch: self._name(ch) for ch in "abcdefgh"}
        records = {
            names["a"]: {"name": names["a"], "sid": "S-1-15-2-11",
                         "workspace": str(self.tmp / "ws-a"),
                         "alias": str(self.old_alias), "created": _iso(now - 7200),
                         "pid": 999999},
            names["b"]: {"name": names["b"], "sid": "S-1-15-2-12",
                         "alias": str(self.new_alias), "created": _iso(now - 60)},
            names["c"]: {"name": names["c"], "sid": "S-1-15-2-13",
                         "alias": str(self.old_alias), "created": _iso(now - 7200),
                         "pid": 4242},
            names["d"]: {"name": names["d"], "sid": "S-1-15-2-14",
                         "alias": str(self.old_alias)},
            names["e"]: {"name": names["e"], "sid": "S-1-15-2-15",
                         "alias": str(self.old_alias), "created": _iso(now - 7200)},
        }
        registry = [
            {"name": names["f"], "sid": "S-1-15-2-16", "workspace": "", "alias": ""},
            {"name": names["g"], "sid": "S-1-15-2-17", "workspace": "", "alias": ""},
            {"name": names["h"], "sid": "S-1-15-2-18", "workspace": "", "alias": ""},
            {"name": names["e"], "sid": "S-1-15-2-15", "workspace": "", "alias": ""},
        ]
        aliases = {names["e"]: str(self.old_alias), names["f"]: str(self.old_alias),
                   names["g"]: str(self.new_alias), names["h"]: ""}
        cleaned: list[str] = []

        def fake_cleanup(rec, **_kwargs):
            cleaned.append(str(rec.get("name") or ""))
            win_profiles._forget_created(str(rec.get("name") or ""))
            return {"name": str(rec.get("name") or ""), "sid": str(rec.get("sid") or ""),
                    "profile_deleted": True}

        backend = win_mod.WindowsBackend()
        active = {str(self.tmp / "ws-e"): win_profiles._Profile(
            name=names["e"], sid="S-1-15-2-15", workspace=str(self.tmp / "ws-e"),
            alias=str(self.old_alias))}
        with mock.patch.object(win_mod, "_read_state_file", return_value=records), \
                mock.patch.object(win_mod, "_mapping_monikers", return_value={}), \
                mock.patch.object(win_mod, "_tlh_registry_profiles", return_value=registry), \
                mock.patch.object(win_mod, "_cleanup_record", side_effect=fake_cleanup), \
                mock.patch.object(win_mod, "_alias_from_profile_name",
                                  side_effect=lambda n: aliases.get(n, "")), \
                mock.patch.object(win_mod, "time", mock.Mock(time=lambda: now)), \
                mock.patch.object(win_profiles, "_pid_alive", side_effect=lambda p: p == 4242), \
                mock.patch.dict(win_mod._PROFILES, active, clear=True):
            out = backend.cleanup_stale()
        self.assertEqual(out.get("errors"), [], out)
        self.assertEqual(sorted(cleaned),
                         sorted([names["a"], names["d"], names["f"]]), out)
        self.assertEqual(out.get("skipped"), 5, out)
        for gone in ("a", "d", "f"):
            win_profiles._forget_created(names[gone])

    def test_cleanup_stale_cleans_fresh_profile_created_by_this_process(self):
        now = time.time()
        name = self._name("z")
        win_profiles._mark_created(name)
        self.addCleanup(win_profiles._forget_created, name)
        rec = {"name": name, "sid": "S-1-15-2-99", "alias": str(self.new_alias),
               "created": _iso(now - 1), "pid": os.getpid()}
        cleaned: list[str] = []

        def fake_cleanup(rec, **_kwargs):
            cleaned.append(str(rec.get("name") or ""))
            win_profiles._forget_created(name)
            return {"name": name, "sid": "S-1-15-2-99", "profile_deleted": True}

        backend = win_mod.WindowsBackend()
        with mock.patch.object(win_mod, "_read_state_file", return_value={name: rec}), \
                mock.patch.object(win_mod, "_mapping_monikers", return_value={}), \
                mock.patch.object(win_mod, "_tlh_registry_profiles", return_value=[]), \
                mock.patch.object(win_mod, "_cleanup_record", side_effect=fake_cleanup), \
                mock.patch.object(win_mod, "time", mock.Mock(time=lambda: now)), \
                mock.patch.dict(win_mod._PROFILES, {}, clear=True):
            out = backend.cleanup_stale()
        self.assertEqual(out.get("errors"), [], out)
        self.assertEqual(cleaned, [name], "本进程刚建的 profile 应允许本进程清理")
        self.assertEqual(out.get("skipped"), 0, out)


if __name__ == "__main__":
    unittest.main()
