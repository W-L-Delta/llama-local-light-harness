# -*- coding: utf-8 -*-
"""工具信任矩阵 UI 守卫：只读数据来源、筛选、风险提示、草稿快捷操作与加载顺序。"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "panel" / "assets" / "ui"
HTML = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
CORE = UI / "trust-matrix-core.js"
MATRIX = UI / "trust-matrix.js"
TRUST = UI / "trust.js"
CSS = (ROOT / "panel" / "assets" / "ui-console.css").read_text(encoding="utf-8")
DICTS = sorted(UI.glob("i18n-*.js"))
KEY_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:')
T_CALL = re.compile(r'\bT\("((?:[^"\\]|\\.)+)"')
DATA_I18N = re.compile(r'data-i18n(?:-title|-placeholder|-aria-label)?="([^"]+)"')
JS_ID_REF = re.compile(r"""\$\("#([A-Za-z0-9_\-]+)"\)""")
ID_ATTR = re.compile(r'\bid="([^"]+)"')

MATRIX_IDS = (
    "trustMatrixSection", "trustMatrixHelp", "trustMatrixPreset", "trustMatrixSurface",
    "tmSource", "tmMode", "tmSearch", "tmOnlyCard", "tmRisk", "tmReset", "tmImport",
    "tmHead", "tmBody", "tmEmpty",
)

FORBIDDEN = ("\u7528\u6237", "u" + "ser")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def matrix_chunk() -> str:
    start = HTML.index('id="trustMatrixSection"')
    return HTML[start:HTML.index('id="permissionSection"', start)]


def dict_keys() -> set[str]:
    keys = set()
    for path in DICTS:
        for line in read(path).splitlines():
            match = KEY_LINE.match(line)
            if match:
                keys.add(match.group(1))
    return keys


class TrustMatrixMarkupTest(unittest.TestCase):
    def test_scripts_loaded_once_in_order(self):
        scripts = re.findall(r'<script[^>]+src="(/ui-assets/ui/[^"]+\.js)"[^>]*>', HTML)
        for name in ("trust-matrix-core.js", "trust-matrix.js"):
            self.assertEqual(scripts.count("/ui-assets/ui/" + name), 1, name)
        self.assertLess(scripts.index("/ui-assets/ui/tool-surface.js"),
                        scripts.index("/ui-assets/ui/trust.js"))
        self.assertLess(scripts.index("/ui-assets/ui/trust.js"),
                        scripts.index("/ui-assets/ui/trust-matrix-core.js"))
        self.assertLess(scripts.index("/ui-assets/ui/trust-matrix-core.js"),
                        scripts.index("/ui-assets/ui/trust-matrix.js"))
        self.assertLess(scripts.index("/ui-assets/ui/trust-matrix.js"),
                        scripts.index("/ui-assets/ui/init.js"))

    def test_matrix_is_inside_trust_card_before_permission(self):
        start = HTML.index('id="modelHarnessGroup"')
        group = HTML[start:HTML.index('id="harnessGroup"', start)]
        self.assertIn('id="trustCard"', group)
        self.assertLess(group.index('id="toolSurfaceBox"'), group.index('id="trustMatrixSection"'))
        self.assertLess(group.index('id="trustMatrixSection"'), group.index('id="permissionSection"'))
        chunk = matrix_chunk()
        for ident in MATRIX_IDS:
            self.assertIn(f'id="{ident}"', chunk, ident)
        self.assertIn('data-i18n="工具信任矩阵"', chunk)
        self.assertIn('data-i18n="只看当前卡有效面"', chunk)
        self.assertIn('data-i18n="重置为默认选择"', chunk)
        self.assertIn('data-i18n="导入当前预设到自定义"', chunk)

    def test_filters_cover_mode_source_and_search(self):
        chunk = matrix_chunk()
        for value in ('value="all"', 'value="builtin"', 'value="custom"', 'value="mcp"'):
            self.assertIn(value, chunk, value)
        for value in ('value="standard"', 'value="office"', 'value="code"'):
            self.assertIn(value, chunk, value)
        source = chunk[chunk.index('id="tmMode"'):chunk.index('id="tmSearch"')]
        self.assertIn('value="custom"', source, "用途包筛选要有自定义（手工清单）")
        self.assertIn('type="search"', chunk)
        self.assertIn('id="tmOnlyCard"', chunk)

    def test_every_new_dom_id_is_referenced_by_script(self):
        js = read(CORE) + "\n" + read(MATRIX)
        referenced = set(JS_ID_REF.findall(js))
        for ident in MATRIX_IDS:
            self.assertIn(ident, referenced, ident)
        self.assertNotIn('id="tmHint"', HTML, "未接线的 id 不保留")

    def test_matrix_wiring_and_read_only_guards(self):
        trust = read(TRUST)
        self.assertIn('if (typeof renderTrustMatrix === "function") renderTrustMatrix(m);', trust)
        self.assertIn('if (typeof renderMigrationUi === "function") renderMigrationUi();', trust)
        self.assertIn('renderTrustMatrix(trustCard());', trust)
        matrix = read(MATRIX)
        self.assertIn('core.buildMatrix(data, card, draft)', matrix)
        self.assertIn('state.data', matrix)
        self.assertIn('resetTrustDraft()', matrix)
        self.assertIn('trustDraft = {', matrix)
        self.assertIn('trustBaseLimits(base)', matrix)
        self.assertNotIn('api(', matrix, "矩阵渲染/草稿操作不得直接保存")
        self.assertNotIn('fetch(', matrix)
        self.assertNotIn('setTrust(', matrix)
        core = read(CORE)
        self.assertIn('data.tools', core)
        self.assertIn('data.trustPresets', core)
        self.assertIn('trust_limits', core)
        self.assertIn('tools_allowed', core)
        self.assertIn('wideTiers', core)
        self.assertIn('WIDE_LIMIT', core)

    def test_risk_wording_and_thresholds_wired(self):
        matrix = read(MATRIX)
        core = read(CORE)
        self.assertIn('"全放开"', matrix)
        self.assertIn('"大范围放宽"', matrix)
        self.assertIn('T("明显放宽")', matrix)
        self.assertIn("WIDE_LIMIT", core)
        self.assertIn("OPEN_LIMIT", core)
        self.assertIn("WIDE_MIN", core)
        self.assertIn("scopeRisk", core)
        css = CSS[CSS.index("/* ---- 信任矩阵与配置迁移 ---- */"):]
        for needle in (".trust-matrix-risk", ".tm-cell-wide", ".trust-matrix-actions",
                       ".trust-matrix-filters", ".trust-matrix-wrap"):
            self.assertIn(needle, css, needle)


class TrustMatrixI18nTest(unittest.TestCase):
    def test_i18n_covers_matrix_markup_and_scripts(self):
        keys = dict_keys()
        for key in DATA_I18N.findall(matrix_chunk()):
            self.assertIn(key, keys, key)
        for key in T_CALL.findall(read(MATRIX)):
            self.assertIn(key, keys, key)
        for key in ("全放开", "大范围放宽", "明显放宽", "风险提示（只读）：",
                    "TLH 内置", "MCP", "未设 · 每次确认", "每次确认", "超限后每次确认",
                    "当前卡有效面", "元工具", "只读展示；重置/导入只改草稿，不会保存。",
                    "重置为默认选择", "导入当前预设到自定义", "只看当前卡有效面"):
            self.assertIn(key, keys, key)

    def test_table_driven_labels_have_entries(self):
        keys = dict_keys()
        for label in ("TLH 内置", "自定义", "MCP", "关闭", "只读", "可写", "可执行",
                      "T1 谨慎", "T2 基础", "T3 熟练", "T4 充裕", "标准", "办公", "代码"):
            self.assertIn(label, keys, label)

    def test_no_duplicate_keys_in_console_dicts(self):
        rows = []
        for path in DICTS:
            for no, line in enumerate(read(path).splitlines(), 1):
                match = KEY_LINE.match(line)
                if match:
                    rows.append((match.group(1), path.name, no))
        seen, dups = {}, []
        for key, name, no in rows:
            if key in seen:
                dups.append(f"{key!r}: {seen[key]} 与 {name}:{no}")
            else:
                seen[key] = f"{name}:{no}"
        self.assertEqual(dups, [], "控制台词表重复键：\n  " + "\n  ".join(dups))

    def test_new_copy_avoids_identity_wording(self):
        sources = [read(CORE), read(MATRIX), matrix_chunk(),
                   CSS[CSS.index("/* ---- 信任矩阵与配置迁移 ---- */"):]]
        for text in sources:
            for word in FORBIDDEN:
                self.assertNotIn(word, text.lower() if word.isascii() else text)

    def test_files_stay_within_line_limit(self):
        for path in (CORE, MATRIX, TRUST, ROOT / "panel" / "assets" / "ui-console.css",
                     UI / "i18n-advice.js", Path(__file__)):
            lines = read(path).splitlines()
            self.assertLessEqual(len(lines), 600, f"{path.name} 超过 600 行")


class TrustMatrixRuntimeTest(unittest.TestCase):
    def test_new_scripts_pass_node_check(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 做语法检查")
        for path in (CORE, MATRIX, TRUST, UI / "i18n-advice.js"):
            proc = subprocess.run([node, "--check", str(path)],
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=60)
            self.assertEqual(proc.returncode, 0, path.name + "\n" + proc.stderr)

    def test_core_suite(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 运行纯函数测试")
        proc = subprocess.run([node, str(ROOT / "tests" / "js" / "trust_matrix_core.test.cjs")],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         f"信任矩阵纯函数测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)

    def test_ui_suite(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 运行 UI 交互测试")
        proc = subprocess.run([node, str(ROOT / "tests" / "js" / "trust_matrix_ui.test.cjs")],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         f"信任矩阵 UI 交互测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
