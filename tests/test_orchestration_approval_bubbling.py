# -*- coding: utf-8 -*-
"""P0 遗留：worker 审批冒泡（批准 / 拒绝 / 超时 / 取消 / 超限强制确认）。

使用真实 Executor（假 runner / requester / waiter）和根回回合真实 loop：
worker 只保持只读工具面；待审批调用在根事件流中以 worker 的 agent_id 与 call_id 出现，
批准后带票据继续执行，拒绝/超时把拒绝结果交回 worker 模型，取消/超时级联正确。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import orchestration_tools as tool_mod  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402
from agent.executor import Executor  # noqa: E402
from agent.orchestration_store import OrchestrationStore  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS,
    FakeSession,
    FakeTransport,
    call,
    delta,
    make_view,
    run,
)

USAGE = {"prompt_tokens": 10, "completion_tokens": 4}
WRITE_TOOL = {
    "type": "function",
    "function": {"name": "write_file", "description": "写", "parameters": {}},
}


def _end(calls=None, text=""):
    script = []
    if text:
        script.append(delta(text))
    script.append(StreamEnd(finish_reason="tool_calls" if calls else "stop",
                            tool_calls=list(calls or []), usage=dict(USAGE)))
    return script


def _view(**over):
    base = {
        "orchestration": "manager_worker",
        "tool_names": ("read_file", "web_search", "write_file"),
        "all_tools": ("read_file", "web_search", "write_file"),
        "tool_limits": {"read_file": 12, "web_search": 12, "write_file": 12},
    }
    base.update(over)
    return make_view(**base)


def _tools():
    return [*TOOLS, WRITE_TOOL, tool_mod.internal_tool_schema("spawn_agent")]


def _spawn(task="读 README", tools=None):
    return call("c1", "spawn_agent", json.dumps(
        {"task": task, "tools": tools or ["read_file"]}, ensure_ascii=False))


def _make_executor(view, *, decision="allow", precheck=None, requester=None,
                   runner=None, calls=None, refused=None):
    calls = calls if calls is not None else []
    refused = refused if refused is not None else []

    def _runner(payload):
        calls.append(dict(payload))
        return {"ok": True, "output": "读取成功"}

    def _waiter(ticket, should_stop=None):
        if callable(should_stop) and should_stop():
            return "aborted"
        if decision == "abort_now":
            return "aborted"
        return decision

    return Executor(
        view, headless=False, interactive=True,
        precheck=precheck or (lambda *a, **k: {
            "needs_confirm": True, "reason": "越出工作区，需要确认", "risks": ["高风险"]}),
        runner=runner or _runner,
        requester=requester or (lambda *a, **k: {
            "ticket": "tk-1", "expires_at": 4102444800}),
        waiter=_waiter,
        refuser=lambda conv, name, why: refused.append((name, why)),
    )


class WorkerApprovalCase(unittest.TestCase):
    def test_allow_bubbles_with_worker_attribution_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view()
            calls, refused = [], []
            executor = _make_executor(view, decision="allow", calls=calls, refused=refused)
            scripts = [
                _end(calls=[_spawn()]),
                _end(calls=[call("w1", "read_file", '{"path":"README.md"}')]),
                _end(text="worker 摘要：已读取"),
                _end(text="主代理最终结果"),
            ]
            events, _executor, _session = run(
                FakeTransport(scripts), executor=executor, session=FakeSession(),
                view=view, tools=_tools(), limits={"orchestration_root": tmp})
            spawned = next(e for e in events if e.type == "agent.spawned")
            child_id = spawned.agent
            approvals = [e for e in events if e.type == "tool.approval"]
            self.assertEqual(len(approvals), 1)
            approval = approvals[0]
            self.assertEqual(approval.agent_id, child_id)
            self.assertEqual(approval.call_id, child_id + ":r1:w1")
            self.assertEqual(approval.ticket, "tk-1")
            self.assertIn("越出工作区", approval.reason)
            kinds = [e.type for e in events
                     if getattr(e, "call_id", None) == approval.call_id]
            self.assertEqual(kinds, ["tool.call", "tool.approval", "tool.result"])
            worker_result = next(e for e in events
                                 if e.type == "tool.result" and e.call_id == approval.call_id)
            self.assertTrue(worker_result.ok)
            self.assertEqual(worker_result.agent_id, child_id)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["ticket"], "tk-1", "批准后必须带票据去执行面核销")
            self.assertEqual(calls[0]["level"], "read")
            self.assertEqual(refused, [])
            finished = next(e for e in events if e.type == "agent.finished")
            self.assertEqual(finished.agent_id, child_id)
            self.assertEqual(finished.state, "done")
            self.assertIn("已读取", finished.summary)
            root_result = next(e for e in events if e.type == "tool.result" and e.call_id == "c1")
            self.assertTrue(root_result.ok)
            self.assertIn("【worker 完成】", root_result.output)
            self.assertIn("已读取", root_result.output)
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertEqual(len(loaded.approvals), 1)
            row = loaded.approvals[0]
            self.assertEqual(row["call_id"], approval.call_id)
            self.assertEqual(row["agent"], child_id)
            self.assertEqual(row["name"], "read_file")
            self.assertEqual(row["decision"], "approved")
            self.assertEqual(loaded.workers[child_id].status, "done")

    def test_deny_returns_refusal_to_worker_without_executing(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view()
            calls, refused = [], []
            executor = _make_executor(view, decision="deny", calls=calls, refused=refused)
            transport = FakeTransport([
                _end(calls=[_spawn()]),
                _end(calls=[call("w1", "read_file", '{"path":"a.md"}')]),
                _end(text="worker 收到拒绝后改用已有信息"),
                _end(text="主代理继续"),
            ])
            events, _executor, _session = run(
                transport, executor=executor, session=FakeSession(), view=view,
                tools=_tools(), limits={"orchestration_root": tmp})
            self.assertEqual(calls, [], "拒绝后不得执行工具")
            approval = next(e for e in events if e.type == "tool.approval")
            worker_result = next(e for e in events
                                 if e.type == "tool.result" and e.call_id == approval.call_id)
            self.assertFalse(worker_result.ok)
            self.assertIn("操作者拒绝执行", worker_result.output)
            self.assertEqual(refused, [("read_file", "操作者拒绝执行")])
            # worker 第二轮模型请求里必须看到 tool 拒绝回执
            worker_second = transport.payloads[2]
            tool_messages = [m for m in worker_second["messages"] if m.get("role") == "tool"]
            self.assertTrue(any("操作者拒绝执行" in str(m.get("content")) for m in tool_messages))
            finished = next(e for e in events if e.type == "agent.finished")
            self.assertEqual(finished.state, "done")
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertEqual(loaded.approvals[0]["decision"], "denied")

    def test_timeout_is_denied_with_receipt_and_worker_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view()
            calls = []
            executor = _make_executor(view, decision="timeout", calls=calls)
            events, _executor, _session = run(
                FakeTransport([
                    _end(calls=[_spawn()]),
                    _end(calls=[call("w1", "read_file", '{"path":"a.md"}')]),
                    _end(text="worker 等待超时后继续"),
                    _end(text="主代理继续"),
                ]),
                executor=executor, session=FakeSession(), view=view, tools=_tools(),
                limits={"orchestration_root": tmp})
            self.assertEqual(calls, [])
            approval = next(e for e in events if e.type == "tool.approval")
            worker_result = next(e for e in events
                                 if e.type == "tool.result" and e.call_id == approval.call_id)
            self.assertFalse(worker_result.ok)
            self.assertIn("审批超时", worker_result.output)
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertEqual(loaded.approvals[0]["decision"], "timeout")
            self.assertEqual(next(e for e in events if e.type == "agent.finished").state, "done")

    def test_cancel_during_approval_closes_worker_call_and_aborts_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view()
            calls = []
            signal = CancelSignal()
            executor = _make_executor(view, decision="deny", calls=calls)
            executor._waiter = lambda ticket, should_stop=None: (
                signal.abort("操作者停止") or "aborted")  # noqa: E731
            events, _executor, _session = run(
                FakeTransport([
                    _end(calls=[_spawn("取消测试", ["read_file"])]),
                    _end(calls=[call("w1", "read_file", '{"path":"a.md"}')]),
                ]),
                executor=executor, session=FakeSession(), view=view, tools=_tools(),
                limits={"orchestration_root": tmp}, signal=signal)
            self.assertTrue(signal.aborted)
            self.assertEqual(calls, [])
            approval = next(e for e in events if e.type == "tool.approval")
            worker_result = next(e for e in events
                                 if e.type == "tool.result" and e.call_id == approval.call_id)
            self.assertFalse(worker_result.ok)
            self.assertIn("取消", worker_result.output)
            finished = next(e for e in events if e.type == "agent.finished")
            self.assertEqual(finished.state, "cancelled")
            self.assertEqual(next(e for e in events
                                  if e.type == "turn.finished").finish_reason, "abort")
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertEqual(loaded.approvals[0]["decision"], "cancelled")
            self.assertEqual(loaded.status, "interrupted")

    def test_worker_timeout_while_waiting_approval_cascades(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view()
            calls = []
            executor = _make_executor(view, decision="allow", calls=calls)

            def _wait_until_deadline(ticket, should_stop=None):
                import time as _time

                until = _time.monotonic() + 1.0
                while _time.monotonic() < until:
                    if callable(should_stop) and should_stop():
                        return "aborted"
                    _time.sleep(0.005)
                return "timeout"

            executor._waiter = _wait_until_deadline
            events, _executor, _session = run(
                FakeTransport([
                    _end(calls=[_spawn("超时测试", ["read_file"])]),
                    _end(calls=[call("w1", "read_file", '{"path":"a.md"}')]),
                    _end(text="主代理收到 worker 超时后继续"),
                ]),
                executor=executor, session=FakeSession(), view=view, tools=_tools(),
                limits={"orchestration_root": tmp, "worker_timeout_s": 0.02})
            self.assertEqual(calls, [])
            finished = next(e for e in events if e.type == "agent.finished")
            self.assertEqual(finished.state, "failed")
            self.assertIn("超时", finished.error)
            self.assertEqual(events[-1].finish_reason, "stop")
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertEqual(loaded.approvals[0]["decision"], "cancelled")

    def test_over_quota_worker_call_requires_forced_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view(tool_limits={"read_file": 0, "web_search": 12, "write_file": 12})
            requests, calls = [], []
            requester = lambda conv, name, args, level, role, workspace, **kw: (  # noqa: E731
                requests.append(dict(kw)) or {"ticket": "tk-force", "expires_at": 4102444800})

            def _precheck(*args, **kwargs):
                return {"needs_confirm": False}

            executor = _make_executor(view, decision="allow", calls=calls,
                                      requester=requester, precheck=_precheck)
            events, _executor, _session = run(
                FakeTransport([
                    _end(calls=[_spawn()]),
                    _end(calls=[call("w1", "read_file", '{"path":"a.md"}')]),
                    _end(text="worker 已读取"),
                    _end(text="主代理最终"),
                ]),
                executor=executor, session=FakeSession(), view=view, tools=_tools(),
                limits={"orchestration_root": tmp})
            approval = next(e for e in events if e.type == "tool.approval")
            self.assertTrue(requests and requests[0].get("force"))
            self.assertIn("上限 0", approval.reason)
            self.assertEqual(approval.ticket, "tk-force")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["ticket"], "tk-force")
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertEqual(loaded.approvals[0]["decision"], "approved")

    def test_root_approval_is_attributed_to_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view()
            calls = []
            executor = _make_executor(view, decision="allow", calls=calls)
            events, _executor, _session = run(
                FakeTransport([
                    _end(calls=[call("r1", "read_file", '{"path":"a.md"}')]),
                    _end(text="直接回答"),
                ]),
                executor=executor, session=FakeSession(), view=view, tools=_tools(),
                limits={"orchestration_root": tmp})
            approval = next(e for e in events if e.type == "tool.approval")
            self.assertEqual(approval.agent_id, "root")
            self.assertEqual(approval.call_id, "r1")
            self.assertEqual(len(calls), 1)
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertEqual(loaded.approvals[0]["agent"], "root")
            self.assertEqual(loaded.approvals[0]["decision"], "approved")


if __name__ == "__main__":
    unittest.main()
