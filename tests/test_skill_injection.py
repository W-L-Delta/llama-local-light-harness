# -*- coding: utf-8 -*-
"""技能 system 注入：prompt.assemble 顺序、sysOverride、固定顺序、无段、缺失失败、回合边界。

覆盖服务端 agent 回合（runtime → api.agent → loop）与纯函数 prompt 两层；
使用临时数据根/临时配置与假 transport/executor，不联网、不写仓库数据。
"""
import sys
import tempfile
import unittest
import contextlib
import io
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

import config  # noqa: E402
import cli  # noqa: E402
from agent import prompt as prompt_mod  # noqa: E402
from agent import runtime  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.prompt import PromptInput  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from agent.view import SessionView  # noqa: E402
from api import agent as api_agent  # noqa: E402
from core import skill_store  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, FakeTransport, call, delta, run,
)

VIEW = SessionView(
    conv="c1", perm="read", effective_perm="read", workspace="D:/ws", workspace_note="",
    role="base", alias="qwen", max_tokens=1024,
    tool_names=("read",), all_tools=("read", "write"),
    tool_levels={"read": "read", "write": "write"},
)

BASE_CONF = """[model]
model = models/qwen3.gguf

[gpu]
ctx_size = 8192
"""


class TempSkillCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.skills_dir = self.root / "data" / "skills"
        self.builtin_dir = self.root / "builtins"
        self.builtin_dir.mkdir()
        self.uploads = self.root / "uploads"
        self.uploads.mkdir()
        self.conf = self.root / "llama.conf.ini"
        self.conf.write_text(BASE_CONF, encoding="utf-8")
        for patcher in (
            mock.patch.multiple(skill_store, SKILLS_DIR=self.skills_dir,
                                BUILTIN_DIR=self.builtin_dir),
            mock.patch.object(config, "CONF", self.conf),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_conf(self, skills: str = "") -> None:
        self.conf.write_text(
            BASE_CONF + (f"skills_enabled = {skills}\n" if skills else ""), encoding="utf-8")

    def add_skill(self, name: str, body: str) -> str:
        source = self.uploads / name
        source.write_text(body, encoding="utf-8")
        result = skill_store.import_paths([str(source)])[0]
        self.assertTrue(result["ok"], result)
        return result["id"]


class AssembleCase(unittest.TestCase):
    BLOCK = "【已启用技能】\n\n=== 技能：甲 ===\n甲正文"

    def test_order_is_system_skill_summary_perm_note(self):
        msgs = prompt_mod.assemble(
            system="基础", skill_block=self.BLOCK, summary="摘要", perm_note="权限提醒",
            history=[{"role": "user", "content": "q"}])
        self.assertEqual(len([m for m in msgs if m["role"] == "system"]), 1)
        self.assertEqual(msgs[0]["content"],
                         "基础\n\n" + self.BLOCK + "\n\n【较早对话的摘要】\n摘要\n\n权限提醒")

    def test_empty_skill_block_produces_no_segment_and_matches_golden_shape(self):
        without = prompt_mod.assemble(system="甲", summary="乙", perm_note="丙")
        with_empty = prompt_mod.assemble(system="甲", skill_block="", summary="乙", perm_note="丙")
        self.assertEqual(without, with_empty)
        self.assertEqual(without, [{"role": "system", "content": "甲\n\n【较早对话的摘要】\n乙\n\n丙"}])

    def test_skill_block_only_system_when_build_system_empty(self):
        msgs = prompt_mod.assemble(system="", skill_block=self.BLOCK)
        self.assertEqual(msgs, [{"role": "system", "content": self.BLOCK}])
        self.assertEqual(prompt_mod.assemble(system="", skill_block=""), [])

    def test_sys_override_replaces_only_build_system_segment(self):
        inp = PromptInput(model_prompt="原模型提示", sys_override=True,
                          sys_override_text="接管文本")
        built = prompt_mod.build_system(inp)
        self.assertEqual(built, "接管文本")
        self.assertNotIn(self.BLOCK, built)
        msgs = prompt_mod.assemble(system=built, skill_block=self.BLOCK,
                                   summary="摘要", perm_note="提醒")
        self.assertEqual(len([m for m in msgs if m["role"] == "system"]), 1)
        content = msgs[0]["content"]
        self.assertEqual(content,
                         "接管文本\n\n" + self.BLOCK + "\n\n【较早对话的摘要】\n摘要\n\n提醒")
        self.assertNotIn("原模型提示", content)
        self.assertIn("甲正文", content)

    def test_no_second_system_even_with_history_and_turn_msgs(self):
        msgs = prompt_mod.assemble(
            system="基础", skill_block=self.BLOCK, summary="摘要", perm_note="提醒",
            history=[{"role": "user", "content": "旧问题"},
                     {"role": "assistant", "content": "旧回答"}],
            turn_msgs=[{"role": "user", "content": "【系统提醒】临时"}])
        self.assertEqual([m["role"] for m in msgs].count("system"), 1)
        self.assertIn(self.BLOCK, msgs[0]["content"])
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "assistant", "user"])


class BuildBlockCase(TempSkillCase):
    def test_multi_skill_order_is_fixed_independent_of_config_order(self):
        first = self.add_skill("alpha.md", "---\nname: Alpha\ndescription: 仅展示-甲\n---\n甲正文")
        second = self.add_skill("beta.md", "---\nname: Beta\ndescription: 仅展示-乙\n---\n乙正文")
        block_ab = skill_store.build_skill_block([first, second])
        block_ba = skill_store.build_skill_block([second, first])
        self.assertEqual(block_ab, block_ba)
        self.assertLess(block_ab.index("=== 技能：Alpha ==="), block_ab.index("=== 技能：Beta ==="))
        self.assertEqual(block_ab.count("【已启用技能】"), 1)
        self.assertEqual(block_ab.count("=== 技能："), 2)
        for description in ("仅展示-甲", "仅展示-乙"):
            self.assertNotIn(description, block_ab)
        self.assertNotIn("name:", block_ab)
        self.assertNotIn("description:", block_ab)

    def test_no_enabled_returns_empty_string(self):
        self.add_skill("only.md", "正文")
        self.assertEqual(skill_store.build_skill_block([]), "")
        self.assertEqual(skill_store.build_skill_block({"skills_enabled": []}), "")
        self.write_conf("")
        self.assertEqual(runtime.skill_block_for(VIEW), "")

    def test_runtime_reads_card_selection_and_missing_file_fails_visible(self):
        ident = self.add_skill("vanish.md", "启用后文件缺失")
        self.write_conf(ident)
        self.assertIn("启用后文件缺失", runtime.skill_block_for(VIEW))
        (self.skills_dir / (ident + ".md")).unlink()
        with self.assertRaises(runtime.RuntimeError_) as ctx:
            runtime.skill_block_for(VIEW)
        self.assertIn("技能加载失败", str(ctx.exception))
        self.assertIn("缺失", str(ctx.exception))

    def test_runtime_unknown_reference_fails_visible(self):
        self.write_conf("a" * 64)
        with self.assertRaises(runtime.RuntimeError_) as ctx:
            runtime.skill_block_for(VIEW)
        self.assertIn("技能加载失败", str(ctx.exception))

    def test_selection_change_takes_effect_on_next_prepare(self):
        first = self.add_skill("first.md", "第一技能正文")
        second = self.add_skill("second.md", "第二技能正文")
        self.write_conf(first)
        before = runtime.skill_block_for(VIEW)
        self.assertIn("第一技能正文", before)
        self.assertNotIn("第二技能正文", before)
        self.write_conf(second)
        after = runtime.skill_block_for(VIEW)
        self.assertNotIn("第一技能正文", after)
        self.assertIn("第二技能正文", after)
        self.write_conf("")
        self.assertEqual(runtime.skill_block_for(VIEW), "")


class LoopCase(unittest.TestCase):
    BLOCK = "【已启用技能】\n\n以下技能由操作者在模型卡中显式启用，作为独立于模型卡提示词的附加指令：\n\n=== 技能：甲 ===\n甲正文"

    def test_two_rounds_share_same_single_system_with_skill_between_base_and_summary(self):
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()])],
            [delta("完成"), StreamEnd(finish_reason="stop")],
        ])
        executor = FakeExecutor([ToolOutcome(ok=True, output="ok")])
        events, _, _ = run(
            transport, executor=executor, tools=TOOLS,
            prompt_input=PromptInput(model_prompt="你是助手。"), skill_block=self.BLOCK,
            summary="摘要", perm_note="提醒")
        self.assertEqual(len(transport.payloads), 2)
        expected = ("你是助手。\n\n" + self.BLOCK +
                    "\n\n【较早对话的摘要】\n摘要\n\n提醒")
        for payload in transport.payloads:
            systems = [m for m in payload["messages"] if m["role"] == "system"]
            self.assertEqual(len(systems), 1)
            self.assertEqual(systems[0]["content"], expected)
            self.assertEqual(payload["tools"], TOOLS)
        self.assertEqual(transport.payloads[0]["messages"][0]["content"],
                         transport.payloads[1]["messages"][0]["content"])
        self.assertEqual(events[-1].finish_reason, "stop")

    def test_loop_without_skill_block_matches_empty_skill_block(self):
        def run_once(extra):
            transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
            run(transport, prompt_input=PromptInput(model_prompt="只有基础"),
                summary="摘要", perm_note="提醒", **extra)
            return transport.payloads[0]["messages"]

        self.assertEqual(run_once({}), run_once({"skill_block": ""}))
        self.assertNotIn("【已启用技能】", run_once({})[0]["content"])

    def test_loop_skill_block_does_not_change_tools_or_permission(self):
        def run_once(block):
            transport = FakeTransport([[delta("答"), StreamEnd(finish_reason="stop")]])
            events, executor, _ = run(
                transport, tools=TOOLS, prompt_input=PromptInput(model_prompt="基础"),
                skill_block=block)
            return transport.payloads[0], executor

        base_payload, _ = run_once("")
        skill_payload, executor = run_once(self.BLOCK)
        self.assertEqual(base_payload["tools"], skill_payload["tools"])
        self.assertEqual(base_payload.get("tool_choice"), skill_payload.get("tool_choice"))
        self.assertEqual([m for m in base_payload["messages"] if m["role"] != "system"],
                         [m for m in skill_payload["messages"] if m["role"] != "system"])
        self.assertIn(self.BLOCK, skill_payload["messages"][0]["content"])
        self.assertEqual(VIEW.effective_perm, "read")


class FakeHandler:
    def __init__(self, stream_ok=True):
        self.payload = None
        self.status = 200
        self.started = False
        self.ended = False
        self.frames = []
        self._stream_ok = stream_ok

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status
        return None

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


class ApiInjectionCase(TempSkillCase):
    def patch_api(self, transport, *, settings=None, schema=None):
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": VIEW),
            mock.patch.object(api_agent.runtime, "_settings_and_prompt",
                              lambda view: (dict(settings or {}), "你是助手。")),
            mock.patch.object(api_agent.runtime, "tools_schema",
                              lambda v, lang="zh", level="": schema),
            mock.patch.object(api_agent.runtime, "permission_note_for", lambda v, **kw: ""),
            mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: transport),
            mock.patch.object(api_agent.runtime, "make_executor", lambda *a, **k: object()),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
            mock.patch.object(api_agent, "_maybe_summarize", lambda view, history: ("", 0)),
            mock.patch("agent.sessions.load_messages", lambda conv: []),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_api_run_injects_skill_into_unique_system(self):
        ident = self.add_skill("chat.md", "---\nname: 对话技能\n---\n对话技能正文")
        self.write_conf(ident)
        schema = [{"type": "function", "function": {"name": "read"}}]
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        self.patch_api(transport, schema=schema)
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "hi", "conv": "c1"}, None)
        self.assertEqual(h.status, 200)
        self.assertTrue(h.payload["ok"])
        self.assertEqual(len(transport.payloads), 1)
        payload = transport.payloads[0]
        systems = [m for m in payload["messages"] if m["role"] == "system"]
        self.assertEqual(len(systems), 1)
        self.assertEqual(
            systems[0]["content"],
            "你是助手。\n\n" + skill_store.build_skill_block([ident]))
        self.assertIn("对话技能正文", systems[0]["content"])
        self.assertEqual(payload["tools"], schema)
        self.assertEqual(VIEW.effective_perm, "read")
        self.assertEqual(VIEW.tool_names, ("read",))

    def test_api_stream_without_tools_uses_same_skill_injection(self):
        ident = self.add_skill("plain.md", "---\nname: 普通对话技能\n---\n普通对话正文")
        self.write_conf(ident)
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        self.patch_api(transport, schema=None)
        h = FakeHandler()
        api_agent.post_1_agent_stream(h, "/api/agent/stream", {"prompt": "hi", "conv": "c1"}, None)
        self.assertTrue(h.started)
        self.assertTrue(h.ended)
        self.assertEqual(len(transport.payloads), 1)
        content = transport.payloads[0]["messages"][0]["content"]
        self.assertIn("普通对话正文", content)
        self.assertEqual(len([m for m in transport.payloads[0]["messages"]
                              if m["role"] == "system"]), 1)

    def test_api_sys_override_keeps_skill_independent(self):
        ident = self.add_skill("override.md", "覆盖接管也要注入的正文")
        self.write_conf(ident)
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        self.patch_api(transport, settings={"sysOverride": True, "sysOverrideText": "接管文本"})
        h = FakeHandler()
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "hi", "conv": "c1"}, None)
        self.assertEqual(h.status, 200)
        content = transport.payloads[0]["messages"][0]["content"]
        self.assertEqual(
            content,
            "接管文本\n\n" + skill_store.build_skill_block([ident]))
        self.assertNotIn("你是助手。", content)
        self.assertIn("覆盖接管也要注入的正文", content)

    def test_api_missing_skill_fails_turn_visibly_without_upstream_call(self):
        self.write_conf("a" * 64)
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        self.patch_api(transport)
        for name, call_fn in (
                ("run", lambda h: api_agent.post_0_agent_run(
                    h, "/api/agent/run", {"prompt": "hi", "conv": "c1"}, None)),
                ("stream", lambda h: api_agent.post_1_agent_stream(
                    h, "/api/agent/stream", {"prompt": "hi", "conv": "c1"}, None))):
            with self.subTest(endpoint=name):
                h = FakeHandler()
                call_fn(h)
                self.assertEqual(h.status, 400)
                self.assertIn("技能加载失败", h.payload["error"])
                self.assertFalse(h.started, "失败应在开流/请求之前")
        self.assertEqual(transport.payloads, [])

    def test_api_skills_do_not_change_tools_or_permission(self):
        ident = self.add_skill("unchanged.md", "只影响 system")
        schema = [{"type": "function", "function": {"name": "read"}}]

        def run_once(skills):
            self.write_conf(skills)
            transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
            self.patch_api(transport, schema=schema)
            h = FakeHandler()
            api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "hi", "conv": "c1"}, None)
            self.assertEqual(h.status, 200)
            return transport.payloads[0]

        plain = run_once("")
        with_skill = run_once(ident)
        self.assertEqual(plain["tools"], with_skill["tools"])
        self.assertEqual(plain.get("tool_choice"), with_skill.get("tool_choice"))
        self.assertEqual(plain["messages"][1:], with_skill["messages"][1:])
        self.assertEqual(
            with_skill["messages"][0]["content"],
            plain["messages"][0]["content"] + "\n\n" + skill_store.build_skill_block([ident]))
        self.assertEqual(VIEW.effective_perm, "read")
        self.assertEqual(VIEW.tool_names, ("read",))


class CliSkillCase(TempSkillCase):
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

    def test_cli_injects_skill_block_into_system(self):
        ident = self.add_skill("cli.md", "CLI 也要注入")
        self.write_conf(ident)
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        code, _, _ = self.run_cli(transport)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(len(transport.payloads), 1)
        self.assertIn(skill_store.build_skill_block([ident]),
                      transport.payloads[0]["messages"][0]["content"])

    def test_cli_missing_skill_fails_visible_before_request(self):
        self.write_conf("b" * 64)
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        code, _, err = self.run_cli(transport)
        self.assertEqual(code, cli.EXIT_FAIL)
        self.assertIn("无法加载技能", err)
        self.assertIn("技能加载失败", err)
        self.assertEqual(transport.payloads, [])


if __name__ == "__main__":
    unittest.main()
