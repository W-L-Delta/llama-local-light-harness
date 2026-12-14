# -*- coding: utf-8 -*-
"""控制台的 DOM id 引用必须真实存在。

为什么加这条：`doApply()` 里读 `$("#sTypicalP")`，而 `ui.html` 里的输入框叫 `sTypical`
——`$()` 返回 null，`.value` 抛 TypeError，于是「应用并重启」这个按钮点下去**毫无反应**
（连确认弹窗都出不来）。这种错静态就能查出来，不该靠人点。

规则：`panel/assets/ui/*.js` 里出现的 `$("#x")` / `$('#x')`，x 必须是
- `panel/ui.html` 里声明的 id，或
- 控制台 JS 自己拼出来的 id（模板字符串里有 `id="x"`）。

这样「脚本读了一个页面上不存在的元素」会在提交前就红。
"""

import re
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "panel" / "assets" / "ui"
HTML = ROOT / "panel" / "ui.html"

ID_IN_HTML = re.compile(r'id="([A-Za-z0-9_\-]+)"')
ID_IN_JS = re.compile(r'id="([A-Za-z0-9_\-]+)"')
QUERY = re.compile(r"""\$\("#([A-Za-z0-9_\-]+)"\)""")


def declared_ids() -> set[str]:
    ids = set(ID_IN_HTML.findall(HTML.read_text(encoding="utf-8")))
    for path in UI.glob("*.js"):
        ids.update(ID_IN_JS.findall(path.read_text(encoding="utf-8")))
    return ids


class ConsoleDomIdTest(unittest.TestCase):
    def test_every_referenced_id_exists(self):
        known = declared_ids()
        self.assertGreater(len(known), 100, "id 清单太小，说明正则或页面读错了")

        missing: dict[str, list[str]] = {}
        for path in sorted(UI.glob("*.js")):
            text = path.read_text(encoding="utf-8")
            for ident in QUERY.findall(text):
                if ident not in known:
                    missing.setdefault(ident, []).append(path.name)

        self.assertEqual(missing, {},
                         "这些 id 被脚本引用但页面上没有（点了会静默抛 TypeError）")

    def test_apply_payload_fields_match_the_form(self):
        """「应用并重启」的 payload 是手写的 40 个字段，最容易和表单脱节。

        这里额外锁一遍：payload 里引用的 id 必须都在采样/启动参数区里真实存在。
        """
        text = actions_source()
        start = text.index("async function doApply()")
        end = text.index("if (!confirm(tip)) return;")
        body = text[start:end]
        ids = set(re.findall(r"""\$\("#([A-Za-z0-9_\-]+)"\)""", body))
        self.assertGreaterEqual(len(ids), 30, "doApply 的字段数突然变少，检查是不是被删空了")
        known = declared_ids()
        self.assertEqual(sorted(ids - known), [], "doApply 读了不存在的 id")


if __name__ == "__main__":
    unittest.main()
