# -*- coding: utf-8 -*-
"""工具执行：包 `tools.run` / `ctl.exec_tool` + 审批策略 + 输出裁剪。

对应 `web/assets/chat/tools.js:465-542`（前端那段"取参数 → 走审批 → 执行 → 拼结果文本"）。

三条硬规则（设计文档 §5.3/§5.4/§5.5）：

1. **权威只从 `SessionView` 来**：`run(name, arguments)` 的签名里根本没有
   `level` / `workspace` / `role`，调用方（浏览器请求体、命令行参数、脚本）无处伪造。
2. **无头 fail-closed**：默认只到 `read`；`--allow-write` / `--allow-full` 显式放开上限，
   但**只降不升**——会话档位本身更低时以会话为准。需要人工审批的调用在无头模式一律拒绝
   （不自动同意），并写 `approval.log` 审计。
3. **结果文本与前端逐字一致**：成功是工具原始输出，失败是
   `❌ {name} 失败：{error}` + 可选 `\n提示：{hint}`；再做本轮预算裁剪
   （总额 20000、单条 8000，超出加固定尾注）。这段文本就是写进会话、被模型看到的内容，
   所以渲染必须和旧路径一样，否则 golden transcript 对不上。

工具**通过注入的 runner 执行**（默认 `ctl.exec_tool`）：这样既复用了既有的四道闸门
（卡上限 / 本机上限 / 工具等级 / 票据核销）与审计，又能在单测里完全离线。
不要直接调 `tools.run()`——那会绕过审批与 shell 审计（交接文档 §5.4）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from agent.cancel import CancelSignal
from agent.view import SessionView

# 与 web/assets/chat/render-msg.js:280-286 保持一致
TOOL_BUDGET = 20000
TOOL_CAP = 8000
TRUNCATE_NOTE = "\n…（本轮工具输出已达上限，需要细节请缩小范围再查）"

FAIL_TEMPLATE = "❌ {name} 失败：{error}"
HINT_TEMPLATE = "\n提示：{hint}"
UNKNOWN_TOOL_HINT = "可用工具见系统提示词里的 tools 列表"

PERM_RANK = {"off": 0, "read": 1, "write": 2, "full": 3}


class ExecutionCancelled(Exception):
    """用户取消 / 连接断开：上层按"中断"语义收尾（补工具占位、保留半截回答）。"""


@dataclass(frozen=True)
class ToolOutcome:
    """一次工具执行的结果；`output` 已经是要写进历史的最终文本。"""

    ok: bool
    output: str
    truncated: bool = False


class Executor:
    """一个回合一个实例：工具输出预算是**按轮**重置的（`tools.js:369`）。"""

    def __init__(
        self,
        view: SessionView,
        *,
        headless: bool = True,
        allow_write: bool = False,
        allow_full: bool = False,
        runner: Callable[[dict[str, Any]], Mapping[str, Any]] | None = None,
        precheck: Callable[..., Mapping[str, Any]] | None = None,
        refuser: Callable[..., None] | None = None,
        lang: str = "zh",
    ) -> None:
        self.view = view
        self.headless = bool(headless)
        self.allow_write = bool(allow_write)
        self.allow_full = bool(allow_full)
        self.lang = str(lang or "zh")
        self._runner = runner
        self._precheck = precheck
        self._refuser = refuser
        self._budget = TOOL_BUDGET
        self.calls = 0

    # -- 权限上限 ------------------------------------------------------

    @property
    def cap(self) -> str:
        """本次运行**允许**的最高档位（只降不升）。"""
        if not self.headless:
            ceiling = "full"
        elif self.allow_full:
            ceiling = "full"
        elif self.allow_write:
            ceiling = "write"
        else:
            ceiling = "read"
        return _lower(self.view.effective_perm, ceiling)

    @property
    def level(self) -> str:
        """真正传给执行面的 level（`ctl.exec_tool` 的 `payload["level"]`）。"""
        return self.cap

    @property
    def budget_left(self) -> int:
        return self._budget

    # -- 执行 ----------------------------------------------------------

    def run(
        self,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        signal: CancelSignal | None = None,
    ) -> ToolOutcome:
        """执行一次工具调用。

        注意签名：**没有** level / workspace / role 参数——这三个只能来自 `view`。
        """
        if signal is not None and signal.aborted:
            raise ExecutionCancelled(signal.reason or "已取消")

        tool = str(name or "").strip()
        args = dict(arguments or {})

        if tool not in self.view.all_tools:
            # 与前端一致：未知工具在本地就失败，不发请求
            return self._render(tool, ok=False, error=f"未知工具 {tool}", hint=UNKNOWN_TOOL_HINT)

        blocked = self._level_block(tool)
        if blocked is not None:
            return blocked

        verdict = self._check(tool, args)
        if verdict.get("needs_confirm"):
            reason = str(verdict.get("reason") or "需要人工审批")
            self._refuse(tool, reason)
            return self._render(
                tool,
                ok=False,
                error=f"需要人工审批，但无头模式不会自动同意（{reason}）",
                hint="在面板里先授予该工具，或改用不需要审批的工具；事件流里的审批交互还没接线",
            )

        self.calls += 1
        try:
            result = self._call_runner({
                "name": tool,
                "args": args,
                # 下面三个是**服务端推导**的权威值；任何调用方都无法覆盖
                "level": self.level,
                "workspace": self.view.workspace,
                "role": self.view.role,
                "conv": self.view.conv,
                "lang": self.lang,
                "ticket": "",
            })
        except ExecutionCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - 与前端 `catch (e) { r2 = {ok:false, error} }` 对齐
            return self._render(tool, ok=False, error=str(exc) or exc.__class__.__name__)

        if not isinstance(result, Mapping):
            return self._render(tool, ok=False, error="执行面返回了非法结果")
        if result.get("ok"):
            return self._render(tool, ok=True, output=str(result.get("output") or ""))
        return self._render(
            tool,
            ok=False,
            error=str(result.get("error") or "未知错误"),
            hint=str(result.get("hint") or ""),
        )

    # -- 内部 ----------------------------------------------------------

    def _level_block(self, name: str) -> ToolOutcome | None:
        """档位闸门：比当前上限高的工具先去问审批是错的（用户批了也执行不了）。

        文案与 `tools.run` 的等级拒绝逐字一致（`panel/tools.py:385-387`），
        这样无头与浏览器两条路径对同一个调用给出同样的解释。
        """
        need = str(self.view.tool_levels.get(name) or "")
        if not need:
            return None
        if PERM_RANK.get(need, 0) <= PERM_RANK.get(self.level, 0):
            return None
        return self._render(
            name,
            ok=False,
            error=f"权限不足：{name} 需要 {need} 级别，当前 {self.level}",
            hint=f"请用户把控制台的工具权限调到「{need}」或更高；只读需求用 list/read/grep 就够",
        )

    def _check(self, name: str, args: Mapping[str, Any]) -> Mapping[str, Any]:
        if self._precheck is None:
            return {"needs_confirm": False}
        try:
            verdict = self._precheck(
                self.view.conv, name, dict(args), self.level, self.view.role, self.view.workspace
            )
        except Exception:  # noqa: BLE001 - 审批判定挂了也不能放行
            return {"needs_confirm": True, "reason": "审批判定不可用"}
        return verdict if isinstance(verdict, Mapping) else {"needs_confirm": True, "reason": "审批判定异常"}

    def _refuse(self, name: str, reason: str) -> None:
        if self._refuser is None:
            return
        try:
            self._refuser(self.view.conv, name, reason)
        except Exception:  # noqa: BLE001 - 审计写不进去时执行面自己也会 fail-closed，这里不静默成功
            pass

    def _call_runner(self, payload: dict[str, Any]) -> Mapping[str, Any]:
        if self._runner is not None:
            return self._runner(payload)
        import ctl  # 延迟 import：只有真执行时才碰执行面

        return ctl.exec_tool(payload)

    def _render(
        self,
        name: str,
        *,
        ok: bool,
        output: str = "",
        error: str = "",
        hint: str = "",
    ) -> ToolOutcome:
        if ok:
            text = output
        else:
            text = FAIL_TEMPLATE.format(name=name, error=error or "未知错误")
            if hint:
                text += HINT_TEMPLATE.format(hint=hint)
        text, truncated = self._clip(text)
        return ToolOutcome(ok=ok, output=text, truncated=truncated)

    def _clip(self, text: str) -> tuple[str, bool]:
        cap = min(TOOL_CAP, max(0, self._budget))
        if len(text) <= cap:
            self._budget -= len(text)
            return text, False
        self._budget -= cap
        return text[:cap] + TRUNCATE_NOTE, True


def _lower(mine: str, ceiling: str) -> str:
    """取两档位里更低的一个（未知档位按 off 处理）。"""
    mine_rank = PERM_RANK.get(str(mine or "").strip().lower(), 0)
    ceil_rank = PERM_RANK.get(str(ceiling or "").strip().lower(), 0)
    return str(mine if mine_rank <= ceil_rank else ceiling)
