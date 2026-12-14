# -*- coding: utf-8 -*-
"""控制台前端源码读取工具（tests/*.py 共用）。

背景：`panel/assets/ui/actions.js` 按职责拆成了 `actions.js` + `actions-*.js`
几个文件，但它们仍是 classic script：浏览器按 `panel/ui.html` 的 `<script>` 顺序
加载，共享同一个全局作用域。所以测试断言「整个控制台动作模块」的源码时，不能只读
单个物理文件，要按 HTML 顺序拼接——这里统一提供这个视角，避免每个测试各猜一遍。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "panel" / "assets" / "ui"
UI_HTML = ROOT / "panel" / "ui.html"

# ui.html 里控制台自己的模块（/ui-assets/ui/*.js；/assets/i18n.js 这类共享资源不算）
_UI_SCRIPT = re.compile(r'<script[^>]+src="/ui-assets/ui/([^"]+\.js)"')


def script_order():
    """ui.html 里控制台模块的加载顺序（按 <script> 出现顺序）。"""
    return _UI_SCRIPT.findall(UI_HTML.read_text(encoding="utf-8"))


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


def actions_source():
    """所有 `actions*.js` 按 ui.html 顺序拼接（拆分前就是一个 actions.js）。"""
    files = {p.name for p in UI.glob("actions*.js")}
    order = [n for n in script_order() if re.fullmatch(r"actions[\w-]*\.js", n)]
    if set(order) != files:
        # ui.html 少加载了文件，或目录里多了没人加载的 actions*.js
        #（test_frontend_modules 也会抓，但测试这里先报，免得读到不完整的源码）
        raise AssertionError(
            "panel/assets/ui/actions*.js 与 ui.html 的 <script> 列表不一致：\n"
            "  目录：%s\n  HTML：%s" % (sorted(files), order))
    return console_js(*order)
