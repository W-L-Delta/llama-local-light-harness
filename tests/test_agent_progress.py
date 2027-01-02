# -*- coding: utf-8 -*-
"""Prefill 进度事件：llama.cpp return_progress → prompt_progress → prompt.progress → UI。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import events as E  # noqa: E402
from agent import loop as lp  # noqa: E402
from agent import transport  # noqa: E402


def _sse(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


class PromptProgressParsingTest(unittest.TestCase):
    def test_parse_prompt_progress_from_empty_delta_chunk(self):
        parsed = transport.parse_line(_sse({
            "choices": [{"delta": {}, "finish_reason": None}],
            "prompt_progress": {"total": 1200, "cache": 300, "processed": 750, "time_ms": 412.5},
        }))
        self.assertEqual(parsed["delta"], {})
        self.assertEqual(parsed["progress"], {"total": 1200, "cache": 300, "processed": 750, "time_ms": 412.5})
        self.assertEqual([e.type for e in transport._deltas(parsed)], ["prompt.progress"])
        ev = next(transport._deltas(parsed))
        self.assertEqual((ev.total, ev.cache, ev.processed), (1200, 300, 750))
        self.assertAlmostEqual(ev.time_ms, 412.5)
        self.assertEqual(ev.encode(), {"type": "prompt.progress", "proto": 2, "seq": 0,
                                       "turn_id": "", "agent_id": "root", "total": 1200,
                                       "cache": 300, "processed": 750, "time_ms": 412.5})

    def test_invalid_or_missing_progress_is_ignored(self):
        for pp in (None, "x", {}, {"total": 0}, {"total": -1}):
            obj = {"choices": [{"delta": {}}]}
            if pp is not None:
                obj["prompt_progress"] = pp
            parsed = transport.parse_line(_sse(obj))
            self.assertIsNone(parsed["progress"], pp)
            self.assertEqual(list(transport._deltas(parsed)), [])

    def test_fractional_total_below_one_is_ignored_not_zero_total(self):
        # total 在 (0,1) 小数时 int(total)=0 会产生非法 PromptProgress(total=0)。
        for total in (0.5, 0.999, 1e-9):
            pp = {"total": total, "cache": 0, "processed": 0, "time_ms": 1}
            self.assertIsNone(transport._progress_of({"prompt_progress": pp}), total)
            parsed = transport.parse_line(_sse({"choices": [{"delta": {}}],
                                                "prompt_progress": pp}))
            self.assertIsNone(parsed["progress"], total)
            self.assertEqual(list(transport._deltas(parsed)), [], total)
        # 整数化后 >= 1 的 total 仍照旧（1.9 → 1），clamp/cache 语义不变。
        self.assertEqual(transport._progress_of({"prompt_progress": {
            "total": 1.9, "cache": 0.5, "processed": 1.9, "time_ms": 2}}),
            {"total": 1, "cache": 0, "processed": 1, "time_ms": 2.0})

    def test_progress_values_are_clamped_and_processed_includes_cache_floor(self):
        parsed = transport.parse_line(_sse({"choices": [{"delta": {}}], "prompt_progress": {
            "total": 100, "cache": 80, "processed": 20, "time_ms": -3,
        }}))
        self.assertEqual(parsed["progress"], {"total": 100, "cache": 80, "processed": 80, "time_ms": 0.0})
        parsed = transport.parse_line(_sse({"choices": [{"delta": {}}], "prompt_progress": {
            "total": 100, "cache": 999, "processed": 999, "time_ms": 4,
        }}))
        self.assertEqual(parsed["progress"], {"total": 100, "cache": 100, "processed": 100, "time_ms": 4.0})

    def test_existing_delta_still_has_progress_none(self):
        parsed = transport.parse_line(_sse({"choices": [{"delta": {"content": "你"}}]}))
        self.assertIsNone(parsed["progress"])
        evs = list(transport._deltas(parsed))
        self.assertEqual([(e.channel, e.text) for e in evs], [("content", "你")])


class PromptProgressProtocolTest(unittest.TestCase):
    def test_builder_and_validate_allow_multiple_progress_before_content(self):
        b = E.Builder()
        seq = [b.started("t1", "c1", "qwen")]
        seq += [b.progress(1000, 200, 200, 10), b.progress(1000, 200, 600, 80)]
        seq += [b.delta("content", "回答"), b.finished("t1", "stop", {"role": "assistant", "content": "回答"})]
        E.validate(seq)
        self.assertEqual([e.type for e in seq],
                         ["turn.started", "prompt.progress", "prompt.progress", "message.delta", "turn.finished"])
        self.assertEqual(list(seq[1].encode().keys()),
                         ["type", "proto", "seq", "turn_id", "agent_id", "total", "cache",
                          "processed", "time_ms"])

    def test_progress_rejected_after_finish_and_illegal_numbers(self):
        b = E.Builder()
        b.started("t1", "c1", "qwen")
        fin = b.finished("t1", "stop", {"role": "assistant", "content": ""})
        with self.assertRaises(E.ProtocolError):
            b.progress(10, 0, 5, 1)
        with self.assertRaises(E.ProtocolError):
            E.validate([E.PromptProgress(total=0), fin])
        self.assertEqual(fin.type, "turn.finished")


class PromptProgressLoopTest(unittest.TestCase):
    def test_loop_requests_return_progress_and_forwards_as_protocol_event(self):
        from _agent_loop_helpers import FakeTransport, run, kinds
        t = FakeTransport([[
            E.PromptProgress(total=100, cache=20, processed=20, time_ms=1.0),
            E.PromptProgress(total=100, cache=20, processed=70, time_ms=40.0),
            E.MessageDelta(channel="content", text="好了"),
            transport.StreamEnd(finish_reason="stop"),
        ]])
        events, _executor, _session = run(t)
        self.assertTrue(t.payloads[0]["return_progress"])
        self.assertEqual(kinds(events), ["turn.started", "prompt.progress", "prompt.progress",
                                         "message.delta", "turn.finished"])
        prog = [e for e in events if e.type == "prompt.progress"]
        self.assertEqual([(e.processed, e.total) for e in prog], [(20, 100), (70, 100)])
        self.assertEqual(events[-1].finish_reason, "stop")


class PrefillProgressUiSourceTest(unittest.TestCase):
    def setUp(self):
        self.status = (ROOT / "web/assets/chat/agent-status.js").read_text(encoding="utf-8")
        self.render = (ROOT / "web/assets/chat/agent-render.js").read_text(encoding="utf-8")
        self.css = (ROOT / "web/assets/chat-layout.css").read_text(encoding="utf-8")
        self.refresh = (ROOT / "web/assets/chat-refresh.css").read_text(encoding="utf-8")

    def test_status_widget_has_bar_percentage_and_aria(self):
        for needle in ('className = "turn-pending-progress"', 'bar.className = "turn-pending-bar"',
                       'bar.setAttribute("role", "progressbar")', 'bar.setAttribute("aria-valuemin", "0")',
                       'bar.setAttribute("aria-valuemax", "100")', 'pct.className = "turn-pending-pct"',
                       'fill.style.width = value.toFixed(1) + "%"', 'pct.textContent = rounded + "%"',
                       'bar.setAttribute("aria-valuenow", String(rounded))'):
            self.assertIn(needle, self.status)
        self.assertIn("Number(progress.processed) || 0) / Number(progress.total) * 100", self.status)
        self.assertIn("wrap.hidden = !isContext", self.status)
        self.assertIn(".bub .turn-pending-progress {", self.css)
        self.assertIn(".bub .turn-pending-bar {", self.css)
        self.assertIn("transition: width .18s linear;", self.css)
        self.assertIn("font-variant-numeric: tabular-nums;", self.css)
        self.assertIn("prefers-reduced-motion: reduce", self.css)

    def test_event_planner_and_agent_render_forward_progress_to_pending(self):
        self.assertIn('if (type === "prompt.progress")', self.render)
        self.assertIn('kind: "prefill", total: Number(data.total) || 0', self.render)
        self.assertIn('if (action.kind === "prefill")', self.render)
        self.assertIn('window.setTurnPending(bubble, "context", null, action)', self.render)

    def test_table_cells_get_vertical_accents_between_columns(self):
        self.assertIn("border-right: 1px solid var(--accent); text-align: left; vertical-align: top;", self.refresh)
        self.assertIn(".bub table th:last-child, .bub table td:last-child { border-right: 0; }", self.refresh)
        self.assertIn(".bub table tr:last-child td { border-bottom: 0; }", self.refresh)


if __name__ == "__main__":
    unittest.main()
