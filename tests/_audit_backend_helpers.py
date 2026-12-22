# -*- coding: utf-8 -*-
"""`test_audit_backend_2026_12_23.py` 的共享夹具（非测试模块，名字不以 test 开头）。

全部用临时会话库 + 假 handler / 假 transport / 假 executor，不碰真实 panel/data、
不绑定 live 端口；需要真实写入的用例走真实 `panelsess` 临时目录与 `_SessionSink`。
"""
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import events as E  # noqa: E402
from agent import runs as agent_runs  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.prompt import PromptInput  # noqa: E402
from agent.transport import StreamAborted, StreamEnd  # noqa: E402
from agent.view import SessionView  # noqa: E402
from api import agent as api_agent  # noqa: E402
from core import panelsess  # noqa: E402

VIEW = SessionView(
    conv="c1", perm="read", effective_perm="read", workspace="D:/ws", workspace_note="",
    role="base", alias="qwen", max_tokens=1024,
    tool_names=("read_file",), all_tools=("read_file", "write_file"),
    tool_levels={"read_file": "read", "write_file": "write"},
)


class FakeHandler:
    """假 HTTP handler：记录 JSON 响应与 SSE 帧；`_stream_ok=False` 模拟 503。"""

    def __init__(self, stream_ok=True):
        self.payload = None
        self.status = 200
        self.frames = []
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

    def types(self):
        out = []
        for frame in self.frames:
            head, _, data = frame.partition("\ndata: ")
            out.append(head.replace("event: ", "").strip())
        return out


class FakeTransport:
    """按轮给脚本；异常实例就地抛出。"""

    def __init__(self, scripts=None):
        self.scripts = list(scripts or [])
        self.payloads = []

    def stream(self, payload, signal=None):
        self.payloads.append(payload)
        for item in (self.scripts.pop(0) if self.scripts else []):
            if isinstance(item, BaseException):
                raise item
            yield item


class BlockingTransport:
    """先吐半截正文，然后等取消信号；用于验证 /run 可被 /api/agent/cancel 停下。"""

    def __init__(self):
        self.started = threading.Event()
        self.payloads = []

    def stream(self, payload, signal=None):
        self.payloads.append(payload)
        yield E.MessageDelta("content", "半截")
        self.started.set()
        deadline = time.time() + 10
        while not (signal is not None and getattr(signal, "aborted", False)):
            if time.time() > deadline:
                break
            time.sleep(0.01)
        raise StreamAborted("操作者停止", 0)


class FakeExecutor:
    """按队列返回 ToolOutcome；列表里放异常就抛出。"""

    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [ToolOutcome(True, "ok")])
        self.calls = []

    def run(self, name, args, signal=None, force_confirm=""):
        self.calls.append((name, dict(args)))
        out = self.outcomes.pop(0) if self.outcomes else ToolOutcome(True, "ok")
        if isinstance(out, BaseException):
            raise out
        return out


class Completer:
    """给 `post_3_agent_summarize` 的 `make_transport` 打桩：只实现 complete()。"""

    def __init__(self, text="新摘要"):
        self.text = text
        self.payloads = []

    def complete(self, payload):
        self.payloads.append(payload)
        return self.text


def call(call_id="c1", name="read_file", args='{"path":"a.md"}'):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": args}}


def answer(text):
    return [E.MessageDelta("content", text), StreamEnd(finish_reason="stop")]


def seed_store(messages, conv_id="c1", updated_at=1):
    """把真实 panelsess 临时库塞成「一个工作区、一个会话」；返回 payload。"""
    payload = {
        "v": 1, "settings": {}, "activeWs": "w1", "activeConv": conv_id,
        "updatedAt": updated_at,
        "workspaces": [{
            "id": "w1", "name": "测试", "folder": "D:/ws", "includeListing": False,
            "convs": [{"id": conv_id, "title": "新会话", "perm": "read", "model": "qwen",
                       "messages": [dict(m) for m in messages]}],
        }],
    }
    panelsess.save_sessions(payload)
    return payload


class AuditStoreCase(unittest.TestCase):
    """真实 `panelsess` 临时目录 + 干净回合登记表（每个用例互不影响）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-be-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._old_paths = (
            panelsess.SESS_FILE, panelsess.MSG_DIR,
            panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR,
        )
        panelsess.SESS_FILE = self.tmp / "chat-sessions.json"
        panelsess.MSG_DIR = self.tmp / "session-messages"
        panelsess.SESS_BACKUP_DIR = self.tmp / "backups"
        panelsess.DELETED_DIR = panelsess.SESS_BACKUP_DIR / "deleted"
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""
        agent_runs.HUB.reset()
        self.addCleanup(self._restore)

    def _restore(self):
        (panelsess.SESS_FILE, panelsess.MSG_DIR,
         panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR) = self._old_paths
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""
        agent_runs.HUB.reset()

    def messages(self, conv_id="c1"):
        from agent import sessions

        return sessions.load_messages(conv_id)


def patch_agent_runtime(case, *, transport=None, executor=None, view=VIEW):
    """把 api.agent 依赖的 runtime 装配打桩，只留真实会话写入与回合登记表。"""
    slots = {
        "transport": transport if transport is not None else FakeTransport([]),
        "executor": executor if executor is not None else object(),
    }
    patches = [
        mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": view),
        mock.patch.object(api_agent.runtime, "prompt_input_for",
                          lambda v: PromptInput(model_prompt="你是助手。")),
        mock.patch.object(api_agent.runtime, "tools_schema",
                          lambda v, lang="zh", level="": None),
        mock.patch.object(api_agent.runtime, "permission_note_for", lambda v, **kw: ""),
        mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
        mock.patch.object(api_agent.runtime, "make_transport",
                          lambda *a, **k: slots["transport"]),
        mock.patch.object(api_agent.runtime, "make_executor",
                          lambda *a, **k: slots["executor"]),
        mock.patch.object(api_agent.runtime, "server_base_for", lambda v: "http://127.0.0.1:1"),
        mock.patch.object(api_agent, "_maybe_summarize", lambda view, history: ("", 0)),
    ]
    for patch in patches:
        patch.start()
        case.addCleanup(patch.stop)
    return slots
