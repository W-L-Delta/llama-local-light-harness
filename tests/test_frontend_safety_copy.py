# -*- coding: utf-8 -*-
"""P2 前端安全文案 / 初值 / 动态接管守卫（S-04 / S-05=F-10 / F-01 / F-05）。

- S-04：控制台必须明确「L1 只做文件隔离、不隔离网络；Linux L1 的 shell 可访问本机面板 API」，
  但**不改变 L1 语义**（只加提示，不改后端/沙箱级别）；
- S-05/F-10：聊天页 never 文案对齐 C 方案（工作区内写/删/shell 不问；仅越界路径+超限强制确认），
  聊天 UI ↔ i18n 词表 ↔ 硬编码 ALLOW ↔ 后端注释一致，旧 B 文案不再出现；
- F-01：动态节点打上 `data-i18n-dynamic`，避免 I18N.apply 覆盖；
- F-05：chat.html 初值有 data-i18n*（详见 test_chat_i18n_hardcoded）。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
UI = ROOT / "panel" / "assets" / "ui"
I18N_EN = (UI / "i18n-en.js").read_text(encoding="utf-8")
CHAT_I18N = (CHAT / "i18n.js").read_text(encoding="utf-8")
TOOLS_POLICY = (CHAT / "tools-policy.js").read_text(encoding="utf-8")
TOOLS_UI = (CHAT / "tools-ui.js").read_text(encoding="utf-8")
CHAT_HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
UI_HTML = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
SANDBOX_JS = (UI / "sandbox.js").read_text(encoding="utf-8")
APPROVAL_PY = (ROOT / "panel" / "core" / "approval.py").read_text(encoding="utf-8")
SHELLGUARD_PY = (ROOT / "panel" / "core" / "shellguard.py").read_text(encoding="utf-8")

L1_WARNING = "L1 仅做文件隔离、不隔离网络；Linux 下 L1 的 shell 可访问本机面板 API（默认无 token 时等于控制面）。"


class NeverCopyTest(unittest.TestCase):
    """S-05/F-10：聊天页 never 文案与 C 方案一致。"""

    def test_chat_ask_label_uses_c_scheme_wording(self):
        self.assertIn('never: "从不询问（越界/超限仍问）"', TOOLS_POLICY)
        self.assertNotIn("高危除外", TOOLS_POLICY)
        self.assertIn('"从不询问（越界/超限仍问）":', CHAT_I18N)
        self.assertNotIn("从不询问（高危除外）", CHAT_I18N)
        # 英文词条不能是中文源文（漏译）
        m = re.search(r'"从不询问（越界/超限仍问）"\s*:\s*"([^"]+)"', CHAT_I18N)
        self.assertIsNotNone(m)
        self.assertNotRegex(m.group(1), r"[\u4e00-\u9fff]")

    def test_tools_ui_never_and_shell_hints_follow_c_scheme(self):
        self.assertIn("工作区内写 / 删 / 执行命令都不再弹窗，只有越界路径（以及某个工具超过本轮限额时）仍会确认。",
                      TOOLS_UI)
        self.assertIn("执行命令默认不再确认（只有超过本轮限额才会问）", TOOLS_UI)
        self.assertNotIn("但越界写 / 删除 / 执行命令属于高危，仍会各确认一次", TOOLS_UI)
        self.assertNotIn("各确认一次", TOOLS_UI)
        # shell 提示按策略分支，always/risk 才说「每次都确认」
        self.assertIn('pol.ask === "always" || pol.ask === "risk"', TOOLS_UI)
        # 对应中英词条都在词表里
        for key in ("这张卡设为「从不询问」；工作区内写 / 删 / 执行命令都不再弹窗，只有越界路径（以及某个工具超过本轮限额时）仍会确认。",
                    "这张卡设为「从不询问」：执行命令默认不再确认（只有超过本轮限额才会问）；执行记录写入审计日志 panel/data/shell-audit.log",
                    "本等级下「执行命令」同类只问一次；超过本轮限额后每次都会确认；执行记录写入审计日志 panel/data/shell-audit.log"):
            self.assertIn('"%s":' % key, CHAT_I18N, key)

    def test_hardcoded_allowlist_no_longer_whitelists_old_b_copy(self):
        allow = (ROOT / "tests" / "test_chat_i18n_hardcoded.py").read_text(encoding="utf-8")
        self.assertNotIn("从不询问（高危除外）", allow)
        self.assertNotIn("高危除外", allow)
        self.assertIn("从不询问（越界/超限仍问）", allow)
        self.assertNotIn('re.compile(r\'never: "从不询问（高危除外）"\')', allow)

    def test_backend_docstrings_match_c_scheme(self):
        self.assertNotIn("高危不能静默", APPROVAL_PY)
        self.assertIn("C 方案", APPROVAL_PY)
        self.assertIn("越界路径每次都要确认", APPROVAL_PY)
        self.assertNotIn("也会强制弹一次确认", SHELLGUARD_PY)
        self.assertIn("C 方案", SHELLGUARD_PY)

    def test_approval_behaviour_entry_points_still_exist(self):
        """行为不动：越界路径先于 ask 判断；never 提前返回（只改注释/文案）。"""
        self.assertIn('if ask == "never":', APPROVAL_PY)
        self.assertIn("outside_paths", APPROVAL_PY)
        self.assertLess(APPROVAL_PY.index("outside_paths"), APPROVAL_PY.index('if ask == "never":'))


class SandboxRiskCopyTest(unittest.TestCase):
    """S-04：控制台明确 L1 风险（仅文件隔离、不隔离网络；Linux L1 shell 可达面板 API）。"""

    def test_console_html_shows_l1_warning(self):
        self.assertIn('data-i18n="%s"' % L1_WARNING, UI_HTML)
        self.assertIn(">%s<" % L1_WARNING, UI_HTML)
        self.assertIn('"%s":' % L1_WARNING, I18N_EN)
        m = re.search(r'"%s"\s*:\s*"([^"]+)"' % re.escape(L1_WARNING), I18N_EN)
        self.assertIsNotNone(m, "缺 L1 风险提示英文词条")
        self.assertIn("not the network", m.group(1))
        self.assertIn("panel API", m.group(1))

    def test_sandbox_js_repeats_warning_in_status_and_accept_confirm(self):
        self.assertIn(L1_WARNING, SANDBOX_JS)
        self.assertIn("req === \"L1\" || eff === \"L1\"", SANDBOX_JS)
        # 降级确认框里也要带上（L1 请求/实际级别）
        self.assertIn("T(L1_WARNING)", SANDBOX_JS)
        self.assertGreaterEqual(SANDBOX_JS.count("T(L1_WARNING)"), 2)

    def test_l1_semantics_unchanged_in_level_table(self):
        # L1 仍是「文件隔离」级别，不改成 L2/网络隔离（S-04 只改提示，不改语义）
        self.assertIn('L1: "L1 文件隔离"', SANDBOX_JS)
        self.assertIn('"L1 文件隔离": "L1 file isolation"', I18N_EN)
        self.assertIn('data-i18n="L1 文件隔离"', UI_HTML)
        self.assertIn('<option value="L1"', UI_HTML)


class DynamicI18nOwnerTest(unittest.TestCase):
    """F-01：动态文案/标题的写入方都要打 data-i18n-dynamic；静态初值走 data-i18n*。"""

    def test_dynamic_writers_mark_nodes(self):
        checks = [
            ("render-sidebar.js", 'head.setAttribute("data-i18n-dynamic", "1")'),
            ("render-sidebar.js", 'chipFolder.setAttribute("data-i18n-dynamic", "1")'),
            ("render-sidebar.js", 'chipListing.setAttribute("data-i18n-dynamic", "1")'),
            ("tools-policy.js", 'btn.setAttribute("data-i18n-dynamic", "1")'),
            ("render-ctx.js", 'el.setAttribute("data-i18n-dynamic", "1")'),
            ("settings.js", 'migBtn.setAttribute("data-i18n-dynamic", "1")'),
            ("state.js", 'el.setAttribute("data-i18n-dynamic", "1")'),
            ("render.js", 'stat.setAttribute("data-i18n-dynamic", "1")'),
            ("i18n.js", "function isDynamic(el)"),
            ("i18n.js", 'el.classList.contains("busy")'),
            ("i18n.js", "el.disabled === true"),
        ]
        for rel, needle in checks:
            path = (ROOT / "web" / "assets" / "i18n.js") if rel == "i18n.js" else (CHAT / rel)
            self.assertIn(needle, path.read_text(encoding="utf-8"), f"{rel} 缺 {needle}")

    def test_chat_html_initial_values_are_wired(self):
        for key in ("正在读取服务端会话…", "连接中…", "≠ 本会话原模型", "关闭", "清单 关", "当前工作区目录（只读）"):
            self.assertIn('data-i18n="%s"' % key if key != "当前工作区目录（只读）" else 'data-i18n-title="%s"' % key,
                          CHAT_HTML, f"chat.html 初值缺 data-i18n*：{key}")
        # 动态标记的初始节点仍保留 data-i18n*（首屏可译，运行时由写入方接管）
        self.assertIn('id="convHead" data-i18n="会话"', CHAT_HTML)
        self.assertIn('id="btnPerm"', CHAT_HTML)


class DefaultNameWritePathTest(unittest.TestCase):
    """F-03：默认工作区名 / 工作区空名 / 副本标题的写路径必须落中文哨兵。"""

    def test_write_paths_store_sentinels(self):
        state = (CHAT / "state.js").read_text(encoding="utf-8")
        sidebar = (CHAT / "render-sidebar.js").read_text(encoding="utf-8")
        ws_js = (CHAT / "workspaces.js").read_text(encoding="utf-8")
        events = (CHAT / "events.js").read_text(encoding="utf-8")
        self.assertIn("name: name || LEGACY_DEFAULTS.wsName", state)
        self.assertIn("name: w.name || LEGACY_DEFAULTS.wsName", state)
        self.assertIn("newWs(LEGACY_DEFAULTS.wsDefault", state)
        self.assertIn("function copyConvTitle(c)", state)
        self.assertIn("window.copyConvTitle = copyConvTitle;", state)
        self.assertIn("newWs(window.LEGACY_DEFAULTS.wsDefault, dst)", ws_js)
        self.assertIn("window.LEGACY_DEFAULTS.wsName", events)
        self.assertIn("createWorkspace(window.LEGACY_DEFAULTS.wsDefault)", sidebar)
        self.assertIn("copy.title = copyConvTitle(c);", sidebar)
        self.assertIn("val === wsNameText(w)", sidebar, "重命名未改动时应保留哨兵")
        self.assertIn("box.name === I18N.t(\"新会话\")", sidebar, "接受翻译后的默认标题应保留哨兵")
        self.assertNotIn('I18N.t("默认工作区")', sidebar, "创建默认工作区不该把翻译名写进存储")
        self.assertNotIn('w.name = box.name || I18N.t("工作区")', sidebar)


class B08VisionCopyTest(unittest.TestCase):
    """B-08 收尾：投影校验现在是「拒绝」而不是「警告」，UI/i18n 文案与后端行为一致。"""

    def test_create_card_label_says_rejected_not_warns(self):
        rc = (UI / "render-card.js").read_text(encoding="utf-8")
        self.assertIn('T("视觉投影（自动匹配；可手动改，校验不通过会被拒绝）")', rc)
        self.assertNotIn("不匹配会警告", rc)
        self.assertIn('"视觉投影（自动匹配；可手动改，校验不通过会被拒绝）": "Vision projector (auto-matched; editable, rejected if validation fails)"',
                      I18N_EN)
        self.assertNotIn("不匹配会警告", I18N_EN)
        self.assertNotIn("mismatch warns", I18N_EN)

    def test_generic_projector_hint_mentions_gguf_dimension_check(self):
        rc = (UI / "render-card.js").read_text(encoding="utf-8")
        key = "通用投影（名字里不含模型信息）：保存/自动配对时会读取 GGUF 校验维度；读不出维度或维度不一致会被拒绝"
        self.assertIn('T("%s")' % key, rc)
        self.assertNotIn("加载时由 llama-server 校验维度", rc)
        self.assertNotIn("加载时由 llama-server 校验维度", I18N_EN)
        self.assertIn('"%s":' % key, I18N_EN)
        self.assertIn("rejected", I18N_EN)
        # 通用投影只放行名字；真正校验在保存/自动配对时读 GGUF 维度
        self.assertIn('if (!m) return true;', rc)
        self.assertIn("读取 GGUF 元数据失败", (ROOT / "panel" / "api" / "post_models.py").read_text(encoding="utf-8"))
        self.assertIn("投影维度与模型不匹配（%d ≠ %d），已禁用：%s",
                      (ROOT / "panel" / "modelcards_build.py").read_text(encoding="utf-8"))

    def test_vision_reason_text_translates_new_dimension_reasons(self):
        render = (UI / "render.js").read_text(encoding="utf-8")
        self.assertIn("投影维度与模型不匹配（{proj} ≠ {embd}），已禁用：{file}", render)
        self.assertIn("视觉可用（{file}，维度匹配）", render)
        self.assertIn('"投影维度与模型不匹配（{proj} ≠ {embd}），已禁用：{file}": "Projector dimensions do not match the model ({proj} ≠ {embd}); disabled: {file}"',
                      I18N_EN)
        self.assertIn('"视觉可用（{file}，维度匹配）": "Vision available ({file}; dimensions match)"', I18N_EN)
        # 旧格式（只有「视觉可用（file）」）仍兼容
        self.assertIn("视觉可用（{file}）", render)
        self.assertIn('"视觉可用（{file}）": "Vision available ({file})"', I18N_EN)


if __name__ == "__main__":
    unittest.main()
