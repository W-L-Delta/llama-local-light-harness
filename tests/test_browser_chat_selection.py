# -*- coding: utf-8 -*-
"""真浏览器回归：聊天页选中的文字不能在几秒后（回答结束/流式定稿）被重绘清掉。

用户反馈：选中聊天文字后正常变蓝，但过几秒自动解除，来不及复制。
根因：回答结束 agent-render 的 reloadAfterTurn → renderChat() 整线程 innerHTML 重建；
流式气泡 finalizeRound() 也会整块替换 innerHTML。DOM 被替换，选区随之丢失。
修复：render-msg.js 的选区快照/恢复（文本偏移 + 选中文字就近匹配）包住 renderChat 重建，
agent-render finalizeRound 包住气泡定稿；见 smoke-selection.mjs / selection.js 注释。

两个场景（见 scripts/dev/smoke-selection.mjs）：
A. 流式回答进行中选中「旧回答」→ 回合结束整线程重绘 + 空闲轮询后仍保持；
B. 选中「正在流式输出的回答」→ 气泡定稿 + 回合结束重建后仍保持。
"""
import json
import sys
import unittest
from pathlib import Path

try:
    from ._browser_smoke import BrowserSmokeBase
except ImportError:  # discover -s tests 时测试目录在 sys.path 上
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _browser_smoke import BrowserSmokeBase


def _chunks(tag, n=10):
    arr = [{"choices": [{"delta": {"content": "STREAM-%s-%d " % (tag, i)}}]} for i in range(n)]
    arr.append({"choices": [{"delta": {"content": "STREAM-%s-END" % tag}}]})
    arr.append({"choices": [{"delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2}})
    return arr


def _markdown_chunks():
    """流式阶段是原始 markdown 文本，定稿后 ** / ` 标记会被渲染掉（选中原文会变）。"""
    return [
        {"choices": [{"delta": {"content": "**加粗开头** 普通句子，"}}]},
        {"choices": [{"delta": {"content": "后面有 `行内代码` 和列表。"}}]},
        {"choices": [{"delta": {"content": " STREAM-C-END"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
    ]


def _reasoning_chunks():
    """先流式输出思考过程（reasoning 通道），再输出回答；选思考正文时后续 reasoning delta 会继续改 DOM。"""
    return [
        {"choices": [{"delta": {"reasoning_content": "先想一想：本地部署的优点是隐私、离线、可控。"}}]},
        {"choices": [{"delta": {"reasoning_content": " 继续推理：数据不出本机，断网也能用。"}}]},
        {"choices": [{"delta": {"content": "**结论**：本地部署更可控。STREAM-F-END"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
    ]


class BrowserChatSelectionCase(BrowserSmokeBase):
    def test_selected_chat_text_survives_stream_end_and_rerender(self):
        # 每个回合首 token 前停 0.8s：既让场景 E 能选到等待状态，也不影响其它场景（都在等首字）。
        self._reset(scripts=[_chunks("A"), _chunks("B"), _markdown_chunks(), _chunks("D"), _reasoning_chunks()],
                    delay=0.2, delay_before=0.8)
        # 预置一条历史提问 + 一条历史回答（供场景 A 在流式输出中选中），并设置会话标题。
        ws = str(self.ws).replace("\\", "/")
        index = {"v": 1, "settings": {}, "activeWs": "w1", "activeConv": "c1",
                 "workspaces": [{"id": "w1", "name": "冒烟", "folder": ws, "includeListing": False,
                                 "convs": [{"id": "c1", "title": "选择测试", "model": "qwen"}]}]}
        (self.data / "chat-sessions.json").write_text(json.dumps(index, ensure_ascii=False),
                                                      encoding="utf-8")
        msgs = {"v": 1, "id": "c1", "wsId": "w1", "title": "选择测试", "summary": "", "summaryUpTo": 0,
                "messages": [
                    {"role": "user", "content": "请介绍本地模型。", "at": 1},
                    {"role": "assistant", "content": "历史回答：这是一段已经完成的回答，用于验证选中文字在后续回答结束时不会被清掉。", "at": 2},
                ]}
        (self.data / "session-messages").mkdir(parents=True, exist_ok=True)
        (self.data / "session-messages" / "c1.json").write_text(
            json.dumps(msgs, ensure_ascii=False), encoding="utf-8")

        payload = self._run_smoke("selection", "/chat", extra=("--timeout", "70000"))
        self.assertEqual(payload.get("clientErrors"), [], payload.get("clientErrors"))

        # ---- 场景 A：流式过程中选旧回答 ----
        old_selected = (payload.get("oldSelected") or {}).get("text") or ""
        self.assertTrue(old_selected, "旧回答应能选中文字: %r" % (payload.get("oldSelected"),))
        self.assertEqual((payload.get("oldDuring") or {}).get("text"), old_selected,
                         "刚选中就丢了: %r" % (payload.get("oldDuring"),))
        after = payload.get("oldAfterEnd") or {}
        self.assertEqual(after.get("text"), old_selected,
                         "回答结束整线程重绘把旧回答的选区清掉了: %r" % (after,))
        self.assertTrue(after.get("connected"), "选区节点应仍连着 DOM: %r" % (after,))
        self.assertTrue(after.get("inThread"), "选区应在 #thread 内: %r" % (after,))
        self.assertFalse(after.get("busy"), "此时回合应已结束: %r" % (after,))
        idle = payload.get("oldAfterIdle") or {}
        self.assertEqual(idle.get("text"), old_selected,
                         "空闲轮询又把选区清掉了: %r" % (idle,))

        # ---- 场景 B：选中正在流式输出的回答 ----
        stream_selected = (payload.get("streamSelected") or {}).get("text") or ""
        self.assertTrue(stream_selected, "流式气泡应能选中文字: %r" % (payload.get("streamSelected"),))
        self.assertEqual((payload.get("streamDuring") or {}).get("text"), stream_selected,
                         "流式中刚选中就丢了: %r" % (payload.get("streamDuring"),))
        after2 = payload.get("streamAfterEnd") or {}
        self.assertEqual(after2.get("text"), stream_selected,
                         "气泡定稿/回合结束重建把流式回答的选区清掉了: %r" % (after2,))
        self.assertTrue(after2.get("connected") and after2.get("inThread"), after2)
        idle2 = payload.get("streamAfterIdle") or {}
        self.assertEqual(idle2.get("text"), stream_selected,
                         "空闲轮询把流式回答的选区清掉了: %r" % (idle2,))

        # ---- 场景 C：整段选中（元素边界）+ 手动 renderChat 重绘 ----
        render_selected = (payload.get("renderSelected") or {}).get("text") or ""
        self.assertTrue(render_selected, "整段选中应得到文字: %r" % (payload.get("renderSelected"),))
        after3 = payload.get("renderAfter") or {}
        self.assertEqual(after3.get("text"), render_selected,
                         "整段选中在 renderChat 重绘后丢失: %r" % (after3,))
        self.assertTrue(after3.get("connected") and after3.get("inThread"), after3)
        self.assertEqual((payload.get("renderAfterIdle") or {}).get("text"), render_selected,
                         "整段选区在空闲轮询后丢失: %r" % (payload.get("renderAfterIdle"),))

        # ---- 场景 D：流式中选「原始 markdown」（含 ** 标记）→ 定稿渲染后标记消失 ----
        md_selected = (payload.get("mdSelected") or {}).get("text") or ""
        self.assertEqual(md_selected, "**加粗开头** 普", "应选中含 markdown 标记的原文: %r" % (payload.get("mdSelected"),))
        self.assertEqual((payload.get("mdDuring") or {}).get("text"), md_selected,
                         "流式中选中 markdown 原文后立刻丢了: %r" % (payload.get("mdDuring"),))
        md_after = payload.get("mdAfterEnd") or {}
        self.assertEqual(md_after.get("text"), md_selected,
                         "markdown 定稿把含 ** 的选区清掉/改掉了: %r" % (md_after,))
        self.assertTrue(md_after.get("connected") and md_after.get("inThread"), md_after)
        self.assertEqual((payload.get("mdAfterIdle") or {}).get("text"), md_selected,
                         "markdown 选区空闲后丢了: %r" % (payload.get("mdAfterIdle"),))
        before_collapse = payload.get("mdBeforeCollapse") or {}
        self.assertTrue(before_collapse.get("marked"),
                        "选区还在时应先保留原始 markdown 节点（延迟定稿）: %r" % (before_collapse,))
        after_collapse = payload.get("mdAfterCollapse") or {}
        self.assertTrue(after_collapse.get("strong"),
                        "选区收起后应自动补定稿渲染出 <strong>: %r" % (after_collapse,))
        self.assertFalse(after_collapse.get("marked"),
                         "选区收起后不应还停在原始 markdown: %r" % (after_collapse,))
        self.assertEqual(after_collapse.get("selLen"), 0, after_collapse)
        self.assertFalse(after_collapse.get("busy"), after_collapse)

        # ---- 场景 E：选中「正在处理上下文（Prefill）…」等待状态 → 首 token 时 status 改标签/进度 ----
        pending_selected = (payload.get("pendingSelected") or {}).get("text") or ""
        pending_selected = pending_selected.strip()
        self.assertIn("正在处理上下文（Prefill）", pending_selected,
                      "应选中等待状态文字: %r" % (payload.get("pendingSelected"),))
        self.assertEqual(((payload.get("pendingDuring") or {}).get("text") or "").strip(), pending_selected,
                         "等待状态选中后立刻丢了: %r" % (payload.get("pendingDuring"),))
        pending_after = payload.get("pendingAfterEnd") or {}
        # 后面追加了流式内容，selectNodeContents 的 Range.toString() 可能多一个块尾换行；
        # 比较 strip 后内容仍一致即选区文字保持（节点未丢失）。
        self.assertEqual((pending_after.get("text") or "").strip(), pending_selected,
                         "首 token/回合结束把等待状态选区清掉了: %r" % (pending_after,))
        self.assertTrue(pending_after.get("connected") and pending_after.get("inThread"), pending_after)
        self.assertEqual(((payload.get("pendingAfterIdle") or {}).get("text") or "").strip(), pending_selected,
                         "等待状态选区空闲后丢了: %r" % (payload.get("pendingAfterIdle"),))
        pending_after_collapse = payload.get("pendingAfterCollapse") or {}
        self.assertEqual(pending_after_collapse.get("selLen"), 0, pending_after_collapse)
        self.assertNotIn("正在处理上下文（Prefill）",
                         (pending_after_collapse.get("pendingText") or ""),
                         "选区收起后等待状态应已切到最新内容或移除: %r" % (pending_after_collapse,))

        # ---- 场景 F：流式「思考过程」正文 → 后续 reasoning delta / 回答定稿后仍保持 ----
        think_selected = (payload.get("thinkSelected") or {}).get("text") or ""
        self.assertTrue(think_selected.strip(), "应能选中思考过程正文: %r" % (payload.get("thinkSelected"),))
        self.assertEqual((payload.get("thinkDuring") or {}).get("text"), think_selected,
                         "思考过程流式中选中的文字被后续 delta 清掉了: %r" % (payload.get("thinkDuring"),))
        think_after = payload.get("thinkAfterEnd") or {}
        self.assertEqual(think_after.get("text"), think_selected,
                         "回答定稿/回合结束把思考过程选区清掉了: %r" % (think_after,))
        self.assertTrue(think_after.get("connected") and think_after.get("inThread"), think_after)
        self.assertEqual((payload.get("thinkAfterIdle") or {}).get("text"), think_selected,
                         "思考过程选区空闲后丢了: %r" % (payload.get("thinkAfterIdle"),))

        # ---- 场景 G（真实根因）：拖选后焦点在 body；syncAgentRuns→refreshBusyUI 不得抢焦点清选区 ----
        focus_selected = (payload.get("focusSelected") or {}).get("text") or ""
        self.assertTrue(focus_selected, "应能选中历史回答文字: %r" % (payload.get("focusSelected"),))
        after_blur = payload.get("focusAfterBlur") or {}
        self.assertNotEqual(after_blur.get("active"), "input", "blur 后焦点应在 body 而非输入框: %r" % (after_blur,))
        self.assertEqual(after_blur.get("text"), focus_selected, after_blur)
        after_sync = payload.get("focusAfterSync") or {}
        self.assertEqual(after_sync.get("text"), focus_selected,
                         "syncAgentRuns→refreshBusyUI 把焦点抢回输入框清掉了选区: %r" % (after_sync,))
        self.assertNotEqual(after_sync.get("active"), "input",
                            "有非折叠选区时 refreshBusyUI 不应 focus 输入框: %r" % (after_sync,))
        after_idle = payload.get("focusAfterIdle") or {}
        self.assertEqual(after_idle.get("text"), focus_selected,
                         "选区在后续空闲对账后丢了: %r" % (after_idle,))
        self.assertNotEqual(after_idle.get("active"), "input", after_idle)


if __name__ == "__main__":
    unittest.main()
