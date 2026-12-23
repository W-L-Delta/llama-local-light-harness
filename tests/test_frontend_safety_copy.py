# -*- coding: utf-8 -*-
"""P2 前端安全文案 / 初值 / 动态接管守卫（S-04 / S-05=F-10 / F-01 / F-05）。

- S-04：控制台必须明确「L1 只做文件隔离、仍不隔离网络；Linux L1 的 shell 仍可访问本机回环 API；
  L1 生效时自动生成 [panel] token 并自动登录，沙箱内读不到该口令，要网络隔离用 L2/L3」；
  L1 的级别名仍是「文件隔离」，旧「默认未设 token 等同控制面」的说明不再出现；
- S-05/F-10：聊天页 never 文案对齐 C 方案（工作区内写/删/shell 不问；仅越界路径+超限强制确认），
  聊天 UI ↔ i18n 词表 ↔ 硬编码 ALLOW ↔ 后端注释一致，旧 B 文案不再出现；
- F-01：动态节点打上 `data-i18n-dynamic`，避免 I18N.apply 覆盖；
- F-05：chat.html 初值有 data-i18n*（详见 test_chat_i18n_hardcoded）。
"""
import re
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_en, render_card_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_en, render_card_source

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
UI = ROOT / "panel" / "assets" / "ui"
I18N_EN = console_en()
CHAT_I18N = (CHAT / "i18n.js").read_text(encoding="utf-8")
TOOLS_POLICY = (CHAT / "tools-policy.js").read_text(encoding="utf-8")
TOOLS_UI = (CHAT / "tools-ui.js").read_text(encoding="utf-8")
CHAT_HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
UI_HTML = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
SANDBOX_JS = (UI / "sandbox.js").read_text(encoding="utf-8")
APPROVAL_PY = (ROOT / "panel" / "core" / "approval.py").read_text(encoding="utf-8")
SHELLGUARD_PY = (ROOT / "panel" / "core" / "shellguard.py").read_text(encoding="utf-8")

L1_WARNING = (
    "L1 只做文件隔离、不隔离网络：Linux 下 L1 的 shell 仍可访问本机回环（含面板 API "
    "127.0.0.1:8090）。L1 生效时面板会自动生成访问口令 [panel] token（已有显式值则保留）"
    "并让浏览器自动登录；沙箱内读不到该口令，L1 调面板 API 需要凭据。需要网络隔离仍请用 "
    "L2/L3，共享主机仍建议自设 [panel] token。"
)
# 旧「未设 token 等同控制面」表述的识别片段；新提示与文档里都不应再出现。
OLD_L1_PHRASES = (
    "等同于控制面", "默认未设 [panel] token", "默认无 token 时等于控制面",
    "默认未设 token", "自行批准待审批操作",
)
ARCH_WARNING = (
    "当前 Linux 架构 {arch} 没有 seccomp 系统调用表：L2/L3 不可用（会报「seccomp 不支持当前架构」），"
    "L1 也无法安装 setsid/setpgid 过滤，仅剩 Landlock 文件隔离；需要网络隔离或系统调用加固请使用 x86_64 Linux。"
)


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
    """S-04：控制台明确 L1 边界（仅文件隔离、仍不隔离网络；自动生成 token + 自动登录，沙箱读不到，要隔离用 L2/L3）。"""

    def test_console_html_shows_l1_warning(self):
        # 控制台改版把静态风险说明收进问号圈的 title；data-i18n-title 负责语言切换。
        self.assertIn('data-i18n-title="%s"' % L1_WARNING, UI_HTML)
        self.assertIn('title="%s"' % L1_WARNING, UI_HTML)
        self.assertIn('"%s":' % L1_WARNING, I18N_EN)
        m = re.search(r'"%s"\s*:\s*"([^"]+)"' % re.escape(L1_WARNING), I18N_EN)
        self.assertIsNotNone(m, "缺 L1 风险提示英文词条")
        en = m.group(1)
        self.assertNotRegex(en, r"[\u4e00-\u9fff]", "英文词条不能残留中文")
        for needle in ("does not isolate the network", "panel API", "127.0.0.1:8090",
                       "auto-generates", "access token", "auto-login", "sandbox cannot read",
                       "L2/L3", "[panel] token", "shared hosts"):
            self.assertIn(needle, en)
        for needle in ("不隔离网络", "127.0.0.1:8090", "自动生成", "自动登录",
                       "沙箱内读不到", "L2/L3", "共享主机", "[panel] token"):
            self.assertIn(needle, L1_WARNING)
        for old in OLD_L1_PHRASES:
            self.assertNotIn(old, L1_WARNING, "中文 L1 提示仍残留旧表述：" + old)
            self.assertNotIn(old, en, "英文词条不应带旧中文表述：" + old)
        # 旧英文「未设 token 等同控制面」的说法不能留
        self.assertNotIn("equivalent to the control plane", en)
        self.assertNotIn("control plane", en)

    def test_sandbox_js_repeats_warning_in_status_and_accept_confirm(self):
        self.assertIn(L1_WARNING, SANDBOX_JS)
        self.assertIn("req === \"L1\" || eff === \"L1\"", SANDBOX_JS)
        # 降级确认框里也要带上（L1 请求/实际级别）
        self.assertIn("T(L1_WARNING)", SANDBOX_JS)
        self.assertGreaterEqual(SANDBOX_JS.count("T(L1_WARNING)"), 2)

    def test_l1_semantics_unchanged_in_level_table(self):
        # L1 仍是「文件隔离」级别，不改成 L2/网络隔离（只改提示与自动口令，不改级别语义）
        self.assertIn('L1: "文件隔离"', SANDBOX_JS)
        self.assertIn('"文件隔离": "File isolation"', I18N_EN)
        self.assertIn('data-i18n="文件隔离"', UI_HTML)
        self.assertIn('<option value="L1"', UI_HTML)

    def test_old_l1_warning_replaced_everywhere(self):
        docs = [ROOT / "docs" / "CONFIG.md", ROOT / "docs" / "USAGE.md",
                ROOT / "docs" / "TOOLS.md", ROOT / "docs" / "ARCHITECTURE.md",
                ROOT / "scripts" / "llama.conf.example.ini"]
        targets = [("sandbox.js", SANDBOX_JS), ("ui.html", UI_HTML),
                   ("i18n-en-console.js", I18N_EN)]
        for path in docs:
            targets.append((path.name, path.read_text(encoding="utf-8")))
        for name, text in targets:
            for old in OLD_L1_PHRASES:
                self.assertNotIn(old, text, f"{name} 仍残留旧 L1 提示：{old}")
        for name, text in (("sandbox.js", SANDBOX_JS), ("ui.html", UI_HTML),
                           ("i18n-en-console.js", I18N_EN)):
            self.assertIn(L1_WARNING, text, f"{name} 缺新 L1 提示")

    def test_arch_warning_key_and_english_table(self):
        """L5：非 x86_64 Linux 的 seccomp 架构警告必须与英文词条完全一致。"""
        self.assertIn(ARCH_WARNING, SANDBOX_JS)
        self.assertIn('"%s":' % ARCH_WARNING, I18N_EN)
        m = re.search(r'"%s"\s*:\s*"([^"]+)"' % re.escape(ARCH_WARNING), I18N_EN)
        self.assertIsNotNone(m, "缺 Linux 架构警告英文词条")
        en = m.group(1)
        self.assertNotRegex(en, r"[\u4e00-\u9fff]")
        for needle in ("seccomp", "x86_64", "L2/L3", "setsid/setpgid", "Landlock"):
            self.assertIn(needle, en)
        self.assertIn("{arch}", en)


class DynamicI18nOwnerTest(unittest.TestCase):
    """F-01：动态文案/标题的写入方都要打 data-i18n-dynamic；静态初值走 data-i18n*。"""

    def test_dynamic_writers_mark_nodes(self):
        checks = [
            ("render-sidebar.js", 'head.setAttribute("data-i18n-dynamic", "1")'),
            ("render-sidebar.js", 'chipFolder.setAttribute("data-i18n-dynamic", "1")'),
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
        for key in ("正在读取服务端会话…", "连接中…", "≠ 本会话原模型", "关闭", "当前工作区目录（只读）"):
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
    """投影校验「只警告、不阻止」：UI/i18n 文案与后端行为一致。"""

    def test_create_card_label_says_warning_not_rejected(self):
        rc = render_card_source()
        self.assertIn('T("视觉投影（自动匹配；可手动改，校验不通过只警告）")', rc)
        self.assertNotIn("校验不通过会被拒绝", rc)
        self.assertIn('"视觉投影（自动匹配；可手动改，校验不通过只警告）": "Vision projector (auto-matched; editable, validation only warns)"',
                      I18N_EN)

    def test_generic_projector_hint_mentions_gguf_dimension_check(self):
        rc = render_card_source()
        key = "通用投影（名字里不含模型信息）：会读取 GGUF 校验维度；不匹配只警告，仍可保存"
        self.assertIn('T("%s")' % key, rc)
        self.assertIn('"%s":' % key, I18N_EN)
        # 名字不匹配不再拦截创建；后端名字/维度只作为 warning
        self.assertIn("仍可使用", (ROOT / "panel" / "api" / "post_models_cards.py").read_text(encoding="utf-8"))
        self.assertIn("仍可使用", (ROOT / "panel" / "modelcards_fields.py").read_text(encoding="utf-8"))
        self.assertIn("投影与模型名不匹配", (ROOT / "panel" / "modelcards_fields.py").read_text(encoding="utf-8"))

    def test_vision_reason_text_translates_warning_reasons(self):
        render = (UI / "render.js").read_text(encoding="utf-8")
        self.assertIn("投影维度与模型不匹配（{proj} ≠ {embd}），仍可使用：{file}", render)
        self.assertIn("投影与模型名不匹配，仍可使用：{file}", render)
        self.assertIn("视觉可用（{file}，维度匹配）", render)
        self.assertIn('"投影维度与模型不匹配（{proj} ≠ {embd}），仍可使用：{file}": "Projector dimensions do not match the model ({proj} ≠ {embd}), but it can still be used: {file}"',
                      I18N_EN)
        self.assertIn('"投影与模型名不匹配，仍可使用：{file}": "Projector name doesn\'t match the model, but it can still be used: {file}"',
                      I18N_EN)
        self.assertIn('"视觉可用（{file}，维度匹配）": "Vision available ({file}; dimensions match)"', I18N_EN)


if __name__ == "__main__":
    unittest.main()
