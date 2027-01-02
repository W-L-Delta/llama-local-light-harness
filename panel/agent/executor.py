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

启用归档时（默认开，`[chat] context_archive`），达到 `ARCHIVE_MIN_CHARS` 或 token 账本
判定需归档的输出会在 `_clip` 前替换成「短预览 + ref」；归档失败或关闭开关时保留原文走原裁剪路径。
`recall_context` 是上下文维护 meta 工具：只读本会话归档，不走审批/沙箱/审计，
不占本轮工具预算，也不参与归档。

工具**通过注入的 runner 执行**（默认 `ctl.exec_tool`）：这样既复用了既有的三道闸门
（卡上限 / 工具等级 / 票据核销）与审计，又能在单测里完全离线。
不要直接调 `tools.run()`——那会绕过审批与 shell 审计（交接文档 §5.4）。
"""

from __future__ import annotations

import threading
import time
import hashlib
from dataclasses import dataclass
from dataclasses import field
from typing import Any, Callable, Mapping, Sequence

from agent import context_archive, context_recall
from agent import resource_wire
from agent.cancel import CancelSignal
from agent.view import SessionView
from core import asks
from core import tool_envelope, tool_metadata
from core.resource_governor import ResourceGovernorError
# 与 web/assets/chat/render-msg.js:280-286 保持一致
TOOL_BUDGET = 20000
TOOL_CAP = 8000
TRUNCATE_NOTE = "\n…（本轮工具输出已达上限，需要细节请缩小范围再查）"
FAIL_TEMPLATE = "❌ {name} 失败：{error}"
HINT_TEMPLATE = "\n提示：{hint}"
UNKNOWN_TOOL_HINT = "可用工具见系统提示词里的 tools 列表"
PERM_RANK = {"off": 0, "read": 1, "write": 2, "full": 3}
class ExecutionCancelled(Exception):
    """取消 / 连接断开：上层按"中断"语义收尾（补工具占位、保留半截回答）。"""
@dataclass(frozen=True)
class ToolOutcome:
    """一次工具执行的结果；`output` 已经是要写进历史的最终文本。"""
    ok: bool
    output: str
    truncated: bool = False
    # 非空表示「需要人工审批」：调用方（loop）把它变成 tool.approval 事件，
    # 再用 resume(pending) 等操作者决定。此时 output 是空串，工具还没执行。
    pending: dict[str, Any] | None = None
    # 工具返回的图片附件 id（view_image）；loop 会把它挂到 tool 结果消息上，
    # 下一次模型请求由 image_resolver 还原成 image_url（会话只存 id，不存 base64）。
    images: tuple[str, ...] = ()
    # 已归档时对应的 ref（正文已被预览替换）；不改变事件协议，文本首行已带 ref。
    archive_ref: str = ""
    # 工具结果信封（§15.1）：工具自报的状态变化、规范化结果哈希与可扩展元数据。
    # changed=None 表示未自报，由上层用工具类别保守推断。
    changed: bool | None = None
    effect_hash: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
class Executor(resource_wire.ResourceExecutorHooks):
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
        requester: Callable[..., Mapping[str, Any]] | None = None,
        waiter: Callable[..., str] | None = None,
        ask_requester: Callable[..., Mapping[str, Any]] | None = None,
        ask_waiter: Callable[..., Mapping[str, Any]] | None = None,
        interactive: bool = False,
        lang: str = "zh",
        context_archive_enabled: bool = True,
        context_ledger: Any = None,
        resource_governor: Any = None,
        resource_timeout_ms: int | None = 120000,
    ) -> None:
        self.view = view
        self.headless = bool(headless)
        self.allow_write = bool(allow_write)
        self.allow_full = bool(allow_full)
        self.interactive = bool(interactive)
        self.lang = str(lang or "zh")
        # 大工具输出是否归档为「短预览 + ref」；关闭时行为与旧路径完全一致。
        self.context_archive_enabled = bool(context_archive_enabled)
        self._runner = runner
        self._precheck = precheck
        self._refuser = refuser
        self._requester = requester or _default_requester
        self._waiter = waiter or _default_waiter
        self._ask_requester = ask_requester or _default_ask_requester
        self._ask_waiter = ask_waiter or _default_ask_waiter
        self._budget = TOOL_BUDGET
        self.calls = 0
        self.context_ledger = context_ledger
        self._ledger_lock = threading.Lock()
        self._init_resource_hooks(resource_governor, resource_timeout_ms)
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
    # -- 执行 ----------------------------------------------------------
    def run(
        self,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        signal: CancelSignal | None = None,
        force_confirm: str = "",
    ) -> ToolOutcome:
        """执行一次工具调用。

        注意签名：**没有** level / workspace / role 参数——这三个只能来自 `view`。
        """
        _raise_if_aborted(signal)
        tool = str(name or "").strip()
        args = dict(arguments or {})
        if tool not in self.view.all_tools:
            # 与前端一致：未知工具在本地就失败，不发请求
            return self._render(tool, ok=False, error=f"未知工具 {tool}", hint=UNKNOWN_TOOL_HINT)
        if tool == "view_image" and not bool(getattr(self.view, "vision", False)):
            return self._render(tool, ok=False, error="当前模型实例未启用视觉，不能调用 view_image",
                                hint="给这张卡配置可用的 mmproj 并重启/重新加载模型后再试；不要换成其它方式假装看过图片")
        blocked = self._level_block(tool)
        if blocked is not None:
            return blocked
        if tool not in set(self.view.tool_names or ()):
            return self._render(
                tool, ok=False,
                error=f"工具 {tool} 不在当前模型工具档位中",
                hint="到控制台左栏「信任与权限」→「工具等级」调整档位或自定义工具清单",
            )

        if tool == "recall_context":
            # 上下文维护 meta 工具：只读本会话归档，直接在这里处理；不走审批/沙箱/
            # 票据/审计，也不占本轮工具预算、不参与归档。可用性仍受权限与工具档位约束。
            # force_confirm 只表示本轮调用次数已达上限：直接失败（与 ask_user 同层）。
            return self._recall(args, force_confirm)

        if tool == "ask_user":
            # ask_user 是交互原语：不计入审批，也不经过 ctl.exec_tool。
            # 超限（force_confirm 非空）直接失败，避免问一个问题还要先审批一次。
            if not self.interactive:
                return self._render(tool, ok=False,
                                    error="当前环境没有交互界面，不能向操作者提问",
                                    hint="请直接以文字回复操作者并结束本轮")
            if force_confirm:
                return self._render(tool, ok=False, error="本轮提问次数已用完",
                                    hint="请直接把问题写进最终回复并结束本轮")
            return self._pending_ask(tool, args)

        verdict = self._check(tool, args)
        forced = bool(force_confirm)
        if forced:
            # 调用方要求"这次必须问"（典型：某工具已达本轮上限）。
            # 与 ask 策略无关，也不写 asked —— 否则批准一次就绕过上限。
            # 注意：check() 在 never 档 / read 类 / kind 已 asked 时会说"不用问"，
            # 但 force 场景必须仍然能弹窗；_pending 会显式走 approval.request(force=True)。
            verdict = {**verdict, "needs_confirm": True, "reason": force_confirm, "forced": True}
        if verdict.get("needs_confirm"):
            reason = str(verdict.get("reason") or "需要人工审批")
            if not self.interactive:
                self._refuse(tool, reason)
                return self._render(
                    tool,
                    ok=False,
                    error=f"需要人工审批，但无头模式不会自动同意（{reason}）",
                    hint="在面板里先授予该工具，或改用不需要审批的工具；事件流里的审批交互还没接线",
                )
            return self._pending(tool, args, verdict, force=forced,
                                 force_reason=force_confirm)

        return self._execute(tool, args, signal=signal)

    def resume(self, pending: Mapping[str, Any], *, signal: CancelSignal | None = None) -> ToolOutcome:
        """等操作者对一张票据的决定，再决定执行还是拒绝。

        `pending` 就是 `run()` 返回里那个 `pending` 字典。判定权威仍然是执行面的
        `consume()`：这里等到 `allow` 只说明"可以去试"，票据不匹配照样会被拒。
        """
        ticket = str(pending.get("ticket") or "")
        tool = str(pending.get("name") or "")
        args = dict(pending.get("arguments") or {})
        decision = self._wait(ticket, signal)
        if decision == "aborted":
            raise ExecutionCancelled("已取消")
        if decision == "allow":
            # 审批通过后、真正执行前还有一次取消窗口：已停止就不再启动工具。
            _raise_if_aborted(signal)
            return self._execute(tool, args, ticket=ticket, signal=signal)
        reason = {
            "deny": "操作者拒绝执行",
            "timeout": "审批超时，已拒绝执行",
            "gone": "审批票据已失效，已拒绝执行",
        }.get(decision, "审批未通过，已拒绝执行")
        self._refuse(tool, reason)
        return self._render(tool, ok=False, error=reason,
                            hint="需要的话重新发起；票据是一次性的，参数改过也要重新批准")

    def resume_ask(self, pending: Mapping[str, Any], *, signal: CancelSignal | None = None) -> ToolOutcome:
        """等操作者回答/取消提问；返回值必须是同 call_id 的最终 ToolOutcome。"""
        ticket = str(pending.get("ticket") or "")
        wait = self._wait_ask(ticket, signal)
        status = str((wait or {}).get("status") or "gone")
        answer = str((wait or {}).get("answer") or "")
        if status == "answered":
            _raise_if_aborted(signal)
            return self._render("ask_user", ok=True, output="操作者回答：" + answer, changed=False)
        if status == "aborted":
            raise ExecutionCancelled("已取消")
        if status == "cancelled":
            return self._render("ask_user", ok=False, error="操作者取消了回答，没有提供答案",
                                hint="可以用已有信息继续，或直接结束本轮")
        if status == "timeout":
            return self._render("ask_user", ok=False, error="操作者未在规定时间内回答",
                                hint="不要再重复提问；可以结束本轮或给出当前能做的结论")
        return self._render("ask_user", ok=False, error="提问票据已失效（过期或已处理）",
                            hint="需要的话重新发起提问；票据是一次性的")

    # -- 内部 ----------------------------------------------------------

    def _recall(self, args: Mapping[str, Any], force_confirm: str = "") -> ToolOutcome:
        """``recall_context``：参数校验与分页回读都在 ``context_recall``；默认不计字符预算。

        ``force_confirm`` 非空只表示达到了本轮调用上限：直接失败，不走审批/票据/审计。
        接入 ContextLedger 后回读结果计入 token 可见预算，但不再归档。
        """
        if force_confirm:
            limit = _int_or((self.view.tool_limits or {}).get("recall_context"), 0)
            return self._render(
                "recall_context",
                ok=False,
                error=f"本轮 recall_context 次数已用完（上限 {limit}）",
                hint=("recall_context 是上下文维护 meta 工具；需要更多回读可让操作者在控制台调高"
                      "该工具的每轮限额，或结束本轮后重新开始"),
                count_budget=False,
            )
        ok, text = context_recall.handle(self.view.conv, args)
        if ok:
            if self.context_ledger is not None:
                return self._render("recall_context", ok=True, output=text, count_budget=True,
                                    changed=False)
            return ToolOutcome(ok=True, output=text, truncated=False, changed=False,
                               effect_hash=tool_envelope.digest_text(text),
                               meta=tool_envelope.read_only_meta("recall_context"))
        prefix = context_recall.ERROR_PREFIX
        error = text[len(prefix):] if text.startswith(prefix) else text
        return self._render("recall_context", ok=False, error=error or "未知错误",
                            count_budget=False)

    def _execute(self, tool: str, args: Mapping[str, Any], *, ticket: str = "",
                 signal: CancelSignal | None = None) -> ToolOutcome:
        _raise_if_aborted(signal)
        try:
            lease = resource_wire.acquire_for(self, tool, signal, args=args)
        except ResourceGovernorError as exc:
            if signal is not None and signal.aborted:
                raise ExecutionCancelled(str(getattr(signal, "reason", "") or "已取消")) from exc
            return self._render(tool, ok=False, error=resource_wire.failure_text(exc),
                                hint=resource_wire.FAILURE_HINT)
        try:
            _raise_if_aborted(signal)
            self.calls += 1
            return self._run_with_lease(tool, args, ticket=ticket, signal=signal)
        finally:
            resource_wire.release_for(self, lease)

    def _run_with_lease(self, tool: str, args: Mapping[str, Any], *, ticket: str,
                        signal: CancelSignal | None) -> ToolOutcome:
        payload = {
            "name": tool,
            "args": dict(args),
            # 下面三个是**服务端推导**的权威值；任何调用方都无法覆盖
            "level": self.level,
            "workspace": self.view.workspace,
            "role": self.view.role,
            "conv": self.view.conv,
            "lang": self.lang,
            "ticket": ticket, "quota_automatic": not ticket,
        }
        if signal is not None:
            # 执行面（tools_exec 的 run_command/run_python）可据此轮询中止并杀掉子进程；
            # 其它工具/旧 runner 忽略这个可选键即可。
            payload["should_stop"] = lambda: bool(signal.aborted)  # noqa: E731
        try:
            result = self._call_runner(payload)
        except ExecutionCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - 与前端 `catch (e) { r2 = {ok:false, error} }` 对齐
            _raise_if_aborted(signal)
            return self._render(tool, ok=False, error=str(exc) or exc.__class__.__name__)

        # 执行期间被停止：结果作废（即使执行面已经跑完，也不能再进历史/事件）。
        _raise_if_aborted(signal)
        if not isinstance(result, Mapping):
            return self._render(tool, ok=False, error="执行面返回了非法结果")
        if result.get("ok"):
            imgs = result.get("images")
            images = tuple(str(x) for x in imgs) if isinstance(imgs, (list, tuple)) else ()
            meta = result.get("meta")
            reported = result.get("changed")
            if not isinstance(reported, bool):
                reported = tool_metadata.default_changed(tool, args)
                meta = dict(meta) if isinstance(meta, Mapping) else {}
                meta.setdefault("changed_source", "default")
            changed = reported
            return self._render(
                tool, ok=True, output=str(result.get("output") or ""), images=images,
                changed=changed,
                effect_hash=str(result.get("effect_hash") or ""),
                meta=dict(meta) if isinstance(meta, Mapping) else {})
        return self._render(
            tool,
            ok=False,
            error=str(result.get("error") or "未知错误"),
            hint=str(result.get("hint") or ""),
            meta=dict(result["meta"]) if isinstance(result.get("meta"), Mapping) else {},
        )

    def _pending(self, tool: str, args: Mapping[str, Any],
                 verdict: Mapping[str, Any], *, force: bool = False,
                 force_reason: str = "") -> ToolOutcome:
        """签发票据并返回"等审批"的结果；由 loop 变成 `tool.approval` 事件。

        force 场景（每工具超限）显式调用 `approval.request(..., force=True)`：
        跳过 check() 的 needs_confirm 直接签票，否则 never/read/已 asked 会拿不到票。
        """
        if force:
            request = self._requester(
                self.view.conv, tool, dict(args), self.level, self.view.role,
                self.view.workspace, force=True, force_reason=force_reason,
            )
        else:
            request = self._requester(
                self.view.conv, tool, dict(args), self.level, self.view.role, self.view.workspace
            )
        ticket = str(request.get("ticket") or "")
        if not ticket:
            reason = str(request.get("error") or "无法申请审批票据")
            self._refuse(tool, reason)
            return self._render(tool, ok=False, error=reason,
                                hint="稍后重试；一直失败就看 panel/data/approval.log")
        expires_at = _int_or(request.get("expires_at"), 0)
        expires_in = max(0, expires_at - int(time.time())) if expires_at else 0
        risks = verdict.get("risks") or ()
        return ToolOutcome(ok=False, output="", pending={
            "kind": "approval",
            "ticket": ticket,
            "name": tool,
            "arguments": dict(args),
            "reason": str(verdict.get("reason") or ""),
            "risks": [str(x) for x in risks] if isinstance(risks, (list, tuple)) else [],
            "expires_in": expires_in,
        }, changed=False, meta=tool_envelope.pending_meta(tool, "approval"))

    def _pending_ask(self, tool: str, args: Mapping[str, Any]) -> ToolOutcome:
        question, options, error = asks.validate_args(dict(args))
        if error:
            return self._render(tool, ok=False, error=error,
                                hint="question 必填（≤500 字）；options 可选、2–6 个短字符串")
        try:
            request = self._ask_requester(self.view.conv, question, list(options))
        except Exception as exc:  # noqa: BLE001 - 提问票据发不出来就失败，不悬挂
            return self._render(tool, ok=False, error=f"无法发起提问：{exc}",
                                hint="稍后重试")
        if not request.get("ok"):
            return self._render(tool, ok=False,
                                error=str(request.get("error") or "无法发起提问"),
                                hint="稍后重试")
        expires_at = _int_or(request.get("expires_at"), 0)
        expires_in = max(0, expires_at - int(time.time())) if expires_at else 0
        return ToolOutcome(ok=False, output="", pending={
            "kind": "ask",
            "ticket": str(request.get("ticket") or ""),
            "name": tool,
            "arguments": dict(args),
            "question": question,
            "options": list(options),
            "expires_in": expires_in,
        }, changed=False, meta=tool_envelope.pending_meta(tool, "ask"))

    def _wait_ask(self, ticket: str, signal: CancelSignal | None) -> Mapping[str, Any]:
        should_stop = None
        if signal is not None:
            should_stop = lambda: bool(signal.aborted)  # noqa: E731
        try:
            result = self._ask_waiter(ticket, should_stop=should_stop)
            return result if isinstance(result, Mapping) else {"status": "gone"}
        except Exception:  # noqa: BLE001 - 等待失败按票据失效处理
            return {"status": "gone"}

    def _wait(self, ticket: str, signal: CancelSignal | None) -> str:
        should_stop = None
        if signal is not None:
            should_stop = lambda: bool(signal.aborted)  # noqa: E731 - 只是转发一个属性
        try:
            return str(self._waiter(ticket, should_stop=should_stop))
        except Exception:  # noqa: BLE001 - 等审批挂了也不能放行
            return "gone"

    def _level_block(self, name: str) -> ToolOutcome | None:
        """档位闸门：比当前上限高的工具先去问审批是错的（批了也执行不了）。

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
            hint=f"请操作者把控制台的工具权限调到「{need}」或更高；只读需求用 list_dir/read_file/search_text 就够",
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
        images: Sequence[str] = (),
        count_budget: bool = True,
        changed: bool | None = None,
        effect_hash: str = "",
        meta: Mapping[str, Any] | None = None,
    ) -> ToolOutcome:
        if ok:
            text = output
        else:
            text = FAIL_TEMPLATE.format(name=name, error=error or "未知错误")
            if hint:
                text += HINT_TEMPLATE.format(hint=hint)
        ledger = self.context_ledger
        use_ledger = ledger is not None and (count_budget or name == "recall_context")
        archive_ref = ""
        if use_ledger:
            with self._ledger_lock:
                plan = ledger.reserve_tool_result(
                    text, name=name, recall=(name == "recall_context"))
            archive_ref = self._archive_output(name, text, force=plan.archive_required)
            if archive_ref:
                try:
                    preview = context_archive.preview_block(name, archive_ref, text)
                except Exception:  # noqa: BLE001 - 预览生成失败保留原文
                    preview = ""
                if preview:
                    text = preview
                else:
                    archive_ref = ""
            cap = max(0, int(plan.visible_chars))
            if len(text) > cap:
                text = text[:cap] + TRUNCATE_NOTE
                truncated = True
            else:
                truncated = bool(plan.truncated)
        else:
            archive_ref = self._archive_output(name, text)
            if archive_ref:
                try:
                    preview = context_archive.preview_block(name, archive_ref, text)
                except Exception:  # noqa: BLE001 - 预览生成失败保留原文
                    preview = ""
                if preview:
                    text = preview
                else:
                    archive_ref = ""
            if count_budget:
                text, truncated = self._clip(text)
            else:
                truncated = False
        if not ok:
            changed = False
        final_meta = tool_envelope.render_meta(name, ok, truncated, changed,
                                                archive_ref=archive_ref, meta=meta)
        return ToolOutcome(ok=ok, output=text, truncated=truncated,
                           images=tuple(images) if ok else (),
                           archive_ref=archive_ref, changed=changed,
                           effect_hash=effect_hash or hashlib.sha256(
                               text.encode("utf-8", "replace")).hexdigest()[:16],
                           meta=final_meta)
    def _archive_output(self, name: str, text: str, *, force: bool = False) -> str:
        """在 ``_clip`` 前归档大输出；不满足条件/失败/异常返回空串（走原路径）。"""
        if (not self.context_archive_enabled or name == "recall_context"
                or (not force and len(text) < context_archive.ARCHIVE_MIN_CHARS)):
            return ""
        try:
            return str(context_archive.archive_text(self.view.conv, name, text, force=force) or "")
        except Exception:  # noqa: BLE001 - 归档失败不替换原文
            return ""

    def _clip(self, text: str) -> tuple[str, bool]:
        cap = min(TOOL_CAP, max(0, self._budget))
        if len(text) <= cap:
            self._budget -= len(text)
            return text, False
        self._budget -= cap
        return text[:cap] + TRUNCATE_NOTE, True


def _raise_if_aborted(signal: CancelSignal | None) -> None:
    """取消信号已触发时抛 ExecutionCancelled（原因沿用 signal.reason）。"""
    if signal is not None and signal.aborted:
        raise ExecutionCancelled(str(getattr(signal, "reason", "") or "已取消"))


def _default_requester(*args: Any, **kwargs: Any) -> Mapping[str, Any]:
    from core import approval

    return approval.request(*args, **kwargs)


def _default_waiter(ticket: str, should_stop: Any = None) -> str:
    from core import approval

    return approval.wait_decided(ticket, should_stop=should_stop)


def _default_ask_requester(conv: str, question: str, options: Sequence[str]):
    return asks.request(conv, question, list(options))


def _default_ask_waiter(ticket: str, should_stop: Any = None) -> Mapping[str, Any]:
    return asks.wait_answer(ticket, should_stop=should_stop)


def _int_or(raw: Any, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _lower(mine: str, ceiling: str) -> str:
    """取两档位里更低的一个（未知档位按 off 处理）。"""
    mine_rank = PERM_RANK.get(str(mine or "").strip().lower(), 0)
    ceil_rank = PERM_RANK.get(str(ceiling or "").strip().lower(), 0)
    return str(mine if mine_rank <= ceil_rank else ceiling)
