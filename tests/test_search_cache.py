# -*- coding: utf-8 -*-
"""搜索缓存淘汰（审计 P2-5）：并发下别的线程先删掉候选键时不能抛 KeyError。"""
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import search  # noqa: E402


class _Vanishing(dict):
    """模拟并发竞态：迭代器刚给出第一个键，那个键就被别的线程删掉了。"""

    def __iter__(self):
        iterator = dict.__iter__(self)
        first = next(iterator)
        dict.pop(self, first, None)
        yield first


class SearchCacheTest(unittest.TestCase):
    def setUp(self):
        self._old = search._SEARCH_CACHE
        self.addCleanup(self._restore)

    def _restore(self):
        search._SEARCH_CACHE = self._old

    def test_evict_trims_to_limit(self):
        now = time.time()
        search._SEARCH_CACHE = {f"k{i}": (now, "v") for i in range(70)}
        search._evict_cache()
        self.assertLessEqual(len(search._SEARCH_CACHE), 64)

    def test_evict_survives_concurrent_delete(self):
        now = time.time()
        racy = _Vanishing({f"k{i}": (now, "v") for i in range(70)})
        search._SEARCH_CACHE = racy
        search._evict_cache()          # 旧实现会在这里抛 KeyError
        self.assertLessEqual(len(racy), 64)

    def test_evict_drops_expired_entries(self):
        old = time.time() - search.SEARCH_CACHE_TTL - 10
        search._SEARCH_CACHE = {f"k{i}": (old, "v") for i in range(10)}
        search._evict_cache()
        self.assertEqual(search._SEARCH_CACHE, {})

    def test_no_unsafe_pop_in_source(self):
        src = (ROOT / "panel" / "core" / "search.py").read_text(encoding="utf-8")
        self.assertNotIn("_SEARCH_CACHE.pop(next(iter(", src)


if __name__ == "__main__":
    unittest.main()
