# -*- coding: utf-8 -*-
"""控制台 5 个分区的结构守卫（2026-12-13 重排）。

重排只动 DOM 外层：10 张卡片的 id 全部保留，JS 绑定不变；这里钉住「谁在哪一组里」
和两栏的上下顺序，避免以后又把「本卡设置」搬回左列或把状态/权限拆散。

2026-12-13 二次调整（用户要求）：左列 = 模型 → 运行状态 → 权限与外观，右列 = 本卡设置。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")

# 文档顺序（改布局时同步改这里；顺序本身也有守卫）
ORDER = ["statusGroup", "permsGroup", "settingsGroup", "diagGroup"]


def group(name: str) -> str:
    start = UI.index(f'id="{name}"')
    idx = ORDER.index(name)
    if idx + 1 < len(ORDER):
        end = UI.index(f'id="{ORDER[idx + 1]}"')
    else:
        end = UI.index("</main>")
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

    def test_left_column_order(self):
        """左列从上到下：加载的模型 → 运行状态 → 权限与外观。"""
        left = UI[UI.index('class="leftcol"'):UI.index('class="rightcol"')]
        self.assertIn('id="modelsCard"', left)
        self.assertIn('id="statusGroup"', left)
        self.assertIn('id="permsGroup"', left)
        self.assertNotIn('id="settingsGroup"', left)
        self.assertLess(left.index('id="modelsCard"'), left.index('id="statusGroup"'))
        self.assertLess(left.index('id="statusGroup"'), left.index('id="permsGroup"'))

    def test_right_column_is_the_model_settings(self):
        right = UI[UI.index('class="rightcol"'):UI.index('id="diagGroup"')]
        self.assertIn('id="settingsGroup"', right)
        self.assertNotIn('id="statusGroup"', right)
        self.assertNotIn('id="permsGroup"', right)

    def test_diag_stays_full_width_below_the_columns(self):
        self.assertLess(UI.index('class="rightcol"'), UI.index('id="diagGroup"'))
        diag = UI[UI.index('id="diagGroup"'):UI.index("</main>")]
        self.assertIn("diag-body", diag)


if __name__ == "__main__":
    unittest.main()
