# -*- coding: utf-8 -*-
"""前端词表守卫（F-02/F-04/F-07）：重复键 / 死键 / 表驱动键。

为什么要有这层：
- `I18N.register()` 是 `EN[k] = map[k]`，重复键静默后者覆盖前者；
- `tests/test_frontend_refs.py` 只检查「用到的 key 存在」，不查重复、不查死键；
- 控制台大量文案是「表值经变量传给 T()」（TRUST_META / SANDBOX_* 等），
  字面 `T("…")` 扫描看不到，需要显式断言表里的每个值都在词表里（F-02 的漏点正是这里）。

口径：
- 死键 = 词表里有、但本页的 HTML / JS / 共享脚本 / 后端动态文案都不再引用的键
  （测试、docs、README 不算消费者；死键测试本身不该养着死键）。
- 后端动态文案：控制台把服务端返回的 label/desc/tip 经 `T(raw)` 翻译，所以从
  `panel/**/*.py` 的非 docstring 字符串常量里收集候选（注释、文档字符串不算），
  且只有**整串相等**才算引用——更长说明里碰巧含某个短 key 的子串不能养着死键（QA-10）。
"""
import ast
import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 聊天页词表：i18n.js 为主表，上下文面板词条单放 i18n-context.js（避免主表超过单文件 40KB）。
CHAT_DICTS = [
    ROOT / "web" / "assets" / "chat" / "i18n.js",
    ROOT / "web" / "assets" / "chat" / "i18n-context.js",
]
# 控制台词表按主题拆分：i18n-en.js（界面/外壳/模型卡/参数）→ i18n-en-console.js
# （推荐/信任/沙箱/状态/日志/精调/改版）→ i18n-advice.js（动作/提示长句），
# 由 ui/i18n.js 依次注册到同一份 EN；重复键/死键/表驱动检查必须覆盖全部文件。
CONSOLE_DICTS = [
    ROOT / "panel" / "assets" / "ui" / "i18n-en.js",
    ROOT / "panel" / "assets" / "ui" / "i18n-en-console.js",
    ROOT / "panel" / "assets" / "ui" / "i18n-en-assets.js",
    ROOT / "panel" / "assets" / "ui" / "i18n-advice.js",
    ROOT / "panel" / "assets" / "ui" / "i18n-en-update.js",
]
KEY_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:')

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import render_card_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import render_card_source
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
    """返回非 docstring 的 Python 字符串常量（只用于「后端动态文案」精确匹配）。"""
    out = []
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        docstrings = set()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            body = getattr(node, "body", [])
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstrings.add(id(body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and id(node) not in docstrings:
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
        rows = parse_dict(CHAT_DICTS)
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
        self.assertEqual(dups, [], "控制台词表重复键（i18n-en*.js 与 i18n-advice.js 共用一份 EN）：\n  "
                         + "\n  ".join(dups))


class DeadKeyTest(unittest.TestCase):
    def test_chat_dictionary_has_no_dead_keys(self):
        rows = parse_dict(CHAT_DICTS)
        corpus = read_corpus(
            [ROOT / "web" / "chat.html", ROOT / "web" / "assets" / "i18n.js",
             ROOT / "panel" / "assets" / "ui" / "pick-file.js"]
            + sorted((ROOT / "web" / "assets" / "chat").glob("*.js"))
        )
        # 排除词表本身（i18n.js 与拆出的 i18n-context.js）
        for dictionary in CHAT_DICTS:
            corpus = corpus.replace(dictionary.read_text(encoding="utf-8"), "")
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
        # 后端动态文案：T(label)/T(desc)/T(tip) 的源值来自 Python 字符串常量；
        # 必须整串相等（docstring/更长说明里的子串不算引用，避免死键被宽松匹配养着）。
        backend_strings = set(py_string_constants(sorted((ROOT / "panel").rglob("*.py"))))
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
            if key in backend_strings:
                continue
            dead.append(f"{fname}:{no} {key!r}")
        self.assertEqual(dead, [], "控制台词表死键（无 HTML/JS/后端动态文案引用，请删或接线）：\n  "
                         + "\n  ".join(dead))


class BackendFallbackStrictnessTest(unittest.TestCase):
    """QA-10：后端动态文案兜底收紧为「非 docstring 常量 + 整串相等」。"""

    def test_docstrings_and_substrings_do_not_keep_keys_alive(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample_backend.py"
            path.write_text(
                '"""启动参数 与 调参参考 的旧文档说明"""\n'
                'A = "视觉可用（{file}）"\n'
                'B = "说明里提到 启动参数 但不是文案本身"\n'
                'C = "模型外观"\n',
                encoding="utf-8",
            )
            values = py_string_constants([path])
        self.assertIn("视觉可用（{file}）", values)
        self.assertIn("模型外观", values)
        self.assertIn("说明里提到 启动参数 但不是文案本身", values)
        self.assertNotIn("启动参数", values, "更长说明里的子串不算引用")
        self.assertNotIn("调参参考", values, "docstring 不算引用")
        self.assertFalse(any("旧文档说明" in v for v in values), "docstring 不应被收集")

    def test_console_dead_key_fallback_is_exact_membership(self):
        src = Path(__file__).read_text(encoding="utf-8")
        block = src[src.index("def test_console_dictionary_has_no_dead_keys"):
                    src.index("class BackendFallbackStrictnessTest")]
        self.assertIn("if key in backend_strings:", block, "后端兜底应改为整串相等")
        loose = "any(key " + "in s for s in backend_strings)"
        self.assertNotIn(loose, block, "不能再退回宽松子串匹配（会养死键）")


class TableDrivenKeyTest(unittest.TestCase):
    """F-02：表驱动文案（值经变量传给 T()）必须全部有英文词条。"""

    def test_chat_label_tables_have_entries(self):
        rows = set(k for k, _, _ in parse_dict(CHAT_DICTS))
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
        # TIP_TEXT 已随「调参参考」卡删除（FE-08），不再有这张表要查。
        sandbox = (ui / "sandbox.js").read_text(encoding="utf-8")
        check_table("sandbox.js", "SANDBOX_LEVEL_TEXT", table_values(sandbox, "SANDBOX_LEVEL_TEXT"))
        check_table("sandbox.js", "SANDBOX_FEATURE_TEXT", table_values(sandbox, "SANDBOX_FEATURE_TEXT"))
        self.assertEqual(missing, [], "控制台表驱动文案缺英文词条（英文界面会漏中文）：\n  "
                         + "\n  ".join(missing))

    def test_render_card_translates_trust_meta_and_auto_label(self):
        """F-02 回归：render-card*.js 不能再把 TRUST_META / 后端 label 原样插进英文模板。"""
        src = render_card_source()
        self.assertIn('T((TRUST_META[autoTrust] || {}).label || "")', src)
        self.assertIn('T((TRUST_META[cur] || {}).desc || "")', src)
        self.assertIn('T((TRUST_META[v] || {}).desc || "")', src)
        self.assertIn("T(autoInfo.label || autoInfo.level)", src)


class ConsoleDictionaryCoverageTest(unittest.TestCase):
    """CONSOLE_DICTS 必须覆盖 ui/i18n-*.js 的全部词表文件（再拆词表不能漏查）。"""

    def test_console_dicts_cover_all_dictionary_files(self):
        on_disk = sorted(p.name for p in (ROOT / "panel" / "assets" / "ui").glob("i18n-*.js"))
        self.assertEqual(sorted(p.name for p in CONSOLE_DICTS), on_disk,
                         "CONSOLE_DICTS 与 panel/assets/ui/i18n-*.js 不一致")


if __name__ == "__main__":
    unittest.main()
