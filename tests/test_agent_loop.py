# -*- coding: utf-8 -*-
"""C 迁移阶段 1：`panel/agent/loop.py` 的回合编排测试。

全部用假 transport / 假 executor / 假 session，不碰网络与文件系统。
每个场景最后都跑一次 `events.validate()`——这样"事件顺序对不对"由协议本身断言，
而不是靠测试里再写一遍顺序规则。

覆盖：单轮问答、工具轮、步数用尽、强制收尾轮、中断（有/无内容）、工具执行被取消、
上游失败、length 截断、usage 只发一次、web 配额、历史消息形状。
"""

import sys
import json
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import events as E  # noqa: E402
from agent import loop as lp  # noqa: E402
from agent.executor import ExecutionCancelled, ToolOutcome  # noqa: E402
from agent.transport import StreamAborted, StreamEnd, StreamInterrupted, TransportError  # noqa: E402
from agent.view import SessionView  # noqa: E402

TOOLS = [
    {"type": "function", "function": {"name": "read_file", "description": "读", "parameters": {}}},
    {"type": "function", "function": {"name": "web_search", "description": "搜", "parameters": {}}},
]


def make_view(**over):
    base = dict(
        conv="c1", perm="read", effective_perm="read", workspace="D:/ws", workspace_note="",
        role="base", alias="qwen", max_tokens=2048,
        tool_names=("read_file", "web_search"), all_tools=("read_file", "web_search"),
        trust_level="standard",
    )
    base.update(over)
    return SessionView(**base)


def delta(text, channel="content"):
    return E.MessageDelta(channel=channel, text=text)


def call(call_id="c1", name="read_file", args='{"path":"a.md"}'):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}


class FakeTransport:
    """按脚本逐轮产出；脚本里出现异常实例就在该位置抛出。"""

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.payloads = []

    def stream(self, payload, signal=None):
        self.payloads.append(payload)
        for item in self.scripts.pop(0):
            if isinstance(item, BaseException):
                raise item
            yield item


class FakeExecutor:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.forced = []

    def run(self, name, args, signal=None, force_confirm=""):
        self.calls.append((name, dict(args)))
        self.forced.append(force_confirm)
        out = self.outcomes.pop(0)
        if isinstance(out, BaseException):
            raise out
        return out


class FakeSession:
    def __init__(self):
        self.messages = []

    def append(self, message):
        self.messages.append(message)


class RollbackSession(FakeSession):
    """带 `rollback_user()` 的假落库层（真实现是 `_SessionSink.rollback_user`）。"""

    def __init__(self):
        super().__init__()
        self.rolled_back = 0

    def rollback_user(self):
        self.rolled_back += 1
        self.messages = []
        return True


def run(transport, executor=None, session=None, view=None, tools=None, **kw):
    executor = executor or FakeExecutor([])
    events = list(lp.run_turn(
        view=view or make_view(), user_message={"role": "user", "content": "问题"},
        transport=transport, executor=executor, session=session, tools=tools,
        turn_id="t_fix", **kw,
    ))
    E.validate(events)
    return events, executor, session


def kinds(events):
    return [e.type for e in events]


class TimingCase(unittest.TestCase):
    """消息底部要显示「x tok/s」：速度必须由服务端算好并落库。

    旧路径是浏览器用 performance.now() 量的；搬到服务端后如果 `_meta` 写死 0，
    这条信息就永久消失了（刷新后也一样，因为重绘读的是落库的 meta）。
    """

    def test_meta_matches_the_old_formula(self):
        """逐字对齐旧 streamRound：ms 是本轮耗时，spd = (n-1)/decode。"""
        t = lp._Timing()
        t.t0, t.first, t.end = 100.0, 100.5, 101.0   # 本轮 1s，其中解码 0.5s
        meta = t.meta(21)
        self.assertEqual(meta["ms"], 1000)
        self.assertEqual(meta["ttft"], 500)
        self.assertAlmostEqual(meta["spd"], 40.0, places=1)   # (21-1)/0.5s
        self.assertGreater(meta["at"], 0)

    def test_single_token_has_no_speed(self):
        """旧 decodeTps 在 n<=1 时返回 0（首 token 不算速度）。"""
        t = lp._Timing()
        t.t0, t.first, t.end = 100.0, 100.1, 100.9
        self.assertEqual(t.meta(1)["spd"], 0)

    def test_each_round_gets_its_own_timer(self):
        """旧逻辑是**每轮**一份计时（工具往返不摊进来）：两轮就该建两次。"""
        session = FakeSession()
        t = FakeTransport([
            [delta("", "content"), StreamEnd(finish_reason="tool_calls", tool_calls=[call()])],
            [delta("好"), StreamEnd(finish_reason="stop", usage={"completion_tokens": 2})],
        ])
        with mock.patch.object(lp, "_Timing", wraps=lp._Timing) as spy:
            events, _, _ = run(t, session=session,
                               executor=FakeExecutor([ToolOutcome(ok=True, output="读到了")]))
        self.assertEqual(spy.call_count, 2)
        self.assertGreaterEqual(events[-1].message["meta"]["ms"], 1)

    def test_upstream_timings_win_over_the_wall_clock(self):
        """墙钟会被"写帧慢 → 上游被反压"污染；上游自己的 predicted_per_second 才是模型速度。

        实测同一次生成：墙钟算出 3.4 tok/s，上游 timings 说 53.8 tok/s。
        """
        t = lp._Timing()
        t.t0, t.first, t.end = 100.0, 100.5, 101.0     # 墙钟看起来只有 40 tok/s
        t.absorb({"predicted_per_second": 53.8, "prompt_ms": 120.5})
        meta = t.meta(21)
        self.assertAlmostEqual(meta["spd"], 53.8, places=1)
        self.assertEqual(meta["ttft"], 120, "首字延迟也用上游的 prompt_ms")
        self.assertEqual(meta["ms"], 1000, "ms 仍是本轮墙钟（用户感知的等待）")

    def test_tool_execution_time_is_not_in_the_round_timing(self):
        """工具执行发生在"上一轮"里，最后一轮计时从新一轮开始算。

        合成测试：让工具睡 1 秒，最终 meta.ms 必须仍是毫秒级——否则会看到
        "用了工具速度就掉到个位数"（这正是之前的误判来源）。
        """
        class SlowExecutor(FakeExecutor):
            def run(self, name, args, signal=None, force_confirm=""):
                time.sleep(0.5)
                return super().run(name, args, signal=signal, force_confirm=force_confirm)

        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()])],
            [delta("答"), StreamEnd(finish_reason="stop", usage={"completion_tokens": 2})],
        ])
        events, _, _ = run(t, executor=SlowExecutor([ToolOutcome(ok=True, output="x")]),
                           session=FakeSession(), tools=TOOLS)
        self.assertLess(events[-1].message["meta"]["ms"], 400,
                        "工具睡的 500ms 不该出现在最终 meta.ms 里")

    def test_no_first_token_means_no_speed(self):
        t = lp._Timing()
        t.end = t.t0 + 0.5                          # 一个字都没出
        meta = t.meta(0)
        self.assertEqual(meta["ttft"], 0)
        self.assertEqual(meta["spd"], 0)
        self.assertGreater(meta["ms"], 0)

    def test_persisted_message_carries_timing(self):
        session = FakeSession()
        t = FakeTransport([[delta("好"), StreamEnd(
            finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 1})]])
        events, _, session = run(t, session=session)
        meta = events[-1].message["meta"]
        self.assertGreaterEqual(meta["ms"], 1)
        self.assertGreater(meta["at"], 0)
        self.assertIn("spd", meta)
        self.assertEqual(session.messages[-1]["meta"]["ms"], meta["ms"])

    def test_abort_still_records_elapsed_time(self):
        session = FakeSession()
        t = FakeTransport([[delta("半截"), StreamAborted("用户取消", 0)]])
        _, _, session = run(t, session=session)
        self.assertEqual(session.messages[-1]["interrupted"], True)
        self.assertGreaterEqual(session.messages[-1]["meta"]["ms"], 1)


class PermissionTailReminderCase(unittest.TestCase):
    """工具变更说明只在 system；绝不伪装成 user 消息，也不每轮重复成用户指令。"""

    def test_reminder_lives_in_system_and_never_as_user_on_each_round(self):
        note = "【系统提醒】工具设置通知：\n（系统提示：本轮可用工具已变更。已移除工具：write_file。请以本轮 tools 定义为准。）"
        session = FakeSession()
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()])],
            [delta("好"), StreamEnd(finish_reason="stop")],
        ])
        run(t, executor=FakeExecutor([ToolOutcome(ok=True, output="读到了")]),
            session=session, tools=TOOLS, perm_note=note)
        self.assertEqual(len(t.payloads), 2)
        for payload in t.payloads:
            msgs = payload["messages"]
            self.assertEqual(msgs[0]["role"], "system")
            self.assertIn("已移除工具", msgs[0]["content"])
            # 唯一一条 user 是真实提问：没有尾部伪 user 提醒，也没有“收到确认”。
            users = [m for m in msgs if m["role"] == "user"]
            self.assertEqual(len(users), 1)
            self.assertEqual(users[0]["content"], "问题")
            self.assertNotIn("本轮工具提醒", json.dumps(msgs, ensure_ascii=False))
            self.assertNotIn("本轮可用工具已变更", json.dumps(msgs[1:], ensure_ascii=False))
        self.assertEqual(t.payloads[1]["messages"][-1]["role"], "tool")

    def test_no_permission_note_adds_no_trailing_reminder(self):
        t = FakeTransport([[delta("好"), StreamEnd(finish_reason="stop")]])
        run(t)
        msgs = t.payloads[0]["messages"]
        self.assertEqual([m["role"] for m in msgs], ["user"])
        self.assertNotIn("本轮工具提醒", msgs[-1]["content"])


class SingleRoundCase(unittest.TestCase):
    def test_plain_answer(self):
        session = FakeSession()
        t = FakeTransport([[delta("你"), delta("好"), StreamEnd(
            finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 2})]])
        events, _, session = run(t, session=session)

        self.assertEqual(kinds(events), ["turn.started", "message.delta", "message.delta",
                                         "usage", "turn.finished"])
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

    def test_tool_failure_is_recorded(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call(name="write_file")])],
            [delta("没写成"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=False, output="❌ write_file 失败：用户拒绝执行")])
        events, _, _ = run(t, executor=ex, tools=TOOLS)
        result = [e for e in events if e.type == "tool.result"][0]
        self.assertFalse(result.ok)
        self.assertEqual(result.output, "❌ write_file 失败：用户拒绝执行")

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


class AbortBeforeStartCase(unittest.TestCase):
    """请求还没真正发出就被停：提问要回滚（旧 `rollbackBeforeStart()`）。"""

    class _Aborted:
        aborted = True

    def test_abort_before_the_request_rolls_the_question_back(self):
        session = RollbackSession()
        events, _, session = run(FakeTransport([[]]), session=session, signal=self._Aborted())
        self.assertEqual(session.messages, [], "还没发出请求就停：不能留下孤儿提问")
        self.assertEqual(session.rolled_back, 1)
        finished = events[-1]
        self.assertEqual(finished.finish_reason, "abort")
        self.assertTrue(finished.message.get("rolled_back"), "前端据此把输入框还回去")

    def test_without_rollback_support_the_question_stays(self):
        """落库层不支持回滚时退化成「中断占位」，不能丢提问。"""
        session = FakeSession()
        run(FakeTransport([[]]), session=session, signal=self._Aborted())
        self.assertEqual([m["role"] for m in session.messages], ["assistant"])
        self.assertTrue(session.messages[-1]["interrupted"])


class AbortUsageCase(unittest.TestCase):
    """中断轮要带已经收到的 usage（旧 `finalizeInterrupted` 用 res.usage）。"""

    def test_interrupted_turn_keeps_the_usage_it_saw(self):
        session = FakeSession()
        t = FakeTransport([[StreamEnd(finish_reason="stop", interrupted=True,
                                      usage={"prompt_tokens": 7, "completion_tokens": 3})]])
        _, _, session = run(t, session=session)
        meta = session.messages[-1]["meta"]
        self.assertEqual((meta["p"], meta["c"], meta["t"]), (7, 3, 10))


class ToolLimitCase(unittest.TestCase):
    """每工具限额：超过上限后不熔断，而是每一次调用都强制审批。"""

    def _limited_view(self, **limits):
        return make_view(tool_limits=dict(limits), max_rounds=10)

    def test_over_limit_asks_instead_of_failing(self):
        """read 上限 1：第二次调用不执行，但结果原因是"需要确认"，不是"步数用尽"。"""
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[call("c1"), call("c2", args='{"path":"b.md"}')])],
            [delta("好的"), StreamEnd(finish_reason="stop")],
        ])
        view = self._limited_view(read_file=1)
        ex = FakeExecutor([ToolOutcome(ok=True, output="第一个"),
                           ToolOutcome(ok=False, output="需要人工审批，但无头模式不会自动同意")])
        _, ex, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(len(ex.calls), 2, "第二次仍然交给执行面，由它去要审批")
        self.assertEqual(ex.forced[0], "", "第一次没超限，不该强制审批")
        self.assertIn("上限 1", ex.forced[1], "超限那次必须带上强制审批原因")

    def test_zero_limit_asks_every_time(self):
        t = FakeTransport([[StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")])],
                           [StreamEnd(finish_reason="stop")]])
        ex = FakeExecutor([ToolOutcome(ok=False, output="需要人工审批")])
        _, ex, _ = run(t, executor=ex, session=FakeSession(),
                       view=self._limited_view(read_file=0), tools=TOOLS)
        self.assertIn("上限 0", ex.forced[0], "0 = 每次调用都要问")

    def test_unlimited_never_asks(self):
        t = FakeTransport([[StreamEnd(finish_reason="tool_calls",
                                      tool_calls=[call(f"c{i}") for i in range(4)])],
                           [StreamEnd(finish_reason="stop")]])
        ex = FakeExecutor([ToolOutcome(ok=True, output="ok")] * 4)
        _, ex, _ = run(t, executor=ex, session=FakeSession(),
                       view=self._limited_view(read_file=-1), tools=TOOLS)
        self.assertEqual(len(ex.calls), 4)
        self.assertEqual(ex.forced, ["", "", "", ""], "-1 = 不限，永远不强制审批")

    def test_counter_is_per_tool(self):
        """read 用满不影响 write：两个工具各自计数。"""
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[call("c1", "read_file"), call("c2", "write_file", '{"path":"a"}')])],
            [StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="r"), ToolOutcome(ok=True, output="w")])
        _, ex, _ = run(t, executor=ex, session=FakeSession(),
                       view=self._limited_view(read_file=1, write_file=1), tools=TOOLS)
        self.assertEqual(ex.forced, ["", ""], "两个工具各自计数，各用一次都没超限")

    def test_forced_final_round_has_no_tools(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")])],
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c2")])],
            [delta("最后答案"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="a"), ToolOutcome(ok=True, output="b")])
        events, _, _ = run(t, executor=ex, tools=TOOLS,
                           view=make_view(max_rounds=2),
                           limits={"max_rounds": 2})
        self.assertEqual(len(t.payloads), 3)
        self.assertNotIn("tools", t.payloads[2])
        final_msgs = t.payloads[2]["messages"]
        self.assertEqual(final_msgs[0]["role"], "system")
        self.assertIn("【系统提醒】本轮工具回合已达上限", final_msgs[0]["content"])
        self.assertNotIn("本轮工具回合已达上限",
                         json.dumps(final_msgs[1:], ensure_ascii=False),
                         "上限提示不能伪装成 user 消息")
        self.assertEqual([m["role"] for m in final_msgs if m["role"] == "user"], ["user"])
        self.assertEqual(events[-1].message["content"], "最后答案")


class AbortCase(unittest.TestCase):
    def test_abort_keeps_partial_answer(self):
        session = FakeSession()
        t = FakeTransport([[delta("半截"), StreamAborted("用户取消", 0)]])
        events, _, session = run(t, session=session)
        done = events[-1]
        self.assertEqual(done.finish_reason, "abort")
        self.assertTrue(done.message["interrupted"])
        self.assertEqual(done.message["content"], "半截")
        self.assertTrue(session.messages[-1]["interrupted"])

    def test_abort_before_any_content_still_writes_placeholder(self):
        t = FakeTransport([[StreamAborted("用户取消", 0)]])
        events, _, _ = run(t)
        done = events[-1]
        self.assertEqual(done.finish_reason, "abort")
        self.assertEqual(done.message["content"], "")
        self.assertTrue(done.message["interrupted"])

    def test_abort_before_first_round(self):
        class AbortedSignal:
            aborted = True

        t = FakeTransport([])
        events = list(lp.run_turn(
            view=make_view(), user_message={"role": "user", "content": "q"},
            transport=t, executor=FakeExecutor([]), signal=AbortedSignal(), turn_id="t_x"))
        E.validate(events)
        self.assertEqual(kinds(events), ["turn.started", "turn.finished"])
        self.assertEqual(events[-1].finish_reason, "abort")
        self.assertEqual(t.payloads, [])

    def test_stream_interrupted_without_content_is_a_failure(self):
        t = FakeTransport([[StreamInterrupted("上游断流", 0)]])
        events, _, _ = run(t)
        self.assertEqual(kinds(events)[-2:], ["error", "turn.finished"])
        self.assertEqual(events[-1].finish_reason, "error")
        self.assertTrue(events[-1].message["failed"])

    def test_stream_interrupted_with_content_keeps_it(self):
        t = FakeTransport([[delta("半截"), StreamInterrupted("上游断流", 0)]])
        events, _, _ = run(t)
        self.assertEqual(events[-1].finish_reason, "abort")
        self.assertEqual(events[-1].message["content"], "半截")
        self.assertIn("上游断流", events[-1].message["failure"])

    def test_cancelled_execution_gets_placeholders(self):
        t = FakeTransport([[StreamEnd(finish_reason="tool_calls",
                                      tool_calls=[call("c1"), call("c2", args="{}")])]])
        ex = FakeExecutor([ExecutionCancelled("用户取消")])
        session = FakeSession()
        events, _, session = run(t, executor=ex, session=session, tools=TOOLS)
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual(len(results), 2)
        self.assertTrue(all(not r.ok for r in results))
        self.assertEqual(results[0].output, lp.CANCEL_NOTE)
        self.assertEqual([m["role"] for m in session.messages],
                         ["assistant", "tool", "tool", "assistant"])
        self.assertEqual(events[-1].finish_reason, "abort")


class FailureCase(unittest.TestCase):
    def test_http_error_emits_error_then_finished(self):
        t = FakeTransport([[TransportError("context is full", 500)]])
        events, _, _ = run(t, error_id_factory=lambda: "e_test")
        self.assertEqual(kinds(events), ["turn.started", "error", "turn.finished"])
        err = events[1]
        self.assertEqual(err.code, "upstream_http")
        self.assertEqual(err.error_id, "e_test")
        self.assertNotIn("Traceback", err.message)
        self.assertNotIn("context is full", err.message, "细节只进日志，不进事件")
        self.assertEqual(events[-1].finish_reason, "error")
        self.assertTrue(events[-1].message["failed"])

    def test_unreachable_has_its_own_code(self):
        t = FakeTransport([[TransportError("连不上", 0)]])
        events, _, _ = run(t, error_id_factory=lambda: "e_x")
        self.assertEqual(events[1].code, "upstream_unreachable")

    def test_missing_end_marker_is_a_failure(self):
        t = FakeTransport([[delta("x")]])
        events, _, _ = run(t, error_id_factory=lambda: "e_y")
        err = [e for e in events if e.type == "error"][0]
        self.assertEqual(err.code, "upstream_empty")


class UsageCase(unittest.TestCase):
    def test_usage_only_once_across_rounds(self):
        usage = {"prompt_tokens": 5, "completion_tokens": 1}
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()], usage=usage)],
            [StreamEnd(finish_reason="stop", usage=usage)],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="x")])
        events, _, _ = run(t, executor=ex, tools=TOOLS)
        self.assertEqual(len([e for e in events if e.type == "usage"]), 1)

    def test_final_meta_and_usage_event_use_the_answer_round(self):
        """工具轮的 usage 不能拿来配最终回答的 timing（否则调用工具时 tok/s 极低）。"""
        first_usage = {"prompt_tokens": 100, "completion_tokens": 50}
        final_usage = {"prompt_tokens": 120, "completion_tokens": 10}
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()], usage=first_usage,
                       timings={"predicted_per_second": 10.0, "prompt_ms": 100})],
            [delta("答"), StreamEnd(finish_reason="stop", usage=final_usage,
                                    timings={"predicted_per_second": 42.5, "prompt_ms": 90})],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="x")])
        events, _, _ = run(t, executor=ex, tools=TOOLS)
        done = events[-1]
        self.assertEqual(done.finish_reason, "stop")
        meta = done.message["meta"]
        self.assertEqual((meta["p"], meta["c"], meta["t"]), (120, 10, 130))
        self.assertAlmostEqual(meta["spd"], 42.5, places=1)
        self.assertEqual(meta["ttft"], 90)
        usage_events = [e for e in events if e.type == "usage"]
        self.assertEqual(len(usage_events), 1)
        self.assertEqual((usage_events[0].prompt_tokens, usage_events[0].completion_tokens),
                         (120, 10))
        self.assertEqual((done.usage["prompt_tokens"], done.usage["completion_tokens"]),
                         (120, 10))

    def test_final_round_without_usage_does_not_reuse_tool_round_usage(self):
        """同轮配对：最后一轮没上报 usage 就显示 0，不借上一轮的 token 数。"""
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()],
                       usage={"prompt_tokens": 100, "completion_tokens": 50})],
            [delta("答"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="x")])
        events, _, _ = run(t, executor=ex, tools=TOOLS)
        meta = events[-1].message["meta"]
        self.assertEqual((meta["p"], meta["c"], meta["t"]), (0, 0, 0))
        self.assertFalse([e for e in events if e.type == "usage"])

    def test_no_usage_when_upstream_omits_it(self):
        t = FakeTransport([[StreamEnd(finish_reason="stop")]])
        events, _, _ = run(t)
        self.assertFalse([e for e in events if e.type == "usage"])
        self.assertIsNone(events[-1].usage)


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
