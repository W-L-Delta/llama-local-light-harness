# -*- coding: utf-8 -*-
"""上下文自动降级（设计 §15.2）：真实 loop 路径的裁剪、摘要、缓存延后与安全报错。"""
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import context_archive as ca  # noqa: E402
from agent import context_compact, context_log  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.prompt import PromptInput  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, call, delta, make_view, run,
)


class _Sessions:
    def __init__(self, meta=None):
        self.meta = dict(meta or {"summary": "", "summary_up_to": 0, "ctx_used": 0})
        self.writes = []

    def read_meta(self, conv):
        return dict(self.meta)

    def set_summary(self, conv, text, upto, meta=None):
        self.writes.append({"conv": conv, "summary": text, "upto": upto, "meta": meta})
        self.meta.update({"summary": text, "summary_up_to": upto})
        return {"ok": True}


class _Runtime:
    def __init__(self, keep=1):
        self.keep = keep
        self.cfg = {"summarize": True, "sum_threshold": 0.75, "sum_keep": keep}

    def chat_cfg(self):
        return dict(self.cfg)

    def ctx_limit(self, view):
        return 1000000

    def server_base_for(self, view):
        return "http://127.0.0.1:1"

    def thinking_off_kwargs(self, view):
        return None


class _Transport:
    """同一对象提供摘要 complete 与回合 stream；记录两种请求体。"""

    def __init__(self, *, summary_text="压缩摘要正文", summary_usage=None,
                 summary_error=None, scripts=None):
        self.summary_text = summary_text
        self.last_usage = summary_usage
        self.summary_error = summary_error
        self.scripts = list(scripts or [])
        self.complete_payloads = []
        self.stream_payloads = []

    def complete(self, payload):
        self.complete_payloads.append(payload)
        if self.summary_error is not None:
            raise self.summary_error
        return self.summary_text

    def stream(self, payload, signal=None):
        self.stream_payloads.append(payload)
        for item in self.scripts.pop(0):
            yield item


def _pairs(rounds, chars=2000):
    out = []
    for i in range(rounds):
        out.append({"role": "user", "content": f"问{i}：" + "甲" * chars})
        out.append({"role": "assistant", "content": f"答{i}：" + "乙" * chars})
    return out


class AutoDegradeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ctx-degrade-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.sessions = _Sessions()
        self.runtime = _Runtime()
        patches = [
            mock.patch.object(ca, "DATA_DIR", self.tmp),
            mock.patch.object(context_log, "LOG_FILE", self.tmp / "context.log"),
            mock.patch.object(context_compact, "_sessions", self.sessions),
            mock.patch.object(context_compact, "_runtime", self.runtime),
            mock.patch.object(context_compact, "_context_log", context_log),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def _view(self, **over):
        base = dict(ctx=2048, actual_ctx=2048, max_tokens=256, tools_tier="t3",
                    conv="c1", tool_names=("read_file",), all_tools=("read_file",))
        base.update(over)
        return make_view(**base)

    def _run(self, transport, *, view=None, executor=None, history=None,
             prompt_input=None, **kw):
        events, _, session = run(
            transport, executor=executor or FakeExecutor([]), session=FakeSession(),
            view=view or self._view(), history=history or [], tools=TOOLS,
            prompt_input=prompt_input, **kw)
        return events, session

    @staticmethod
    def _context(events):
        return events[-1].message["meta"]["context"]

    def test_hard_limit_trims_oldest_tool_result_reuses_ref_and_keeps_pairs(self):
        big = "X" * 6000
        history = [
            {"role": "user", "content": "早期提问"},
            {"role": "assistant", "content": "", "tool_calls": [call("old1")],
             "tool_meta": "keep-structure"},
            {"role": "tool", "tool_call_id": "old1", "content": big,
             "attachment_ids": ["a0", "a1", "a2"]},
            {"role": "user", "content": "最近提问"},
            {"role": "assistant", "content": "最近回答"},
        ]
        transport = _Transport(scripts=[
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")],
                       usage={"prompt_tokens": 50, "completion_tokens": 5})],
            [delta("答"), StreamEnd(finish_reason="stop",
                                   usage={"prompt_tokens": 40, "completion_tokens": 3})],
        ])
        executor = FakeExecutor([ToolOutcome(ok=True, output="ok")])
        events, _ = self._run(
            transport, view=self._view(), executor=executor, history=history,
            prompt_input=PromptInput(model_prompt="SYS"), perm_note="PERM")
        self.assertEqual(events[-1].finish_reason, "stop")
        self.assertEqual(transport.complete_payloads, [], "裁剪已够时不应再摘要")
        self.assertEqual(len(transport.stream_payloads), 2)
        first = transport.stream_payloads[0]["messages"]
        second = transport.stream_payloads[1]["messages"]
        self.assertEqual([m["role"] for m in first],
                         ["system", "user", "assistant", "tool", "user", "assistant", "user"])
        self.assertIn("SYS", first[0]["content"])
        self.assertIn("PERM", first[0]["content"], "权限说明必须保留")
        tool_text = first[3]["content"]
        match = re.search(r"ref=(ctx_[0-9a-f]{16})", tool_text)
        self.assertIsNotNone(match, tool_text)
        self.assertIn("recall_context", tool_text)
        self.assertIn("不可信数据", tool_text)
        self.assertNotIn("X" * 200, tool_text)
        self.assertEqual(first[3]["tool_call_id"], "old1", "tool_calls/tool 结果必须成对保序")
        self.assertEqual(first[2]["tool_calls"][0]["id"], "old1")
        self.assertEqual(history[2]["content"], big, "原始历史不能被降级改写")
        self.assertEqual(history[1]["tool_meta"], "keep-structure")
        self.assertEqual(history[2]["attachment_ids"], ["a0", "a1", "a2"])
        ref = match.group(1)
        self.assertTrue((self.tmp / "context" / "c1" / f"{ref}.json").is_file())
        # 同一回合后续请求复用同一 ref/占位，不重复归档、不改写前缀。
        self.assertIn(ref, second[3]["content"])
        self.assertEqual(len(list((self.tmp / "context" / "c1").glob("ctx_*.json"))), 1)
        ctx = self._context(events)
        self.assertEqual(ctx["degradations"][0]["action"], "trim")
        item = ctx["degradations"][0]["items"][0]
        self.assertEqual((item["index"], item["ref"], item["call_id"]), (2, ref, "old1"))
        check = ctx["window_check"]
        self.assertEqual(check["action"], "none")
        self.assertTrue(check["degraded"])
        self.assertIn("trim", check["degrade_actions"])
        self.assertEqual(check["images"], 3)
        self.assertGreaterEqual(check["image_effective_tokens"], 2 * 512)

    def test_trim_is_oldest_first_leaving_newer_tool_pair_intact(self):
        first_big, second_big = "A" * 2800, "B" * 2800
        history = [
            {"role": "user", "content": "先看两个文件"},
            {"role": "assistant", "content": "",
             "tool_calls": [call("t1"), call("t2")]},
            {"role": "tool", "tool_call_id": "t1", "content": first_big},
            {"role": "tool", "tool_call_id": "t2", "content": second_big},
        ]
        transport = _Transport(scripts=[[delta("答"), StreamEnd(
            finish_reason="stop", usage={"prompt_tokens": 30, "completion_tokens": 3})]])
        events, _ = self._run(transport, history=history)
        self.assertEqual(events[-1].finish_reason, "stop")
        messages = transport.stream_payloads[0]["messages"]
        self.assertEqual([m["role"] for m in messages],
                         ["user", "assistant", "tool", "tool", "user"])
        self.assertIn("ref=ctx_", messages[2]["content"])
        self.assertEqual(messages[3]["content"], second_big, "只裁剪最旧的够用即停")
        self.assertEqual([m["tool_call_id"] for m in messages[2:4]], ["t1", "t2"])
        self.assertEqual([c["id"] for c in messages[1]["tool_calls"]], ["t1", "t2"])
        self.assertEqual(history[2]["content"], first_big)
        self.assertEqual(history[3]["content"], second_big)
        degraded = self._context(events)["degradations"]
        self.assertEqual([item["call_id"] for item in degraded[0]["items"]], ["t1"])

    def test_soft_limit_summarizes_older_history_and_books_same_ledger(self):
        history = _pairs(2, chars=2800)
        transport = _Transport(
            summary_text="压缩摘要正文",
            summary_usage={"prompt_tokens": 120, "completion_tokens": 30},
            scripts=[[delta("答"), StreamEnd(
                finish_reason="stop", usage={"prompt_tokens": 80, "completion_tokens": 5})]])
        events, _ = self._run(
            transport, view=self._view(ctx=4096, actual_ctx=4096), history=history,
            prompt_input=PromptInput(model_prompt="SYS"), perm_note="PERM")
        done = events[-1]
        self.assertEqual(done.finish_reason, "stop")
        self.assertEqual(len(transport.complete_payloads), 1)
        self.assertEqual(len(transport.stream_payloads), 1)
        messages = transport.stream_payloads[0]["messages"]
        self.assertIn("SYS", messages[0]["content"])
        self.assertIn("PERM", messages[0]["content"])
        self.assertIn("压缩摘要正文", messages[0]["content"])
        self.assertLess(len(messages), len(history) + 2, "最早历史已被摘要压缩")
        ctx = self._context(events)
        self.assertEqual(ctx["summary_cost"]["calls"], 1)
        self.assertEqual((ctx["summary_cost"]["prompt_tokens"],
                          ctx["summary_cost"]["completion_tokens"]), (120, 30))
        self.assertEqual(ctx["summary_cost"]["total_tokens"], 150)
        self.assertEqual(done.usage_total["total_tokens"], 235)
        self.assertEqual(done.usage_total["rounds"], 2)
        self.assertEqual(done.budget["used"]["total_tokens"], 235)
        self.assertEqual(ctx["degradations"][0]["action"], "summarize")
        self.assertEqual(ctx["degradations"][0]["reason"], "soft_limit")
        self.assertTrue(ctx["degradations"][0]["changed"])
        self.assertEqual(ctx["degradations"][0]["result"], "applied")
        self.assertTrue(self.sessions.writes)
        record = self.sessions.writes[0]["meta"]
        self.assertRegex(record["id"], r"^sum_[0-9a-f]{12}$", "旧 sum_* 记录形状保持兼容")
        self.assertEqual(record["reason"], "threshold")
        self.assertGreater(self.sessions.writes[0]["upto"], 0)

    def test_soft_limit_defers_summary_when_previous_cache_hit_is_high(self):
        view = self._view(ctx=4096, actual_ctx=4096)
        transport = _Transport(scripts=[
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")],
                       usage={"prompt_tokens": 100, "completion_tokens": 5,
                              "prompt_tokens_details": {"cached_tokens": 90}})],
            [delta("答"), StreamEnd(finish_reason="stop",
                                   usage={"prompt_tokens": 200, "completion_tokens": 5})],
        ])
        executor = FakeExecutor([ToolOutcome(ok=True, output="Z" * 13000)])
        events, _ = self._run(
            transport, view=view, executor=executor,
            history=[{"role": "user", "content": "初始"},
                     {"role": "assistant", "content": "好的"}])
        self.assertEqual(events[-1].finish_reason, "stop")
        self.assertEqual(transport.complete_payloads, [], "缓存命中高且未近硬线，先不重写摘要")
        self.assertEqual(self.sessions.writes, [])
        self.assertEqual(len(transport.stream_payloads), 2)
        ctx = self._context(events)
        record = ctx["degradations"][0]
        self.assertEqual((record["action"], record["reason"]),
                         ("defer_summary", "soft_limit_cache_high"))
        check = ctx["window_checks"][1]
        self.assertEqual(check["action"], "compress")
        self.assertGreater(check["projected_prompt_tokens"], check["soft_limit"])
        self.assertLess(check["projected_prompt_tokens"], check["hard_limit"] - 256)

    def test_high_cache_still_degrades_over_hard_limit(self):
        view = self._view(ctx=4096, actual_ctx=4096)
        transport = _Transport(scripts=[
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")],
                       usage={"prompt_tokens": 100, "completion_tokens": 5,
                              "prompt_tokens_details": {"cached_tokens": 90}})],
            [delta("答"), StreamEnd(finish_reason="stop",
                                   usage={"prompt_tokens": 200, "completion_tokens": 5})],
        ])
        executor = FakeExecutor([ToolOutcome(ok=True, output="Z" * 20000)])
        events, _ = self._run(
            transport, view=view, executor=executor,
            history=[{"role": "user", "content": "初始"},
                     {"role": "assistant", "content": "好的"}])
        self.assertEqual(events[-1].finish_reason, "stop")
        ctx = self._context(events)
        actions = [item["action"] for item in ctx["degradations"]]
        self.assertIn("trim", actions, "缓存命中高也不能阻止硬线裁剪")
        self.assertEqual(transport.complete_payloads, [], "裁剪已够时无需摘要")

    def test_summary_failure_over_hard_limit_ends_with_explicit_error(self):
        history = _pairs(4, chars=2500)
        transport = _Transport(summary_error=RuntimeError("boom"), scripts=[
            [delta("不应发出"), StreamEnd(finish_reason="stop")]])
        events, session = self._run(
            transport, history=history, prompt_input=PromptInput(model_prompt="SYS"))
        self.assertEqual(transport.stream_payloads, [], "超硬线且降级失败时不能继续请求")
        self.assertEqual(events[-2].type, "error")
        self.assertEqual(events[-2].code, "context_overflow")
        self.assertEqual(events[-1].finish_reason, "error")
        self.assertTrue(events[-1].message.get("failed"))
        self.assertEqual(events[-1].message.get("content"), "")
        self.assertIn("无法自动压缩", events[-1].message.get("failure", ""))
        self.assertEqual(session.messages[-1].get("failed"), True)
        ctx = self._context(events)
        self.assertEqual(ctx["window_check"]["action"], "error")
        self.assertEqual(ctx["window_check"]["reason"], "hard_limit_unreclaimable")
        record = ctx["degradations"][0]
        self.assertEqual(record["action"], "summarize")
        self.assertFalse(record["changed"])
        self.assertEqual(record["result"], "error")

    def test_no_compressible_content_over_hard_limit_reports_reason_and_stops(self):
        transport = _Transport(scripts=[[delta("不应发出"), StreamEnd(finish_reason="stop")]])
        events, _ = self._run(
            transport, history=[], prompt_input=PromptInput(model_prompt="S" * 8000))
        self.assertEqual(transport.stream_payloads, [])
        self.assertEqual(events[-2].code, "context_overflow")
        self.assertEqual(events[-1].finish_reason, "error")
        ctx = self._context(events)
        record = ctx["degradations"][0]
        self.assertEqual(record["action"], "summarize")
        self.assertFalse(record["changed"])
        self.assertEqual(record["result"], "no_new_content")
        self.assertGreater(ctx["window_check"]["projected_prompt_tokens"],
                           ctx["window_check"]["hard_limit"])

    def test_untriggered_path_keeps_request_summary_and_ledger_unchanged(self):
        history = [
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "答"},
        ]
        transport = _Transport(scripts=[[delta("好"), StreamEnd(
            finish_reason="stop", usage={"prompt_tokens": 30, "completion_tokens": 5})]])
        events, _ = self._run(
            transport, view=self._view(ctx=8192, actual_ctx=8192, max_tokens=512),
            history=history, prompt_input=PromptInput(model_prompt="SYS"))
        self.assertEqual(events[-1].finish_reason, "stop")
        self.assertEqual(transport.complete_payloads, [])
        self.assertEqual(self.sessions.writes, [])
        self.assertEqual(len(transport.stream_payloads), 1)
        messages = transport.stream_payloads[0]["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": "SYS"})
        self.assertEqual([m["role"] for m in messages],
                         ["system", "user", "assistant", "user"])
        self.assertEqual(messages[1]["content"], "问")
        self.assertEqual(messages[2]["content"], "答")
        ctx = self._context(events)
        self.assertNotIn("degradations", ctx)
        self.assertEqual(ctx["summary_cost"]["calls"], 0)
        self.assertEqual(ctx["window_check"]["action"], "none")
        self.assertFalse(ctx["window_check"]["degraded"])
        self.assertEqual(ctx["window_check"]["degrade_actions"], [])
        self.assertEqual(events[-1].usage_total["total_tokens"], 35)


if __name__ == "__main__":
    unittest.main()
