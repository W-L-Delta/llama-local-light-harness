# -*- coding: utf-8 -*-
"""C 迁移阶段 1：`panel/agent/view.py`（服务端推导权威）与 `executor.py`（执行 + 审批 + 裁剪）。

这里最重要的不是"能执行工具"，而是两件事：

1. **伪造无效**：`Executor.run()` 的签名里没有 level / workspace / role，这三个只能来自
   `SessionView`。测试用假 runner 抓到实际 payload，断言它用的就是服务端推导值。
2. **无头 fail-closed**：默认只到 read；`--allow-write` / `--allow-full` 只降不升；
   需要人工审批的调用一律拒绝并写审计，绝不自动同意（设计文档 §5.5）。

顺带覆盖 view 的推导规则（卡上限、默认权限、联网工具、信任步数）与前端逐条对齐。
"""

import inspect
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import executor as ex  # noqa: E402
from agent import runtime  # noqa: E402
from agent import view as vw  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402


# ---------------------------------------------------------------- view 夹具

INDEX = {
    "workspaces": [
        {"id": "w1", "name": "默认", "folder": "D:/ws", "includeListing": False,
         "convs": [{"id": "c1", "perm": None, "model": "qwen"}]},
        {"id": "w2", "name": "别的", "folder": "", "convs": [{"id": "c2", "perm": "full", "model": "qwen"}]},
    ]
}

TOOLS = {
    "level": "read",
    "workspace": "D:/fallback",
    "workspace_note": "",
    "max_rounds": 8,
    "tools": [
        {"name": "list_dir", "level": "read", "kind": "read"},
        {"name": "read_file", "level": "read", "kind": "read"},
        {"name": "web_search", "level": "read", "kind": "web"},
        {"name": "write_file", "level": "write", "kind": "write"},
        {"name": "run_command", "level": "full", "kind": "exec"},
    ],
}

MODELS = {
    "base": {"alias": "qwen", "tools_level": "read", "web": False,
             "tools_allowed": ["list_dir", "read_file", "web_search", "write_file", "run_command"],
             "trust_limits": {"read_file": 15, "write_file": 4}, "max_tokens": 4096},
}


def make_view(**over):
    base = dict(
        conv="c1", perm="read", effective_perm="read", workspace="D:/ws", workspace_note="",
        role="base", alias="qwen", max_tokens=4096,
        tool_names=("list_dir", "read_file", "web_search", "write_file", "run_command"),
        all_tools=("list_dir", "read_file", "web_search", "write_file", "run_command"),
        tool_levels={"list_dir": "read", "read_file": "read", "web_search": "read",
                     "write_file": "write", "run_command": "full"},
    )
    base.update(over)
    return vw.SessionView(**base)


class ResolveCase(unittest.TestCase):
    def _resolve(self, conv="c1", **kw):
        return vw.resolve(conv, index=kw.pop("index", INDEX), tools=kw.pop("tools", TOOLS),
                          models=kw.pop("models", MODELS))

    def test_session_perm_falls_back_to_global_level(self):
        v = self._resolve("c1")
        self.assertEqual(v.perm, "read")          # conv.perm 为 null → [tools] level
        self.assertEqual(v.effective_perm, "read")
        self.assertEqual(v.workspace, "D:/ws")    # 工作区目录优先于 [tools] workspace
        self.assertEqual(v.role, "base")
        self.assertEqual(v.alias, "qwen")

    def test_empty_workspace_falls_back_to_global(self):
        v = self._resolve("c2")                   # 工作区 folder 为空
        self.assertEqual(v.workspace, "D:/fallback")

    def test_card_ceiling_lowers_session_perm(self):
        """会话选了 full、卡上限只有 read：有效档位必须是 read。"""
        v = self._resolve("c2")
        self.assertEqual(v.perm, "full")
        self.assertEqual(v.effective_perm, "read")

    def test_missing_card_level_falls_back_to_global_level(self):
        """卡上没写 tools_level 时，按默认工具权限兜底（本机上限已删除）。"""
        models = {"base": {"alias": "qwen", "web": True}}
        v = self._resolve("c2", models=models)     # 会话 full，默认权限 read
        self.assertEqual(v.perm, "full")
        self.assertEqual(v.effective_perm, "read")

    def test_legacy_ceiling_is_ignored(self):
        """旧配置里残留的 [tools] ceiling 不再参与权限夹取。"""
        tools = dict(TOOLS, ceiling="full")
        models = {"base": {"alias": "qwen", "web": True}}
        v = self._resolve("c2", tools=tools, models=models)
        self.assertEqual(v.effective_perm, "read")

    def test_tool_names_follow_card_tools_allowed(self):
        # 联网开关已移除；卡级 web=False 不再隐藏 web_search。
        v = self._resolve("c1")
        self.assertIn("web_search", v.tool_names)
        # 空的自定义工具清单必须得到空工具集，不能因为空集合就跳过过滤。
        models = {"base": {"alias": "qwen", "tools_level": "read", "tools_allowed": []}}
        v2 = self._resolve("c1", models=models)
        self.assertEqual(v2.tool_names, ())

    def test_tool_names_respect_level(self):
        v = self._resolve("c1")
        self.assertEqual(v.tool_names, ("list_dir", "read_file", "web_search"))
        self.assertIn("run_command", v.all_tools)

    def test_tool_levels_are_exposed(self):
        v = self._resolve("c1")
        self.assertEqual(v.tool_levels["write_file"], "write")
        self.assertEqual(v.tool_levels["run_command"], "full")

    def test_tool_limits_come_from_the_card(self):
        """每工具上限原样带进 view；0 与 -1 都是合法值，不能被夹掉。"""
        models = {"base": {"alias": "qwen", "tools_level": "read",
                           "trust_limits": {"read_file": 15, "run_command": 0, "web_search": -1}}}
        v = self._resolve("c1", models=models)
        self.assertEqual(v.tool_limits["read_file"], 15)
        self.assertEqual(v.tool_limits["run_command"], 0, '0 = 每次都问，不是"没配"')
        self.assertEqual(v.tool_limits["web_search"], -1, "-1 = 不限")

    def test_max_rounds_is_clamped_and_never_negative(self):
        """每卡上限 1..999；缺省 24，-1 不接受；全局 [tools] max_rounds 不再生效。"""
        for raw, want in ((999, 999), (0, 1), (-1, 1), ("abc", 24), (None, 24), (50, 50)):
            models = {"base": dict(MODELS["base"], max_rounds=raw)}
            tools = dict(TOOLS, max_rounds=777)
            self.assertEqual(self._resolve("c1", tools=tools, models=models).max_rounds,
                             want, raw)

    def test_unknown_conv_is_rejected(self):
        with self.assertRaises(vw.ViewError):
            self._resolve("nope")

    def test_invalid_perm_fails_closed_to_off(self):
        index = {
            "workspaces": [{"id": "w1", "folder": "D:/ws",
                            "convs": [{"id": "c1", "perm": "admin", "model": "qwen"}]}]
        }
        v = self._resolve("c1", index=index)
        self.assertEqual(v.perm, "off")
        self.assertEqual(v.effective_perm, "off")

    def test_unknown_alias_is_rejected_not_fail_open(self):
        """前端拿不到 role 时会给空串，后端就跳过整段卡上限检查（fail-open）——这里必须拒。"""
        index = {"workspaces": [{"id": "w1", "folder": "D:/ws",
                                 "convs": [{"id": "cx", "model": "ghost"}]}]}
        with self.assertRaises(vw.ViewError):
            self._resolve("cx", index=index)

    def test_missing_model_falls_back_to_the_active_card(self):
        """老会话没有 model 字段是正常状态：旧前端把模型存在全局，从不写进会话。

        这时回落到控制台激活的卡（`[models] active`，缺省 base），与旧路径实际行为一致；
        不能直接报错——否则老会话一条消息都发不出去。
        """
        index = {"workspaces": [{"id": "w1", "folder": "D:/ws", "convs": [{"id": "cx"}]}]}
        v = self._resolve("cx", index=index)
        self.assertEqual(v.role, "base")
        self.assertEqual(v.alias, "qwen")

    def test_missing_model_prefers_the_configured_active_card(self):
        index = {"workspaces": [{"id": "w1", "folder": "D:/ws", "convs": [{"id": "cx"}]}]}
        models = {"base": {"alias": "qwen", "tools_level": "read"},
                  "qwen36": {"alias": "qwen3.6", "tools_level": "read"}}
        v = vw.resolve("cx", index=index, tools=TOOLS, models=models, active="qwen36")
        self.assertEqual(v.role, "qwen36")
        self.assertEqual(v.alias, "qwen3.6")

    def test_explicit_model_is_honoured(self):
        index = {"workspaces": [{"id": "w1", "folder": "D:/ws",
                                 "convs": [{"id": "cx", "model": "qwen36"}]}]}
        models = {"base": {"alias": "qwen", "tools_level": "read"},
                  "qwen36": {"alias": "qwen3.6", "tools_level": "read"}}
        v = vw.resolve("cx", index=index, tools=TOOLS, models=models, active="base")
        self.assertEqual(v.alias, "qwen3.6")

    def test_no_cards_at_all_is_rejected(self):
        index = {"workspaces": [{"id": "w1", "folder": "D:/ws", "convs": [{"id": "cx"}]}]}
        with self.assertRaises(vw.ViewError):
            vw.resolve("cx", index=index, tools=TOOLS, models={})


class ToolsSchemaCase(unittest.TestCase):
    def test_filters_by_card_allowed_names(self):
        entries = [
            {"type": "function", "function": {"name": "list_dir"}},
            {"type": "function", "function": {"name": "read_file"}},
            {"type": "function", "function": {"name": "web_search"}},
        ]
        with mock.patch("tools.tools_for", return_value=entries):
            schema = runtime.tools_schema(
                make_view(tool_names=("list_dir", "read_file"), effective_perm="read"))
        names = [t["function"]["name"] for t in schema or []]
        self.assertEqual(names, ["list_dir", "read_file"], "只把 view 允许的工具交给模型")

    def test_off_returns_none(self):
        self.assertIsNone(runtime.tools_schema(make_view(effective_perm="off", tool_names=())))


class SignatureCase(unittest.TestCase):
    """伪造无效：结构上就没有可以传权威字段的地方。"""

    def test_run_accepts_no_authority_fields(self):
        params = list(inspect.signature(ex.Executor.run).parameters)
        # force_confirm 只是"这次必须问"的提示，不是权限来源；等级/工作区仍只能来自 view`n        self.assertEqual(params, ["self", "name", "arguments", "signal", "force_confirm"])

    def test_view_wins_over_any_caller_value(self):
        seen = {}

        def runner(payload):
            seen.update(payload)
            return {"ok": True, "output": "ok"}

        e = ex.Executor(make_view(), headless=False, runner=runner)
        e.run("read_file", {"path": "a.md", "level": "full", "workspace": "/etc", "role": "root"})
        self.assertEqual(seen["level"], "read")
        self.assertEqual(seen["workspace"], "D:/ws")
        self.assertEqual(seen["role"], "base")
        self.assertEqual(seen["conv"], "c1")
        self.assertEqual(seen["args"], {"path": "a.md", "level": "full", "workspace": "/etc", "role": "root"})


class HeadlessCapCase(unittest.TestCase):
    def test_default_is_read(self):
        self.assertEqual(ex.Executor(make_view(effective_perm="full")).level, "read")

    def test_allow_write(self):
        self.assertEqual(ex.Executor(make_view(effective_perm="full"), allow_write=True).level, "write")

    def test_allow_full(self):
        self.assertEqual(ex.Executor(make_view(effective_perm="full"), allow_full=True).level, "full")

    def test_flags_never_escalate_above_session(self):
        """会话只有 read：给了 --allow-full 也不能升到 full。"""
        self.assertEqual(ex.Executor(make_view(effective_perm="read"), allow_full=True).level, "read")

    def test_interactive_keeps_session_perm(self):
        self.assertEqual(ex.Executor(make_view(effective_perm="write"), headless=False).level, "write")


class ApprovalCase(unittest.TestCase):
    def test_tool_above_level_is_refused_before_approval(self):
        """档位不够时不该去问审批：批了也执行不了，只会让人困惑。"""
        consulted = []
        called = []

        def precheck(*a, **k):
            consulted.append(a)
            return {"needs_confirm": True, "reason": "x"}

        e = ex.Executor(make_view(effective_perm="read"), precheck=precheck,
                        runner=lambda p: called.append(p) or {"ok": True, "output": "x"})
        out = e.run("write_file", {"path": "a.md", "content": "x"})
        self.assertFalse(out.ok)
        self.assertIn("权限不足：write_file 需要 write 级别，当前 read", out.output)
        self.assertEqual(consulted, [])
        self.assertEqual(called, [])

    def test_level_gate_does_not_affect_allowed_tools(self):
        e = ex.Executor(make_view(effective_perm="read"), runner=lambda p: {"ok": True, "output": "x"})
        self.assertTrue(e.run("read_file", {}).ok)

    def _executor(self, needs_confirm, reason="写文件"):
        self.refused = []

        def precheck(conv, name, args, level, role, workspace):
            return {"needs_confirm": needs_confirm, "reason": reason}

        def refuser(conv, name, why):
            self.refused.append((conv, name, why))

        return ex.Executor(make_view(effective_perm="write"), allow_write=True,
                           precheck=precheck, refuser=refuser,
                           runner=lambda p: {"ok": True, "output": "写了"})

    def test_needs_confirm_is_refused_and_audited(self):
        e = self._executor(True)
        out = e.run("write_file", {"path": "a.md", "content": "x"})
        self.assertFalse(out.ok)
        self.assertIn("需要人工审批", out.output)
        self.assertIn("❌ write_file 失败：", out.output)
        self.assertEqual(self.refused, [("c1", "write_file", "写文件")])
        self.assertEqual(e.calls, 0)

    def test_no_confirm_runs(self):
        e = self._executor(False)
        out = e.run("read_file", {"path": "a.md"})
        self.assertTrue(out.ok)
        self.assertEqual(out.output, "写了")
        self.assertEqual(e.calls, 1)

    def test_precheck_failure_fails_closed(self):
        def boom(*a, **k):
            raise RuntimeError("conf 坏了")

        e = ex.Executor(make_view(), precheck=boom, runner=lambda p: {"ok": True, "output": "x"})
        out = e.run("read_file", {})
        self.assertFalse(out.ok)
        self.assertIn("需要人工审批", out.output)


class RenderCase(unittest.TestCase):
    def _run(self, result, name="read_file", view=None):
        e = ex.Executor(view or make_view(), runner=lambda p: result)
        return e.run(name, {})

    def test_success_keeps_output_verbatim(self):
        out = self._run({"ok": True, "output": "README.md（第 1-40 行）\n# 标题"})
        self.assertTrue(out.ok)
        self.assertEqual(out.output, "README.md（第 1-40 行）\n# 标题")
        self.assertFalse(out.truncated)

    def test_failure_with_hint(self):
        out = self._run({"ok": False, "error": "路径越界", "hint": "用相对路径"})
        self.assertFalse(out.ok)
        self.assertEqual(out.output, "❌ read_file 失败：路径越界\n提示：用相对路径")

    def test_failure_without_hint(self):
        out = self._run({"ok": False, "error": "权限不足"})
        self.assertEqual(out.output, "❌ read_file 失败：权限不足")

    def test_failure_without_error_field(self):
        out = self._run({"ok": False})
        self.assertEqual(out.output, "❌ read_file 失败：未知错误")

    def test_unknown_tool_is_local(self):
        called = []
        e = ex.Executor(make_view(), runner=lambda p: called.append(p) or {"ok": True, "output": "x"})
        out = e.run("teleport", {})
        self.assertFalse(out.ok)
        self.assertEqual(out.output,
                         "❌ teleport 失败：未知工具 teleport\n提示：可用工具见系统提示词里的 tools 列表")
        self.assertEqual(called, [])

    def test_runner_exception_becomes_failure_text(self):
        def boom(_p):
            raise RuntimeError("HTTP 400")

        out = ex.Executor(make_view(), runner=boom).run("read_file", {})
        self.assertEqual(out.output, "❌ read_file 失败：HTTP 400")


class BudgetCase(unittest.TestCase):
    # 归档会把 ≥4000 字符的长输出换成短预览；这里只测旧的 8000/20000 裁剪语义，显式关闭归档。
    def test_single_output_capped_at_8000(self):
        e = ex.Executor(make_view(), runner=lambda p: {"ok": True, "output": "x" * 9000},
                        context_archive_enabled=False)
        out = e.run("read_file", {})
        self.assertTrue(out.truncated)
        self.assertEqual(out.output, "x" * 8000 + ex.TRUNCATE_NOTE)
        self.assertEqual(e._budget, ex.TOOL_BUDGET - 8000)

    def test_budget_shrinks_and_then_caps_at_zero(self):
        e = ex.Executor(make_view(), runner=lambda p: {"ok": True, "output": "y" * 8000},
                        context_archive_enabled=False)
        first = e.run("read_file", {})
        second = e.run("read_file", {})
        third = e.run("read_file", {})
        fourth = e.run("read_file", {})
        self.assertFalse(first.truncated)
        self.assertFalse(second.truncated)
        self.assertTrue(third.truncated)              # 只剩 4000
        self.assertEqual(len(third.output), 4000 + len(ex.TRUNCATE_NOTE))
        self.assertEqual(e._budget, 0)
        self.assertEqual(fourth.output, ex.TRUNCATE_NOTE)
        self.assertTrue(fourth.truncated)

    def test_short_output_does_not_truncate(self):
        e = ex.Executor(make_view(), runner=lambda p: {"ok": True, "output": "短"})
        out = e.run("read_file", {})
        self.assertFalse(out.truncated)
        self.assertEqual(e._budget, ex.TOOL_BUDGET - 1)


class CancelCase(unittest.TestCase):
    def test_aborted_signal_stops_before_running(self):
        signal = CancelSignal()
        signal.abort("操作者停止")
        called = []
        e = ex.Executor(make_view(), runner=lambda p: called.append(p) or {"ok": True, "output": "x"})
        with self.assertRaises(ex.ExecutionCancelled):
            e.run("read_file", {}, signal=signal)
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
