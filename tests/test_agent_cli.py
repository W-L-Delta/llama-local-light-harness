# -*- coding: utf-8 -*-
"""C 迁移阶段 1：`panel/cli.py` 无头入口的测试。

策略：把 transport / executor / view 全部注入，用假上游跑通 CLI 的装配与渲染，
不碰真模型、不碰会话文件。真子进程 E2E（起假 llama-server）留给阶段 2 的契约测试。

断言重点：
- 默认流式、`--quiet` 只给最终回答、`--json` 是合法 NDJSON；
- 退出码 0/2/130 的三种情形；
- 思考增量默认不打印；
- 权限上限默认 read（`--allow-*` 才放开），且 CLI 没有 level/workspace 开关。
"""

import io
import contextlib
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import cli  # noqa: E402
from agent import events as E  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.transport import StreamAborted, StreamEnd, TransportError  # noqa: E402
from agent.view import SessionView  # noqa: E402


def make_view(**over):
    base = dict(
        conv="c1", perm="read", effective_perm="read", workspace="D:/ws", workspace_note="",
        role="base", alias="qwen", max_tokens=1024,
        tool_names=("read_file",), all_tools=("read_file", "write_file"), trust_level="standard",
    )
    base.update(over)
    return SessionView(**base)


class FakeTransport:
    def __init__(self, items):
        self.items = items
        self.payloads = []

    def stream(self, payload, signal=None):
        self.payloads.append(payload)
        for item in self.items:
            if isinstance(item, BaseException):
                raise item
            yield item


class FakeExecutor:
    def __init__(self, outcomes=()):
        self.outcomes = list(outcomes)
        self.calls = []

    def run(self, name, args, signal=None):
        self.calls.append((name, dict(args)))
        return self.outcomes.pop(0) if self.outcomes else ToolOutcome(ok=True, output="ok")


class FakeSession:
    def __init__(self):
        self.messages = []

    def append(self, message):
        self.messages.append(message)


def run_cli(argv, transport=None, executor=None, view=None, session=None, **kwargs):
    # 默认不触发权限提醒的实际落库（需要测提醒时显式传 perm_note）
    kwargs.setdefault("perm_note", "")
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(
            argv,
            transport=transport or FakeTransport([]),
            executor=executor or FakeExecutor(),
            view_resolver=lambda _conv: view or make_view(),
            session=session or FakeSession(),
            **kwargs,
        )
    return code, out.getvalue(), err.getvalue()


def quiet(*extra):
    return cli.EXIT_OK


class RenderCase(unittest.TestCase):
    def test_streams_content_by_default(self):
        t = FakeTransport([E.MessageDelta("content", "你"), E.MessageDelta("content", "好"),
                           StreamEnd(finish_reason="stop",
                                     usage={"prompt_tokens": 3, "completion_tokens": 2})])
        code, out, err = run_cli(["--prompt", "hi"], transport=t)
        self.assertEqual(code, 0)
        self.assertEqual(out, "你好\n")
        self.assertIn("生成 2 token", err)

    def test_quiet_prints_only_final_answer(self):
        t = FakeTransport([E.MessageDelta("content", "你"), E.MessageDelta("content", "好"),
                           StreamEnd(finish_reason="stop")])
        code, out, _ = run_cli(["--prompt", "hi", "--quiet"], transport=t)
        self.assertEqual(code, 0)
        self.assertEqual(out, "你好\n")

    def test_json_mode_is_valid_ndjson(self):
        t = FakeTransport([E.MessageDelta("content", "x"), StreamEnd(finish_reason="stop")])
        code, out, _ = run_cli(["--prompt", "hi", "--json"], transport=t)
        self.assertEqual(code, 0)
        lines = [json.loads(line) for line in out.strip().splitlines()]
        self.assertEqual([x["type"] for x in lines], ["turn.started", "message.delta", "turn.finished"])
        self.assertEqual(lines[-1]["finish_reason"], "stop")

    def test_reasoning_hidden_unless_asked(self):
        t = FakeTransport([E.MessageDelta("reasoning", "想"), E.MessageDelta("content", "答"),
                           StreamEnd(finish_reason="stop")])
        _, out, err = run_cli(["--prompt", "hi"], transport=t)
        self.assertEqual(out, "答\n")
        self.assertNotIn("想", err)

        t2 = FakeTransport([E.MessageDelta("reasoning", "想"), E.MessageDelta("content", "答"),
                            StreamEnd(finish_reason="stop")])
        _, out2, err2 = run_cli(["--prompt", "hi", "--show-reasoning"], transport=t2)
        self.assertEqual(out2, "答\n")
        self.assertIn("想", err2)


class ContextCase(unittest.TestCase):
    def test_history_is_sent_with_the_new_prompt(self):
        transport = FakeTransport([E.MessageDelta("content", "好"), StreamEnd(finish_reason="stop")])
        code, _, _ = run_cli(
            ["--prompt", "新问题", "--quiet"], transport=transport,
            history=[{"role": "user", "content": "旧问题"},
                     {"role": "assistant", "content": "旧回答"}],
            summary="", summary_up_to=0, perm_note="",
        )
        self.assertEqual(code, 0)
        messages = transport.payloads[0]["messages"]
        self.assertEqual([m["content"] for m in messages], ["旧问题", "旧回答", "新问题"])
        self.assertEqual(messages[0]["role"], "user")

    def test_max_rounds_is_bounded(self):
        code, _, err = run_cli(["--prompt", "hi", "--max-rounds", "1000"])
        self.assertEqual(code, 2)
        self.assertIn("max-rounds", err)


class ExitCodeCase(unittest.TestCase):
    def test_abort_is_130(self):
        t = FakeTransport([E.MessageDelta("content", "半"), StreamAborted("操作者中断", 0)])
        code, out, _ = run_cli(["--prompt", "hi"], transport=t)
        self.assertEqual(code, cli.EXIT_ABORT)
        self.assertEqual(out, "半\n")

    def test_failure_is_2(self):
        t = FakeTransport([TransportError("context is full", 500)])
        code, _, err = run_cli(["--prompt", "hi"], transport=t)
        self.assertEqual(code, cli.EXIT_FAIL)
        self.assertNotIn("Traceback", err)

    def test_unresolvable_session_is_2(self):
        out, err = io.StringIO(), io.StringIO()

        def boom(_conv):
            raise RuntimeError("会话不存在：c9")

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--prompt", "hi"], transport=FakeTransport([]),
                            executor=FakeExecutor(), view_resolver=boom)
        self.assertEqual(code, cli.EXIT_FAIL)
        self.assertIn("无法确定会话权限", err.getvalue())

    def test_help_exits_zero(self):
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stdout(io.StringIO()):
            cli.main(["--help"], transport=FakeTransport([]), executor=FakeExecutor(),
                     view_resolver=lambda _c: make_view())
        self.assertEqual(ctx.exception.code, 0)


class AuthorityCase(unittest.TestCase):
    def test_cli_has_no_level_or_workspace_switches(self):
        parser = cli.build_parser()
        options = {opt for action in parser._actions for opt in action.option_strings}
        for forbidden in ("--level", "--workspace", "--role", "--perm"):
            self.assertNotIn(forbidden, options)

    def test_executor_defaults_to_read_in_headless(self):
        view = make_view(effective_perm="full")
        executor = cli._executor(view, False, False)
        self.assertEqual(executor.level, "read")
        self.assertTrue(executor.headless)

    def test_allow_write_raises_cap(self):
        executor = cli._executor(make_view(effective_perm="full"), True, False)
        self.assertEqual(executor.level, "write")

    def test_allow_full_raises_cap(self):
        executor = cli._executor(make_view(effective_perm="full"), False, True)
        self.assertEqual(executor.level, "full")


class SessionSinkCase(unittest.TestCase):
    """`--save` 才写会话文件；默认只攒在内存里。

    这里**不注入** session：要测的正是 CLI 自己怎么挑落库方式。
    """

    def _run(self, argv, transport):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv, transport=transport, executor=FakeExecutor(),
                            view_resolver=lambda _conv: make_view())
        return code, out.getvalue(), err.getvalue()

    def test_default_is_memory_only(self):
        calls = []
        with mock.patch("agent.sessions.append", side_effect=lambda *a, **k: calls.append(a)):
            code, _, _ = self._run(["--prompt", "hi"], FakeTransport([
                E.MessageDelta("content", "x"), StreamEnd(finish_reason="stop")]))
        self.assertEqual(code, 0)
        self.assertEqual(calls, [], "没加 --save 不该碰会话文件")

    def test_save_writes_each_message(self):
        calls = []
        with mock.patch("agent.sessions.append",
                        side_effect=lambda conv, msg: calls.append((conv, msg["role"])) or {"ok": True}):
            code, _, _ = self._run(["--prompt", "hi", "--save"], FakeTransport([
                E.MessageDelta("content", "x"), StreamEnd(finish_reason="stop")]))
        self.assertEqual(code, 0)
        self.assertEqual(calls, [("c1", "user"), ("c1", "assistant")],
                         "提问和本轮回答都要落库")

    def test_save_reports_write_failure(self):
        from agent import sessions

        with mock.patch("agent.sessions.append", side_effect=sessions.SessionWriteError("冲突")):
            with self.assertRaises(sessions.SessionWriteError):
                self._run(["--prompt", "hi", "--save"], FakeTransport([
                    E.MessageDelta("content", "x"), StreamEnd(finish_reason="stop")]))


class HelperCase(unittest.TestCase):
    def test_path_sep(self):
        self.assertEqual(cli._path_sep("D:/ws"), "\\")
        self.assertEqual(cli._path_sep("D:\\ws"), "\\")
        self.assertEqual(cli._path_sep("/home/me"), "/")

    def test_listing_dirs_first_and_separator(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "b.txt").write_text("x", encoding="utf-8")
            Path(tmp, "a_dir").mkdir()
            from agent.prompt import PromptInput

            text = cli._listing(PromptInput(workspace_folder=tmp, include_listing=True))
            self.assertTrue(text.startswith("a_dir"))
            self.assertIn("b.txt", text)
            self.assertEqual(text.splitlines()[-1], "b.txt")

    def test_listing_skipped_when_disabled(self):
        from agent.prompt import PromptInput

        self.assertEqual(cli._listing(PromptInput(workspace_folder="D:/ws")), "")

    def test_thinking_kwargs(self):
        self.assertIsNone(cli._kwargs_from_card({"thinking": "auto", "thinking_kwarg": "enable_thinking"}))
        self.assertIsNone(cli._kwargs_from_card({"thinking": "high", "thinking_kwarg": ""}))
        self.assertEqual(
            cli._kwargs_from_card({"thinking": "high", "thinking_kwarg": "reasoning_effort"}),
            {"reasoning_effort": "high"})
        self.assertEqual(
            cli._kwargs_from_card({"thinking": "off", "thinking_kwarg": "enable_thinking"}),
            {"enable_thinking": False})
        self.assertEqual(
            cli._kwargs_from_card({"thinking": "on", "thinking_kwarg": "thinking"}),
            {"thinking": True})
        self.assertEqual(
            cli._kwargs_from_card({"thinking": "off", "thinking_kwarg": "thinking"}),
            {"thinking": False})
        self.assertIsNone(
            cli._kwargs_from_card({"thinking": "off", "thinking_kwarg": "reasoning_effort"}))


if __name__ == "__main__":
    unittest.main()
