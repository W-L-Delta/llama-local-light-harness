# -*- coding: utf-8 -*-
"""C 迁移阶段 2：`/api/agent/run` 与 `/api/agent/stream` 的适配层测试。

用假 handler + 打桩的 runtime（假 transport / 假 executor）覆盖：
- 请求体只认 conv/prompt/summary_up_to，**伪造 level/workspace/role 无处可去**；
- 非流式返回收尾消息、工具表与事件类型序列；
- SSE 每帧是 `event: <type>\ndata: <json>`，首帧 turn.started、末帧 turn.finished，最后关流；
- 长连接额度满（`_stream_start` 返回 False）时什么都不写；
- 路由表里有这两条路径。
"""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import api.agent as api_agent  # noqa: E402
from agent import events as E  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.prompt import PromptInput  # noqa: E402
from agent.transport import StreamAborted, StreamEnd, TransportError  # noqa: E402
from agent.view import SessionView  # noqa: E402

VIEW = SessionView(
    conv="c1", perm="read", effective_perm="read", workspace="D:/ws", workspace_note="",
    role="base", alias="qwen", max_tokens=1024,
    tool_names=("read",), all_tools=("read", "write"),
    tool_levels={"read": "read", "write": "write"},
)


class FakeHandler:
    def __init__(self, stream_ok=True):
        self.payload = None
        self.status = 200
        self.frames: list[str] = []
        self.started = False
        self.ended = False
        self._stream_ok = stream_ok

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status
        return payload

    def _error(self, message, status=400):
        return self._json({"error": message}, status)

    def _stream_start(self):
        self.started = True
        return self._stream_ok

    def _stream_write(self, text):
        self.frames.append(text)
        return True

    def _stream_end(self):
        self.ended = True


class FakeTransport:
    """按轮给脚本：每叫一次 `stream()` 取走一轮，脚本里的异常实例就地抛出。"""

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.payloads = []

    def stream(self, payload, signal=None):
        self.payloads.append(payload)
        items = self.scripts.pop(0) if self.scripts else []
        for item in items:
            if isinstance(item, BaseException):
                raise item
            yield item


class FakeExecutor:
    def __init__(self, outcome=None):
        self.outcome = outcome or ToolOutcome(ok=True, output="ok")
        self.calls = []

    def run(self, name, args, signal=None, force_confirm=""):
        self.calls.append((name, dict(args)))
        return self.outcome


def patch_runtime(case, *, transport=None, executor=None, view=VIEW):
    """把 adapter 依赖的 runtime 装配全部打桩，只留被观测的部分。"""
    patches = [
        mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": view),
        mock.patch.object(api_agent.runtime, "prompt_input_for",
                          lambda v: PromptInput(model_prompt="你是助手。")),
        mock.patch.object(api_agent.runtime, "tools_schema", lambda v, lang="zh", level="": None),
        mock.patch.object(api_agent.runtime, "permission_note_for",
                          lambda v, **kw: ""),
        mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
        mock.patch.object(api_agent.runtime, "make_transport",
                          lambda *a, **k: transport or FakeTransport([[StreamEnd(finish_reason="stop")]])),
        mock.patch.object(api_agent.runtime, "make_executor",
                          lambda *a, **k: executor or FakeExecutor()),
        # 假 handler 不该碰真实会话文件：默认落库换成 None，需要时用例自己注入
        mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
        # 摘要与历史读取也都打桩：这里测的是适配层，不是 IO
        mock.patch.object(api_agent, "_maybe_summarize", lambda view, history: ("", 0)),
        mock.patch("agent.sessions.load_messages", lambda conv: []),
    ]
    for p in patches:
        p.start()
        case.addCleanup(p.stop)


def tool_round_events():
    return [
        E.MessageDelta("content", ""),
        StreamEnd(finish_reason="tool_calls",
                  tool_calls=[{"id": "c1", "type": "function",
                               "function": {"name": "read", "arguments": '{"path":"a.md"}'}}]),
        StreamEnd(finish_reason="stop"),
    ]


class ValidationCase(unittest.TestCase):
    def test_missing_prompt(self):
        patch_runtime(self)
        h = FakeHandler()
        api_agent.post_1_agent_stream(h, "/api/agent/stream", {"conv": "c1"}, None)
        self.assertEqual(h.status, 400)
        self.assertIn("prompt", h.payload["error"])

    def test_non_object_body(self):
        patch_runtime(self)
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run", ["nope"], None)
        self.assertEqual(h.status, 400)

    def test_prompt_too_long(self):
        patch_runtime(self)
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run",
                                   {"prompt": "x" * (api_agent.MAX_PROMPT + 1)}, None)
        self.assertEqual(h.status, 400)
        self.assertIn("太长", h.payload["error"])

    def test_unknown_session_is_400(self):
        patcher = mock.patch.object(api_agent.runtime, "resolve_view",
                                    side_effect=api_agent.runtime.RuntimeError_("会话不存在：c9"))
        patcher.start()
        self.addCleanup(patcher.stop)
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "hi"}, None)
        self.assertEqual(h.status, 400)
        self.assertIn("会话不存在", h.payload["error"])


class AuthorityCase(unittest.TestCase):
    def test_client_cannot_inject_level_or_workspace(self):
        """请求体里塞 level/workspace/role 也不会被读取：传给 executor 的只有 view。"""
        seen = {}
        patch_runtime(self, executor=FakeExecutor())
        with mock.patch.object(api_agent.runtime, "make_executor",
                               lambda view, **kw: seen.update(view=view, kw=kw) or FakeExecutor()):
            h = FakeHandler()
            api_agent.post_0_agent_run(h, "/api/agent/run", {
                "prompt": "hi", "conv": "c1",
                "level": "full", "workspace": "/etc", "role": "root",
            }, None)
        self.assertEqual(seen["view"].conv, "c1")
        self.assertEqual(seen["view"].effective_perm, "read")
        self.assertEqual(seen["view"].workspace, "D:/ws")
        self.assertTrue(seen["kw"].get("headless") is False)

    def test_user_message_is_exactly_the_prompt(self):
        captured = {}

        class Cap(FakeTransport):
            def stream(self, payload, signal=None):
                captured.update(payload)
                yield StreamEnd(finish_reason="stop")

        patch_runtime(self, transport=Cap([[]]))
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "  读 README  "}, None)
        self.assertEqual(captured["messages"][-1], {"role": "user", "content": "读 README"})


class RunCase(unittest.TestCase):
    def test_returns_message_and_event_types(self):
        patch_runtime(self, transport=FakeTransport([[
            E.MessageDelta("content", "你"), E.MessageDelta("content", "好"),
            StreamEnd(finish_reason="stop", usage={"prompt_tokens": 3, "completion_tokens": 2}),
        ]]))
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "hi"}, None)
        self.assertEqual(h.status, 200)
        self.assertTrue(h.payload["ok"])
        self.assertEqual(h.payload["finish_reason"], "stop")
        self.assertEqual(h.payload["message"]["content"], "你好")
        self.assertEqual(h.payload["usage"]["completion_tokens"], 2)
        self.assertEqual(h.payload["events"],
                         ["turn.started", "message.delta", "message.delta", "model.usage",
                          "usage", "turn.finished"])
        self.assertFalse(h.started, "非流式路径不该开长连接")

    def test_tool_calls_are_paired(self):
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[{"id": "c1", "type": "function",
                                    "function": {"name": "read", "arguments": '{"path":"a.md"}'}}])],
            [E.MessageDelta("content", "读完了"), StreamEnd(finish_reason="stop")],
        ])
        patch_runtime(self, transport=transport, executor=FakeExecutor(ToolOutcome(True, "# 标题")))
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "读"}, None)
        calls = h.payload["tool_calls"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "read")
        self.assertEqual(calls[0]["arguments"], {"path": "a.md"})
        self.assertTrue(calls[0]["ok"])
        self.assertEqual(calls[0]["output"], "# 标题")

    def test_abort_is_not_ok(self):
        patch_runtime(self, transport=FakeTransport([[
            E.MessageDelta("content", "半"),
            StreamAborted("取消", 0),
        ]]))
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "hi"}, None)
        self.assertFalse(h.payload["ok"])
        self.assertEqual(h.payload["finish_reason"], "abort")


class StreamCase(unittest.TestCase):
    def test_sse_frames(self):
        patch_runtime(self, transport=FakeTransport([[
            E.MessageDelta("content", "你"), StreamEnd(finish_reason="stop"),
        ]]))
        h = FakeHandler()
        api_agent.post_1_agent_stream(h, "/api/agent/stream", {"prompt": "hi"}, None)
        self.assertTrue(h.started)
        self.assertTrue(h.ended)
        self.assertTrue(h.frames)
        parsed = []
        for frame in h.frames:
            self.assertTrue(frame.startswith("event: "))
            self.assertTrue(frame.endswith("\n\n"))
            head, _, data = frame.partition("\ndata: ")
            event_type = head[len("event: "):]
            body = json.loads(data.strip())
            parsed.append(event_type)
            self.assertEqual(body["type"], event_type)
        self.assertEqual(parsed, ["turn.started", "message.delta", "turn.finished"])

    def test_stream_slot_full_writes_nothing(self):
        patch_runtime(self)
        h = FakeHandler(stream_ok=False)
        api_agent.post_1_agent_stream(h, "/api/agent/stream", {"prompt": "hi"}, None)
        self.assertTrue(h.started)
        self.assertFalse(h.ended)
        self.assertEqual(h.frames, [])

    def test_errors_use_sse_too(self):
        patch_runtime(self, transport=FakeTransport([[
            TransportError("boom", 500),
        ]]))
        h = FakeHandler()
        api_agent.post_1_agent_stream(h, "/api/agent/stream", {"prompt": "hi"}, None)
        types = [json.loads(f.partition("\ndata: ")[2])["type"] for f in h.frames]
        self.assertEqual(types, ["turn.started", "error", "turn.finished"])

    def test_stream_slot_full_does_not_persist_user(self):
        patch_runtime(self)

        class Sink:
            def __init__(self):
                self.messages = []

            def append(self, message):
                self.messages.append(message)

        sink = Sink()
        h = FakeHandler(stream_ok=False)
        with mock.patch.object(api_agent, "_make_session", lambda conv, title="": sink):
            api_agent.post_1_agent_stream(h, "/api/agent/stream", {"prompt": "hi"}, None)
        self.assertEqual(sink.messages, [], "503 时不能留下没有回答的提问")

    def test_unexpected_loop_error_still_terminates(self):
        patch_runtime(self)

        def boom(**kwargs):
            raise RuntimeError("boom")

        h = FakeHandler()
        with mock.patch.object(api_agent, "run_turn", boom):
            api_agent.post_1_agent_stream(h, "/api/agent/stream", {"prompt": "hi"}, None)
        types = [json.loads(f.partition("\ndata: ")[2])["type"] for f in h.frames]
        self.assertEqual(types, ["error", "turn.finished"])
        self.assertTrue(h.ended)


HISTORY = [{"role": "user", "content": f"m{i}"} for i in range(4)]


class SummarizeWiringCase(unittest.TestCase):
    """`_maybe_summarize`：什么时候压、压完写哪、失败怎么办。"""

    def _patch(self, *, should=True, summary="新摘要"):
        from agent import summarize

        plan = {"should": should, "from": 0, "upto": 3, "used": 900, "limit": 1000, "ratio": 0.9}
        patches = [
            mock.patch("agent.sessions.read_meta",
                       lambda conv: {"summary": "旧摘要", "summary_up_to": 0, "ctx_used": 900}),
            mock.patch.object(api_agent.runtime, "chat_cfg",
                              lambda: {"summarize": True, "sum_threshold": 0.5, "sum_keep": 4}),
            mock.patch.object(api_agent.runtime, "ctx_limit", lambda view: 1000),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: FakeConnection()),
            mock.patch.object(summarize, "plan", lambda *a, **k: plan),
            mock.patch.object(summarize, "build_body", lambda *a, **k: "对话正文"),
            mock.patch("agent.context_log.log_event", lambda *a, **k: True),
            mock.patch("agent.sessions.set_summary",
                       lambda conv, text, upto, **kw: self.written.append((conv, text, upto))
                       or self.metas.append(kw.get("meta")) or {"ok": True}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def setUp(self):
        self.written = []
        self.metas = []

    def test_summarizes_and_persists(self):
        self._patch()
        summary, upto = api_agent._maybe_summarize(VIEW, HISTORY)
        self.assertEqual(summary, "新摘要")
        self.assertEqual(upto, 3)
        self.assertEqual(self.written, [("c1", "新摘要", 3)])
        meta = self.metas[0]
        self.assertTrue(meta["id"].startswith("sum_"))
        self.assertEqual(meta["from"], 0)
        self.assertEqual(meta["upto"], 3)
        self.assertEqual(meta["summary"], "新摘要")
        self.assertEqual(meta["reason"], "threshold")
        self.assertEqual(meta["lang"], "zh")
        self.assertEqual(meta["model"], "qwen")
        self.assertEqual((meta["used"], meta["limit"]), (900, 1000))
        self.assertEqual(meta["chars"], len("新摘要"))
        self.assertIsInstance(meta["createdAt"], int)
        self.assertGreaterEqual(meta["estBefore"], 0)
        self.assertGreaterEqual(meta["estAfter"], 0)

    def test_legacy_two_argument_call_still_works(self):
        self._patch()
        self.assertEqual(api_agent._maybe_summarize(VIEW, HISTORY), ("新摘要", 3))

    def test_no_plan_leaves_store_alone(self):
        self._patch(should=False)
        summary, upto = api_agent._maybe_summarize(VIEW, [])
        self.assertEqual((summary, upto), ("旧摘要", 0))
        self.assertEqual(self.written, [])

    def test_upstream_failure_is_swallowed(self):
        self._patch()
        with mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: BoomConnection()):
            summary, upto = api_agent._maybe_summarize(VIEW, HISTORY)
        self.assertEqual((summary, upto), ("旧摘要", 0))
        self.assertEqual(self.written, [])

    def test_empty_summary_is_ignored(self):
        self._patch()
        with mock.patch.object(api_agent.runtime, "make_transport",
                               lambda *a, **k: EmptyConnection()):
            summary, upto = api_agent._maybe_summarize(VIEW, HISTORY)
        self.assertEqual((summary, upto), ("旧摘要", 0))


class SummarizeLangCallCase(unittest.TestCase):
    """`_summarize_call`：按语言调用摘要，并兼容旧的两参测试替身。"""

    def test_three_arg_call_receives_lang(self):
        seen = []

        def fake(view, history, lang="zh"):
            seen.append(lang)
            return ("新", 3)

        with mock.patch.object(api_agent, "_maybe_summarize", fake):
            self.assertEqual(api_agent._summarize_call(VIEW, HISTORY, "en"), ("新", 3))
        self.assertEqual(seen, ["en"])

    def test_legacy_two_arg_double_still_called(self):
        with mock.patch.object(api_agent, "_maybe_summarize",
                               lambda view, history: ("旧", 2)):
            self.assertEqual(api_agent._summarize_call(VIEW, HISTORY, "en"), ("旧", 2))

    def test_prepare_passes_request_lang(self):
        seen = []
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": VIEW),
            mock.patch.object(api_agent.runtime, "prompt_input_for",
                              lambda v: PromptInput(model_prompt="你是助手。")),
            mock.patch.object(api_agent.runtime, "tools_schema",
                              lambda v, lang="zh", level="": None),
            mock.patch.object(api_agent.runtime, "permission_note_for", lambda v, **kw: ""),
            mock.patch.object(api_agent.runtime, "tools_notice_for",
                              lambda v, change_note="", lang="zh": ""),
            mock.patch.object(api_agent.runtime, "model_tools_notice",
                              lambda text="", lang="zh": ""),
            mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: object()),
            mock.patch.object(api_agent.runtime, "make_executor", lambda *a, **k: object()),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
            mock.patch("agent.sessions.load_messages", lambda conv: []),
            mock.patch.object(api_agent, "_maybe_summarize",
                              lambda view, history, lang="zh": seen.append(lang) or ("", 0)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        api_agent._prepare({"prompt": "hi", "lang": "en"}, interactive=False)
        self.assertEqual(seen, ["en"])


class ManualSummarizeCase(unittest.TestCase):
    def test_manual_summary_runs_on_server(self):
        history = []
        for i in range(5):
            history.append({"role": "user", "content": f"问{i}"})
            history.append({"role": "assistant", "content": f"答{i}"})
        written = []
        metas = []
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": VIEW),
            mock.patch.object(api_agent.runtime, "chat_cfg",
                              lambda: {"sum_keep": 2, "summarize": True}),
            mock.patch.object(api_agent.runtime, "make_transport",
                              lambda *a, **k: FakeConnection()),
            mock.patch("agent.context_log.log_event", lambda *a, **k: True),
            mock.patch("agent.sessions.load_messages", lambda conv: list(history)),
            mock.patch("agent.sessions.read_meta",
                       lambda conv: {"summary": "", "summary_up_to": 0, "ctx_used": 0}),
            mock.patch("agent.sessions.set_summary",
                       lambda conv, text, upto, **kw: written.append((text, upto))
                       or metas.append(kw.get("meta")) or {"ok": True}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        h = FakeHandler()
        api_agent.post_3_agent_summarize(h, "/api/agent/summarize", {"conv": "c1"}, None)
        self.assertEqual(h.status, 200)
        self.assertTrue(h.payload["ok"])
        self.assertTrue(written)
        self.assertEqual(written[0][0], "新摘要")
        self.assertEqual(h.payload["summaryMeta"]["reason"], "manual")
        self.assertEqual(metas[0]["reason"], "manual")
        self.assertEqual(h.payload["chars"], len("新摘要"))

    def test_manual_summary_without_new_round_is_400(self):
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": VIEW),
            mock.patch.object(api_agent.runtime, "chat_cfg", lambda: {"sum_keep": 4}),
            mock.patch("agent.sessions.load_messages", lambda conv: [
                {"role": "user", "content": "问"}, {"role": "assistant", "content": "答"}]),
            mock.patch("agent.sessions.read_meta",
                       lambda conv: {"summary": "", "summary_up_to": 0, "ctx_used": 0}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        h = FakeHandler()
        api_agent.post_3_agent_summarize(h, "/api/agent/summarize", {"conv": "c1"}, None)
        self.assertEqual(h.status, 400)
        self.assertFalse(h.payload["ok"])


class FakeConnection:
    def complete(self, payload):
        return "新摘要"


class EmptyConnection:
    def complete(self, payload):
        return ""


class BoomConnection:
    def complete(self, payload):
        raise __import__("agent.transport", fromlist=["TransportError"]).TransportError("boom", 500)


class RouteCase(unittest.TestCase):
    def test_routes_registered(self):
        self.assertIn("/api/agent/run", api_agent.ROUTES)
        self.assertIn("/api/agent/stream", api_agent.ROUTES)
        self.assertIn("/api/agent/summarize", api_agent.ROUTES)
        self.assertIn("/api/agent/delete", api_agent.ROUTES)

    def test_routes_merged_into_post_table(self):
        from api import POST_ROUTES

        self.assertIn("/api/agent/run", POST_ROUTES)
        self.assertIn("/api/agent/stream", POST_ROUTES)
        self.assertIn("/api/agent/summarize", POST_ROUTES)
        self.assertIn("/api/agent/summary/rollback", POST_ROUTES)

    def test_context_routes_registered(self):
        from api import GET_ROUTES, POST_ROUTES

        self.assertIn("/api/agent/context", GET_ROUTES)
        self.assertIn("/api/agent/archive", GET_ROUTES)
        self.assertIn("/api/agent/summary/rollback", api_agent.ROUTES)
        self.assertNotIn("/api/agent/context", POST_ROUTES)
        self.assertNotIn("/api/agent/archive", POST_ROUTES)


class TextAttachmentFilesMetaCase(unittest.TestCase):
    """#6：文本附件要在落库消息里留展示元数据（气泡下的「📄 名称（N 字）」芯片）。"""

    def test_prepare_keeps_files_metadata(self):
        patch_runtime(self)
        ctx = api_agent._prepare({"prompt": "看下", "files": [
            {"name": "a.md", "text": "hello"},
            {"name": "", "text": "x"},
        ]}, interactive=False)
        self.assertEqual(ctx["user_message"]["files"],
                         [{"name": "a.md", "chars": 5}, {"name": "附件", "chars": 1}])
        self.assertIn("【附件：a.md】", ctx["user_message"]["content"])

    def test_bad_items_are_skipped(self):
        patch_runtime(self)
        ctx = api_agent._prepare({"prompt": "x", "files": ["nope", {"name": "b", "text": 3}]},
                                 interactive=False)
        # 与 attach_files 同口径：非对象跳过，text 不是字符串按空正文算（照样拼空围栏）
        self.assertEqual(ctx["user_message"]["files"], [{"name": "b", "chars": 0}])
        self.assertIn("【附件：b】", ctx["user_message"]["content"])


class SessionSinkCase(unittest.TestCase):
    """写入通道的两条旧语义：失败也给提问打标记；没真正发出时要能回滚提问。"""

    def _patch(self, **patches):
        for name, fn in patches.items():
            p = mock.patch(f"agent.sessions.{name}", fn)
            p.start()
            self.addCleanup(p.stop)

    def test_failed_turn_marks_the_question(self):
        marked = []
        self._patch(append=lambda *a, **k: None,
                    mark_last_user_interrupted=lambda conv, **k: marked.append(conv) or True)
        sink = api_agent._SessionSink("c1")
        sink.append({"role": "user", "content": "问"})
        sink.append({"role": "assistant", "content": "", "failed": True})
        self.assertEqual(marked, ["c1"], "失败也要有「删除这条提问」的入口")

    def test_rollback_removes_the_lone_question(self):
        deleted = []
        self._patch(append=lambda *a, **k: None,
                    delete_turn=lambda conv, **k: deleted.append(conv) or {"ok": True})
        sink = api_agent._SessionSink("c1")
        sink.append({"role": "user", "content": "问"})
        self.assertTrue(sink.rollback_user())
        self.assertEqual(deleted, ["c1"])

    def test_rollback_refuses_after_more_messages(self):
        self._patch(append=lambda *a, **k: None,
                    delete_turn=lambda *a, **k: self.fail("已经写了回答就不该删"))
        sink = api_agent._SessionSink("c1")
        sink.append({"role": "user", "content": "问"})
        sink.append({"role": "assistant", "content": "答"})
        self.assertFalse(sink.rollback_user())


if __name__ == "__main__":
    unittest.main()
