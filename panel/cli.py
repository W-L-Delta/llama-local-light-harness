# -*- coding: utf-8 -*-
"""无头入口：`python -m panel.cli --prompt "..."`（C 迁移阶段 1 的 C-lite）。

设计文档 §6 阶段 1 的退出标准：**在无浏览器环境完成一次带工具的多轮对话，审计有记录**。
所以这个文件只做三件事：装配依赖、把事件渲染成终端输出、决定退出码。

安全默认值（设计文档 §5.5）：

- 工具上限默认只到 `read`；要写文件必须显式 `--allow-write` / `--allow-full`，
  而且**只降不升**（会话档位更低时以会话为准）；
- 需要人工审批的调用一律拒绝并写 `approval.log`，绝不自动同意；
- `level` / `workspace` / `role` 全部由 `agent.view` 从会话状态推导，命令行没有对应的开关。

用法：

    python -m panel.cli --prompt "读一下 README 并总结"          # 流式打印正文
    python -m panel.cli --prompt "..." --quiet                  # 只打印最终回答
    python -m panel.cli --prompt "..." --json                   # 逐行 NDJSON 事件
    python -m panel.cli --prompt "..." --conv c_01 --allow-write
    python -m panel.cli --prompt "..." --base http://127.0.0.1:8080

退出码：0 正常收尾（stop/length/tool_calls）、2 失败（error）、130 中断（abort）。
"""

from __future__ import annotations

import argparse
import os
import sys

# `python -m panel.cli` 时 sys.path[0] 是仓库根；把 panel/ 也放进去，
# 这样 `import ctl` / `from core import ...` 与 `from agent import ...` 两套口径都能用。
_PANEL_DIR = os.path.dirname(os.path.abspath(__file__))
if _PANEL_DIR not in sys.path:
    sys.path.insert(0, _PANEL_DIR)

from agent import runtime  # noqa: E402  (必须在 sys.path 调整之后)

EXIT_OK = 0
EXIT_FAIL = 2
EXIT_ABORT = 130


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m panel.cli",
        description="控制面 CLI（无头）。权限与工作区由服务端从会话推导，不接受命令行覆盖。",
    )
    parser.add_argument("--prompt", required=True, help="本轮提问消息")
    parser.add_argument("--conv", default="", help="会话 id（默认取索引里的 activeConv）")
    parser.add_argument("--base", default="", help="推理服务地址（默认按配置里的端口）")
    parser.add_argument("--timeout", type=float, default=300.0, help="整条流的读超时（秒）")
    parser.add_argument("--max-rounds", type=int, default=0,
                        help="覆盖工具回合上限（0=用配置里的值；1..999）")
    parser.add_argument("--allow-write", action="store_true", help="把工具上限放到 write（默认 read）")
    parser.add_argument("--allow-full", action="store_true", help="把工具上限放到 full（默认 read）")
    parser.add_argument("--quiet", action="store_true", help="只打印最终回答")
    parser.add_argument("--json", action="store_true", help="逐行输出协议事件（NDJSON）")
    parser.add_argument("--show-reasoning", action="store_true", help="把思考增量打到 stderr")
    parser.add_argument("--save", action="store_true",
                        help="把本轮的 assistant/tool 消息写回会话文件（默认只在内存里）")
    return parser


def main(argv: list[str] | None = None, *, transport=None, executor=None,
         view_resolver=None, session=None, history=None, summary=None,
         summary_up_to=None, perm_note=None) -> int:
    """CLI 主流程；可注入参数只为单测（默认走真实现）。"""
    args = build_parser().parse_args(argv)
    if args.max_rounds < 0 or args.max_rounds > 999:
        print("--max-rounds 必须在 0..999 之间（0=用配置）", file=sys.stderr)
        return EXIT_FAIL

    try:
        view = (view_resolver or _resolve_view)(args.conv)
    except Exception as exc:  # noqa: BLE001 - 配置/会话问题都要变成一句人话
        print(f"无法确定会话权限：{exc}", file=sys.stderr)
        return EXIT_FAIL

    try:
        skill_block = runtime.skill_block_for(view)
    except runtime.RuntimeError_ as exc:
        print(f"无法加载技能：{exc}", file=sys.stderr)
        return EXIT_FAIL

    try:
        for notice in runtime.sync_lora_for_turn(view):
            print("LoRA 缩放：" + notice, file=sys.stderr)
    except runtime.RuntimeError_ as exc:
        print(f"无法同步 LoRA 缩放：{exc}", file=sys.stderr)
        return EXIT_FAIL

    prompt_input = _prompt_input(view)
    executor = executor or _executor(view, args.allow_write, args.allow_full)
    tools = _tool_schema(view, getattr(executor, "cap", ""))
    chat_kwargs = _thinking_kwargs(view)

    transport = transport or _transport(args.base, args.timeout)
    turn_session = session if session is not None else _make_session(args, view.conv)

    limits = {"max_rounds": args.max_rounds} if args.max_rounds > 0 else None
    sink = _Sink(args)

    if history is None:
        try:
            from agent import sessions

            loaded = sessions.load_messages(view.conv)
            history = loaded
            meta = sessions.read_meta(view.conv)
            if summary is None:
                summary = str(meta.get("summary") or "")
            if summary_up_to is None:
                summary_up_to = int(meta.get("summary_up_to") or 0)
        except Exception:  # noqa: BLE001 - 读不到历史就按空历史跑，不让 CLI 崩
            history = []
    if summary is None:
        summary = ""
    if summary_up_to is None:
        summary_up_to = 0
    if perm_note is None:
        change_note = runtime.permission_note_for(
            view, perm=getattr(executor, "cap", ""),
            tools=runtime.schema_tool_names(tools),
            persist=bool(getattr(args, "save", False)))
        perm_note = runtime.tools_notice_for(view, change_note)
        perm_note = runtime.model_tools_notice(perm_note)

    user_message = {"role": "user", "content": args.prompt}
    if turn_session is not None:
        turn_session.append(user_message)

    from agent.loop import run_turn

    final = None
    try:
        for event in run_turn(
            view=view,
            user_message=user_message,
            prompt_input=prompt_input,
            summary=summary,
            summary_up_to=max(0, int(summary_up_to or 0)),
            perm_note=str(perm_note or ""),
            history=history or [],
            tools=tools,
            chat_template_kwargs=chat_kwargs,
            transport=transport,
            executor=executor,
            session=turn_session,
            limits=limits,
            signal=sink.signal,
            image_resolver=runtime.image_resolver,
            skill_block=skill_block,
        ):
            sink.on_event(event)
            if event.type == "turn.finished":
                final = event
    except KeyboardInterrupt:
        sink.signal.abort("操作者中断")
        print("\n已中断", file=sys.stderr)
        return EXIT_ABORT

    if final is None:
        print("没有收到收尾事件", file=sys.stderr)
        return EXIT_FAIL
    sink.finish(final)
    return _exit_code(final.finish_reason)


# ---------------------------------------------------------------- 依赖装配
# ---------------------------------------------------------------- 依赖装配
# 真正的装配逻辑在 agent/runtime.py —— HTTP API 也要用同一套，两边各抄一份迟早漂移。
# 这里只留薄别名：cli 的测试是按这些私有名字写的，它们本就该指向同一份实现。

_resolve_view = runtime.resolve_view
_prompt_input = runtime.prompt_input_for
_executor = runtime.make_executor
_kwargs_from_card = runtime.kwargs_from_card


def _transport(base: str, timeout: float):
    return runtime.make_transport(base, timeout)


def _tool_schema(view, level: str = ""):
    schema = runtime.tools_schema(view, level=level, interactive=False)
    return schema


def _thinking_kwargs(view):
    return runtime.thinking_kwargs(view)


# ---------------------------------------------------------------- 输出


class _Sink:
    """把事件渲染成终端输出；默认流式打印正文，`--json` 走 NDJSON。"""

    def __init__(self, args) -> None:
        from agent.cancel import CancelSignal

        self.args = args
        self.signal = CancelSignal()
        self._wrote = False
        self._install_interrupt()

    def _install_interrupt(self) -> None:
        import signal as sigmod

        def handler(_signum, _frame):
            self.signal.abort("操作者中断")

        try:
            sigmod.signal(sigmod.SIGINT, handler)
        except (ValueError, OSError):  # 非主线程 / 平台不支持
            pass

    def on_event(self, event) -> None:
        from agent.events import dumps

        if self.args.json:
            print(dumps(event), flush=True)
            return
        if event.type != "message.delta":
            return
        if event.channel == "reasoning":
            if self.args.show_reasoning:
                sys.stderr.write(event.text)
                sys.stderr.flush()
            return
        if self.args.quiet:
            return
        sys.stdout.write(event.text)
        sys.stdout.flush()
        self._wrote = True

    def finish(self, event) -> None:
        if self.args.json:
            return
        if not self.args.quiet and self._wrote:
            sys.stdout.write("\n")
            sys.stdout.flush()
        if self.args.quiet:
            sys.stdout.write(str(event.message.get("content") or "") + "\n")
            sys.stdout.flush()
        usage = event.usage or {}
        if usage and not self.args.quiet:
            print(f"[{event.finish_reason}] 提示 {usage.get('prompt_tokens', 0)} + "
                  f"生成 {usage.get('completion_tokens', 0)} token", file=sys.stderr)


def _exit_code(finish_reason: str) -> int:
    if finish_reason == "abort":
        return EXIT_ABORT
    if finish_reason == "error":
        return EXIT_FAIL
    return EXIT_OK


class _MemorySession:
    """默认：只在内存里攒消息，不碰会话文件。

    CLI 默认不写会话是有意的——很多人只是拿它试一句，不该悄悄改动自己的聊天记录。
    要真正落库用 `--save`。
    """

    def __init__(self) -> None:
        self.messages: list[dict] = []

    def append(self, message: dict) -> None:
        self.messages.append(dict(message))


class _StoreSession:
    """`--save`：每条消息立刻写回会话文件（走 CAS，撞车会重试）。"""

    def __init__(self, conv: str) -> None:
        self.conv = conv
        self.written = 0

    def append(self, message: dict) -> None:
        from agent import sessions

        sessions.append(self.conv, message)
        self.written += 1

    def append_many(self, messages) -> None:
        """工具轮整轮一次 CAS 原子写（`loop_messages._persist_round`）。"""
        from agent import sessions

        items = [dict(m) for m in messages]
        if not items:
            return
        sessions.append_many(self.conv, items)
        self.written += len(items)


def _make_session(args, conv: str):
    if getattr(args, "save", False):
        return _StoreSession(conv)
    return _MemorySession()


if __name__ == "__main__":
    sys.exit(main())
