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

退出码：0 正常收尾（stop/length/tool_calls）、2 失败（error）、130 用户中断（abort）。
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

EXIT_OK = 0
EXIT_FAIL = 2
EXIT_ABORT = 130


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m panel.cli",
        description="控制面 CLI（无头）。权限与工作区由服务端从会话推导，不接受命令行覆盖。",
    )
    parser.add_argument("--prompt", required=True, help="本轮用户消息")
    parser.add_argument("--conv", default="", help="会话 id（默认取索引里的 activeConv）")
    parser.add_argument("--base", default="", help="推理服务地址（默认按配置里的端口）")
    parser.add_argument("--timeout", type=float, default=300.0, help="整条流的读超时（秒）")
    parser.add_argument("--max-steps", type=int, default=0, help="覆盖工具步数上限（0=用卡上的值）")
    parser.add_argument("--allow-write", action="store_true", help="把工具上限放到 write（默认 read）")
    parser.add_argument("--allow-full", action="store_true", help="把工具上限放到 full（默认 read）")
    parser.add_argument("--quiet", action="store_true", help="只打印最终回答")
    parser.add_argument("--json", action="store_true", help="逐行输出协议事件（NDJSON）")
    parser.add_argument("--show-reasoning", action="store_true", help="把思考增量打到 stderr")
    return parser


def main(argv: list[str] | None = None, *, transport=None, executor=None,
         view_resolver=None, session=None) -> int:
    """CLI 主流程；四个可注入参数只为单测（默认走真实现）。"""
    args = build_parser().parse_args(argv)

    try:
        view = (view_resolver or _resolve_view)(args.conv)
    except Exception as exc:  # noqa: BLE001 - 配置/会话问题都要变成一句人话
        print(f"无法确定会话权限：{exc}", file=sys.stderr)
        return EXIT_FAIL

    prompt_input = _prompt_input(view)
    listing = _listing(prompt_input)
    prompt_input = _with_listing(prompt_input, listing)
    tools = _tool_schema(view)
    chat_kwargs = _thinking_kwargs(view)

    transport = transport or _transport(args.base, args.timeout)
    executor = executor or _executor(view, args.allow_write, args.allow_full)
    turn_session = session if session is not None else _MemorySession()

    limits = {"max_steps": args.max_steps} if args.max_steps > 0 else None
    sink = _Sink(args)

    from agent.loop import run_turn

    final = None
    try:
        for event in run_turn(
            view=view,
            user_message={"role": "user", "content": args.prompt},
            prompt_input=prompt_input,
            tools=tools,
            chat_template_kwargs=chat_kwargs,
            transport=transport,
            executor=executor,
            session=turn_session,
            limits=limits,
            signal=sink.signal,
        ):
            sink.on_event(event)
            if event.type == "turn.finished":
                final = event
    except KeyboardInterrupt:
        sink.signal.abort("用户中断")
        print("\n已中断", file=sys.stderr)
        return EXIT_ABORT

    if final is None:
        print("没有收到收尾事件", file=sys.stderr)
        return EXIT_FAIL
    sink.finish(final)
    return _exit_code(final.finish_reason)


# ---------------------------------------------------------------- 依赖装配


def _resolve_view(conv: str):
    from agent import view as view_mod

    conv_id = conv or _active_conv()
    if not conv_id:
        raise RuntimeError("找不到会话：请先启动面板并在聊天页建一个会话，或用 --conv 指定")
    return view_mod.resolve(conv_id)


def _active_conv() -> str:
    from core import panelsess

    index = panelsess.load_index() or {}
    return str(index.get("activeConv") or "")


def _transport(base: str, timeout: float):
    from agent.transport import HttpTransport

    return HttpTransport(base or _server_base(), timeout=timeout)


def _server_base() -> str:
    try:
        from core.panelproc import server_port

        return f"http://127.0.0.1:{server_port()}"
    except Exception:  # noqa: BLE001 - 配置读不出来就让上游连接失败，别在这里炸
        return "http://127.0.0.1:8080"


def _executor(view, allow_write: bool, allow_full: bool):
    from agent.executor import Executor
    from core import approval

    return Executor(
        view,
        headless=True,
        allow_write=allow_write,
        allow_full=allow_full,
        precheck=approval.check,
        refuser=approval.refuse,
    )


def _prompt_input(view):
    from agent.prompt import PromptInput

    settings, model_prompt = _settings_and_prompt(view)
    return PromptInput(
        model_prompt=model_prompt,
        user_system=str(settings.get("system") or ""),
        perm=view.perm,
        workspace_folder=view.workspace_folder,
        include_listing=view.include_listing,
        dir_listing="",
        workspace_note=view.workspace_note,
        sys_override=bool(settings.get("sysOverride")),
        sys_override_text=str(settings.get("sysOverrideText") or ""),
    )


def _settings_and_prompt(view):
    """会话设置里的 system/sysOverride + 模型卡上的 system_prompt。"""
    from config import parse_conf
    from core import panelsess
    from modelcards import build_models

    index = panelsess.load_index() or {}
    settings = index.get("settings") if isinstance(index.get("settings"), dict) else {}
    prompt = ""
    try:
        card = build_models(parse_conf()).get(view.role) or {}
        prompt = str(card.get("system_prompt") or "")
    except Exception:  # noqa: BLE001 - 卡读不出来就当没有模型提示词
        prompt = ""
    return settings, prompt


def _with_listing(prompt_input, listing: str):
    from dataclasses import replace

    if not listing:
        return prompt_input
    return replace(prompt_input, dir_listing=listing)


def _listing(prompt_input) -> str:
    """`send.js:13` dirListing() 的等价实现：目录在前、文件在后，各取前 40 项。"""
    if not prompt_input.workspace_folder or not prompt_input.include_listing:
        return ""
    folder = prompt_input.workspace_folder
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return ""
    dirs = sorted(e.name for e in entries if e.is_dir())
    files = sorted(e.name for e in entries if not e.is_dir())
    sep = _path_sep(folder)
    return "\n".join([n + sep for n in dirs[:40]] + files[:40])


def _path_sep(path: str) -> str:
    """Windows 用反斜杠、POSIX 用斜杠（与 `send.js:8` localPathSep 同口径）。"""
    text = str(path or "")
    if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
        return "\\"
    return "\\" if "\\" in text else "/"


def _tool_schema(view):
    """按档位取工具 schema。目录里的 desc 是中文，`tools.tools_for` 已经按等级过滤。"""
    if view.effective_perm == "off":
        return None
    try:
        import tools as local_tools

        return local_tools.tools_for(view.effective_perm) or None
    except Exception:  # noqa: BLE001 - 取不到就不带工具，而不是崩
        return None


def _thinking_kwargs(view):
    """思考档位 → chat_template_kwargs（可选；读不到就不传）。"""
    try:
        from config import parse_conf
        from modelcards import build_models

        card = build_models(parse_conf()).get(view.role) or {}
    except Exception:  # noqa: BLE001
        return None
    return _kwargs_from_card(card)


def _kwargs_from_card(card) -> dict | None:
    """`thinkingKwargs()` 的服务端等价物（pure.js:153）：auto/无变量时不传。"""
    mode = str((card or {}).get("thinking") or "auto").lower()
    key = str((card or {}).get("thinking_kwarg") or "")
    if not key or mode == "auto":
        return None
    levels = card.get("thinking_levels") or []
    if levels and mode not in levels:
        return None
    if mode == "off":
        off_key = card.get("thinking_off_kwarg") or (
            "enable_thinking" if card.get("thinking_both")
            else ("" if key == "reasoning_effort" else key))
        return {off_key: False} if off_key else None
    if key in ("enable_thinking", "preserve_thinking"):
        return {key: mode != "off"}
    return {key: mode}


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
            self.signal.abort("用户中断")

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
    """阶段 1 的落库只在内存里；写回会话文件（CAS）留到阶段 2 的 API 层。"""

    def __init__(self) -> None:
        self.messages: list[dict] = []

    def append(self, message: dict) -> None:
        self.messages.append(dict(message))


if __name__ == "__main__":
    sys.exit(main())
