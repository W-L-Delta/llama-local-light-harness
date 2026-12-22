# -*- coding: utf-8 -*-
"""`agent.loop` 回合编排测试的共享假件（非测试模块：名字不以 test 开头）。

全部用假 transport / 假 executor / 假 session，不碰网络与文件系统。
`run()` 每个场景最后都跑一次 `events.validate()`——"事件顺序对不对"由协议本身断言。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import events as E  # noqa: E402
from agent import loop as lp  # noqa: E402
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
