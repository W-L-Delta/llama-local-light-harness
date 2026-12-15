# -*- coding: utf-8 -*-
"""前端词表守卫（F-02/F-04/F-07）：重复键 / 死键 / 表驱动键。

为什么要有这层：
- `I18N.register()` 是 `EN[k] = map[k]`，重复键静默后者覆盖前者；
- `tests/test_frontend_refs.py` 只检查「用到的 key 存在」，不查重复、不查死键；
- 控制台大量文案是「表值经变量传给 T()」（TRUST_META / TIP_TEXT / SANDBOX_* 等），
  字面 `T("…")` 扫描看不到，需要显式断言表里的每个值都在词表里（F-02 的漏点正是这里）。

口径：
- 死键 = 词表里有、但本页的 HTML / JS / 共享脚本 / 后端动态文案都不再引用的键
  （测试、docs、README 不算消费者；死键测试本身不该养着死键）。
- 后端动态文案：控制台把服务端返回的 label/desc/tip 经 `T(raw)` 翻译，所以从
  `panel/**/*.py` 的字符串常量里收集候选（注释不算）。
"""
import ast
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT_DICT = ROOT / "web" / "assets" / "chat" / "i18n.js"
CONSOLE_DICTS = [
    ROOT / "panel" / "assets" / "ui" / "i18n-en.js",
    ROOT / "panel" / "assets" / "ui" / "i18n-advice.js",
]
KEY_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:')
ATTR_KEY = re.compile(r'data-i18n(?:-title|-placeholder)?="([^"]*)"')


def js_unescape(text: str) -> str:
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt == "n":
                out.append("\n"); i += 2; continue
            if nxt == "t":
                out.append("\t"); i += 2; continue
            if nxt in ('"', "'", "\\", "/"):
                out.append(nxt); i += 2; continue
            if nxt == "u" and i + 5 < len(text):
                try:
                    out.append(chr(int(text[i + 2:i + 6], 16))); i += 6; continue
                except ValueError:
                    pass
        out.append(ch); i += 1
    return "".join(out)


def parse_dict(paths):
    """返回 [(key, file, lineno)]（key 已按 JS 反转义）。"""
    rows = []
    for path in paths:
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            m = KEY_LINE.match(line)
            if m:
                rows.append((js_unescape(m.group(1)), path.name, no))
    return rows


def ref_variants(key: str):
    raw = key.replace("\n", "\\n").replace('"', '\\"')
    variants = {key, raw, key.replace('"', '\\"'), key.replace("\\", "\\\\")}
    return [v for v in variants if v]


def quoted_in(text: str, key: str) -> bool:
    for v in ref_variants(key):
        if ('"' + v + '"') in text or ("'" + v + "'") in text or ("`" + v + "`") in text:
            return True
    return False


def py_string_constants(paths):
    out = []
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                out.append(node.value)
    return out


def read_corpus(paths):
    return "\n".join(p.read_text(encoding="utf-8") for p in paths)


def table_values(src: str, name: str):
    """从 `const NAME = { ... };` 里取字符串值（label/desc 或全部 value）。"""
    m = re.search(r"(?:const|let|var)\s+" + re.escape(name) + r"\s*=\s*\{(.*?)\};", src, re.S)
    if not m:
        return []
    block = m.group(1)
    vals = []
    for key, val in re.findall(r'"((?:[^"\\]|\\.)*)"\s*:\s*"((?:[^"\\]|\\.)*)"', block):
        vals.append(js_unescape(key))
        vals.append(js_unescape(val))
    return vals


def trust_meta_values(src: str):
    m = re.search(r"const TRUST_META\s*=\s*\{(.*?)\};", src, re.S)
    if not m:
        return []
    block = m.group(1)
    vals = []
    for field in ("label", "desc"):
        vals += [js_unescape(v) for v in re.findall(field + r':\s*"((?:[^"\\]|\\.)*)"', block)]
    return vals


class DictionaryDuplicateTest(unittest.TestCase):
    def test_chat_dictionary_has_no_duplicate_keys(self):
        rows = parse_dict([CHAT_DICT])
        seen, dups = {}, []
        for key, fname, no in rows:
            if key in seen:
                dups.append(f"{key!r}: {seen[key]} 与 {fname}:{no}")
            else:
                seen[key] = f"{fname}:{no}"
        self.assertEqual(dups, [], "聊天词表重复键（后者会静默覆盖前者）：\n  " + "\n  ".join(dups))

    def test_console_dictionary_has_no_duplicate_keys(self):
        rows = parse_dict(CONSOLE_DICTS)
        seen, dups = {}, []
        for key, fname, no in rows:
            if key in seen:
                dups.append(f"{key!r}: {seen[key]} 与 {fname}:{no}")
            else:
                seen[key] = f"{fname}:{no}"
        self.assertEqual(dups, [], "控制台词表重复键（i18n-en.js 与 i18n-advice.js 共用一份 EN）：\n  "
                         + "\n  ".join(dups))


class DeadKeyTest(unittest.TestCase):
    def test_chat_dictionary_has_no_dead_keys(self):
        rows = parse_dict([CHAT_DICT])
        corpus = read_corpus(
            [ROOT / "web" / "chat.html", ROOT / "web" / "assets" / "i18n.js",
             ROOT / "panel" / "assets" / "ui" / "pick-file.js"]
            + sorted((ROOT / "web" / "assets" / "chat").glob("*.js"))
        )
        # 排除词表本身
        corpus = corpus.replace(CHAT_DICT.read_text(encoding="utf-8"), "")
        dead = []
        seen = set()
        for key, fname, no in rows:
            if key in seen:
                continue
            seen.add(key)
            if key == "SearXNG":
                continue
            # 聊天页可能把后端返回的动态文案经 T() 翻译（如工具类别标签）；
            # 这些值也在前面 JS 表里出现过，若只来自后端则单列提醒。
            if not quoted_in(corpus, key):
                dead.append(f"{fname}:{no} {key!r}")
        self.assertEqual(dead, [], "聊天词表死键（无 HTML/JS/共享脚本引用，请删或接线）：\n  " + "\n  ".join(dead))

    def test_console_dictionary_has_no_dead_keys(self):
        rows = parse_dict(CONSOLE_DICTS)
        console_files = [ROOT / "panel" / "ui.html"] + sorted(
            p for p in (ROOT / "panel" / "assets" / "ui").glob("*.js")
            if p not in CONSOLE_DICTS
        )
        corpus = read_corpus(console_files)
        # 后端动态文案：T(label)/T(desc)/T(tip) 的源值来自 Python 字符串
        backend_strings = py_string_constants(sorted((ROOT / "panel").rglob("*.py")))
        dead = []
        seen = set()
        for key, fname, no in rows:
            if key in seen:
                continue
            seen.add(key)
            if key == "SearXNG":
                continue
            if quoted_in(corpus, key):
                continue
            if any(key in s for s in backend_strings):
                continue
            dead.append(f"{fname}:{no} {key!r}")
        self.assertEqual(dead, [], "控制台词表死键（无 HTML/JS/后端动态文案引用，请删或接线）：\n  "
                         + "\n  ".join(dead))


class TableDrivenKeyTest(unittest.TestCase):
    """F-02：表驱动文案（值经变量传给 T()）必须全部有英文词条。"""

    def test_chat_label_tables_have_entries(self):
        rows = set(k for k, _, _ in parse_dict([CHAT_DICT]))
        policy = (ROOT / "web" / "assets" / "chat" / "tools-policy.js").read_text(encoding="utf-8")
        missing = []
        for name in ("KIND_LABEL", "RISK_LABEL", "TRUST_LABEL", "ASK_LABEL", "PERM_LABEL"):
            for val in table_values(policy, name):
                if val not in rows:
                    missing.append(f"{name}: {val!r}")
        self.assertEqual(missing, [], "聊天表驱动标签缺英文词条：\n  " + "\n  ".join(missing))

    def test_console_label_tables_have_entries(self):
        rows = set(k for k, _, _ in parse_dict(CONSOLE_DICTS))
        ui = ROOT / "panel" / "assets" / "ui"
        missing = []

        def check_table(file, name, values):
            for val in values:
                if val and val not in rows:
                    missing.append(f"{file}:{name}: {val!r}")

        trust = (ui / "trust.js").read_text(encoding="utf-8")
        check_table("trust.js", "TRUST_META", trust_meta_values(trust))
        check_table("trust.js", "TRUST_ASK_TEXT", table_values(trust, "TRUST_ASK_TEXT"))
        check_table("trust.js", "TRUST_TOOLS_TEXT", table_values(trust, "TRUST_TOOLS_TEXT"))
        status = (ui / "render-status.js").read_text(encoding="utf-8")
        check_table("render-status.js", "TIP_TEXT", table_values(status, "TIP_TEXT"))
        sandbox = (ui / "sandbox.js").read_text(encoding="utf-8")
        check_table("sandbox.js", "SANDBOX_LEVEL_TEXT", table_values(sandbox, "SANDBOX_LEVEL_TEXT"))
        check_table("sandbox.js", "SANDBOX_FEATURE_TEXT", table_values(sandbox, "SANDBOX_FEATURE_TEXT"))
        self.assertEqual(missing, [], "控制台表驱动文案缺英文词条（英文界面会漏中文）：\n  "
                         + "\n  ".join(missing))

    def test_render_card_translates_trust_meta_and_auto_label(self):
        """F-02 回归：render-card.js 不能再把 TRUST_META / 后端 label 原样插进英文模板。"""
        src = (ROOT / "panel" / "assets" / "ui" / "render-card.js").read_text(encoding="utf-8")
        self.assertIn('T((TRUST_META[autoTrust] || {}).label || "")', src)
        self.assertIn('T((TRUST_META[cur] || {}).desc || "")', src)
        self.assertIn('T((TRUST_META[v] || {}).desc || "")', src)
        self.assertIn("esc(T(autoInfo.label || autoInfo.level))", src)


if __name__ == "__main__":
    unittest.main()
