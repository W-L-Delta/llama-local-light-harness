# -*- coding: utf-8 -*-
"""W4-22 / F-05：聊天前端（JS + chat.html 初值）不能再新增「没包 I18N.t() 的界面可见中文」。

扫描 web/assets/chat/*.js（i18n.js 是词表本身，跳过）与 web/chat.html：
- 注释里的中文不算；
- 已经包 I18N.t()/T() 或 data-i18n* 的源文不算；
- HTML：文本节点的中文必须落在带 data-i18n 且键等于该文本的元素里；title/placeholder
  等属性的中文必须有对应的 data-i18n-title/-placeholder（防止首屏英文模式闪中文）；
- 下面白名单只保留两类东西：
  1. 服务端/历史数据的哨兵与翻译键表（不能翻译，否则会破坏语义）；
  2. 纯技术文案（协议匹配 / 系统提示 / 调试日志，不直接显示成 UI 文案）。

新增中文 UI 文案请用 I18N.t("原中文") 并在 web/assets/chat/i18n.js 补英文。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
CHAT_HTML = ROOT / "web" / "chat.html"

CJK = re.compile(r"[\u3400-\u9fff\u3000-\u303f\uff01-\uff60]")
I18N_CALL = re.compile(r"\b(?:I18N\.t|T)\(")
DATA_I18N = re.compile(r"data-i18n(?:-title|-placeholder)?=")
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
HTML_TOKEN = re.compile(r"<[^>]+>|[^<]+", re.S)
ATTR = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*"([^"]*)"', re.S)
VOID_TAGS = {"meta", "link", "img", "input", "br", "hr", "source", "area", "base", "col", "embed", "param", "track", "wbr"}
I18N_ATTRS = {"data-i18n", "data-i18n-title", "data-i18n-placeholder"}
# 纯符号按钮/图标（＋ / × / ✎ …）不需要翻译
SYMBOL_ONLY = re.compile(r"^[\s＋\-—×✎⚙▣·…]+$")

# 只允许具体行（按子串/正则），不要整文件放行，避免以后的新文案跟着漏过。
# 每条都写明为什么可以保留中文。
ALLOW = {
    "send.js": [
        # data-i18n 的键（不是展示文案）：语言切换时 I18N.apply() 会按它重译发送/排队按钮。
        re.compile(r"sendBtn\.dataset\.i18n = (?:on|active) \?"),
    ],
    "state.js": [
        # 新会话/默认工作区的历史哨兵，服务端 merge_ui_state 也按它识别；
        # 显示层用 convTitleText()/wsNameText() 翻译，存储值不能改。
        re.compile(r"const LEGACY_DEFAULTS = "),
    ],
    "agent-render.js": [
        # 本地 t() 是 I18N.t() 的兼容包装（无 I18N 环境回落源文），算已翻译。
        re.compile(r"(?<![\w$.])t\("),
    ],
    "tools-policy.js": [
        # 这些是 I18N.t() 的键表（值在 UI 渲染时再翻译），不是直接显示的硬编码。
        re.compile(r"const KIND_LABEL ="),
        re.compile(r"const RISK_LABEL ="),
        re.compile(r"const TRUST_LABEL ="),
        re.compile(r"const ASK_LABEL ="),
        re.compile(r'never: "从不询问（越界/超限仍问）"'),
        re.compile(r"const PERM_LABEL ="),
        re.compile(r'off: "模型收不到任何工具"'),
        re.compile(r'read: "列目录 / 读文件 / 搜索"'),
        re.compile(r'write: "再加写文件、改文件、删除（限工作区）"'),
        re.compile(r'full: "再加执行命令，可访问工作区外"'),
    ],
    "tools-ui.js": [
        # 匹配后端工具结果的协议前缀（已写入/追加/修改），不是展示文案。
        re.compile(r"/已\(\?:写入\|追加\|修改\)"),
    ],
}


def strip_comments(text):
    """去掉 JS 注释但保留行号；字符串里的 http:// 之类不会误伤。"""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"(?m)(?<!:)//[^\n]*", "", text)


def allowed(name, line):
    return any(p.search(line) for p in ALLOW.get(name, ()))


def html_offenders(html):
    """聊天页初值守卫：文本/属性里的中文必须挂上对应 data-i18n*，否则英文首屏会闪中文。"""
    text = HTML_COMMENT.sub("", html)
    out = []
    stack = []
    for m in HTML_TOKEN.finditer(text):
        tok = m.group(0)
        line = text.count("\n", 0, m.start()) + 1
        if not tok.startswith("<"):
            if not CJK.search(tok) or SYMBOL_ONLY.match(tok.strip()):
                continue
            parent = stack[-1] if stack else None
            if not parent:
                out.append("chat.html:%d: 裸文本 %r" % (line, tok.strip()))
                continue
            tag, attrs = parent
            key = attrs.get("data-i18n")
            if key is None or key != tok.strip():
                out.append("chat.html:%d: <%s> 文本 %r 没有 data-i18n（或键不匹配）" % (line, tag, tok.strip()))
            continue
        closing = tok.startswith("</")
        selfclose = tok.rstrip().endswith("/>")
        name = re.match(r"</?\s*([a-zA-Z0-9]+)", tok)
        name = name.group(1).lower() if name else ""
        if closing:
            if stack and stack[-1][0] == name:
                stack.pop()
            continue
        attrs = dict(ATTR.findall(tok))
        for attr, val in attrs.items():
            if attr in I18N_ATTRS or not CJK.search(val):
                continue
            want = {"title": "data-i18n-title", "placeholder": "data-i18n-placeholder"}.get(attr)
            key = attrs.get(want) if want else None
            if key is None or key != val:
                out.append("chat.html:%d: <%s %s=%r> 没有对应 data-i18n*（或键不匹配）" % (line, name, attr, val))
        if name in VOID_TAGS or selfclose:
            continue
        stack.append((name, attrs))
    return out


class ChatHardcodedChineseTest(unittest.TestCase):
    def test_no_new_hardcoded_chinese(self):
        offenders = []
        for path in sorted(CHAT.glob("*.js")):
            if path.name == "i18n.js":
                continue
            text = strip_comments(path.read_text(encoding="utf-8", errors="replace"))
            for no, line in enumerate(text.splitlines(), 1):
                if not CJK.search(line):
                    continue
                if I18N_CALL.search(line) or DATA_I18N.search(line) or allowed(path.name, line):
                    continue
                offenders.append("%s:%d: %s" % (path.name, no, line.strip()))
        self.assertEqual(
            [], offenders,
            "聊天前端还有未包 I18N.t() 的中文（新增请补词表，确实保留请进 ALLOW）：\n"
            + "\n".join(offenders),
        )

    def test_html_initial_values_are_localized(self):
        """F-05：chat.html 的初值中文必须挂 data-i18n*，英文首屏/未就绪时不闪中文。"""
        offenders = html_offenders(CHAT_HTML.read_text(encoding="utf-8"))
        self.assertEqual(
            [], offenders,
            "chat.html 里这些中文不会随语言切换（请补 data-i18n*）：\n" + "\n".join(offenders),
        )


if __name__ == "__main__":
    unittest.main()
