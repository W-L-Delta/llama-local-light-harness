# -*- coding: utf-8 -*-
"""gguf 头缓存上限（审计 P3-7）：键含 mtime，长期运行不能只增不减。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import gguf  # noqa: E402


class GgufCacheTest(unittest.TestCase):
    def setUp(self):
        self._old = dict(gguf._CACHE)
        gguf._CACHE.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old)

    def test_cache_is_bounded(self):
        for i in range(gguf._CACHE_MAX + 20):
            gguf._cache_put((str(i), 0, 0), {"ok": True, "n": i})
        self.assertEqual(len(gguf._CACHE), gguf._CACHE_MAX)
        self.assertNotIn((str(0), 0, 0), gguf._CACHE, "最旧的条目应被淘汰")
        self.assertIn((str(gguf._CACHE_MAX + 19), 0, 0), gguf._CACHE)

    def test_oldest_is_evicted_first(self):
        gguf._cache_put(("a", 0, 0), {"ok": True})
        gguf._cache_put(("b", 0, 0), {"ok": True})
        for i in range(gguf._CACHE_MAX - 1):
            gguf._cache_put((f"x{i}", 0, 0), {"ok": True})
        self.assertNotIn(("a", 0, 0), gguf._CACHE)


if __name__ == "__main__":
    unittest.main()
