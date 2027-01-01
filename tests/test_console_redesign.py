# -*- coding: utf-8 -*-
"""控制台两栏改版的交互守卫：移除调参参考、think_max 自动保存、切卡保护。"""
import tempfile
import shutil
import sys
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_css, console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_css, console_en

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
RF = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
AP = (ROOT / "panel" / "assets" / "ui" / "actions-pool.js").read_text(encoding="utf-8")
ACTIONS = (ROOT / "panel" / "assets" / "ui" / "actions.js").read_text(encoding="utf-8")
STATUS = (ROOT / "panel" / "assets" / "ui" / "render-status.js").read_text(encoding="utf-8")
SANDBOX = (ROOT / "panel" / "assets" / "ui" / "sandbox.js").read_text(encoding="utf-8")
EN = console_en()
RENDER = (ROOT / "panel" / "assets" / "ui" / "render.js").read_text(encoding="utf-8")
TOOLTIP = (ROOT / "panel" / "assets" / "ui" / "tooltip.js").read_text(encoding="utf-8")
CSS = console_css()
TRUST = (ROOT / "panel" / "assets" / "ui" / "trust.js").read_text(encoding="utf-8")


class ConsoleRedesignBehaviorTest(unittest.TestCase):
    def test_tips_card_is_gone_and_refresh_is_inert(self):
        self.assertNotIn('id="tipsCard"', UI)
        self.assertNotIn('id="tipsList"', UI)
        # 兼容空入口不再用 $("#tipsCard") 等已删除 id，也不应请求接口。
        for ident in ("tipsCard", "tipsMeta", "tipsList"):
            self.assertNotIn(f'$("#{ident}")', STATUS)
            self.assertNotIn(f'getElementById("{ident}")', STATUS)
        self.assertIn("function renderTips() {}", STATUS)
        self.assertIn("async function refreshTips() {}", STATUS)
        self.assertNotIn("/api/tuning-reference", STATUS)
        self.assertNotIn("async function refreshTips() {", ACTIONS)

    def test_think_max_autosaves_without_old_button_handler(self):
        self.assertNotIn('id="sThinkMaxSave"', UI)
        self.assertNotIn("thinkMaxSaveBtn", ACTIONS)
        self.assertNotIn("sThinkMaxSave", ACTIONS)
        self.assertIn("async function saveThinkMax(role, rawValue)", RF)
        self.assertIn("think_max_tok: t", RF)
        self.assertIn("setTimeout(() => saveThinkMax(role, value), 900)", RF)
        self.assertIn('thinkMaxEl.addEventListener("blur"', RF)
        # 思考上限继续走原 /api/model/request-params 单字段接口，不经 doApply；语义不变。
        self.assertIn("/api/model/request-params", RF)

    def test_switching_models_asks_before_discarding_dirty_launch_params(self):
        self.assertIn("function formDirtySnapshot()", RF)
        self.assertIn('document.querySelectorAll("#paramsCard input[id], #paramsCard select[id], #filesCard input[id], #filesCard select[id]")', RF)
        self.assertIn('if (el.id === "sThinkMax") return;', RF)
        self.assertIn("function isFormDirty()", RF)
        self.assertIn('if (state.applyNote === "recommend") return true;', RF)
        msg = "当前模型有未保存的修改。是否先保存这些修改，再切换模型卡？"
        discard = "不保存这些修改并切换？"
        self.assertIn(msg, AP)
        self.assertIn(discard, AP)
        self.assertIn(f'"{msg}":', EN)
        self.assertIn(f'"{discard}":', EN)
        guard = "card.dataset.role !== state.selected"
        i = AP.index(guard)
        j = AP.index("state.selected = card.dataset.role;", i)
        self.assertLess(i, j)
        self.assertIn("isFormDirty()", AP[i:j])
        self.assertIn("window.confirm(T(", AP[i:j])
        self.assertIn("window.doSaveSettings()", AP[i:j])

    def test_harness_summary_is_updated_from_live_state_and_sandbox(self):
        self.assertIn('id="harnessSummary"', UI)
        self.assertIn('id="harnessSandbox"', UI)
        for key in ('id="harnessNet"', 'id="harnessSum"', 'id="harnessRounds"'):
            self.assertIn(key, UI)
        self.assertIn("function refreshHarnessSummary()", RF)
        self.assertIn("refreshHarnessSummary();", (ROOT / "panel" / "assets" / "ui" / "render.js").read_text(encoding="utf-8"))
        self.assertIn("function sandboxSummary(st)", SANDBOX)
        self.assertIn("sandboxSummary(st);", SANDBOX)

    def test_model_card_name_is_stable_and_chat_display_name_is_scoped(self):
        self.assertNotIn('<div class="m-alias">', RENDER, "模型卡下方重复别名行应删除")
        self.assertIn("const name = m.label;", RENDER, "模型卡名字用卡自己的名字")
        self.assertNotIn("m.display_name", RENDER,
                         "聊天显示名不应出现在模型卡渲染/重绘签名里")
        self.assertIn('editName.textContent = m.label || m.alias || m.role || "—"', RF,
                      "右栏「当前编辑」仍是模型卡自己的名字")
        self.assertIn('$("#sModelName").value = m.display_name || ""', RF,
                      "个性化设置里的显示名输入仍读写 display_name")
        self.assertIn('data-rename=', RENDER)
        self.assertIn("data-copy=", RENDER, "复制模型 ID 能力保留在顶部操作区")
        self.assertIn("const rename = ev.target.closest(\"[data-rename]\")", AP)
        self.assertIn('fetch("/api/model-name"', AP)
        self.assertIn("window.prompt(T(\"设置「{label}」在聊天页的显示名（留空恢复默认）\"", AP)
        self.assertIn('box.dataset.sig = ""', AP)
        for key in ("聊天显示名", "设置聊天页里的模型显示名（不改模型卡名字）", "复制模型 ID",
                    "设置「{label}」在聊天页的显示名（留空恢复默认）",
                    "已保存聊天显示名：{name}"):
            self.assertIn(f'"{key}":', EN, key)

    def test_excess_static_annotations_are_question_mark_help_dots(self):
        self.assertGreaterEqual(UI.count('class="help-dot"'), 30)
        self.assertIn('title="3 次采样取中位，短文本解码抽检；不代表长上下文速度"', UI)
        self.assertNotIn('<span class="hint" data-i18n="3 次采样取中位，短文本解码抽检；不代表长上下文速度">', UI)
        # 动态状态仍直接显示（保存结果、型号状态、错误），不藏进问号圈。
        for ident in ("applyNote", "thinkMaxHint", "visionHint", "mtpHint", "engramStatus", "promptHint"):
            self.assertIn(f'id="{ident}"', UI)
        self.assertIn('class="help-dot" id="trustToolsHint"', UI)
        self.assertIn('class="help-dot" id="samplingHint"', UI)
        self.assertNotIn('$("#trustToolsHint").textContent', (ROOT / "panel" / "assets" / "ui" / "trust.js").read_text(encoding="utf-8"))
        # 点击固定/再点或 Esc/点外面收起，Enter/Space 可键盘打开；capture 防止 summary 被顺带展开。
        self.assertIn('closest(".help-dot")', TOOLTIP)
        self.assertIn("function togglePinned(el)", TOOLTIP)
        self.assertIn("function clearPinned()", TOOLTIP)
        self.assertIn('e.key === "Escape"', TOOLTIP)
        self.assertIn('e.key !== "Enter" && e.key !== " "', TOOLTIP)
        self.assertIn('document.addEventListener("click", (e) => {', TOOLTIP)
        self.assertIn(".help-dot {", CSS)
        self.assertIn('white-space:normal', CSS.replace(" ", ""), "长说明应换行而不是被省略成一行")
        # 信任卡的「询问：只问高危 · 每轮限额：...」整段也必须是问号圈，而不是直接铺在卡面。
        self.assertIn('class="help-dot" id="trustLine"', UI)
        self.assertNotIn('$("#trustLine").innerHTML', TRUST)
        self.assertIn("trustLine.title = trustLineText", TRUST)
        self.assertIn('T("询问：{ask} · 每轮限额：{limits}"', TRUST)
        self.assertIn('"询问：{ask} · 每轮限额：{limits}":', EN)
        self.assertNotIn('"询问：<b>{ask}</b> · 每轮限额：{limits}":', EN)

    def test_state_exposes_experts_count_for_conditional_moe_fields(self):
        # 控制台条件展示读的是 /api/state 的 m.experts；此前 build_models 忘了下发，导致 MoE 参数永远被收进高级。
        sys.path.insert(0, str(ROOT / "panel"))
        from _gguf import build, kv_str, kv_u32
        import models
        tmp = Path(tempfile.mkdtemp(prefix="console-moe-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        path = tmp / "moe.gguf"
        path.write_bytes(build([], [
            kv_str("general.architecture", "qwen2moe"),
            kv_u32("qwen2moe.block_count", 32),
            kv_u32("qwen2moe.expert_count", 128),
        ]))
        info = models.build_models({"model": {"model": str(path)}})["base"]
        self.assertEqual(info["experts"], 128)
        dense = tmp / "dense.gguf"
        dense.write_bytes(build([], [
            kv_str("general.architecture", "qwen2"),
            kv_u32("qwen2.block_count", 32),
        ]))
        self.assertEqual(models.build_models({"model": {"model": str(dense)}})["base"]["experts"], 0)


if __name__ == "__main__":
    unittest.main()
