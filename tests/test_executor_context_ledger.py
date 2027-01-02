# -*- coding: utf-8 -*-
"""Executor 可选接入 ContextLedger：工具结果按 token 预算截断，recall 也计入。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent.context_ledger import ContextLedger  # noqa: E402
from agent.executor import TRUNCATE_NOTE, Executor  # noqa: E402
from _agent_loop_helpers import make_view  # noqa: E402


class ExecutorLedgerCase(unittest.TestCase):
    def test_long_tool_result_uses_token_visible_budget(self):
        ledger = ContextLedger(4096, max_tokens=256, tier="t3", n_ctx_source="card")
        view = make_view(tool_names=("read_file",), all_tools=("read_file",))
        ex = Executor(view, runner=lambda p: {"ok": True, "output": "x" * 5000},
                      context_archive_enabled=False, context_ledger=ledger)
        out = ex.run("read_file", {"path": "a.txt"})
        self.assertTrue(out.truncated)
        plan = ledger.tool_decisions[-1]
        self.assertEqual(len(out.output), plan.visible_chars + len(TRUNCATE_NOTE))
        self.assertGreater(ledger.tool_visible_tokens, 0)
        self.assertGreater(ledger.tool_archived_tokens, 0)

    def test_recall_result_is_counted_in_token_budget(self):
        ledger = ContextLedger(4096, max_tokens=256, tier="t3", n_ctx_source="card")
        view = make_view(tool_names=("recall_context",), all_tools=("recall_context",))
        ex = Executor(view, runner=lambda p: {"ok": True, "output": "x"},
                      context_archive_enabled=False, context_ledger=ledger)
        with mock.patch("agent.executor.context_recall.handle", return_value=(True, "y" * 4000)):
            out = ex.run("recall_context", {"ref": "ctx_1234567890abcdef"})
        self.assertTrue(out.ok)
        self.assertTrue(out.truncated)
        self.assertEqual(len(ledger.tool_decisions), 1)
        self.assertTrue(ledger.tool_decisions[0].recall)
        self.assertFalse(ledger.tool_decisions[0].archive_required)


if __name__ == "__main__":
    unittest.main()
