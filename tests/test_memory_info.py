# -*- coding: utf-8 -*-
"""内存条口径（F-02）：mmap 模型页算在「可回收缓存」里，不能被当成空闲。

背景：Linux 现场内存条显示「2.9 / 30.1 GB」却明显卡顿——面板只报
total − MemAvailable，而 mmap 的 GGUF 页面全落在 page cache（可回收），
看起来像「内存没被用」。修法：后端多给 cached_gb / available_gb / free_gb，
前端画「已用 / 可回收缓存 / 空闲」分段条。

这里用纯函数 parse_meminfo 覆盖解析，再从 memory_info 验证各段口径。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_en

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import panelhwinfo  # noqa: E402

MEMINFO = """MemTotal:       33554432 kB
MemFree:         2097152 kB
MemAvailable:   10485760 kB
Buffers:          131072 kB
Cached:          8388608 kB
SReclaimable:     524288 kB
Shmem:             65536 kB
HugePages_Total:       0
"""


class ParseMeminfoTest(unittest.TestCase):
    def test_kb_converted_to_bytes(self):
        vals = panelhwinfo.parse_meminfo(MEMINFO)
        self.assertEqual(vals["MemTotal"], 33554432 * 1024)
        self.assertEqual(vals["MemAvailable"], 10485760 * 1024)

    def test_count_without_unit_kept_raw(self):
        # HugePages_* 是页数，不是 kB；乘 1024 会变成天文数字
        vals = panelhwinfo.parse_meminfo("HugePages_Total:       0\n")
        self.assertEqual(vals["HugePages_Total"], 0)

    def test_bad_lines_ignored(self):
        vals = panelhwinfo.parse_meminfo("garbage\nMemFree: x kB\n\nMemFree: 1024 kB\n")
        self.assertEqual(vals, {"MemFree": 1024 * 1024})


class MemoryInfoTest(unittest.TestCase):
    def _linux_info(self):
        fake = mock.Mock()
        fake.read_text.return_value = MEMINFO
        with mock.patch.object(panelhwinfo, "IS_WIN", False), \
                mock.patch.object(panelhwinfo, "Path", return_value=fake):
            return panelhwinfo.memory_info(0)

    def test_segments_add_up(self):
        info = self._linux_info()
        self.assertEqual(info["total_gb"], 32.0)
        self.assertEqual(info["used_gb"], 22.0)       # (32 − 10) GiB，口径不变
        self.assertEqual(info["cached_gb"], 8.0)      # MemAvailable − MemFree
        self.assertEqual(info["free_gb"], 2.0)
        self.assertEqual(info["available_gb"], 10.0)
        self.assertEqual(info["percent"], 69)         # 22 / 32

    def test_used_semantics_unchanged(self):
        # 调参预算 / 常驻增量读 used_gb：改了这里等于偷偷改推荐器
        info = self._linux_info()
        self.assertEqual(info["used_gb"], round(32.0 - 10.0, 1))

    def test_cache_never_negative(self):
        fake = mock.Mock()
        # 极端内核：MemAvailable < MemFree（理论上不该出现），不能出负数
        fake.read_text.return_value = "MemTotal: 1048576 kB\nMemFree: 524288 kB\nMemAvailable: 262144 kB\n"
        with mock.patch.object(panelhwinfo, "IS_WIN", False), \
                mock.patch.object(panelhwinfo, "Path", return_value=fake):
            info = panelhwinfo.memory_info(0)
        self.assertEqual(info["cached_gb"], 0.0)


class RamBarFrontendTest(unittest.TestCase):
    """静态守卫：前端必须把缓存段画出来，别退回「单条 used%」。"""

    def test_render_status_uses_cached_gb(self):
        src = (ROOT / "panel" / "assets" / "ui" / "render-status.js").read_text(encoding="utf-8")
        self.assertIn("cached_gb", src)
        self.assertIn("可回收缓存", src)
        ram_block = src[src.index("if (d.memory && d.memory.total_gb)"):]
        self.assertNotIn("其余/空闲 {pct}%", ram_block, "RAM 条不该再把缓存混进「其余/空闲」")

    def test_ui_html_has_segment_containers(self):
        html = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
        self.assertIn('id="ramSeg"', html)
        self.assertIn('id="ramLegend"', html)

    def test_english_keys_present(self):
        en = console_en()
        for key in ("已用 {gb} GB", "其它已用 {gb} GB", "可回收缓存 {gb} GB", "空闲 {gb} GB"):
            self.assertIn('"' + key + '"', en, f"英文词表缺 {key}")


if __name__ == "__main__":
    unittest.main()
