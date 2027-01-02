# -*- coding: utf-8 -*-
"""C 迁移阶段 1：`panel/agent/loop.py` 的回合编排测试（单轮 / 工具轮 / 写文件 / 视图图片历史）。

全部用假 transport / 假 executor / 假 session（共享假件在 `_agent_loop_helpers.py`），
不碰网络与文件系统；每个场景最后都跑一次 `events.validate()`，事件顺序由协议本身断言。
计时与 usage、中断/失败、限额与收尾轮分别见同目录 `test_agent_loop_timing.py`、
`test_agent_loop_abort.py`、`test_agent_loop_limits.py`。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import loop as lp  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS,
    FakeExecutor,
    FakeSession,
    FakeTransport,
    call,
    delta,
    kinds,
    make_view,
    run,
)


class SingleRoundCase(unittest.TestCase):
    def test_plain_answer(self):
        session = FakeSession()
        t = FakeTransport([[delta("你"), delta("好"), StreamEnd(
            finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 2})]])
        events, _, session = run(t, session=session)

        self.assertEqual(kinds(events), ["turn.started", "message.delta", "message.delta",
                                         "model.usage", "usage", "turn.finished"])
        done = events[-1]
        self.assertEqual(done.finish_reason, "stop")
        self.assertEqual(done.message["content"], "你好")
        self.assertEqual(done.message["meta"]["t"], 12)
        self.assertEqual(session.messages[-1]["content"], "你好")

    def test_reasoning_and_sanitize(self):
        t = FakeTransport([[delta("先想", "reasoning"), delta("</think> 答案"),
                            StreamEnd(finish_reason="stop")]])
        events, _, _ = run(t)
        done = events[-1]
        self.assertEqual(done.message["content"], "答案")
        self.assertEqual(done.message["reasoning"], "先想")

    def test_length_finish_passes_through(self):
        t = FakeTransport([[delta("半句"), StreamEnd(finish_reason="length")]])
        events, _, _ = run(t)
        self.assertEqual(events[-1].finish_reason, "length")

    def test_unknown_finish_reason_falls_back_to_stop(self):
        t = FakeTransport([[delta("x"), StreamEnd(finish_reason="weird")]])
        events, _, _ = run(t)
        self.assertEqual(events[-1].finish_reason, "stop")

    def test_payload_shape(self):
        t = FakeTransport([[StreamEnd(finish_reason="stop")]])
        run(t, tools=TOOLS, prompt_input=lp.PromptInput(model_prompt="你是助手。"))
        payload = t.payloads[0]
        self.assertEqual(payload["model"], "qwen")
        self.assertEqual(payload["max_tokens"], 2048)
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["stream_options"], {"include_usage": True})
        self.assertEqual(payload["tool_choice"], "auto")
        self.assertEqual(payload["messages"][0]["role"], "system")   # 有 prompt_input 时才发
        self.assertEqual(payload["messages"][-1], {"role": "user", "content": "问题"})


class ToolRoundCase(unittest.TestCase):
    def test_tool_then_answer(self):
        session = FakeSession()
        t = FakeTransport([
            [delta("", "content"), StreamEnd(finish_reason="tool_calls", tool_calls=[call()])],
            [delta("读完了"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="# 标题")])
        events, ex, session = run(t, executor=ex, session=session, tools=TOOLS)

        self.assertEqual(kinds(events), ["turn.started", "message.delta", "tool.call",
                                         "tool.result", "message.delta", "turn.finished"])
        self.assertEqual(ex.calls, [("read_file", {"path": "a.md"})])

        # 第二轮请求里必须带上 assistant.tool_calls 与 tool 回执
        second = t.payloads[1]["messages"]
        self.assertEqual(second[-2]["tool_calls"][0]["id"], "c1")
        self.assertEqual(second[-1], {"role": "tool", "tool_call_id": "c1", "content": "# 标题"})

        # 落库顺序：assistant(tool_calls) → tool → 最终回答
        self.assertEqual([m["role"] for m in session.messages],
                         ["assistant", "tool", "assistant"])
        # 工具轮中间的 assistant 也必须记录本轮模型；否则切模型后历史里的
        # 思考块会被前端用会话当前模型/当前加载模型错误标注。
        self.assertEqual(session.messages[0].get("model"), "qwen")
        self.assertEqual(session.messages[-1].get("model"), "qwen")

    def test_tool_failure_is_recorded(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call(name="write_file")])],
            [delta("没写成"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=False, output="❌ write_file 失败：操作者拒绝执行")])
        events, _, _ = run(t, executor=ex, tools=TOOLS)
        result = [e for e in events if e.type == "tool.result"][0]
        self.assertFalse(result.ok)
        self.assertEqual(result.output, "❌ write_file 失败：操作者拒绝执行")

    def test_bad_arguments_become_empty_dict(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call(args='{not json')])],
            [StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="ok")])
        run(t, executor=ex, tools=TOOLS)
        self.assertEqual(ex.calls, [("read_file", {})])

    def test_missing_call_id_is_synthesized(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[{"type": "function", "function": {"name": "read_file",
                                                                    "arguments": "{}"}}])],
            [StreamEnd(finish_reason="stop")],
        ])
        events, _, _ = run(t, executor=FakeExecutor([ToolOutcome(ok=True, output="x")]),
                           tools=TOOLS)
        self.assertEqual([e.call_id for e in events if e.type == "tool.call"], ["call_1"])


class WrittenFilesCase(unittest.TestCase):
    """write/edit：参数正文裁剪 + 本轮新建文件（旧前端 `trimWrittenArgs` 已删；`createdPath` 仍在用）。

    迁移后浏览器不再组装历史，这两件事只能由服务端做；否则每写一个文件，历史里会
    多留一整份正文，而且写完文件后前端再也没有「打开文件」的药丸。
    """

    def _run(self, name, output, args):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[call(name=name, args=json.dumps(args, ensure_ascii=False))])],
            [delta("写好了"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output=output)])
        _, _, session = run(t, executor=ex, session=FakeSession(), tools=TOOLS)
        return session

    def test_big_write_arguments_are_trimmed(self):
        body = "x" * 800
        session = self._run("write_file", "已写入 D:/ws/a.txt（800 字节）",
                            {"path": "D:/ws/a.txt", "content": body})
        slim = json.loads(session.messages[0]["tool_calls"][0]["function"]["arguments"])
        self.assertTrue(slim["trimmed"])
        self.assertEqual(slim["chars"], 800)
        self.assertEqual(slim["path"], "D:/ws/a.txt")
        self.assertNotIn(body, json.dumps(session.messages, ensure_ascii=False))

    def test_small_write_is_kept(self):
        session = self._run("write_file", "已写入 D:/ws/a.txt（5 字节）",
                            {"path": "D:/ws/a.txt", "content": "hello"})
        args = json.loads(session.messages[0]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(args["content"], "hello")

    def test_created_file_is_recorded_on_the_final_message(self):
        session = self._run("write_file", "已写入 D:/ws/sub/a.txt（5 字节）",
                            {"path": "D:/ws/sub/a.txt", "content": "hello"})
        self.assertEqual(session.messages[-1]["created"],
                         [{"path": "D:/ws/sub/a.txt", "name": "a.txt"}])

    def test_failed_write_is_not_created(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[call(name="write_file", args='{"path":"a","content":"x"}')])],
            [delta("没写成"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=False, output="❌ write_file 失败：越界")])
        _, _, session = run(t, executor=ex, session=FakeSession(), tools=TOOLS)
        self.assertNotIn("created", session.messages[-1])


class ViewImageHistoryTest(unittest.TestCase):
    def test_tool_images_are_attachment_ids_in_history_and_multimodal_in_next_payload(self):
        view = make_view(
            tool_names=("view_image",), all_tools=("view_image",),
            tool_levels={"view_image": "read"}, vision=True,
        )
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[
                call("c1", "view_image", '{"path":"red.png"}')])],
            [delta("看到了红色"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="已读取图片 red.png", images=("abcd1234",))])
        session = FakeSession()
        tools = [{"type": "function", "function": {"name": "view_image", "parameters": {}}}]
        events, _, _ = run(t, executor=ex, session=session, view=view, tools=tools,
                           image_resolver=lambda ident: "data:image/png;base64,AAAA" if ident == "abcd1234" else None)
        persisted = [m for m in session.messages if m.get("role") == "tool"][0]
        self.assertEqual(persisted["attachment_ids"], ["abcd1234"])
        self.assertNotIn("base64", json.dumps(session.messages, ensure_ascii=False))
        second = t.payloads[1]["messages"]
        tool_msgs = [m for m in second if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertIsInstance(tool_msgs[0]["content"], list)
        self.assertEqual([p["type"] for p in tool_msgs[0]["content"]], ["text", "image_url"])
        self.assertEqual(tool_msgs[0]["content"][1]["image_url"]["url"],
                         "data:image/png;base64,AAAA")

if __name__ == "__main__":
    unittest.main()
