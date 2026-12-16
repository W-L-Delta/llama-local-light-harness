# -*- coding: utf-8 -*-
"""阶段 3/4：上下文估算与摘要（`panel/agent/summarize.py`）。

对齐 `pure.js` 的 `estimateTokens` / `splitIndex` 与 `summarize.js` 的
`maybeSummarize` / `summarizeHistory` / `applySummary`。

重点盯住三件在迁移里最容易走样的事：
1. 落点选在一条 user 消息上（保留区从完整一轮开始）；
2. 增量摘要要把已有摘要喂回去，否则每压一次丢一次早期信息；
3. `tool` 消息不进摘要（过程不是结论），但**仍然算进** token 估算。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import summarize as sm  # noqa: E402


def convo():
    return [
        {"role": "user", "content": "第一轮问题" * 10},
        {"role": "assistant", "content": "第一轮回答"},
        {"role": "tool", "tool_call_id": "c1", "content": "工具输出" * 50},
        {"role": "user", "content": "第二轮问题"},
        {"role": "assistant", "content": "第二轮回答"},
    ]


class EstimateCase(unittest.TestCase):
    def test_matches_js_formula(self):
        msgs = [{"role": "user", "content": "x" * 160}]
        self.assertEqual(sm.estimate_tokens(msgs), 100)      # 160 / 1.6

    def test_rounds_half_up(self):
        # 8/1.6 = 5.0；10/1.6 = 6.25 → 6；12/1.6 = 7.5 → 8（JS Math.round 向上）
        self.assertEqual(sm.estimate_tokens([{"role": "user", "content": "x" * 12}]), 8)

    def test_images_and_tool_calls_counted(self):
        msgs = [{"role": "user", "content": "", "images": ["u1", "u2"]}]
        self.assertEqual(sm.estimate_tokens(msgs), int(1600 / 1.6))
        args = '{"path":"a"}'
        msgs = [{"role": "assistant", "content": "", "tool_calls": [
            {"function": {"arguments": args}}]}]
        self.assertEqual(sm.estimate_tokens(msgs),
                         int((len(args) + sm.TOOL_CALL_OVERHEAD) / 1.6 + 0.5))

    def test_start_skips_summarised_part(self):
        msgs = [{"role": "user", "content": "x" * 160}, {"role": "user", "content": "y" * 160}]
        self.assertEqual(sm.estimate_tokens(msgs, 1), 100)

    def test_bad_start_clamped(self):
        msgs = [{"role": "user", "content": "x" * 16}]
        self.assertEqual(sm.estimate_tokens(msgs, -5), sm.estimate_tokens(msgs, 0))
        self.assertEqual(sm.estimate_tokens(msgs, 99), 0)


class SplitIndexCase(unittest.TestCase):
    def test_keeps_whole_turns(self):
        msgs = convo()
        self.assertEqual(msgs[sm.split_index(msgs, 1)]["content"], "第二轮问题")
        self.assertEqual(msgs[sm.split_index(msgs, 2)]["content"], "第一轮问题" * 10)

    def test_fewer_turns_than_keep_returns_zero(self):
        msgs = convo()
        self.assertEqual(sm.split_index(msgs, 9), 0)

    def test_keep_at_least_one(self):
        msgs = convo()
        self.assertEqual(sm.split_index(msgs, 0), sm.split_index(msgs, 1))


class PlanCase(unittest.TestCase):
    def test_below_threshold_does_nothing(self):
        out = sm.plan(convo(), used=100, limit=1000, threshold=0.5)
        self.assertFalse(out["should"])
        self.assertEqual(out["ratio"], 0.1)

    def test_above_threshold_plans_range(self):
        out = sm.plan(convo(), used=600, limit=1000, threshold=0.5, keep=1)
        self.assertTrue(out["should"])
        self.assertEqual(out["from"], 0)
        self.assertEqual(out["upto"], 3)          # 第二条 user 的下标

    def test_default_threshold_is_75_percent(self):
        self.assertEqual(sm.DEFAULT_THRESHOLD, 0.75)
        below = sm.plan(convo(), used=700, limit=1000, keep=1)
        self.assertFalse(below["should"], "70% 不应触发默认 75% 阈值")
        above = sm.plan(convo(), used=800, limit=1000, keep=1)
        self.assertTrue(above["should"], "80% 应触发默认 75% 阈值")

    def test_no_room_when_already_summarised(self):
        out = sm.plan(convo(), summary_up_to=3, used=900, limit=1000, keep=1)
        self.assertFalse(out["should"], "没有新的可压内容时不能反复叫模型")

    def test_limit_zero_never_triggers(self):
        out = sm.plan(convo(), used=999999, limit=0)
        self.assertFalse(out["should"], "不知道上下文大小时不自动摘要")

    def test_disabled(self):
        out = sm.plan(convo(), used=900, limit=1000, enabled=False)
        self.assertFalse(out["should"])

    def test_summary_up_to_clamped(self):
        out = sm.plan(convo(), summary_up_to=999, used=0, limit=1000)
        self.assertEqual(out["from"], len(convo()))


class BodyCase(unittest.TestCase):
    def test_uses_role_prefixes_and_skips_tools(self):
        body = sm.build_body(convo(), start=0, upto=5)
        self.assertIn("用户：第一轮问题", body)
        self.assertIn("助手：第一轮回答", body)
        self.assertNotIn("工具输出", body, "tool 消息不进摘要")

    def test_lines_are_truncated_to_1200(self):
        msgs = [{"role": "user", "content": "x" * 5000}]
        body = sm.build_body(msgs, start=0, upto=1)
        self.assertEqual(len(body), len("用户：") + sm.MAX_LINE)

    def test_incremental_keeps_previous_summary(self):
        body = sm.build_body(convo(), start=3, upto=5, prev_summary="用户问过天气。")
        self.assertTrue(body.startswith(sm.PREV_PREFIX + "用户问过天气。"))
        self.assertIn(sm.NEW_HEADER, body)

    def test_previous_summary_ignored_when_start_is_zero(self):
        body = sm.build_body(convo(), start=0, upto=5, prev_summary="不该出现")
        self.assertNotIn("不该出现", body)

    def test_empty_when_only_tools(self):
        msgs = [{"role": "tool", "tool_call_id": "c", "content": "x"}]
        self.assertEqual(sm.build_body(msgs, start=0, upto=1), "")


class RequestCase(unittest.TestCase):
    def test_payload_shape(self):
        payload = sm.request_payload("qwen", "body")
        self.assertEqual(payload["model"], "qwen")
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["max_tokens"], 900)
        self.assertEqual(payload["temperature"], 0.3)
        self.assertEqual(payload["messages"][0]["content"], sm.COMPRESSOR)

    def test_compressor_text_is_the_old_one(self):
        self.assertTrue(sm.COMPRESSOR.startswith("你是一个对话压缩器"))
        self.assertIn("不超过 200 字", sm.COMPRESSOR)


class ApplyCase(unittest.TestCase):
    def test_apply_resets_ctx_used(self):
        out = sm.apply(convo(), "  摘要  ", 3)
        self.assertEqual(out["summary"], "摘要")
        self.assertEqual(out["summary_up_to"], 3)
        self.assertEqual(out["ctx_used"], 0)

    def test_apply_clamps_upto(self):
        self.assertEqual(sm.apply(convo(), "s", 99)["summary_up_to"], len(convo()))
        self.assertEqual(sm.apply(convo(), "s", -3)["summary_up_to"], 0)


if __name__ == "__main__":
    unittest.main()
