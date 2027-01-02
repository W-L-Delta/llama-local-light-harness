# -*- coding: utf-8 -*-
"""LoRA 接线集成测试：回合前缩放同步（API/CLI）与 /api/apply 保存冲突门。

* API：失败 → 400、不发任何上游请求、不触发自动摘要；成功但实例未加载 →
  提示写面板日志、回合继续；
* CLI：同一 helper（runtime.sync_lora_for_turn），失败退出且不打上游；
* /api/apply：结构化 LoRA 与 extra_args 的 --lora* 同时存在 → 409 且不写配置；
  只有旧式 extra_args 或只有结构化 LoRA → 正常保存，不自动改写文本。
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

import cli  # noqa: E402
import config  # noqa: E402
import ops  # noqa: E402
from agent import runtime  # noqa: E402
from agent.prompt import PromptInput  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from agent.view import SessionView  # noqa: E402
from api import agent as api_agent  # noqa: E402
from core import lora_runtime, lora_store  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    FakeExecutor, FakeSession, FakeTransport,
)

VIEW = SessionView(
    conv="c1", perm="read", effective_perm="read", workspace="D:/ws", workspace_note="",
    role="base", alias="qwen", max_tokens=1024,
    tool_names=("read",), all_tools=("read", "write"),
    tool_levels={"read": "read", "write": "write"},
)


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = 200
        self.frames = []

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status
        return None

    def _error(self, message, status=400):
        return self._json({"error": message}, status)

    def _stream_start(self):
        return True

    def _stream_write(self, text):
        self.frames.append(text)
        return True

    def _stream_end(self):
        return None


class _ApplyHandler(ops.OpsMixin):
    def __init__(self):
        self.sent = None

    def _error(self, msg, code=400):
        self.sent = ("error", msg, code)
        return self.sent

    def _json(self, body, code=200):
        self.sent = ("json", body, code)
        return self.sent


class TempCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.conf = self.root / "llama.conf.ini"
        self.conf.write_text("[model]\nmodel = models/qwen3.gguf\n\n[gpu]\nctx_size = 8192\n",
                             encoding="utf-8")
        patcher = mock.patch.object(config, "CONF", self.conf)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env = mock.patch.dict(os.environ, {"LLAMA_PANEL_DATA": str(self.root / "data")})
        self.env.start()
        self.addCleanup(self.env.stop)

    def patch_lora_sync(self, fn):
        patcher = mock.patch.object(lora_runtime, "sync_for_turn", fn)
        patcher.start()
        self.addCleanup(patcher.stop)


class ApiTurnSyncTest(TempCase):
    def patch_api(self, transport, order):
        def summarize(view, history):
            order.append("summarize")
            return ("", 0)

        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": VIEW),
            mock.patch.object(api_agent.runtime, "_settings_and_prompt",
                              lambda view: ({}, "你是助手。")),
            mock.patch.object(api_agent.runtime, "tools_schema",
                              lambda v, lang="zh", level="": None),
            mock.patch.object(api_agent.runtime, "permission_note_for", lambda v, **kw: ""),
            mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: transport),
            mock.patch.object(api_agent.runtime, "make_executor", lambda *a, **k: object()),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
            mock.patch.object(api_agent, "_maybe_summarize", summarize),
            mock.patch("agent.sessions.load_messages", lambda conv: []),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_sync_failure_rejects_turn_before_upstream_or_summary(self):
        order = []

        def fail(view):
            order.append("sync")
            raise lora_runtime.LoraSyncError(
                "运行时 LoRA 缩放同步失败（POST http://127.0.0.1:8080/lora-adapters）：boom")

        self.patch_lora_sync(fail)
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        self.patch_api(transport, order)
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "hi", "conv": "c1"}, None)
        self.assertEqual(h.status, 400)
        self.assertIn("运行时 LoRA 缩放同步失败", h.payload["error"])
        self.assertEqual(transport.payloads, [])
        self.assertEqual(order, ["sync"])

    def test_unloaded_notice_is_logged_and_turn_continues(self):
        logs = []
        order = []

        def unloaded(view):
            order.append("sync")
            return {"attempted": True, "messages": ["有 1 个已启用 LoRA 尚未加载到运行实例：adapter"]}

        self.patch_lora_sync(unloaded)
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        self.patch_api(transport, order)
        with mock.patch("core.panelpaths.log", logs.append):
            h = FakeHandler()
            api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "hi", "conv": "c1"}, None)
        self.assertEqual(h.status, 200, h.payload)
        self.assertTrue(h.payload["ok"])
        self.assertEqual(len(transport.payloads), 1)
        self.assertEqual(order, ["sync", "summarize"])
        self.assertTrue(any("尚未加载到运行实例" in line for line in logs), logs)


class CliTurnSyncTest(TempCase):
    def run_cli(self, transport):
        patches = [
            mock.patch.object(cli, "_prompt_input",
                              lambda view: PromptInput(model_prompt="你是助手。")),
            mock.patch.object(cli, "_thinking_kwargs", lambda view: None),
            mock.patch.object(cli, "_tool_schema", lambda view, level="": None),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--prompt", "hi", "--quiet"], transport=transport,
                            executor=FakeExecutor([]), view_resolver=lambda _c: VIEW,
                            session=FakeSession(), perm_note="")
        return code, out.getvalue(), err.getvalue()

    def test_cli_sync_failure_is_visible_and_no_upstream(self):
        def fail(view):
            raise lora_runtime.LoraSyncError("运行时 LoRA 缩放同步失败：接口报错")

        self.patch_lora_sync(fail)
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        code, _, err = self.run_cli(transport)
        self.assertEqual(code, cli.EXIT_FAIL)
        self.assertIn("无法同步 LoRA 缩放", err)
        self.assertIn("运行时 LoRA 缩放同步失败", err)
        self.assertEqual(transport.payloads, [])

    def test_cli_unloaded_notice_goes_to_stderr_and_turn_runs(self):
        def unloaded(view):
            return {"attempted": True, "messages": ["有 1 个已启用 LoRA 尚未加载到运行实例：adapter"]}

        self.patch_lora_sync(unloaded)
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        code, _, err = self.run_cli(transport)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("尚未加载到运行实例", err)
        self.assertEqual(len(transport.payloads), 1)


class ApplyConflictTest(TempCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(lora_store.set_data_dir, None)
        lora_store.set_data_dir(self.root / "data")
        self.adapter = self.root / "adapter.gguf"
        self.adapter.write_bytes(b"lora-integration-bytes")
        result = lora_store.import_paths([str(self.adapter)])[0]
        self.assertTrue(result["ok"], result)
        self.lid = result["id"]
        self.model = self.root / "m.gguf"
        self.model.write_bytes(b"model-bytes")
        self.updates = []
        self.info = {"path": str(self.model), "vision_ok": True, "extra_args": ""}
        self.values = {"models": {"active": "base"}, "gpu": {}, "server": {}}
        self.h = _ApplyHandler()
        patches = [
            mock.patch.object(ops, "parse_conf", lambda *a, **k: self.values),
            mock.patch.object(ops, "all_roles",
                              lambda v: {"base": {"label": "Base", "switch": "base",
                                                  "file_key": "model", "alias_key": "alias"}}),
            mock.patch.object(ops, "build_models", lambda v: {"base": self.info}),
            mock.patch.object(ops, "save_vision", lambda *a, **k: None),
            mock.patch.object(ops, "backup_conf", lambda: None),
            mock.patch.object(ops, "update_conf", lambda upd: self.updates.append(upd)),
            mock.patch.object(ops, "pool_cfg", lambda v: {"enabled": False}),
            mock.patch.object(ops.JOB, "snapshot", lambda: {"running": False}),
            mock.patch.object(ops.JOB, "start", lambda *a, **k: True),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def payload(self, **extra):
        payload = {"model": "base", "ngl": 10, "ctx": 4096, "threads": 8, "parallel": 1,
                   "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False}
        payload.update(extra)
        return payload

    def test_structured_lora_plus_extra_args_is_rejected_without_writing(self):
        result = self.h._apply(self.payload(
            lora_enabled=self.lid, extra_args="--lora-scaled " + str(self.adapter) + ":1.0"))
        self.assertEqual(result[0], "error", result)
        self.assertEqual(result[2], 409)
        self.assertIn("冲突", result[1])
        self.assertEqual(self.updates, [])

    def test_existing_structured_lora_blocks_saving_new_extra_args(self):
        self.values["gpu"] = {"lora_enabled": self.lid}
        result = self.h._apply(self.payload(extra_args="--lora " + str(self.adapter)))
        self.assertEqual(result[0], "error", result)
        self.assertEqual(result[2], 409)
        self.assertEqual(self.updates, [])

    def test_minimal_payload_keeps_conflict_guard_on_existing_extra_args(self):
        self.values["gpu"] = {"lora_enabled": self.lid,
                              "extra_args": "--lora " + str(self.adapter)}
        self.info["extra_args"] = "--lora " + str(self.adapter)
        result = self.h._apply(self.payload(ngl=12))
        self.assertEqual(result[0], "error", result)
        self.assertEqual(result[2], 409)
        self.assertEqual(self.updates, [])

    def test_legacy_extra_args_only_still_saves_unchanged_text(self):
        text = "--lora-scaled " + str(self.adapter) + ":0.5"
        result = self.h._apply(self.payload(extra_args=text))
        self.assertEqual(result[0], "json", result)
        self.assertEqual(len(self.updates), 1)
        written = self.updates[0]["gpu"]
        self.assertEqual(written["extra_args"], text)
        self.assertNotIn("lora_enabled", written)

    def test_structured_only_saves_selection(self):
        result = self.h._apply(self.payload(lora_enabled=self.lid, skills_enabled=""))
        self.assertEqual(result[0], "json", result)
        self.assertEqual(len(self.updates), 1)
        written = self.updates[0]["gpu"]
        self.assertEqual(written["lora_enabled"], self.lid)
        self.assertEqual(written["skills_enabled"], "")


if __name__ == "__main__":
    unittest.main()
