# -*- coding: utf-8 -*-
"""摘要健壮性回归（从 test_agent_context_summary 拆出，原文件控制在 600 行内）。

覆盖：
- 只有 2 个 user 轮次、但含大量工具调用的长会话（live 46wbblf5 同形）：
  sum_keep=4 时自动/手动摘要都应压缩第一轮、保留最后一轮，不再误报
  「没有可摘要的新内容（保留最近几轮）」；
- 摘要请求只在模型卡模板确实支持关闭思考时才带 chat_template_kwargs；
- thinking_off_from_card 的能力门控（布尔模板/双变量模板可关，纯 reasoning_effort
  与无思考变量的模板不传，避免 llama-server 500）。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import api.agent as api_agent  # noqa: E402
from agent import runtime  # noqa: E402

try:
    from test_agent_context_summary import (  # noqa: E402
        CompactCase, FakeHandler, FakeTransport, VIEW, history_of, seed_store,
    )
except ImportError:  # pragma: no cover - 从 repo 根以 tests.xxx 方式运行时走这里
    from tests.test_agent_context_summary import (  # noqa: E402
        CompactCase, FakeHandler, FakeTransport, VIEW, history_of, seed_store,
    )


def two_user_long_history():
    """live 46wbblf5 同形：2 个 user、12 对工具调用、共 27 条消息，只有 2 个提问轮次。"""
    out = [{"role": "user", "content": "第一轮：" + "甲" * 300}]
    for i in range(12):
        out.append({"role": "assistant", "content": "",
                    "tool_calls": [{"id": f"call_{i}", "type": "function",
                                    "function": {"name": "read_file", "arguments": "{}"}}]})
        out.append({"role": "tool", "tool_call_id": f"call_{i}",
                    "content": "工具输出" * 50})
    out.append({"role": "user", "content": "第二轮：继续"})
    out.append({"role": "assistant", "content": "最终回答"})
    return out


class AutoLongHistoryCase(CompactCase):
    def test_long_two_user_turn_session_auto_summarizes(self):
        history = two_user_long_history()
        self.assertEqual(len(history), 27)
        self.assertEqual(sum(1 for m in history if m["role"] == "user"), 2)
        self.cfg["sum_keep"] = 4
        seed_store(history)
        self.transport = FakeTransport("长会话自动摘要")
        self._patch_runtime()
        summary, upto = api_agent._maybe_summarize(VIEW, history)
        self.assertEqual(summary, "长会话自动摘要")
        self.assertEqual(upto, 25, "压缩第一轮，保留最后一个 user 轮及其回答")
        self.assertEqual(len(self.transport.payloads), 1)
        body = self.transport.payloads[0]["messages"][1]["content"]
        self.assertIn("第一轮", body)
        self.assertNotIn("第二轮", body)
        self.assertEqual(self.conv()["summaryUpTo"], 25)


class ManualLongHistoryCase(CompactCase):
    def test_long_two_user_turn_session_can_be_summarized_manually(self):
        history = two_user_long_history()
        self.cfg["sum_keep"] = 4
        seed_store(history)
        self.transport = FakeTransport("长会话手动摘要")
        self._patch_runtime()
        h = FakeHandler()
        api_agent.post_3_agent_summarize(
            h, "/api/agent/summarize", {"conv": "c1"}, None)
        self.assertEqual(h.status, 200, h.payload)
        self.assertTrue(h.payload["ok"])
        self.assertEqual(h.payload["summary_up_to"], 25)
        self.assertEqual(h.payload["summaryMeta"]["from"], 0)
        self.assertEqual(h.payload["summaryMeta"]["upto"], 25)
        self.assertEqual(len(self.transport.payloads), 1,
                         "2 个 user 轮次的长会话必须真的发出摘要请求")
        body = self.transport.payloads[0]["messages"][1]["content"]
        self.assertIn("第一轮", body)
        self.assertNotIn("第二轮", body)
        self.assertEqual(self.conv()["summary"], "长会话手动摘要")
        ev = self.events()[0]
        self.assertEqual((ev["reason"], ev["ok"], ev["from"], ev["upto"]),
                         ("manual", True, 0, 25))

    def test_manual_payload_requests_thinking_off_when_template_supports_it(self):
        history = history_of(rounds=5)
        seed_store(history)
        self.transport = FakeTransport("关思考摘要")
        self.thinking_kwargs = {"enable_thinking": False}
        self._patch_runtime()
        h = FakeHandler()
        api_agent.post_3_agent_summarize(
            h, "/api/agent/summarize", {"conv": "c1"}, None)
        self.assertEqual(h.status, 200, h.payload)
        self.assertEqual(self.transport.payloads[0]["chat_template_kwargs"],
                         {"enable_thinking": False})

    def test_manual_payload_omits_thinking_kwargs_when_unsupported(self):
        history = history_of(rounds=5)
        seed_store(history)
        self.transport = FakeTransport("普通摘要")
        self.thinking_kwargs = None
        self._patch_runtime()
        h = FakeHandler()
        api_agent.post_3_agent_summarize(
            h, "/api/agent/summarize", {"conv": "c1"}, None)
        self.assertEqual(h.status, 200, h.payload)
        self.assertNotIn("chat_template_kwargs", self.transport.payloads[0])


class ThinkingOffCapabilityCase(unittest.TestCase):
    def test_boolean_templates_can_force_thinking_off(self):
        self.assertEqual(
            runtime.thinking_off_from_card(
                {"thinking": "auto", "thinking_kwarg": "enable_thinking",
                 "thinking_levels": ["off", "on"], "thinking_off_kwarg": "enable_thinking"}),
            {"enable_thinking": False})
        self.assertEqual(
            runtime.thinking_off_from_card(
                {"thinking": "on", "thinking_kwarg": "thinking",
                 "thinking_levels": ["off", "on"], "thinking_off_kwarg": "thinking"}),
            {"thinking": False})

    def test_effort_only_and_no_thinking_templates_are_not_forced(self):
        self.assertIsNone(runtime.thinking_off_from_card(
            {"thinking": "auto", "thinking_kwarg": "reasoning_effort",
             "thinking_levels": ["low", "high"], "thinking_both": False,
             "thinking_off_kwarg": ""}))
        self.assertIsNone(runtime.thinking_off_from_card(
            {"thinking": "auto", "thinking_kwarg": ""}))
        self.assertIsNone(runtime.thinking_off_from_card(None))

    def test_both_reasoning_effort_and_boolean_can_use_boolean_off(self):
        self.assertEqual(
            runtime.thinking_off_from_card(
                {"thinking": "auto", "thinking_kwarg": "reasoning_effort",
                 "thinking_levels": ["low", "high"], "thinking_both": True,
                 "thinking_off_kwarg": "enable_thinking"}),
            {"enable_thinking": False})


if __name__ == "__main__":
    unittest.main()
