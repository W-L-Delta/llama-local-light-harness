# -*- coding: utf-8 -*-
"""控制台「开关类参数」卡片在宽屏下文字被省略号截断（用户 2026-12-23 截图反馈）。

根因：主容器宽屏封顶 1480px，旧 `.switch-grid` 的 `minmax(195px, 1fr)` 在 ≥约 1540px
视口排成 4 列、每卡仅 ~200px；`.lbl`/`.k` 都是 `white-space:nowrap; overflow:hidden;
text-overflow:ellipsis` → 「连续批处理」「输出层不上卡」「--no-op-offload」等被截断。
修复：minmax(240px) 让宽屏稳定 3 列（每卡 ~268px）；label/flag 允许换行、不裁切
（英文长 label 自动两行；flag 不压缩）；≤720px 仍单列并隐藏 flag（既有规则）。

真浏览器测试在 1920 宽（复现宽屏 4 列）下量每张卡的 label/flag `clientWidth` 与
`scrollWidth`；中文单行完整、英文换行完整，均不得裁切。
"""
import sys
import unittest
from pathlib import Path

try:
    from ._browser_smoke import BrowserSmokeBase
except ImportError:  # discover -s tests 时测试目录在 sys.path 上
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _browser_smoke import BrowserSmokeBase

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "panel" / "assets" / "ui-console.css").read_text(encoding="utf-8")
HTML = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
SMOKE = (ROOT / "scripts" / "dev" / "smoke-console.mjs").read_text(encoding="utf-8")
SWITCH_IDS = {"fa", "contBatching", "noKvOffload", "noOpOffload", "mlock", "noMmap", "cpuMoe"}


class SwitchLabelsCssTest(unittest.TestCase):
    def test_switch_grid_is_wide_enough_for_full_labels(self):
        self.assertIn("minmax(240px, 1fr)", CSS)
        lines = [line for line in CSS.splitlines() if line.startswith(".switch-grid {")]
        self.assertTrue(lines, "找不到 .switch-grid 规则")
        self.assertNotIn("minmax(195px", lines[0], "旧的 195px 最小列宽会在宽屏排成 4 列并截断标签")

    def test_switch_labels_and_flags_never_ellipsis(self):
        for selector in (".switch-cell .lbl", ".switch-cell .k"):
            line = next((ln for ln in CSS.splitlines() if ln.startswith(selector + " {")), "")
            self.assertTrue(line, "找不到规则: " + selector)
            self.assertNotIn("text-overflow: ellipsis", line, selector + " 不能再省略号截断")
            self.assertNotIn("overflow: hidden", line, selector + " 不能裁切")
            self.assertIn("white-space: normal", line, selector + " 应允许换行")
            self.assertIn("overflow-wrap: anywhere", line, selector + " 长词应可断行")
        kline = next(ln for ln in CSS.splitlines() if ln.startswith(".switch-cell .k {"))
        self.assertIn("flex: 0 0 auto", kline, "flag 不能被压缩换行；让 label 承担换行")

    def test_mobile_still_hides_flags(self):
        self.assertIn(".switch-cell .k { display: none; }", CSS)

    def test_switch_markup_keeps_full_labels_and_flags(self):
        for text in ("连续批处理", "--cont-batching", "KV 不进显存", "--no-kv-offload",
                     "输出层不上卡", "--no-op-offload", "专家全放内存", "--cpu-moe"):
            self.assertIn(text, HTML, "ui.html 的开关标签/flag 不应省略源文本")
        for ident in SWITCH_IDS:
            self.assertIn('id="%s"' % ident, HTML)

    def test_smoke_captures_switch_metrics_and_viewport_override(self):
        self.assertIn("switchCells", SMOKE)
        self.assertIn("const viewportWidth = Number(args.width) || 1500;", SMOKE)
        self.assertIn("args.lang === \"en\"", SMOKE)


class BrowserSwitchLayoutCase(BrowserSmokeBase):
    def _wide(self, lang):
        extra = ("--width", "1920")
        if lang == "en":
            extra = extra + ("--lang", "en")
        self._reset()
        payload = self._run_smoke("console-redesign", "/", extra=extra)
        self.assertEqual(payload["errors"], [], payload["errors"])
        snap = payload["snapshot"]
        self.assertEqual(snap["switchCols"], 3, "宽屏 1920 应稳定 3 列（旧布局 4 列导致截断）")
        cells = snap["switchCells"]
        self.assertEqual({c["id"] for c in cells}, SWITCH_IDS, cells)
        self.assertTrue(all(c["kDisplay"] != "none" for c in cells), cells)
        bad = [c for c in cells if not (c["lblFits"] and c["kFits"])]
        self.assertEqual(bad, [], "宽屏 %s 下仍有开关标签/flag 被裁切: %r" % (lang, bad))
        return {c["id"]: c for c in cells}

    def test_wide_zh_switch_labels_and_flags_fit_in_full(self):
        cells = self._wide("zh")
        self.assertEqual(cells["contBatching"]["label"], "连续批处理")
        self.assertEqual(cells["contBatching"]["flag"], "--cont-batching")
        self.assertEqual(cells["noKvOffload"]["label"], "KV 不进显存")
        self.assertEqual(cells["noOpOffload"]["label"], "输出层不上卡")
        self.assertEqual(cells["noOpOffload"]["flag"], "--no-op-offload")
        self.assertEqual(cells["cpuMoe"]["label"], "专家全放内存")
        self.assertEqual(cells["cpuMoe"]["flag"], "--cpu-moe")
        for c in cells.values():
            self.assertEqual(c["lblScroll"], c["lblClient"], c["id"])
            self.assertEqual(c["kScroll"], c["kClient"], c["id"])

    def test_wide_en_switch_labels_wrap_instead_of_clipping(self):
        cells = self._wide("en")
        self.assertEqual(cells["contBatching"]["label"], "Continuous batching")
        self.assertEqual(cells["noOpOffload"]["label"], "Keep output layer off GPU")
        self.assertEqual(cells["noOpOffload"]["flag"], "--no-op-offload")
        self.assertEqual(cells["noOpOffload"]["lblScroll"], cells["noOpOffload"]["lblClient"])


if __name__ == "__main__":
    unittest.main()
