# -*- coding: utf-8 -*-
"""配置 schema 迁移 UI 守卫：检测提示、只读预检、显式应用（备份提示/刷新/错误）。"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "panel" / "assets" / "ui"
HTML = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
CORE = UI / "migration-core.js"
MIG = UI / "migration.js"
RENDER = UI / "render.js"
TRUST = UI / "trust.js"
DICTS = sorted(UI.glob("i18n-*.js"))
KEY_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:')
T_CALL = re.compile(r'\bT\("((?:[^"\\]|\\.)+)"')
DATA_I18N = re.compile(r'data-i18n(?:-title|-placeholder|-aria-label)?="([^"]+)"')
JS_ID_REF = re.compile(r"""\$\("#([A-Za-z0-9_\-]+)"\)""")

MIG_IDS = (
    "migrationCard", "migrationStatus", "migrationDetect", "migrationDryRun",
    "migrationApply", "migrationError", "migrationPreview", "migrationSummary",
    "migrationWarnings", "migrationCards", "migrationTools", "migrationBackup",
    "migrationVerify", "migrationNotice",
)
FORBIDDEN = ("\u7528\u6237", "u" + "ser")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def migration_chunk() -> str:
    start = HTML.index('id="migrationCard"')
    return HTML[start:HTML.index("</section>", start)]


def dict_keys() -> set[str]:
    keys = set()
    for path in DICTS:
        for line in read(path).splitlines():
            match = KEY_LINE.match(line)
            if match:
                keys.add(match.group(1))
    return keys


def between(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a)]


class MigrationMarkupTest(unittest.TestCase):
    def test_scripts_loaded_once_in_order(self):
        scripts = re.findall(r'<script[^>]+src="(/ui-assets/ui/[^"]+\.js)"[^>]*>', HTML)
        for name in ("migration-core.js", "migration.js"):
            self.assertEqual(scripts.count("/ui-assets/ui/" + name), 1, name)
        self.assertLess(scripts.index("/ui-assets/ui/trust.js"),
                        scripts.index("/ui-assets/ui/migration-core.js"))
        self.assertLess(scripts.index("/ui-assets/ui/migration-core.js"),
                        scripts.index("/ui-assets/ui/migration.js"))
        self.assertLess(scripts.index("/ui-assets/ui/migration.js"),
                        scripts.index("/ui-assets/ui/init.js"))

    def test_card_is_in_model_harness_group_and_notice_near_models(self):
        group = between(HTML, 'id="modelHarnessGroup"', '<details class="group harness-group" id="harnessGroup">')
        self.assertIn('id="trustCard"', group)
        self.assertIn('id="migrationCard"', group)
        self.assertGreater(group.index('id="migrationCard"'), group.index('id="trustCard"'))
        notice_chunk = between(HTML, 'id="modelList"', 'id="btnNewModel"')
        self.assertIn('id="migrationNotice"', notice_chunk)
        chunk = migration_chunk()
        for ident in MIG_IDS:
            if ident == "migrationNotice":
                continue
            self.assertIn(f'id="{ident}"', chunk, ident)
        self.assertIn('data-i18n="配置迁移"', chunk)
        self.assertIn('data-i18n="只读预检"', chunk)
        self.assertIn('data-i18n="应用迁移…"', chunk)
        self.assertIn('data-i18n-title="只读预检不会写入；应用前会先备份配置文件，成功后刷新状态。不会自动迁移。"', chunk)

    def test_every_new_dom_id_is_referenced_by_script(self):
        js = read(MIG)
        referenced = set(JS_ID_REF.findall(js))
        for ident in MIG_IDS:
            self.assertIn(ident, referenced, ident)

    def test_detection_and_refresh_wiring(self):
        trust = read(TRUST)
        self.assertIn('if (typeof renderMigrationUi === "function") renderMigrationUi();', trust)
        render = read(RENDER)
        self.assertIn("m.schema_version, m.schema_supported_version, m.schema_needs_migration,", render)
        self.assertIn("m.schema_needs_migration ?", render)
        self.assertIn('T("旧 schema v{old}→v{new}"', render)
        self.assertIn('T("旧 schema_version：{old}→{new}；到「harness 功能（模型卡）→ 配置迁移」预检，不会自动写入。"', render)

    def test_preview_and_apply_use_existing_route_with_explicit_apply(self):
        js = read(MIG)
        self.assertEqual(js.count('"/api/config/migrate"'), 2)
        self.assertIn("body: JSON.stringify({})", js)
        self.assertIn("body: JSON.stringify({ apply: true })", js)
        self.assertIn("migDryEl.addEventListener(\"click\", migOnDryRun)", js)
        self.assertIn("migApplyEl.addEventListener(\"click\", migOnApply)", js)
        self.assertIn("refresh()", js)
        self.assertIn("migSetError(T(\"迁移预检失败：{msg}\"", js)
        self.assertIn("migSetError(T(\"迁移失败：{msg}\"", js)
        apply_fn = between(js, "async function migOnApply()", "const migDryEl")
        self.assertIn("confirm(", apply_fn)
        confirm_fn = between(js, "if (!confirm(", "return;")
        self.assertIn("备份", confirm_fn, "应用前必须提示备份")
        self.assertIn("apply: true", apply_fn)
        render_fn = between(js, "function renderMigrationUi()", "async function migRunPreview()")
        self.assertNotIn("api(", render_fn, "渲染/检测不能自动调用迁移接口")
        self.assertNotIn("fetch(", render_fn)

    def test_no_auto_migration_on_page_load(self):
        js = read(MIG)
        self.assertNotIn("DOMContentLoaded", js)
        self.assertNotIn('addEventListener("load"', js)
        for line in js.splitlines():
            stripped = line.strip()
            if stripped.startswith("//") or not stripped:
                continue
            for call in ("migRunPreview();", "migOnDryRun();", "migOnApply();"):
                self.assertFalse(stripped.startswith(call),
                                 "只有按钮/应用流程可以触发预检，不能脚本顶层自动跑：" + stripped)
        self.assertIn("let migPreviewData = null;", js)

    def test_files_stay_within_line_limit(self):
        for path in (CORE, MIG, RENDER, TRUST, UI / "i18n-advice.js", Path(__file__)):
            lines = read(path).splitlines()
            self.assertLessEqual(len(lines), 600, f"{path.name} 超过 600 行")


class MigrationI18nTest(unittest.TestCase):
    def test_i18n_covers_migration_markup_and_scripts(self):
        keys = dict_keys()
        for key in DATA_I18N.findall(migration_chunk()):
            self.assertIn(key, keys, key)
        for key in T_CALL.findall(read(MIG)):
            self.assertIn(key, keys, key)
        for key in ("配置迁移", "只读预检", "应用迁移…", "只读预检不会写入；应用前会先备份配置文件，成功后刷新状态。不会自动迁移。",
                    "迁移预检失败：{msg}", "迁移失败：{msg}", "备份已核验", "备份未通过核验",
                    "备份核验：未提供", "迁移后核验：通过", "迁移后核验：失败（{errors}）",
                    "已备份：{path}", "应用前将先备份配置文件（当前未写入）",
                    "检测到 {n} 张旧 schema 配置卡：{cards}。不会自动迁移；先点「只读预检」查看差异。",
                    "schema {old}→{new}", "旧卡转五维", "工具引用", "工具面变化：无法确定",
                    "移除：{names}", "新增：{names}", "备份核验：未提供",
                    "后端未返回逐字段旧值，这里只展示计划写入的目标值；旧→新说明见 notes。"):
            self.assertIn(key, keys, key)

    def test_new_copy_avoids_identity_wording(self):
        sources = [read(CORE), read(MIG), migration_chunk(),
                   read(UI / "i18n-advice.js")[read(UI / "i18n-advice.js")
                                              .index("// ---------------- 工具信任矩阵 ----------------"):]]
        for text in sources:
            for word in FORBIDDEN:
                self.assertNotIn(word, text.lower() if word.isascii() else text)

    def test_no_duplicate_keys(self):
        seen, dups = {}, []
        for path in DICTS:
            for no, line in enumerate(read(path).splitlines(), 1):
                match = KEY_LINE.match(line)
                if match:
                    key = match.group(1)
                    if key in seen:
                        dups.append(f"{key!r}: {seen[key]} 与 {path.name}:{no}")
                    else:
                        seen[key] = f"{path.name}:{no}"
        self.assertEqual(dups, [], "控制台词表重复键：\n  " + "\n  ".join(dups))


class MigrationRuntimeTest(unittest.TestCase):
    def test_new_scripts_pass_node_check(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 做语法检查")
        for path in (CORE, MIG, RENDER):
            proc = subprocess.run([node, "--check", str(path)],
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=60)
            self.assertEqual(proc.returncode, 0, path.name + "\n" + proc.stderr)

    def test_core_suite(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 运行纯函数测试")
        proc = subprocess.run([node, str(ROOT / "tests" / "js" / "migration_core.test.cjs")],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         f"迁移预检纯函数测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)

    def test_ui_suite(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 运行 UI 交互测试")
        proc = subprocess.run([node, str(ROOT / "tests" / "js" / "migration_ui.test.cjs")],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         f"迁移 UI 交互测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
