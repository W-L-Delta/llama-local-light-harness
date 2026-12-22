# -*- coding: utf-8 -*-
"""SEC-01（安全审计 2026-12-23）：AppContainer 账本/回收回归。

* ACE 移除失败 / 别名清理失败 → 状态记录保留（last_error）→ 重试成功；
* 状态丢失但注册表仍有 TLH profile → cleanup_stale 按注册表对账清共享目标 + 别名；
* 清理按状态记录里授权时的 panel 根（旧记录无 panel 时回退当前 PANEL_DIR）。

夹具在 `_sandbox_windows_base.py`（临时 panel 副本 + addCleanup），不直接改仓库
panel 的 ACL。
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

if sys.platform == "win32":
    try:
        from _sandbox_windows_base import (_SandboxWindowsTestBase, _sid_in_acl,
                                           _tlh_mappings, win_cleanup, win_mod, win_profiles)
    except ImportError:  # 从 repo 根以 tests.test_... 方式加载
        from tests._sandbox_windows_base import (_SandboxWindowsTestBase, _sid_in_acl,
                                                 _tlh_mappings, win_cleanup, win_mod,
                                                 win_profiles)
else:
    from _sandbox_windows_base import _SandboxWindowsTestBase


@unittest.skipUnless(sys.platform == "win32", "Windows AppContainer is Windows-only")
class SandboxLedgerTest(_SandboxWindowsTestBase):
    # ---- SEC-01（2026-12-23）：账本不丢 / 注册表对账 / 记录 panel 路径 ----

    def _create_ws_profile(self):
        r = self._run("read_file", {"path": "inside.txt"}, "read")
        self.assertTrue(r.get("ok"), r)
        ws_key = os.path.normcase(os.path.abspath(str(self.ws)))
        prof = win_mod._PROFILES.get(ws_key)
        self.assertIsNotNone(prof, "ws 未创建 profile")
        return prof

    def _state_records(self):
        return json.loads(self.state_file.read_text(encoding="utf-8")).get("profiles") or {}

    def test_cleanup_keeps_state_when_ace_removal_fails_and_retries(self):
        prof = self._create_ws_profile()
        name, sid = prof.name, prof.sid
        rec = self._state_records().get(name)
        self.assertIsNotNone(rec)
        self.assertEqual(rec.get("panel"), str(self.panel_copy))

        with mock.patch.object(win_cleanup, "_remove_sid_ace",
                               return_value=(False, "模拟 icacls 失败")):
            stats = self.backend.cleanup()
        self.assertEqual(win_mod._PROFILES, {})
        self.assertGreaterEqual(stats.get("ace_errors", 0), 1, stats)
        self.assertGreaterEqual(stats.get("state_kept", 0), 1, stats)
        self.assertGreaterEqual(stats.get("profiles_deleted", 0), 1, stats)
        self.assertTrue(stats.get("errors"), stats)
        kept = self._state_records().get(name)
        self.assertIsNotNone(kept, "ACE 移除失败后状态账本不能被删（否则 SID 永远找不回）")
        self.assertTrue(kept.get("last_error"), kept)
        self.assertIn("模拟 icacls 失败", kept["last_error"])
        self.assertTrue(_sid_in_acl(self.panel_copy / "app.py", sid),
                        "模拟失败后 SID ACE 应该仍在（证明记录指向同一 SID）")
        self.assertTrue(_sid_in_acl(self.ws, sid))

        # 恢复 icacls 后重试（模拟下次 cleanup / 启动清理）
        retry = self.backend.cleanup_stale()
        self.assertEqual(retry.get("errors"), [], retry)
        self.assertGreaterEqual(retry.get("profiles_deleted", 0), 1, retry)
        self.assertNotIn(name, self._state_records())
        for path in (self.panel_copy / "app.py", self.panel_copy,
                     self.ws, win_mod._alias_root()):
            self.assertFalse(_sid_in_acl(path, sid), f"重试后仍有 SID ACE：{path}")
        self.assertNotIn(sid, _tlh_mappings())

    def test_cleanup_keeps_state_when_alias_removal_fails_and_retries(self):
        prof = self._create_ws_profile()
        name, sid, alias = prof.name, prof.sid, prof.alias
        with mock.patch.object(win_cleanup, "_remove_alias",
                               return_value=(False, "模拟别名占用")):
            stats = self.backend.cleanup()
        self.assertGreaterEqual(stats.get("state_kept", 0), 1, stats)
        self.assertTrue(stats.get("errors"), stats)
        kept = self._state_records().get(name)
        self.assertIsNotNone(kept, "别名清理失败后状态账本不能被删")
        self.assertIn("模拟别名占用", kept.get("last_error", ""))
        self.assertTrue(os.path.lexists(alias), "别名仍在（模拟失败）")
        self.assertNotIn(sid, _tlh_mappings(), "profile 本身已删，但账本保留待重试")

        retry = self.backend.cleanup_stale()
        self.assertEqual(retry.get("errors"), [], retry)
        self.assertFalse(os.path.lexists(alias), "重试应删掉残留别名 junction")
        self.assertNotIn(name, self._state_records())
        for path in (self.panel_copy / "app.py", self.ws, win_mod._alias_root()):
            self.assertFalse(_sid_in_acl(path, sid), f"重试后仍有 SID ACE：{path}")

    def test_cleanup_stale_reconciles_registry_without_state(self):
        prof = self._create_ws_profile()
        sid, alias = prof.sid, prof.alias
        # 模拟账本丢失：状态文件清空 + 进程缓存清空（只剩注册表里的 TLH profile）。
        self.assertTrue(win_profiles._write_state_file({}, self.state_file))
        win_mod._PROFILES.clear()
        self.assertIn(sid, _tlh_mappings())
        self.assertTrue(_sid_in_acl(self.panel_copy / "app.py", sid))
        self.assertTrue(_sid_in_acl(win_mod._alias_root(), sid))

        stats = self.backend.cleanup_stale()
        self.assertEqual(stats.get("errors"), [], stats)
        self.assertEqual(stats.get("profiles_deleted"), 1, stats)
        self.assertGreaterEqual(stats.get("ace_targets", 0), 1, stats)
        self.assertNotIn(sid, _tlh_mappings(), "注册表里的 TLH profile 应被对账回收")
        for path in (self.panel_copy / "app.py",
                     self.panel_copy / "core" / "sandbox" / "win.py",
                     win_mod._alias_root()):
            self.assertFalse(_sid_in_acl(path, sid),
                             f"状态丢失后 cleanup_stale 仍需清共享目标 ACE：{path}")
        self.assertFalse(os.path.lexists(alias),
                         "别名目录名可由 TLHSandbox<24hex> 推导，应一并回收")
        self.assertEqual(self._state_records(), {})
        # workspace 的 SID ACE 取决于 icacls 是否跟随 junction；若仍在，用例自行清掉
        # （临时目录随后删除）。这条记录状态丢失时确实无法仅凭名字定位 workspace。
        if _sid_in_acl(self.ws, sid):
            win_mod._remove_sid_ace(str(self.ws), sid)
        self.assertFalse(_sid_in_acl(self.ws, sid))

    def test_cleanup_uses_recorded_panel_path(self):
        prof = self._create_ws_profile()
        name, sid = prof.name, prof.sid
        self.assertEqual(self._state_records()[name].get("panel"), str(self.panel_copy))
        # 模拟从「另一个安装」读取旧记录来清理：当前 PANEL_DIR 指向 other-panel，
        # 但记录里的 panel 是授权时的临时副本 → 只能清副本，不能按当前路径误清。
        other = self.root / "other-panel"
        (other / "core").mkdir(parents=True, exist_ok=True)
        (other / "app.py").write_text("# other panel\n", encoding="utf-8")
        win_mod._grant(other, sid, "(RX)")
        win_mod._grant(other / "app.py", sid, "(RX)")
        win_mod._PROFILES.clear()
        saved = win_profiles.PANEL_DIR
        try:
            win_profiles.PANEL_DIR = other
            win_mod.PANEL_DIR = other
            stats = self.backend.cleanup_stale()
        finally:
            win_profiles.PANEL_DIR = saved
            win_mod.PANEL_DIR = saved
        self.assertEqual(stats.get("errors"), [], stats)
        self.assertEqual(stats.get("profiles_deleted"), 1, stats)
        self.assertFalse(_sid_in_acl(self.panel_copy / "app.py", sid),
                         "记录里的 panel（授权时的目录）上的 ACE 必须被清")
        self.assertFalse(_sid_in_acl(self.panel_copy, sid))
        self.assertTrue(_sid_in_acl(other / "app.py", sid),
                        "不能按当前安装路径误清另一个 panel 的 ACE")
        self.assertFalse(_sid_in_acl(self.ws, sid))
        self.assertNotIn(sid, _tlh_mappings())
        self.assertNotIn(name, self._state_records())
        # 收尾：清掉 other-panel 上模拟的 SID ACE。
        win_mod._remove_sid_ace(str(other / "app.py"), sid)
        win_mod._remove_sid_ace(str(other), sid)

    def test_cleanup_old_record_without_panel_uses_current_panel(self):
        prof = self._create_ws_profile()
        name, sid = prof.name, prof.sid
        records = self._state_records()
        records[name].pop("panel", None)
        self.assertTrue(win_profiles._write_state_file(records, self.state_file))
        win_mod._PROFILES.clear()
        stats = self.backend.cleanup_stale()
        self.assertEqual(stats.get("errors"), [], stats)
        self.assertFalse(_sid_in_acl(self.panel_copy / "app.py", sid),
                         "旧记录没有 panel 键时回退当前 PANEL_DIR")
        self.assertFalse(_sid_in_acl(self.ws, sid))
        self.assertNotIn(sid, _tlh_mappings())
        self.assertNotIn(name, self._state_records())


if __name__ == "__main__":
    unittest.main()
