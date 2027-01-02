# -*- coding: utf-8 -*-
"""ContextLedger 剩余闭环：TurnBudget 同源、token 归档阈值、摘要预检/成本、图片与窗口观测。"""
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import context_archive as ca  # noqa: E402
from agent import context_log, summarize  # noqa: E402
from agent import events as E  # noqa: E402
from agent import runtime, sessions  # noqa: E402
from agent.context_compact import maybe_summarize  # noqa: E402
from agent.context_ledger import ContextLedger  # noqa: E402
from agent.executor import Executor, ToolOutcome  # noqa: E402
from agent.loop_guard_wire import budget_finish_round, init_turn_budget  # noqa: E402
from agent.loop_v2 import UsageLedger, init_context_ledger  # noqa: E402
from agent.prompt import PromptInput  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from api import agent as api_agent  # noqa: E402
from core.loop_guard import LoopGuard, TurnBudget  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, FakeTransport, call, delta, make_view, run,
)


def _turn(**over):
    base = dict(lang="zh", guard=LoopGuard(), guard_round=[], guard_results=set(),
                guard_stop=False, perm_note="", timing=SimpleNamespace(t0=time.monotonic()))
    base.update(over)
    return SimpleNamespace(**base)


class TurnBudgetSourceCase(unittest.TestCase):
    def test_actual_ctx_drives_budget_and_ledger_same_source(self):
        view = SimpleNamespace(tools_tier="t3", ctx=8192, actual_ctx=16384)
        t = SimpleNamespace()
        budget = init_turn_budget(t, view, 99)
        self.assertEqual(budget.max_total_tokens, 16384 * 20)
        ledger = init_context_ledger(t, view)
        self.assertEqual((ledger.n_ctx, ledger.window.n_ctx_source), (16384, "props"))
        self.assertEqual(ledger.max_total_tokens, budget.max_total_tokens)
        fallback = init_turn_budget(SimpleNamespace(), SimpleNamespace(
            tools_tier="t3", ctx=8192, actual_ctx=0), 99)
        self.assertEqual(fallback.max_total_tokens, 8192 * 20)

    def test_card_token_override_still_wins(self):
        view = SimpleNamespace(tools_tier="t3", ctx=8192, actual_ctx=16384,
                               budget_max_total_tokens=777)
        t = SimpleNamespace()
        budget = init_turn_budget(t, view, 99)
        self.assertEqual(budget.max_total_tokens, 777)
        ledger = init_context_ledger(t, view)
        self.assertEqual(ledger.max_total_tokens, 777)

    def test_budget_usage_ledger_delta_counts_final_and_never_double_counts(self):
        ledger = UsageLedger()
        t = _turn(usage_ledger=ledger,
                  budget=TurnBudget(max_rounds=99, max_active_ms=0, max_total_tokens=100),
                  usage=None)
        ledger.note({"prompt_tokens": 60, "completion_tokens": 10})
        self.assertFalse(budget_finish_round(t))
        self.assertEqual((t.budget.rounds, t.budget.total_tokens), (1, 70))
        self.assertFalse(budget_finish_round(t))
        self.assertEqual(t.budget.total_tokens, 70, "无新增 usage 时不能重复累计")
        ledger.note({"prompt_tokens": 20, "completion_tokens": 15})
        self.assertTrue(budget_finish_round(t))
        self.assertEqual(t.budget.total_tokens, 105)
        self.assertEqual(t.budget_reason, "total_tokens")
        self.assertIn("回合预算", t.perm_note)

    def test_loop_budget_total_includes_tool_and_final_round_tokens(self):
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")],
                       usage={"prompt_tokens": 8, "completion_tokens": 2})],
            [delta("收尾"), StreamEnd(finish_reason="stop",
                                     usage={"prompt_tokens": 5, "completion_tokens": 3})],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="ok")])
        view = make_view(ctx=8192, actual_ctx=8192, max_rounds=20, tools_tier="t3")
        events, _, _ = run(transport, executor=ex, session=FakeSession(),
                           view=view, tools=TOOLS)
        used = events[-1].budget["used"]
        self.assertEqual(used["total_tokens"], 18)
        self.assertEqual(used["rounds"], 2)


class TokenArchiveThresholdCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ctx-ledger-archive-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for patcher in (
            mock.patch.object(ca, "DATA_DIR", self.tmp),
            mock.patch.object(context_log, "LOG_FILE", self.tmp / "context.log"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_archive_text_force_overrides_char_floor_but_default_keeps_it(self):
        text = "x" * 1500
        self.assertIsNone(ca.archive_text("c1", "read_file", text))
        ref = ca.archive_text("c1", "read_file", text, force=True)
        self.assertIsNotNone(ref)
        self.assertTrue((self.tmp / "context" / "c1" / f"{ref}.json").is_file())

    def test_executor_archives_by_token_ledger_below_char_threshold(self):
        ledger = ContextLedger(4096, max_tokens=256, tier="t3", n_ctx_source="card")
        view = make_view(tool_names=("read_file",), all_tools=("read_file",))
        ex = Executor(view, runner=lambda p: {"ok": True, "output": "x" * 1500},
                      context_archive_enabled=True, context_ledger=ledger)
        out = ex.run("read_file", {"path": "a.txt"})
        plan = ledger.tool_decisions[-1]
        self.assertTrue(plan.archive_required)
        self.assertTrue(out.archive_ref.startswith("ctx_"))
        self.assertIn("ref=" + out.archive_ref, out.output)
        self.assertGreater(ledger.tool_archived_tokens, 0)
        self.assertTrue((self.tmp / "context" / "c1" / f"{out.archive_ref}.json").is_file())

    def test_executor_without_ledger_keeps_old_char_threshold(self):
        view = make_view(tool_names=("read_file",), all_tools=("read_file",))
        ex = Executor(view, runner=lambda p: {"ok": True, "output": "y" * 1500},
                      context_archive_enabled=True)
        out = ex.run("read_file", {"path": "a.txt"})
        self.assertEqual(out.archive_ref, "")
        self.assertEqual(len(out.output), 1500)


class _SummaryTransport:
    def __init__(self, text="压缩摘要", usage=None):
        self.text = text
        self.last_usage = usage
        self.payloads = []

    def complete(self, payload):
        self.payloads.append(payload)
        return self.text


class _SummarySessions:
    def __init__(self):
        self.writes = []

    def read_meta(self, conv):
        return {"summary": "", "summary_up_to": 0, "ctx_used": 0}

    def set_summary(self, conv, text, upto, meta=None):
        self.writes.append((conv, text, upto, meta))
        return {"ok": True}


class SummaryLedgerCase(unittest.TestCase):
    def _history(self, rounds=8, chars=2000):
        out = []
        for i in range(rounds):
            out.append({"role": "user", "content": f"问{i}：" + "甲" * chars})
            out.append({"role": "assistant", "content": f"答{i}：" + "乙" * chars})
        return out

    def _runtime(self, limit=1000000):
        return SimpleNamespace(
            chat_cfg=lambda: {"summarize": True, "sum_threshold": 0.75, "sum_keep": 2},
            ctx_limit=lambda view: limit,
            server_base_for=lambda view: "http://127.0.0.1:1",
        )

    def _view(self, actual_ctx=12000):
        return SimpleNamespace(conv="c1", alias="qwen", actual_ctx=actual_ctx,
                               ctx=0, max_tokens=500, tools_tier="t2")

    def test_soft_trigger_uses_ledger_and_records_actual_summary_cost(self):
        ledger = ContextLedger(12000, 500, "t2", n_ctx_source="props")
        transport = _SummaryTransport(usage={"prompt_tokens": 120, "completion_tokens": 30})
        sessions = _SummarySessions()
        events = []
        log = SimpleNamespace(log_event=lambda event, **fields: events.append((event, fields)))
        history = self._history()
        target_chars = int(ledger.window.summary_target_tokens * ledger.chars_per_token)
        target_chars = max(300, min(1500, target_chars))
        summary, upto = maybe_summarize(
            self._view(), history, lang="zh", sessions=sessions, runtime=self._runtime(),
            log=log, transport=transport, context_ledger=ledger)
        self.assertEqual((summary, upto), ("压缩摘要", sessions.writes[0][2]))
        payload = transport.payloads[0]
        self.assertEqual(payload["messages"][0]["content"],
                         summarize.prompt_for("zh", target_chars))
        self.assertEqual(payload["max_tokens"], summarize.max_tokens_for(target_chars))
        self.assertEqual(events[0][1]["ledger_action"], "compress")
        self.assertEqual(ledger.rounds[-1].kind, "summary")
        self.assertEqual(ledger.rounds[-1].source, "actual")
        self.assertEqual(ledger.summary_cost["calls"], 1)
        self.assertEqual(
            (ledger.summary_cost["prompt_tokens"], ledger.summary_cost["completion_tokens"]),
            (120, 30))
        self.assertEqual(ledger.summary()["total_tokens"], 150)

    def test_hard_trigger_and_estimated_cost_fallback(self):
        ledger = ContextLedger(1024, 256, "t3", n_ctx_source="props")
        transport = _SummaryTransport()
        sessions = _SummarySessions()
        events = []
        log = SimpleNamespace(log_event=lambda event, **fields: events.append((event, fields)))
        history = self._history(rounds=4, chars=250)
        summary, _ = maybe_summarize(
            self._view(actual_ctx=1024), history, lang="zh", sessions=sessions,
            runtime=self._runtime(), log=log, transport=transport, context_ledger=ledger)
        self.assertEqual(summary, "压缩摘要")
        self.assertEqual(events[0][1]["ledger_action"], "error")
        self.assertEqual(ledger.rounds[-1].kind, "summary")
        self.assertEqual(ledger.rounds[-1].source, "estimated")
        self.assertEqual(ledger.summary_cost["calls"], 1)
        self.assertGreater(ledger.summary_cost["total_tokens"], 0)

    def test_ledger_path_ignores_legacy_ratio_when_below_soft(self):
        transport = _SummaryTransport()
        sessions = _SummarySessions()
        events = []
        log = SimpleNamespace(log_event=lambda event, **fields: events.append((event, fields)))
        history = self._history(rounds=4, chars=300)
        summary, upto = maybe_summarize(
            self._view(actual_ctx=100000), history, lang="zh", sessions=sessions,
            runtime=self._runtime(limit=1000), log=log, transport=transport)
        self.assertEqual((summary, upto), ("", 0))
        self.assertEqual(transport.payloads, [])
        self.assertEqual(sessions.writes, [])
        self.assertEqual(events, [])

    def test_without_actual_ctx_legacy_threshold_and_target_stay(self):
        transport = _SummaryTransport()
        sessions = _SummarySessions()
        events = []
        log = SimpleNamespace(log_event=lambda event, **fields: events.append((event, fields)))
        history = self._history(rounds=8, chars=200)
        view = SimpleNamespace(conv="c1", alias="qwen", ctx=0, max_tokens=1024)
        summary, _ = maybe_summarize(
            view, history, lang="zh", sessions=sessions, runtime=self._runtime(limit=1000),
            log=log, transport=transport)
        self.assertEqual(summary, "压缩摘要")
        payload = transport.payloads[0]
        self.assertEqual(payload["messages"][0]["content"],
                         summarize.prompt_for("zh", summarize.summary_target_chars(1000)))
        self.assertNotIn("ledger_action", events[0][1])


class WindowPrecheckCase(unittest.TestCase):
    def test_window_meta_records_action_target_and_does_not_block(self):
        view = make_view(ctx=1024, actual_ctx=1024, max_tokens=256, tools_tier="t3")
        transport = FakeTransport([[StreamEnd(finish_reason="stop", usage={
            "prompt_tokens": 10, "completion_tokens": 2})]])
        events, _, _ = run(
            transport, view=view, session=FakeSession(),
            history=[{"role": "user", "content": "x" * 3000}])
        self.assertEqual(events[-1].message["content"], "")
        ctx = events[-1].message["meta"]["context"]
        check = ctx["window_check"]
        self.assertEqual(check["action"], "error")
        self.assertEqual(check["reason"], "hard_limit_unreclaimable")
        self.assertEqual(check["summary_target_tokens"], 256)
        self.assertGreater(check["projected_prompt_tokens"], check["hard_limit"])
        self.assertEqual(len(ctx["window_checks"]), 1)
        self.assertEqual(json.loads(json.dumps(ctx))["window_check"]["action"], "error")

    def test_history_and_tool_images_enter_window_precheck(self):
        view = make_view(ctx=8192, actual_ctx=8192, max_tokens=512, tools_tier="t3")
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")],
                       usage={"prompt_tokens": 20, "completion_tokens": 2})],
            [delta("答"), StreamEnd(finish_reason="stop",
                                   usage={"prompt_tokens": 30, "completion_tokens": 3})],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="done", images=("t1",))])
        history = [{"role": "user", "content": "带图", "attachment_ids": ["h1", "h2", "h3"]}]
        events, _, _ = run(transport, executor=ex, session=FakeSession(),
                           view=view, tools=TOOLS, history=history)
        checks = events[-1].message["meta"]["context"]["window_checks"]
        self.assertEqual(len(checks), 2)
        self.assertEqual(checks[0]["images"], 3)
        self.assertEqual(checks[1]["images"], 4)
        self.assertGreaterEqual(checks[1]["image_effective_tokens"], 2 * 512)
        self.assertGreaterEqual(checks[1]["projected_prompt_tokens"],
                                checks[1]["image_effective_tokens"])
        self.assertIn("summary_target_tokens", checks[1])


class _DualTransport:
    """同一对象模拟摘要 complete 与回合 stream；记录摘要 usage。"""

    def __init__(self, *, summary_text="摘要正文", summary_usage=None, scripts=None):
        self.summary_text = summary_text
        self.last_usage = summary_usage
        self.scripts = list(scripts or [])
        self.complete_payloads = []
        self.stream_payloads = []

    def complete(self, payload):
        self.complete_payloads.append(payload)
        return self.summary_text

    def stream(self, payload, signal=None):
        self.stream_payloads.append(payload)
        for item in self.scripts.pop(0):
            yield item


class SummaryTurnApiCase(unittest.TestCase):
    def _history(self, rounds=8, chars=2000):
        out = []
        for i in range(rounds):
            out.append({"role": "user", "content": f"问{i}：" + "甲" * chars})
            out.append({"role": "assistant", "content": f"答{i}：" + "乙" * chars})
        return out

    def _view(self, actual_ctx):
        return make_view(ctx=0, actual_ctx=actual_ctx, max_tokens=500,
                         tools_tier="tier2", conv="c1",
                         tool_names=("read_file",), all_tools=("read_file",))

    def _patch(self, view, history, transport, writes):
        def set_summary(conv, text, upto, **kw):
            writes.append((conv, text, upto))
            return {"ok": True}

        patches = [
            mock.patch.object(runtime, "resolve_view", lambda conv="": view),
            mock.patch.object(sessions, "load_messages", lambda conv: list(history)),
            mock.patch.object(sessions, "read_meta", lambda conv: {
                "summary": "", "summary_up_to": 0, "ctx_used": 0}),
            mock.patch.object(sessions, "set_summary", set_summary),
            mock.patch.object(runtime, "chat_cfg", lambda: {
                "summarize": True, "sum_threshold": 0.75, "sum_keep": 2}),
            mock.patch.object(runtime, "ctx_limit", lambda view: 1000000),
            mock.patch.object(runtime, "server_base_for",
                              lambda view: "http://127.0.0.1:1"),
            mock.patch.object(runtime, "make_transport", lambda *a, **k: transport),
            mock.patch.object(runtime, "thinking_off_kwargs", lambda view: None),
            mock.patch.object(runtime, "prompt_input_for",
                              lambda v: PromptInput(model_prompt="")),
            mock.patch.object(runtime, "tools_schema", lambda *a, **k: []),
            mock.patch.object(runtime, "permission_note_for", lambda *a, **k: ""),
            mock.patch.object(runtime, "tools_notice_for",
                              lambda v, change_note="", lang="zh": ""),
            mock.patch.object(runtime, "model_tools_notice",
                              lambda text="", lang="zh": ""),
            mock.patch.object(runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(runtime, "make_executor",
                              lambda *a, **k: FakeExecutor([])),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
            mock.patch("agent.context_log.log_event", lambda *a, **k: None),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def _run(self, ctx):
        events = list(api_agent.run_turn(**api_agent._turn_kwargs(ctx)))
        E.validate(events)
        return events

    def test_api_auto_summary_ledger_flows_into_loop_usage_and_budget(self):
        view = self._view(12000)
        history = self._history()
        transport = _DualTransport(
            summary_usage={"prompt_tokens": 300, "completion_tokens": 50},
            scripts=[[delta("答"), StreamEnd(
                finish_reason="stop",
                usage={"prompt_tokens": 100, "completion_tokens": 10})]])
        writes = []
        self._patch(view, history, transport, writes)
        ctx = api_agent._prepare({"prompt": "再问", "conv": "c1"}, persist_user=False)
        ledger = ctx["view"].context_ledger
        self.assertIsInstance(ledger, ContextLedger)
        self.assertIsNone(view.context_ledger)
        self.assertEqual(ledger.summary_cost["calls"], 1)
        self.assertEqual(ledger.summary_cost["total_tokens"], 350)
        self.assertEqual(len(transport.complete_payloads), 1)
        self.assertEqual(len(writes), 1)

        done = self._run(ctx)[-1]
        self.assertEqual(done.finish_reason, "stop")
        self.assertEqual((done.usage["prompt_tokens"], done.usage["completion_tokens"]),
                         (100, 10))
        self.assertEqual(done.usage_total, {
            "prompt_tokens": 400, "completion_tokens": 60, "total_tokens": 460,
            "cached_tokens": 0, "reasoning_tokens": 0, "peak_prompt_tokens": 300,
            "rounds": 2,
        })
        self.assertEqual(done.message["meta"]["usage_total"], done.usage_total)
        self.assertEqual(done.budget["used"]["total_tokens"], 460)
        context = done.message["meta"]["context"]
        self.assertEqual(context["summary_cost"]["calls"], 1)
        self.assertEqual(context["summary_cost"]["total_tokens"], 350)
        self.assertEqual((context["total_tokens"], context["rounds"]), (460, 2))
        self.assertIs(ctx["view"].context_ledger, ledger)
        self.assertEqual(ledger.summary()["total_tokens"], 460)

    def test_no_summary_path_keeps_model_only_usage_and_budget(self):
        view = self._view(100000)
        history = self._history(rounds=4, chars=100)
        transport = _DualTransport(scripts=[[delta("答"), StreamEnd(
            finish_reason="stop", usage={"prompt_tokens": 20, "completion_tokens": 5})]])
        writes = []
        self._patch(view, history, transport, writes)
        ctx = api_agent._prepare({"prompt": "再问", "conv": "c1"}, persist_user=False)
        ledger = ctx["view"].context_ledger
        self.assertIsNotNone(ledger)
        self.assertEqual(ledger.summary_cost["calls"], 0)
        self.assertEqual(transport.complete_payloads, [])
        self.assertEqual(writes, [])
        done = self._run(ctx)[-1]
        self.assertEqual(done.usage_total["total_tokens"], 25)
        self.assertEqual(done.usage_total["rounds"], 1)
        self.assertEqual(done.budget["used"]["total_tokens"], 25)
        context = done.message["meta"]["context"]
        self.assertEqual(context["summary_cost"]["calls"], 0)
        self.assertEqual((context["total_tokens"], context["rounds"]), (25, 1))

    def test_ledger_instances_do_not_leak_between_requests(self):
        view = self._view(12000)
        history = self._history()
        transport = _DualTransport(
            summary_usage={"prompt_tokens": 300, "completion_tokens": 50})
        writes = []
        self._patch(view, history, transport, writes)
        first = api_agent._prepare({"prompt": "第一问", "conv": "c1"}, persist_user=False)
        second = api_agent._prepare({"prompt": "第二问", "conv": "c1"}, persist_user=False)
        first_ledger = first["view"].context_ledger
        second_ledger = second["view"].context_ledger
        self.assertIsNot(first_ledger, second_ledger)
        self.assertEqual((first_ledger.summary_cost["calls"],
                          first_ledger.summary_cost["total_tokens"]), (1, 350))
        self.assertEqual((second_ledger.summary_cost["calls"],
                          second_ledger.summary_cost["total_tokens"]), (1, 350))
        self.assertEqual(len(writes), 2)
        self.assertIsNone(view.context_ledger)


if __name__ == "__main__":
    unittest.main()
