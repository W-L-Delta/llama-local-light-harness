# -*- coding: utf-8 -*-
"""控制台 v0.3.2 LoRA / Skill 前端守卫：全局入口、模型卡仅启用选择、接线与文案。"""
import re
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"
UI_HTML = PANEL / "ui.html"
UI = PANEL / "assets" / "ui"
CORE = UI / "model-assets-core.js"
CARD = UI / "model-assets-card.js"
FORM = UI / "render-form.js"
APPLY = UI / "actions-apply.js"
I18N = UI / "i18n.js"
ASSET_DICT = UI / "i18n-en-assets.js"
JS_DIR = ROOT / "tests" / "js"

T_CALL = re.compile(r'\b(?:I18N\.t|T)\("((?:[^"\\]|\\.)+)"')
DATA_I18N = re.compile(r'data-i18n(?:-title|-placeholder|-aria-label)?="([^"]+)"')
DICT_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,?\s*$')
CJK = re.compile(r"[\u3400-\u9fff\u3000-\u303f\uff01-\uff60]")


def read(path):
    return path.read_text(encoding="utf-8")


def js_unescape(text):
    return (text.replace("\\\\", "\x00").replace('\\"', '"')
            .replace("\\n", "\n").replace("\x00", "\\"))


def dictionary():
    entries = {}
    for path in sorted(UI.glob("i18n-*.js")):
        for line in read(path).splitlines():
            m = DICT_LINE.match(line)
            if m:
                entries.setdefault(js_unescape(m.group(1)), js_unescape(m.group(2)))
    return entries


class _Tags(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs), self.getpos()[0]))


def html_tags():
    parser = _Tags()
    parser.feed(read(UI_HTML))
    return parser.tags


def chunk(start_id, end_id):
    html = read(UI_HTML)
    start = html.index(f'id="{start_id}"')
    end = html.index(f'id="{end_id}"', start)
    return html[start:end]


class ConsoleStructureTest(unittest.TestCase):
    def test_scripts_loaded_once_before_form_and_apply(self):
        scripts = re.findall(r'<script[^>]+src="(/ui-assets/ui/[^"]+)"', read(UI_HTML))
        for name in ("model-assets-core.js", "model-assets-card.js"):
            self.assertEqual(scripts.count("/ui-assets/ui/" + name), 1, name)
        self.assertLess(scripts.index("/ui-assets/ui/pick-file.js"),
                        scripts.index("/ui-assets/ui/model-assets-core.js"))
        self.assertLess(scripts.index("/ui-assets/ui/model-assets-core.js"),
                        scripts.index("/ui-assets/ui/model-assets-card.js"))
        self.assertLess(scripts.index("/ui-assets/ui/model-assets-card.js"),
                        scripts.index("/ui-assets/ui/render-form.js"))
        self.assertLess(scripts.index("/ui-assets/ui/model-assets-card.js"),
                        scripts.index("/ui-assets/ui/actions-apply.js"))
        self.assertEqual(scripts.count("/ui-assets/ui/i18n-en-assets.js"), 1)
        self.assertLess(scripts.index("/ui-assets/ui/i18n-en-assets.js"),
                        scripts.index("/ui-assets/ui/i18n.js"))

    def test_global_sections_are_in_harness_group_with_upload_entries(self):
        group = chunk("harnessGroup", "diagGroup")
        for ident in ("loraGlobalCard", "skillGlobalCard", "loraUpload", "skillUpload",
                      "loraGlobalList", "skillGlobalList", "loraUploadStatus",
                      "skillUploadStatus", "loraGlobalError", "skillGlobalError",
                      "loraRefresh", "skillRefresh"):
            self.assertIn(f'id="{ident}"', group, ident)
        self.assertIn('data-i18n="LoRA 适配器"', group)
        self.assertIn('data-i18n="Skill 技能"', group)
        self.assertNotIn('id="loraGlobalCard"', chunk("modelHarnessGroup", "harnessGroup"))
        self.assertNotIn('id="skillGlobalCard"', chunk("modelHarnessGroup", "harnessGroup"))

    def test_files_card_only_has_enable_choices(self):
        card = chunk("filesCard", "diagGroup")
        for ident in ("loraCardItem", "skillCardItem", "loraCardList", "skillCardList",
                      "loraCardHint", "skillCardHint", "loraCardSummary", "skillCardSummary"):
            self.assertIn(f'id="{ident}"', card, ident)
        for forbidden in ("loraUpload", "skillUpload", "loraRefresh", "skillRefresh",
                          "loraUploadStatus", "skillUploadStatus", "loraGlobalList",
                          "skillGlobalList", "data-lora-del", "data-skill-del",
                          "data-skill-preview"):
            self.assertNotIn(f'id="{forbidden}"' if forbidden.startswith(("lora", "skill"))
                             else forbidden, card, forbidden)
        self.assertNotRegex(card, r"<button[^>]*>[^<]*(上传|删除|添加)[^<]*</button>")
        # 上传/删除/预览逻辑只属于全局模块；模型卡模块不得出现这些 API 入口
        card_js = read(CARD)
        for needle in ("/api/loras/import", "/api/skills/import", "/api/loras/delete",
                       "/api/skills/delete", "/api/skills/get", "pickFiles", "uploadFiles"):
            self.assertNotIn(needle, card_js, needle)
        for needle in ('/api/model/lora-scale', 'data-ms-lora', 'data-ms-skill',
                       'data-ms-scale', 'skills_enabled', 'lora_enabled'):
            self.assertIn(needle, card_js, needle)

    def test_global_module_calls_contract_endpoints_and_pick_files(self):
        core = read(CORE)
        for endpoint in ("/api/loras/list", "/api/loras/import", "/api/loras/delete",
                         "/api/skills/list", "/api/skills/get", "/api/skills/import",
                         "/api/skills/delete"):
            self.assertIn(endpoint, core, endpoint)
        self.assertIn('window.pickFiles(kind', core)
        self.assertIn('lora ? T("选择 LoRA 适配器（可多选）") : T("选择技能文件（可多选）")', core)
        self.assertIn("need_confirm", core)
        self.assertIn("confirm: true", core)
        self.assertIn("affected", core)
        self.assertIn("r && r.skill", core, "skills/get 应兼容 {skill:{...}} 与扁平回包")
        self.assertIn("r.loras || r.items", core)
        self.assertIn("r.skills || r.items", core)
        self.assertIn("已加入全局 LoRA，未在任何模型卡启用", core)
        self.assertIn("已加入全局技能，未在任何模型卡启用", core)
        self.assertIn("file_exists === false", core)
        self.assertIn("parse_error", core)
        self.assertIn("source === \"builtin\"", core, "内置技能按 source/readonly 判只读")

    def test_dirty_keeps_checkboxes_and_excludes_scale(self):
        form = read(FORM)
        self.assertIn('if (el.id === "sThinkMax") return;', form)
        self.assertIn('if (String(el.id || "").indexOf("msLoraScale__") === 0) return;', form)
        self.assertIn('document.querySelectorAll("#paramsCard input[id], #paramsCard select[id], #filesCard input[id], #filesCard select[id]")', form)
        self.assertIn("window.ModelAssets.fillCard(d, m)", form)
        self.assertIn("window.ModelAssets.refreshTexts(d, m)", form)
        # checkbox 由 #filesCard input[id] 自然地进入快照；scale 输入带标识被跳过
        self.assertIn('data-ms-lora', read(CARD))
        self.assertIn('data-ms-scale', read(CARD))

    def test_apply_payload_includes_enabled_arrays_only_when_module_present(self):
        apply = read(APPLY)
        self.assertIn("window.ModelAssets.applyFields", apply)
        self.assertIn("payload.lora_enabled = assetFields.lora_enabled", apply)
        self.assertIn("payload.skills_enabled = assetFields.skills_enabled", apply)
        self.assertIn("Array.isArray(assetFields.lora_enabled)", apply)
        self.assertNotIn("lora_scales", apply)

    def test_rerender_hook_wired(self):
        i18n = read(I18N)
        self.assertIn("I18N.register(window.UI_I18N_EN_ASSETS || {})", i18n)
        self.assertIn("window.ModelAssets.refreshTexts", i18n)

    def test_help_dots_follow_existing_role_aria_contract(self):
        tags = html_tags()
        hits = [a for t, a, _ in tags
                if "help-dot" in (a.get("class") or "").split()
                and a.get("title", "").startswith(("上传只进入全局 LoRA", "上传只进入全局技能",
                                                   "勾选启用的 LoRA 集合", "技能勾选随模型卡保存"))]
        self.assertEqual(len(hits), 4, "LoRA/Skill 的四个问号圈说明应存在")
        for a in hits:
            self.assertEqual(a.get("role"), "button")
            self.assertEqual(a.get("tabindex"), "0")
            self.assertEqual(a.get("aria-label"), a.get("data-i18n-aria-label"))
            self.assertEqual(a.get("title"), a.get("data-i18n-title"))
            self.assertIn(a.get("title"), dictionary())

    def test_static_i18n_keys_in_new_sections_exist(self):
        entries = dictionary()
        html = chunk("loraGlobalCard", "resourceStatusGroup") + chunk("loraCardItem", "diagGroup") \
            + chunk("skillPreviewMask", "tsToolPickerMask")
        missing = sorted({k for k in DATA_I18N.findall(html) if k not in entries})
        self.assertEqual(missing, [], "新增静态文案缺英文词条：%r" % missing)

    def test_js_i18n_keys_exist_and_are_english(self):
        entries = dictionary()
        used = set()
        for path in (CORE, CARD):
            used.update(js_unescape(k) for k in T_CALL.findall(read(path)))
        missing = sorted(k for k in used if k not in entries)
        self.assertEqual(missing, [], "新增 JS 文案缺英文词条：%r" % missing)
        required = [
            "已加入全局 LoRA，未在任何模型卡启用",
            "已加入全局技能，未在任何模型卡启用",
            "已自动保存；下一条消息前生效（已加载时）",
            "勾选有未保存修改：需点「保存设置」或「应用并重启」；缩放已自动保存",
        "勾选有未保存修改：保存模型卡后下一条消息生效；未保存不生效",
            "缩放需为 0–2 的数字，未保存",
            "保存失败：{msg}（可重试）",
            "解析警告：{msg}",
            "文件缺失：启动前请重新上传或删除该条目",
            "内置 · 只读",
        ]
        for key in required:
            self.assertIn(key, entries, key)
            self.assertTrue(entries[key], key)
            self.assertNotRegex(entries[key], CJK, "英文词条残留中文：%s" % key)
        self.assertIn("LoRA 适配器", entries)
        self.assertIn("Skill 技能", entries)

    def test_node_behavior_tests_pass(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 运行 LoRA/Skill 前端行为测试")
        for name in ("model_assets_card.test.cjs", "model_assets_global.test.cjs"):
            path = JS_DIR / name
            self.assertTrue(path.is_file(), name)
            proc = subprocess.run([node, str(path)], cwd=str(ROOT), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(proc.returncode, 0,
                             "%s 失败：\n%s\n%s" % (name, proc.stdout, proc.stderr))
            self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
