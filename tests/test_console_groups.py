# -*- coding: utf-8 -*-
"""控制台 5 个分区的结构守卫（2026-12-13 重排）。

重排只动 DOM 外层：10 张卡片的 id 全部保留，JS 绑定不变；这里钉住「谁在哪一组里」，
避免以后又把「本卡设置」拆回左右两列。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")


def group(name: str) -> str:
    start = UI.index(f'id="{name}"')
    stops = ['id="permsGroup"', 'id="statusGroup"', 'id="diagGroup"', "</main>"]
    end = len(UI)
    for stop in stops:
        pos = UI.find(stop, start + 1)
        if pos > -1:
            end = min(end, pos)
    return UI[start:end]


class ConsoleGroupsTest(unittest.TestCase):
    def test_settings_group_owns_launch_and_request(self):
        g = group("settingsGroup")
        self.assertIn('id="paramsCard"', g)
        self.assertIn('id="requestCard"', g)

    def test_perms_group_owns_trust_and_look(self):
        g = group("permsGroup")
        self.assertIn('id="trustCard"', g)
        self.assertIn('id="lookCard"', g)
        self.assertNotIn('id="statusCard"', g)

    def test_status_group_owns_service_test_and_tips(self):
        g = group("statusGroup")
        for cid in ("statusCard", "testCard", "tipsCard"):
            self.assertIn(f'id="{cid}"', g)
        self.assertNotIn('id="lookCard"', g)

    def test_diag_group_owns_audit_and_logs(self):
        g = group("diagGroup")
        self.assertIn('id="auditCard"', g)
        self.assertIn('id="logsCard"', g)
        self.assertLess(g.index('id="auditCard"'), g.index('id="logsCard"'))

    def test_group_headings_are_translated(self):
        for key in ("本卡设置", "权限与外观", "运行状态", "诊断"):
            self.assertIn(f'data-i18n="{key}"', UI)

    def test_old_columns_still_wrap_the_right_groups(self):
        left = UI[UI.index('class="leftcol"'):UI.index('class="rightcol"')]
        self.assertIn('id="settingsGroup"', left)
        self.assertNotIn('id="diagGroup"', left)
        right = UI[UI.index('class="rightcol"'):UI.index('id="diagGroup"')]
        self.assertIn('id="permsGroup"', right)
        self.assertIn('id="statusGroup"', right)


if __name__ == "__main__":
    unittest.main()
