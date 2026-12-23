# -*- coding: utf-8 -*-
"""2026-12-23 后端审计修复的行为级回归（前半：BE-01 ~ BE-04）。

真实 `panelsess` 临时会话库 + 假上游/runtime/handler，不碰 live 数据、不绑固定端口。
BE-05 ~ BE-09（持久化/原子写/取消传播/层数/池忙守卫）在
`test_audit_backend_2026_12_23_safety.py`（为保持单文件 < 600 行拆开）。

- BE-01 regen：只读预检；409/503/400 不丢旧回答；成功才截断；`"false"` 不是真值
- BE-02 `/api/agent/run` 纳入 `agent_runs`：同会话互斥、runs 可见、cancel 可停
- BE-03 落库：整轮一次 `append_many`；写失败/重复 call_id/控制面异常都落 failed 占位
- BE-04 活跃回合中 delete/summarize 返回 409 且不改会话；回合结束恢复正常
"""

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from _audit_backend_helpers import (  # noqa: E402
    AuditStoreCase, BlockingTransport, Completer, FakeExecutor, FakeHandler,
    FakeTransport, answer, call, patch_agent_runtime, seed_store,
)
from agent import runs as agent_runs  # noqa: E402
from agent import sessions  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from api import agent as api_agent  # noqa: E402

OLD_ROUND = [
    {"role": "user", "content": "旧问"},
    {"role": "assistant", "content": "旧答"},
]


class RegenAdmissionTest(AuditStoreCase):
    """BE-01：准入/校验失败不得删除上一轮回答；成功才截断。"""

    def _run(self, payload, transport=None):
        h = FakeHandler()
        patch_agent_runtime(self, transport=transport or FakeTransport([]))
        api_agent.post_0_agent_run(h, "/api/agent/run", payload, None)
        return h

    def test_busy_409_keeps_old_answer(self):
        seed_store(OLD_ROUND)
        job = agent_runs.create("c1", "qwen", CancelSignal())
        self.addCleanup(agent_runs.drop, job)
        t = FakeTransport([answer("不该生成")])
        h = self._run({"regen": True}, t)
        self.assertEqual(h.status, 409, h.payload)
        self.assertIn("正在回答", h.payload["error"])
        self.assertEqual(t.payloads, [], "被拒的 regen 不应请求上游")
        self.assertEqual(self.messages(), OLD_ROUND, "409 后旧回答必须还在")

    def test_stream_slot_full_503_keeps_old_answer(self):
        seed_store(OLD_ROUND)
        h = FakeHandler(stream_ok=False)
        patch_agent_runtime(self, transport=FakeTransport([answer("不该生成")]))
        api_agent.post_1_agent_stream(h, "/api/agent/stream", {"regen": True}, None)
        self.assertEqual(h.frames, [])
        self.assertEqual(self.messages(), OLD_ROUND, "503 后旧回答必须还在")
        self.assertIsNone(agent_runs.active_for("c1"), "503 要把登记的回合名额还回去")

    def test_oversize_attachment_400_keeps_old_answer(self):
        seed_store(OLD_ROUND)
        big = {"name": "big.txt", "text": "x" * (400 * 1024 + 1)}
        h = self._run({"regen": True, "files": [big]})
        self.assertEqual(h.status, 400, h.payload)
        self.assertIn("太大", h.payload["error"])
        self.assertEqual(self.messages(), OLD_ROUND, "400 校验失败不能丢旧回答")

    def test_string_false_is_a_normal_new_prompt(self):
        seed_store(OLD_ROUND)
        t = FakeTransport([answer("新回答")])
        # 字符串 "false" 过去被 bool(str) 当成 regen=True：这里必须是普通新提问
        h = self._run({"regen": "false", "prompt": "新问题"}, t)
        self.assertEqual(h.status, 200, h.payload)
        self.assertTrue(h.payload["ok"])
        msgs = self.messages()
        self.assertEqual([m["role"] for m in msgs],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual(msgs[2]["content"], "新问题")
        self.assertEqual(t.payloads[0]["messages"][-1]["content"], "新问题")

    def test_regen_success_drops_trailing_tool_round(self):
        seed_store([
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答"},
            {"role": "user", "content": "第二问"},
            {"role": "assistant", "content": "", "tool_calls": [call("c9")]},
            {"role": "tool", "tool_call_id": "c9", "content": "工具输出"},
            {"role": "assistant", "content": "第二答"},
        ])
        t = FakeTransport([answer("重新回答")])
        h = self._run({"regen": True}, t)
        self.assertEqual(h.status, 200, h.payload)
        msgs = self.messages()
        self.assertEqual([m["role"] for m in msgs],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual(msgs[2]["content"], "第二问")
        self.assertEqual(msgs[3]["content"], "重新回答")
        sent = [m for m in t.payloads[0]["messages"] if m["role"] != "system"]
        self.assertEqual([(m["role"], m["content"]) for m in sent],
                         [("user", "第一问"), ("assistant", "第一答"), ("user", "第二问")],
                         "重跑请求只带被复用提问之前的历史，不能重复提问/残留旧回答")

    def test_stream_regen_success_commits_after_admission(self):
        seed_store(OLD_ROUND)
        t = FakeTransport([answer("流式新回答")])
        h = FakeHandler()
        patch_agent_runtime(self, transport=t)
        api_agent.post_1_agent_stream(h, "/api/agent/stream", {"regen": True}, None)
        self.assertTrue(h.started)
        self.assertEqual(h.types()[0], "turn.started")
        self.assertEqual(h.types()[-1], "turn.finished")
        msgs = self.messages()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual(msgs[1]["content"], "流式新回答")
        self.assertEqual(len(t.payloads), 1)


class RunRegistryTest(AuditStoreCase):
    """BE-02：/api/agent/run 参与 agent_runs（互斥 / runs / cancel）。"""

    def test_busy_stream_blocks_run_without_writing(self):
        seed_store(OLD_ROUND)
        job = agent_runs.create("c1", "qwen", CancelSignal())
        self.addCleanup(agent_runs.drop, job)
        t = FakeTransport([answer("不该生成")])
        h = FakeHandler()
        patch_agent_runtime(self, transport=t)
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "并发第二问"}, None)
        self.assertEqual(h.status, 409, h.payload)
        self.assertIn("正在回答", h.payload["error"])
        self.assertEqual(t.payloads, [])
        self.assertEqual(self.messages(), OLD_ROUND, "被拒的 /run 不能先写 user")

    def test_run_is_listed_cancellable_and_excludes_second_run(self):
        seed_store([])
        transport = BlockingTransport()
        h1 = FakeHandler()
        patch_agent_runtime(self, transport=transport)
        done = {}

        def run_first():
            api_agent.post_0_agent_run(h1, "/api/agent/run", {"prompt": "长回答"}, None)
            done["ok"] = True

        thread = threading.Thread(target=run_first, daemon=True)
        thread.start()
        self.assertTrue(transport.started.wait(5), "第一个 /run 没有进入生成")
        self.assertIsNotNone(agent_runs.active_for("c1"), "/run 运行期间必须登记 active")
        runs = FakeHandler()
        api_agent.post_1d_agent_runs(runs, "/api/agent/runs", {}, None)
        self.assertIn("c1", [r["conv"] for r in runs.payload["runs"]],
                      "/api/agent/runs 应能看到 /run")

        second = FakeHandler()
        api_agent.post_0_agent_run(second, "/api/agent/run", {"prompt": "第二问"}, None)
        self.assertEqual(second.status, 409, "同会话第二个 /run 必须被互斥拒绝")

        cancel = FakeHandler()
        api_agent.post_1c_agent_cancel(cancel, "/api/agent/cancel", {"conv": "c1"}, None)
        self.assertTrue(cancel.payload["found"], "/api/agent/cancel 应能找到 /run 的回合")
        thread.join(10)
        self.assertFalse(thread.is_alive(), "/run 没有在取消后收尾")
        self.assertEqual(h1.status, 200, h1.payload)
        self.assertFalse(h1.payload["ok"])
        self.assertEqual(h1.payload["finish_reason"], "abort")
        self.assertTrue(h1.payload["message"].get("interrupted"))
        msgs = self.messages()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual(msgs[0]["content"], "长回答")
        self.assertIn("半截", msgs[1]["content"])
        self.assertTrue(msgs[0].get("interrupted"))
        self.assertIsNone(agent_runs.active_for("c1"))


class PersistFailureTest(AuditStoreCase):
    """BE-03：整轮原子落库；失败收尾落 failed 占位 + 标 user interrupted。"""

    def test_tool_round_is_written_by_one_append_many(self):
        seed_store([])
        calls = []
        real = sessions.append_many

        def spy(conv, messages, **kw):
            calls.append([m.get("role") for m in messages])
            return real(conv, messages, **kw)

        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")])],
            answer("读完了"),
        ])
        h = FakeHandler()
        patch_agent_runtime(self, transport=t, executor=FakeExecutor([ToolOutcome(True, "内容")]))
        with mock.patch.object(sessions, "append_many", spy):
            api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "读"}, None)
        self.assertEqual(h.status, 200, h.payload)
        self.assertEqual([r for r in calls if len(r) > 1], [["assistant", "tool"]],
                         "assistant(tool_calls)+tool 必须一次 append_many 写")
        self.assertEqual([m["role"] for m in self.messages()],
                         ["user", "assistant", "tool", "assistant"])

    def test_round_write_failure_has_no_dangling_tool_calls(self):
        seed_store(OLD_ROUND)
        real = sessions.append_many

        def flaky(conv, messages, **kw):
            if any(m.get("role") == "tool" for m in messages):
                raise sessions.SessionWriteError("磁盘写满了")
            return real(conv, messages, **kw)

        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")])],
            answer("不该到"),
        ])
        h = FakeHandler()
        patch_agent_runtime(self, transport=t, executor=FakeExecutor([ToolOutcome(True, "内容")]))
        with mock.patch.object(sessions, "append_many", flaky):
            api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "新问"}, None)
        self.assertEqual(h.status, 200, h.payload)
        self.assertFalse(h.payload["ok"])
        self.assertEqual(h.payload["finish_reason"], "error")
        self.assertEqual(h.payload["events"],
                         ["turn.started", "tool.call", "tool.result", "error", "turn.finished"])
        msgs = self.messages()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "user", "assistant"])
        self.assertEqual(msgs[2]["content"], "新问")
        self.assertTrue(msgs[2].get("interrupted"), "失败轮要能删除这一轮")
        self.assertTrue(msgs[3].get("failed"))
        self.assertNotIn("tool_calls", msgs[3])
        self.assertFalse(any("tool_calls" in m or m.get("role") == "tool" for m in msgs),
                         "原子写失败不能留下半截 assistant(tool_calls) 或 tool 消息")

    def test_duplicate_call_id_fails_closed_with_failed_placeholder(self):
        seed_store([])
        dup = [StreamEnd(finish_reason="tool_calls",
                         tool_calls=[call("c1"), call("c1", args="{}")])]
        h = FakeHandler()
        patch_agent_runtime(self, transport=FakeTransport([dup]),
                            executor=FakeExecutor([ToolOutcome(True, "a"), ToolOutcome(True, "b")]))
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "调两次"}, None)
        self.assertEqual(h.status, 200, h.payload)
        self.assertEqual(h.payload["finish_reason"], "error")
        self.assertEqual(h.payload["events"][-2:], ["error", "turn.finished"])
        msgs = self.messages()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertTrue(msgs[1].get("failed"))
        self.assertNotIn("tool_calls", msgs[1])
        self.assertTrue(msgs[0].get("interrupted"))

    def test_run_control_exception_persists_failed_placeholder(self):
        seed_store(OLD_ROUND)

        def boom(**_kw):
            raise RuntimeError("控制面炸了")

        h = FakeHandler()
        patch_agent_runtime(self, transport=FakeTransport([]))
        with mock.patch.object(api_agent, "run_turn", boom):
            api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "新问"}, None)
        self.assertEqual(h.status, 200, h.payload)
        self.assertFalse(h.payload["ok"])
        self.assertEqual(h.payload["finish_reason"], "error")
        msgs = self.messages()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "user", "assistant"])
        self.assertEqual(msgs[2]["content"], "新问")
        self.assertTrue(msgs[2].get("interrupted"), "异常后不能留下孤 user")
        self.assertTrue(msgs[3].get("failed"))
        self.assertIsNone(agent_runs.active_for("c1"))

    def test_background_catch_also_persists_failed_placeholder(self):
        seed_store([{"role": "user", "content": "问"}])
        sink = api_agent._SessionSink("c1")
        job = agent_runs.create("c1", "qwen", CancelSignal())
        self.addCleanup(agent_runs.drop, job)

        def boom(**_kw):
            raise RuntimeError("后台控制面炸了")

        with mock.patch.object(api_agent, "run_turn", boom):
            api_agent._run_background_turn(job, {"session": sink, "turn_id": ""})
        types = [data["type"] for data in job.wait_events(0, 0.1)[0]]
        self.assertEqual(types, ["error", "turn.finished"])
        msgs = self.messages()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertTrue(msgs[1].get("failed"))
        self.assertTrue(msgs[0].get("interrupted"))


class ActiveTurnMutationTest(AuditStoreCase):
    """BE-04：活跃回合中 delete/summarize 返回 409 不写消息；结束恢复正常。"""

    def _rounds(self, n):
        out = []
        for i in range(n):
            out.append({"role": "user", "content": f"问{i}"})
            out.append({"role": "assistant", "content": f"答{i}"})
        return out

    def test_delete_and_summarize_blocked_then_recover(self):
        seed_store(self._rounds(4))
        job = agent_runs.create("c1", "qwen", CancelSignal())
        self.addCleanup(agent_runs.drop, job)
        patch_agent_runtime(self)

        h = FakeHandler()
        api_agent.post_4_agent_delete(h, "/api/agent/delete", {"conv": "c1"}, None)
        self.assertEqual(h.status, 409, h.payload)
        self.assertIn("正在回答", h.payload["error"])
        self.assertEqual(len(self.messages()), 8, "活跃回合中 delete 不能改消息")

        comp = Completer()
        h2 = FakeHandler()
        patch_agent_runtime(self, transport=comp)
        api_agent.post_3_agent_summarize(h2, "/api/agent/summarize", {"conv": "c1"}, None)
        self.assertEqual(h2.status, 409, h2.payload)
        self.assertEqual(comp.payloads, [], "活跃回合中 summarize 不应请求上游")
        self.assertEqual(sessions.read_meta("c1")["summary"], "")

        agent_runs.finish(job)
        h3 = FakeHandler()
        with mock.patch.object(api_agent.runtime, "chat_cfg",
                               lambda: {"sum_keep": 2, "summarize": True}), \
                mock.patch("agent.context_log.log_event", lambda *a, **k: True):
            api_agent.post_3_agent_summarize(h3, "/api/agent/summarize", {"conv": "c1"}, None)
        self.assertEqual(h3.status, 200, h3.payload)
        self.assertTrue(h3.payload["ok"])
        self.assertEqual(sessions.read_meta("c1")["summary"], "新摘要")
        self.assertEqual(sessions.read_meta("c1")["summary_meta"]["reason"], "manual")

        h4 = FakeHandler()
        api_agent.post_4_agent_delete(h4, "/api/agent/delete", {"conv": "c1"}, None)
        self.assertEqual(h4.status, 200, h4.payload)
        self.assertEqual([m["role"] for m in self.messages()], ["user", "assistant"] * 3)



if __name__ == "__main__":
    unittest.main()
