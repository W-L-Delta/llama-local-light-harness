# -*- coding: utf-8 -*-
"""工作区白名单的路径写法兼容：8.3 短路径 / 符号链接 / 真实路径逃逸。

CI Windows 的 TEMP 可能是 8.3 短路径（RUNNER~1），而 `[tools] workspace` 经
`normalize_workspace()` resolve 成长路径；比较时不能只做字符串包含，解析后的真实
路径也要参与判断；同时总工作区里指向外部的符号链接不能被当作合法新工作区。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import view as view_mod  # noqa: E402
from core import panelsess_authority as auth  # noqa: E402
from core import workspaceroots as wsr  # noqa: E402

LONG_ROOT = "C:/long/root"
LONG_DEFAULT = "C:/long/default"
SHORT_ROOT = "C:/RUNNER~1/root"
LONG_SUB = "C:/long/root/sub"
SHORT_SUB = "C:/RUNNER~1/root/sub"
OUTSIDE = "C:/outside/evil"


class ResolvedPathTest(unittest.TestCase):
    def setUp(self):
        self.map = {
            LONG_ROOT: LONG_ROOT, SHORT_ROOT: LONG_ROOT,
            LONG_DEFAULT: LONG_DEFAULT, LONG_SUB: LONG_SUB, SHORT_SUB: LONG_SUB,
            OUTSIDE: OUTSIDE,
        }
        self.real = mock.patch.object(wsr, "real_path", side_effect=lambda p: self.map.get(str(p), ""))
        self.real.start()
        self.addCleanup(self.real.stop)

    def test_short_path_compares_after_resolve(self):
        self.assertFalse(wsr.is_under(SHORT_SUB, LONG_ROOT), "纯词法比较不相等（模拟 CI 短路径）")
        self.assertTrue(wsr.is_under_resolved(SHORT_SUB, LONG_ROOT))
        self.assertTrue(wsr.same_path_resolved(SHORT_SUB, LONG_SUB))
        self.assertFalse(wsr.is_under_resolved("C:/other/sub", LONG_ROOT))

    def test_new_folder_accepts_short_path_and_rejects_symlink_escape(self):
        with mock.patch.object(wsr, "existing_dir", return_value=True):
            self.assertTrue(auth._new_folder_allowed(SHORT_SUB, LONG_ROOT, LONG_DEFAULT))
            # 总工作区里的链接指向外部：词法在根内，真实路径在根外 → 拒绝。
            with mock.patch.dict(self.map, {SHORT_SUB: OUTSIDE}):
                self.assertFalse(auth._new_folder_allowed(SHORT_SUB, LONG_ROOT, LONG_DEFAULT))

    def test_view_whitelist_accepts_short_path_and_rejects_escape(self):
        index = {"settings": {"rootWorkspace": LONG_ROOT}}
        tools = {"workspace": LONG_DEFAULT}
        with mock.patch.object(wsr, "existing_dir", return_value=True):
            self.assertTrue(view_mod._workspace_allowed(SHORT_SUB, index, tools, False))
            with mock.patch.dict(self.map, {SHORT_SUB: OUTSIDE}):
                self.assertFalse(view_mod._workspace_allowed(SHORT_SUB, index, tools, False))
        self.assertTrue(view_mod._workspace_allowed("C:/anywhere", index, tools, True),
                        "legacy 工作区按旧规则允许")
        self.assertTrue(view_mod._workspace_allowed("C:/anywhere", {"settings": {}}, tools, False),
                        "总工作区为空的历史数据沿用旧行为")
        self.assertFalse(view_mod._workspace_allowed("C:/outside/evil", index, tools, False))


if __name__ == "__main__":
    unittest.main()
