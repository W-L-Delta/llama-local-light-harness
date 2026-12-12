# -*- coding: utf-8 -*-
"""守卫：摘要必须真的裁剪历史。

背景（2026-12-04）：聊天页的「历史摘要」原先只把摘要拼进 system，历史消息照旧全量发送，
于是 prompt 只增不减 —— 上下文占用环永远不降、每轮都重复摘要、回答越来越慢。
这里把「裁剪」这件事固定下来，避免以后重构时又退回全量发送。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "web"
CHAT = ROOT / "assets" / "chat"


def read(name):
    return (CHAT / name).read_text(encoding="utf-8")


class CtxTrimTest(unittest.TestCase):
    def test_summarize_module_is_loaded(self):
        html = (ROOT / "chat.html").read_text(encoding="utf-8")
        self.assertIn("/assets/chat/summarize.js", html, "chat.html 没加载 summarize.js")
        self.assertTrue((CHAT / "summarize.js").exists(), "summarize.js 不见了")
        urls = [l for l in html.splitlines() if 'src="/assets/chat/' in l]
        idx = next(i for i, l in enumerate(urls) if "summarize.js" in l)
        self.assertLess(idx, next(i for i, l in enumerate(urls) if "events.js" in l),
                        "summarize.js 必须在 events.js 之前加载（按钮在加载时就绑定了）")

    def test_requests_slice_history_by_summary_cut(self):
        # 阶段 4：浏览器不再组装请求；裁剪在 prompt.assemble 里按 summary_up_to 切
        tools = read("tools.js")
        self.assertNotIn("convRef.messages.slice", tools, "浏览器不该再切历史")
        prompt = (ROOT.parent / "panel" / "agent" / "prompt.py").read_text(encoding="utf-8")
        self.assertIn("def ctx_cut(", prompt)
        self.assertIn("history[cut:]", prompt)

    def test_summary_resets_ctx_usage(self):
        text = read("summarize.js")
        self.assertIn("convRef.ctxUsed = 0", text, "摘要后应让占用环按裁剪后的历史重算")
        self.assertIn("estimateTokens(convRef, ctxCut(convRef))", text,
                      "占用比例应基于裁剪后的历史估算")


if __name__ == "__main__":
    unittest.main()
