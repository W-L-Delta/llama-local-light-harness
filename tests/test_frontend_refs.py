# -*- coding: utf-8 -*-
"""前端「引用」守卫：拆模块之后最容易出的三类问题。

1. JS 里按 id 找元素，但 HTML 里没有这个 id（拆文件/删区块后残留）——运行时静默不生效
   或直接 TypeError。
2. data-i18n 的 key 在词表里不存在——英文界面会漏出中文源文。
3. 前端调用的 /api/* 没有后端路由——请求 404。

第 1 条允许「动态生成的 id」（JS 模板里 `id: "xxx"` 或 `id="xxx"` 都算存在）。
"""
import re
import sys
import unittest
from pathlib import Path

try:
    from tests._js_comments import strip_js_comments
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _js_comments import strip_js_comments

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"

PAGES = [
    (ROOT / "web" / "chat.html", sorted((ROOT / "web" / "assets" / "chat").glob("*.js"))),
    (PANEL / "ui.html", sorted((PANEL / "assets" / "ui").glob("*.js"))),
]

ID_ATTR = re.compile(r'\bid="([^"]+)"')
ID_PROP = re.compile(r'\bid:\s*"([^"]+)"')
JS_ID_REFS = [
    re.compile(r'\$\("([A-Za-z0-9_\-]+)"\)'),
    re.compile(r'getElementById\("([A-Za-z0-9_\-]+)"\)'),
    re.compile(r'querySelector\("#([A-Za-z0-9_\-]+)"\)'),
    re.compile(r'querySelectorAll\("#([A-Za-z0-9_\-]+)"\)'),
]
T_CALL = re.compile(r'\b(?:I18N\.t|T)\("((?:[^"\\]|\\.)+)"')
DATA_I18N = re.compile(r'data-i18n(?:-title|-placeholder|-aria-label)?="([^"]+)"')
DICT_KEY = re.compile(r'^\s*"((?:[^"\\]|\\.)+)"\s*:', re.M)
API_CALL = re.compile(r'"(/api/[A-Za-z0-9_\-/?=&.]+)"')


def read(path):
    return path.read_text(encoding="utf-8", errors="replace")


def strip_comments(text: str) -> str:
    """字符串感知地去注释再扫 key：注释里的示例不算词条，字符串里的 /*、// 也不误吞。"""
    return strip_js_comments(text)


def unescape_js(text: str) -> str:
    """把 JS 字符串字面量里的转义还原（词表 key 与 data-i18n 属性值对齐用）。"""
    return (text.replace("\\\\", "\x00")
                .replace('\\"', '"')
                .replace("\\n", "\n")
                .replace("\x00", "\\"))


def dict_keys(js_files):
    keys = set()
    for js in js_files:
        for m in DICT_KEY.finditer(read(js)):
            keys.add(unescape_js(m.group(1)))
    return keys


class HtmlIdReferenceTest(unittest.TestCase):
    def test_every_referenced_id_exists(self):
        for html, js_files in PAGES:
            known = set(ID_ATTR.findall(read(html)))
            for js in js_files:
                text = read(js)
                known.update(ID_ATTR.findall(text))
                known.update(ID_PROP.findall(text))
            missing = []
            for js in js_files:
                text = read(js)
                for pat in JS_ID_REFS:
                    for m in pat.finditer(text):
                        if m.group(1) not in known:
                            missing.append(f"{js.name}: {m.group(1)}")
            self.assertEqual(sorted(set(missing)), [],
                             f"{html.name} 里被 JS 引用但不存在的 id：{sorted(set(missing))}")


class I18nKeyReferenceTest(unittest.TestCase):
    def test_chat_keys_exist(self):
        table = dict_keys([ROOT / "web" / "assets" / "i18n.js",
                           ROOT / "web" / "assets" / "chat" / "i18n.js",
                           ROOT / "web" / "assets" / "chat" / "i18n-context.js"])
        used = set()
        for js in sorted((ROOT / "web" / "assets" / "chat").glob("*.js")):
            used.update(unescape_js(k) for k in T_CALL.findall(strip_comments(read(js))))
        used.update(DATA_I18N.findall(read(ROOT / "web" / "chat.html")))
        # data-i18n 大量出现在 JS 拼出来的模板里（设置弹窗、队列、确认框），
        # 只扫 chat.html 会漏；漏掉时英文界面会直接漏出中文源文。
        for js in sorted((ROOT / "web" / "assets" / "chat").glob("*.js")):
            used.update(DATA_I18N.findall(read(js)))
        missing = sorted(k for k in used if k not in table and k != "SearXNG")
        self.assertEqual(missing, [], "聊天页缺英文词条：" + " / ".join(missing))

    def test_console_keys_exist(self):
        table = dict_keys(sorted((PANEL / "assets" / "ui").glob("i18n*.js")))
        used = set()
        for js in sorted((PANEL / "assets" / "ui").glob("*.js")):
            used.update(unescape_js(k) for k in T_CALL.findall(strip_comments(read(js))))
        used.update(DATA_I18N.findall(read(PANEL / "ui.html")))
        for js in sorted((PANEL / "assets" / "ui").glob("*.js")):
            used.update(DATA_I18N.findall(read(js)))
        missing = sorted(k for k in used if k not in table and k != "SearXNG")
        self.assertEqual(missing, [], "控制台缺英文词条：" + " / ".join(missing))


class ApiRouteReferenceTest(unittest.TestCase):
    def test_frontend_calls_have_routes(self):
        sys.path.insert(0, str(PANEL))
        import api  # noqa: E402

        routes = set(api.GET_ROUTES) | set(api.POST_ROUTES)
        prefixes = [p for p, _ in api.GET_PREFIXES]
        called = set()
        for _, js_files in PAGES:
            for js in js_files:
                for m in API_CALL.finditer(read(js)):
                    url = m.group(1).split("?")[0].rstrip("/")
                    if url:
                        called.add(url)
        missing = sorted(u for u in called
                         if u not in routes and not any(u.startswith(p) for p in prefixes))
        self.assertEqual(missing, [], "前端调用了不存在的路由：" + " / ".join(missing))


if __name__ == "__main__":
    unittest.main()
