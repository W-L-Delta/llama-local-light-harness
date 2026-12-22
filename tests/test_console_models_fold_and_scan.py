# -*- coding: utf-8 -*-
"""控制台 2026-12-13 两项改动的守卫：

- 模型卡超过 6 张时默认折叠第 7 张起（可以展开/收起）
- 「扫描 models\\ 目录」独立功能已删除；新建模型卡弹窗仍用 GET /api/models/scan?dir=
"""
import sys
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_css, console_en, render_card_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_css, console_en, render_card_source

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
RENDER = (ROOT / "panel" / "assets" / "ui" / "render.js").read_text(encoding="utf-8")
CARD_JS = render_card_source()
CSS = console_css()
EN = console_en()


class ModelCardsFoldTest(unittest.TestCase):
    def test_fold_after_six_cards(self):
        self.assertIn("FOLD_AFTER = 6", RENDER)
        self.assertIn("beyond-fold", RENDER)
        self.assertIn("syncModelsFoldButton", RENDER)

    def test_ui_has_expand_button(self):
        self.assertIn('id="btnMoreModels"', UI)

    def test_css_hides_folded_cards(self):
        self.assertIn("#modelList:not(.show-all) .model.beyond-fold", CSS)

    def test_labels_are_translated(self):
        for key in ("再显示 {n} 张模型卡", "收起多出的模型卡"):
            self.assertIn(f'"{key}"', EN)


class ScanFeatureRemovedTest(unittest.TestCase):
    def test_scan_button_and_list_are_gone(self):
        for needle in ('id="btnScan"', 'id="scanBox"', 'id="scanHint"'):
            self.assertNotIn(needle, UI)
        self.assertNotIn("renderScan", CARD_JS)
        self.assertNotIn("doScan", CARD_JS)
        self.assertNotIn("rerenderScanIfOpen", CARD_JS)

    def test_scan_styles_removed(self):
        self.assertNotIn(".scan-row", CSS)
        self.assertNotIn(".scan-tag", CSS)

    def test_post_routes_removed_but_get_scan_stays(self):
        sys.path.insert(0, str(ROOT / "panel"))
        from api import GET_ROUTES, POST_ROUTES  # noqa: E402

        self.assertNotIn("/api/models/scan", POST_ROUTES)
        self.assertNotIn("/api/models/assign", POST_ROUTES)
        self.assertIn("/api/models/scan", GET_ROUTES)

    def test_new_model_dialog_still_scans_near_path(self):
        self.assertIn("/api/models/scan?dir=", CARD_JS)


if __name__ == "__main__":
    unittest.main()
