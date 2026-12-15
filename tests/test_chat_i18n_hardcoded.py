# -*- coding: utf-8 -*-
"""W4-22：聊天前端不能再新增「没包 I18N.t() 的用户可见中文」。

扫描 web/assets/chat/*.js（i18n.js 是词表本身，跳过）：
- 注释里的中文不算；
- 已经包 I18N.t()/T() 或 data-i18n* 的源文不算；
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

CJK = re.compile(r"[\u3400-\u9fff\u3000-\u303f\uff01-\uff60]")
I18N_CALL = re.compile(r"\b(?:I18N\.t|T)\(")
DATA_I18N = re.compile(r"data-i18n(?:-title|-placeholder)?=")

# 只允许具体行（按子串/正则），不要整文件放行，避免以后的新文案跟着漏过。
# 每条都写明为什么可以保留中文。
ALLOW = {
    "send.js": [
        # data-i18n 的键（不是展示文案）：语言切换时 I18N.apply() 会按它重译发送/排队按钮。
        re.compile(r"sendBtn\.dataset\.i18n = on \?"),
    ],
    "state.js": [
        # 新会话/默认工作区的历史哨兵，服务端 merge_ui_state 也按它识别；
        # 显示层用 convTitleText()/wsNameText() 翻译，存储值不能改。
        re.compile(r"const LEGACY_DEFAULTS = "),
    ],
    "agent-render.js": [
        # 本地 t() 是 I18N.t() 的兼容包装（无 I18N 环境回落源文），算已翻译。
        re.compile(r"(?<![\w$.])t\("),
        # 内部调试日志，不进 UI。
        re.compile(r'window\.uiLog\("\[agent\] 开关已开但回落到旧控制面：'),
    ],
    "pure.js": [
        # 这是给模型的系统提示 / 纯技术截断提示（语言设置里也说明技术文案保留原文）。
        # 权限标签值在别处经 I18N.t(label[...]) 翻译。
        re.compile(r'…（思考过长，已截断）'),
        re.compile(r'const label = \{ off: "关闭"'),
        re.compile(r'const dir = toolsChanged'),
        re.compile(r'let text = "（系统提示：本会话工具权限'),
        re.compile(r'text \+= nTools\.length'),
        re.compile(r'if \(removed\.length\) text \+='),
        re.compile(r'if \(added\.length\) text \+='),
        re.compile(r'text \+= "请只使用当前可用的工具'),
    ],
    "tools-policy.js": [
        # 这些是 I18N.t() 的键表（值在 UI 渲染时再翻译），不是直接显示的硬编码。
        re.compile(r"const KIND_LABEL ="),
        re.compile(r"const RISK_LABEL ="),
        re.compile(r"const TRUST_LABEL ="),
        re.compile(r"const ASK_LABEL ="),
        re.compile(r'never: "从不询问（高危除外）"'),
        re.compile(r"const PERM_LABEL ="),
        re.compile(r'off: "模型收不到任何工具"'),
        re.compile(r'read: "列目录 / 读文件 / 搜索"'),
        re.compile(r'write: "再加写文件、改文件、删除（限工作区）"'),
        re.compile(r'full: "再加执行命令，可访问工作区外"'),
    ],
    "tools-ui.js": [
        # 匹配后端工具结果的协议前缀（已写入/追加/修改），不是展示文案。
        re.compile(r"/\^已\(写入\|追加\|修改\)/"),
        re.compile(r"/已\(\?:写入\|追加\|修改\)"),
    ],
}


def strip_comments(text):
    """去掉 JS 注释但保留行号；字符串里的 http:// 之类不会误伤。"""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"(?m)(?<!:)//[^\n]*", "", text)


def allowed(name, line):
    return any(p.search(line) for p in ALLOW.get(name, ()))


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


if __name__ == "__main__":
    unittest.main()
