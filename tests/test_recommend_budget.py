# -*- coding: utf-8 -*-
"""一键推荐的显存预算：本机 llama-server 按 PID 排除、其它程序要扣（REC-03）。

实测场景（2026-12）：服务已跑 46 分钟、占 5988/8151 MiB，推荐却写「其它实例占 0 → 可用 7751」。
根因是 ``gpu_process_mem()`` 返回 **pid→MiB**，旧代码却按程序名筛 ``llama-server``——
永远不命中，于是服务自己的 5988 MiB 被当成「其它程序」重复扣掉，界面上还把一串 PID
当程序名显示。现在口径是「总 − 别的常驻实例 − 非本机 llama-server 进程 − 预留」，
排除严格按 PID，名字只用于展示。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_en

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import panelhwinfo, tuning  # noqa: E402


class ForeignVramPidTest(unittest.TestCase):
    """procs 是 pid→MiB；排除按 PID，进程名只用于展示。"""

    def test_current_server_excluded_by_pid(self):
        total, rows = tuning.foreign_vram_mb(
            {1234: 5988, 5678: 800, 9012: 400}, exclude_pids={1234})
        self.assertEqual(total, 1200)
        self.assertEqual([r["pid"] for r in rows], [5678, 9012])
        self.assertEqual([r["name"] for r in rows], ["", ""])

    def test_pid_is_not_displayed_as_name(self):
        _, rows = tuning.foreign_vram_mb({5678: 800}, exclude_pids={1234})
        self.assertEqual(rows[0]["pid"], 5678)
        self.assertEqual(rows[0]["name"], "", "拿不到进程名时不能把 PID 当名字")
        self.assertNotEqual(rows[0]["name"], str(rows[0]["pid"]))

    def test_process_names_attached(self):
        _, rows = tuning.foreign_vram_mb({5678: 800}, exclude_pids=set(),
                                         names={5678: "chrome.exe"})
        self.assertEqual(rows[0], {"pid": 5678, "name": "chrome.exe", "mb": 800})

    def test_string_pid_keys_are_excluded_by_pid(self):
        total, rows = tuning.foreign_vram_mb({"5678": 800}, exclude_pids={5678})
        self.assertEqual(total, 0)
        self.assertEqual(rows, [])

    def test_ignores_zero_and_negative(self):
        self.assertEqual(tuning.foreign_vram_mb({111: 0, 222: -5})[0], 0)

    def test_empty(self):
        self.assertEqual(tuning.foreign_vram_mb({}), (0, []))

    def test_legacy_name_keyed_mapping_still_works(self):
        # 兼容旧调用：key 是程序名时按其展示；llama-server 仍跳过（老语义）
        total, rows = tuning.foreign_vram_mb(
            {"llama-server.exe": 5988, "chrome.exe": 800, "game.exe": 400})
        self.assertEqual(total, 1200)
        self.assertEqual(rows[0]["name"], "chrome.exe")


class CurrentServerPidsTest(unittest.TestCase):
    """单实例（PID 文件）+ 常驻池（running 实例 PID）都要能收集到。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pid_file = Path(tmp.name) / "llama-server.pid"

    def test_reads_single_instance_pid_file(self):
        self.pid_file.write_text("4321\n", encoding="utf-8")
        with mock.patch.object(tuning, "PID_FILE", self.pid_file), \
             mock.patch.object(tuning, "unit_state", return_value={}), \
             mock.patch.object(tuning, "_pid_is_llama_server", return_value=True):
            self.assertEqual(tuning.current_server_pids({}), {4321})

    def test_stale_pid_file_ignored(self):
        self.pid_file.write_text("4321\n", encoding="utf-8")
        with mock.patch.object(tuning, "PID_FILE", self.pid_file), \
             mock.patch.object(tuning, "unit_state", return_value={}), \
             mock.patch.object(tuning, "_pid_is_llama_server", return_value=False):
            self.assertEqual(tuning.current_server_pids({}), set())

    def test_pool_excludes_only_running_instances(self):
        instances = {
            "running": {"running": True, "pid": 111},
            "stopped": {"running": False, "pid": 222},
            "starting": {"running": True, "pid": 0},
        }
        with mock.patch.object(tuning, "PID_FILE", self.pid_file), \
             mock.patch.object(tuning, "unit_state", return_value={}):
            self.assertEqual(tuning.current_server_pids({}, instances), {111})


class SnapshotBudgetTest(unittest.TestCase):
    def _hw(self, procs, pool=False, others=None, own_pids=(), names=None,
            exclude_role="", live_pids=False):
        patches = [
            mock.patch.object(tuning, "parse_conf", return_value={}),
            mock.patch.object(tuning, "pool_cfg", return_value={"enabled": pool}),
            mock.patch.object(tuning, "pool_instance_info", return_value=others or {}),
            mock.patch.object(tuning, "gpu_info",
                              return_value={"total_mb": 8151, "used_mb": 5988}),
            mock.patch.object(tuning, "gpu_process_mem", return_value=procs),
            mock.patch.object(tuning, "process_names", return_value=names or {}),
            mock.patch.object(tuning, "memory_info", return_value={}),
            mock.patch.object(tuning, "ROOT", ROOT),
        ]
        if not live_pids:
            patches.append(mock.patch.object(tuning, "current_server_pids",
                                             return_value=set(own_pids)))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return tuning.hardware_snapshot(exclude_role=exclude_role)

    def test_own_instance_is_added_back(self):
        # 只跑着本卡的 llama-server：它的 PID 必须排除，可用应当接近满卡
        hw = self._hw({1234: 5988}, own_pids={1234})
        self.assertEqual(hw["vram_foreign_mb"], 0)
        self.assertEqual(hw["vram_free_mb"], 8151 - 400)

    def test_other_programs_are_subtracted(self):
        hw = self._hw({1234: 5988, 5678: 800}, own_pids={1234},
                      names={5678: "chrome.exe"})
        self.assertEqual(hw["vram_foreign_mb"], 800)
        self.assertEqual(hw["vram_free_mb"], 8151 - 800 - 400)
        self.assertEqual(hw["vram_foreign_procs"][0]["name"], "chrome.exe")

    def test_foreign_procs_have_pid_and_no_numeric_name(self):
        hw = self._hw({1234: 5988, 5678: 800}, own_pids={1234})
        rows = hw["vram_foreign_procs"]
        self.assertEqual(rows[0]["pid"], 5678)
        self.assertEqual(rows[0]["name"], "")

    def test_pool_instances_and_foreign_both_subtracted(self):
        others = {
            "other": {"running": True, "pid": 1111, "vram_measured_mb": 5000},
            "mine": {"running": True, "pid": 2222, "vram_measured_mb": 3000},
        }
        hw = self._hw({1111: 5000, 2222: 3000, 5678: 500}, pool=True,
                      others=others, own_pids={1111, 2222},
                      names={5678: "chrome.exe"}, exclude_role="mine")
        self.assertEqual(hw["vram_others_mb"], 5000)
        self.assertEqual(hw["vram_foreign_mb"], 500)
        self.assertEqual(hw["vram_free_mb"], 8151 - 5000 - 500 - 400)

    def test_gpu_probe_is_not_forced(self):
        """审计 P2-1：/api/tuning-reference 是 2.5s 轮询，force 会每 2.5s 起一个 nvidia-smi。"""
        self._hw({})
        self.assertFalse(tuning.gpu_info.call_args.kwargs.get("force", False))

    def test_live_pool_pids_are_excluded_without_mock(self):
        # 不 mock current_server_pids：它必须从 running 实例的 pid 字段推出来
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pid_file = Path(tmp.name) / "llama-server.pid"
        others = {"other": {"running": True, "pid": 1111, "vram_measured_mb": 5000}}
        with mock.patch.object(tuning, "PID_FILE", pid_file):
            hw = self._hw({1111: 5000, 5678: 500}, pool=True, others=others,
                          names={5678: "chrome.exe"}, live_pids=True)
        self.assertEqual(hw["vram_foreign_mb"], 500)

    def test_live_single_instance_pid_is_excluded_without_mock(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pid_file = Path(tmp.name) / "llama-server.pid"
        pid_file.write_text("1234\n", encoding="utf-8")
        with mock.patch.object(tuning, "PID_FILE", pid_file), \
             mock.patch.object(tuning, "unit_state", return_value={}), \
             mock.patch.object(tuning, "_pid_is_llama_server", return_value=True):
            hw = self._hw({1234: 5988, 5678: 800}, names={5678: "chrome.exe"},
                          live_pids=True)
        self.assertEqual(hw["vram_foreign_mb"], 800)


class ProcessNamesTest(unittest.TestCase):
    """名字只用于展示：解析失败的 PID 不返回，绝不退化成拿 PID 当名字。"""

    def test_returns_names_for_valid_pids(self):
        fn = "_windows_process_names" if panelhwinfo.IS_WIN else "_linux_process_names"
        with mock.patch.object(panelhwinfo, fn, return_value={4321: "chrome.exe"}):
            got = panelhwinfo.process_names([4321, "not-a-pid", 0, -5], force=True)
        self.assertEqual(got, {4321: "chrome.exe"})

    def test_no_pids_no_lookup(self):
        fn = "_windows_process_names" if panelhwinfo.IS_WIN else "_linux_process_names"
        with mock.patch.object(panelhwinfo, fn) as lookup:
            self.assertEqual(panelhwinfo.process_names(["bad", 0]), {})
        lookup.assert_not_called()


class RecommendRamReserveUiTest(unittest.TestCase):
    """推荐询问页的内存预留：默认 3GB，操作者可改，结果预算按所选值显示。"""

    REC_JS = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")
    EN = console_en()

    def test_form_exposes_reserve_with_default_3(self):
        self.assertIn('id="recRamReserve"', self.REC_JS)
        self.assertIn("ram_reserve_gb: 3", self.REC_JS)
        self.assertIn("系统内存预留（GB）", self.REC_JS)
        self.assertIn('"系统内存预留（GB）":', self.EN)

    def test_form_collect_and_budget_use_reserve(self):
        self.assertIn("ram_reserve_gb: (() => {", self.REC_JS)
        self.assertIn("已用 {used} MiB − 预留 {reserve} MiB", self.REC_JS)
        self.assertIn("已用 {used} MiB − 预留 {reserve} MiB", self.EN)


class RecommendUiForeignEscTest(unittest.TestCase):
    """REC-03 前端：进程名要 esc；纯数字 PID 不能当程序名拼进 innerHTML。"""

    REC_JS = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")

    def test_foreign_detail_helper_escapes_name(self):
        self.assertIn("function recForeignDetail", self.REC_JS)
        body = self.REC_JS.split("function recForeignDetail", 1)[1]
        body = body.split("function renderRecPreview", 1)[0]
        self.assertIn("esc(", body)
        self.assertRegex(body, r"esc\([^)]*\.name")
        self.assertNotIn("x.name +", body)

    def test_no_unescaped_name_concatenation_anywhere(self):
        self.assertNotRegex(self.REC_JS, r"\.name\s*\+")

    def test_pid_is_only_display_fallback(self):
        self.assertIn('"PID "', self.REC_JS)


if __name__ == "__main__":
    unittest.main()
