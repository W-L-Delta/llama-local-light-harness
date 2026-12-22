# -*- coding: utf-8 -*-
"""控制台前端源码读取工具（tests/*.py 共用）。

背景：控制台的 classic script / 样式表 / 词表按职责拆成了多个物理文件，但浏览器仍
按 `panel/ui.html` 的 `<script>` / `<link>` 顺序加载并共享同一个全局作用域。所以测试
断言「整个控制台动作模块 / 样式 / 词表」时，不能只读单个物理文件，要按 HTML 顺序
拼接——这里统一提供这个视角，避免每个测试各猜一遍。

- `console_js(*names)`：按加载顺序拼接指定控制台 JS 模块；
- `actions_source()` / `render_card_source()`：按前缀收集整组拆分模块；
- `console_css()`：按 `<link>` 顺序拼接控制台样式表（ui.css + 覆盖样式）；
- `console_en()`：按 `<script>` 顺序拼接控制台英文词表（i18n-en*.js + i18n-advice.js）。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "panel" / "assets" / "ui"
UI_HTML = ROOT / "panel" / "ui.html"
ASSETS = ROOT / "panel" / "assets"

# ui.html 里控制台自己的模块（/ui-assets/ui/*.js；/assets/i18n.js 这类共享资源不算）
_UI_SCRIPT = re.compile(r'<script[^>]+src="/ui-assets/ui/([^"]+\.js)"')
# ui.html 里控制台自己的样式表（按 <link rel="stylesheet"> 顺序）
_UI_CSS = re.compile(r'<link[^>]+rel="stylesheet"[^>]+href="/ui-assets/([^"]+\.css)"')


def script_order():
    """ui.html 里控制台模块的加载顺序（按 <script> 出现顺序）。"""
    return _UI_SCRIPT.findall(UI_HTML.read_text(encoding="utf-8"))


def css_order():
    """ui.html 里控制台样式表的加载顺序（按 <link rel="stylesheet"> 出现顺序）。"""
    return _UI_CSS.findall(UI_HTML.read_text(encoding="utf-8"))


def _read(name):
    text = (UI / name).read_text(encoding="utf-8")
    return text.rstrip("\n") + "\n"


def console_js(*names):
    """按 ui.html 的加载顺序拼接控制台模块源码。

    - `console_js("core.js", "render-form.js")`：只取这几个，顺序仍按 HTML；
    - `console_js()`：取 ui.html 加载的全部控制台模块。

    拼接结果与浏览器里「这些 classic script 共享全局作用域」的视角一致。
    """
    order = script_order()
    if names:
        missing = [n for n in names if n not in order]
        if missing:
            raise AssertionError("panel/ui.html 没有加载这些控制台模块：%s" % missing)
        wanted = set(names)
        picked = [n for n in order if n in wanted]
    else:
        picked = order
    return "".join(_read(n) for n in picked)


def _group_source(pattern, label):
    """按 ui.html 顺序拼接一组同前缀模块，并核对目录里没有漏加载的文件。"""
    files = {p.name for p in UI.glob(pattern)}
    regex = re.escape(pattern).replace(r"\*", r"[\w-]*")
    order = [n for n in script_order() if re.fullmatch(regex, n)]
    if set(order) != files:
        # ui.html 少加载了文件，或目录里多了没人加载的文件
        #（test_frontend_modules 也会抓，但测试这里先报，免得读到不完整的源码）
        raise AssertionError(
            "panel/assets/ui/%s 与 ui.html 的 <script> 列表不一致：\n"
            "  目录：%s\n  HTML：%s" % (label, sorted(files), order))
    return console_js(*order)


def actions_source():
    """所有 `actions*.js` 按 ui.html 顺序拼接（拆分前就是一个 actions.js）。"""
    return _group_source("actions*.js", "actions*.js")


def render_card_source():
    """所有 `render-card*.js` 按 ui.html 顺序拼接（拆分前就是一个 render-card.js）。"""
    return _group_source("render-card*.js", "render-card*.js")


def console_css():
    """按 ui.html 顺序拼接控制台样式表（ui.css + 拆分出的覆盖样式）。"""
    order = css_order()
    files = {p.name for p in ASSETS.glob("ui*.css")}
    if set(order) != files:
        raise AssertionError(
            "panel/assets/ui*.css 与 ui.html 的样式表列表不一致：\n"
            "  目录：%s\n  HTML：%s" % (sorted(files), order))
    return "".join(
        (ASSETS / n).read_text(encoding="utf-8").rstrip("\n") + "\n" for n in order)


def console_en():
    """按 ui.html 顺序拼接控制台英文词表（i18n-en*.js + i18n-advice.js）。

    拆分前是 i18n-en.js（加 i18n-advice.js）；查键/译文/死键时读这个合并文本。
    """
    order = script_order()
    files = {p.name for p in UI.glob("i18n-*.js")}
    picked = [n for n in order if n in files]
    if set(picked) != files:
        raise AssertionError(
            "panel/assets/ui/i18n-*.js 与 ui.html 的 <script> 列表不一致：\n"
            "  目录：%s\n  HTML：%s" % (sorted(files), picked))
    return "".join(_read(n) for n in picked)
