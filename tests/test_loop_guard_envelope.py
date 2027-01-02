# -*- coding: utf-8 -*-
"""守卫优先消费 ToolOutcome 信封；未自报时才按写类工具名回退。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import loop_guard_wire as gw  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402


class GuardEnvelopeCase(unittest.TestCase):
    def test_reported_changed_and_effect_hash_are_used(self):
        t = SimpleNamespace(guard_results=set(), guard_round=[])
        out = ToolOutcome(ok=True, output="new", changed=True, effect_hash="abc123")
        gw.guard_call(t, "read_file", {}, out)
        rec = t.guard_round[-1]
        self.assertTrue(rec.changed)
        self.assertEqual(rec.result_hash, "abc123")

    def test_unspecified_changed_falls_back_to_write_tool(self):
        t = SimpleNamespace(guard_results=set(), guard_round=[])
        out = ToolOutcome(ok=True, output="written")
        gw.guard_call(t, "write_file", {}, out)
        self.assertTrue(t.guard_round[-1].changed)
        t2 = SimpleNamespace(guard_results=set(), guard_round=[])
        out2 = ToolOutcome(ok=True, output="read")
        gw.guard_call(t2, "read_file", {}, out2)
        self.assertFalse(t2.guard_round[-1].changed)

    def test_reported_false_wins_even_for_write_tool(self):
        t = SimpleNamespace(guard_results=set(), guard_round=[])
        out = ToolOutcome(ok=True, output="noop", changed=False)
        gw.guard_call(t, "write_file", {}, out)
        self.assertFalse(t.guard_round[-1].changed)


if __name__ == "__main__":
    unittest.main()
