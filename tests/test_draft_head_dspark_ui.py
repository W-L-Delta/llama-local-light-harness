# -*- coding: utf-8 -*-
"""草稿头（MTP / DSpark）合并契约测试：推荐预算与 UI 静态接线。

对应 `.tmp/audit-2026-12-24/draft-head-contract.md` 测试 7、8：

7. 推荐：dspark 草稿头按 `mtp_size` 计入预算、备注含 DSpark、关闭为 0；
8. UI 静态接线：`#draftType`、通用草稿头文案、`draft_type` payload、新建卡弹窗与 i18n。

字段/apply/扫描/extra_args 见 test_draft_head_dspark.py；新建卡/启动器见
test_draft_head_dspark_cards.py（三份合计覆盖契约测试 1–8）。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

try:  # `-m unittest tests.x` / `discover -s tests` 两种入口
    from tests._console import actions_source, console_en, render_card_source
except ImportError:
    from _console import actions_source, console_en, render_card_source

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuning  # noqa: E402
from core.recommend import mtp_mb  # noqa: E402

MIB = 1024 * 1024
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
CARD = render_card_source()
ACTIONS = actions_source()
RENDER_FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
RENDER_JS = (ROOT / "panel" / "assets" / "ui" / "render.js").read_text(encoding="utf-8")
RECOMMEND_JS = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")
I18N_EN = console_en()


# --------------------------------------------------------------------------- 7. 推荐


class DSparkRecommendTest(unittest.TestCase):
    """契约测试 7：dspark 草稿头按 mtp_size 计入推荐预算与备注。"""

    HW = {
        "gpu_name": "RTX 4090", "vram_total_mb": 24576, "vram_used_mb": 0,
        "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
        "vram_free_mb": 24000, "ram_total_gb": 64, "ram_used_gb": 8,
        "ram_channels": 2, "ram_bw_gbs": 80.0, "cpu_threads": 16, "disk_free_gb": 100,
    }
    META = {"layers": 40, "heads": 32, "heads_kv": 8, "embd": 4096,
            "experts": 0, "experts_used": 0, "ctx_train": 0}
    ANSWERS = {"purposes": ["chat"], "quality": 60, "ctx_per": 8192, "sessions": 1,
               "offload": True, "vision": False, "web": False}
    CUR = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
           "extra_args": ""}
    MODEL_MB, DRAFT_MB, LAYERS = 4096, 1024, 40

    def _info(self, mtp=False, mtp_size_mb=0, draft_type="dspark"):
        model_mb = self.MODEL_MB
        return {
            "path": "", "label": "Qwen4", "file": "q.gguf", "quant": "Q4_K_M",
            "ngl": self.LAYERS, "ctx": 8192, "ctk": "q8_0", "ctv": "q8_0",
            "vision_ok": False, "max_tokens": 4096, "sampling": {},
            "size": int(model_mb * MIB), "weights_size": int(model_mb * MIB),
            "engram_present": False, "engram_size": 0, "engram_mode": "",
            "mtp": bool(mtp), "mtp_size": int(mtp_size_mb * MIB),
            "draft_type": draft_type,
        }

    def _rec(self, info, hw=None):
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value={"base": {}}), \
             mock.patch.object(tuning, "build_models", return_value={"base": info}), \
             mock.patch.object(tuning, "gguf_meta", return_value=self.META), \
             mock.patch.object(tuning, "card_settings", return_value=self.CUR), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=hw or self.HW), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.recommend_card({"model": "base", "answers": self.ANSWERS})

    def test_mtp_mb_counts_dspark_draft_size(self):
        self.assertEqual(mtp_mb({"mtp": True, "mtp_size": self.DRAFT_MB * MIB,
                                 "draft_type": "dspark"}), float(self.DRAFT_MB))
        self.assertEqual(mtp_mb({"mtp": False, "mtp_size": self.DRAFT_MB * MIB,
                                 "draft_type": "dspark"}), 0.0)
        self.assertEqual(mtp_mb({"mtp": True, "mtp_size": 0,
                                 "draft_type": "dspark"}), 0.0)

    def test_mtp_mb_eagle3_gptoss_uses_measured_gpu_footprint(self):
        info = {"mtp": True, "mtp_size": 1643 * MIB, "draft_type": "eagle3"}
        self.assertAlmostEqual(mtp_mb(info, {"arch": "gpt-oss"}, 131072), 1150.47, places=1)
        self.assertAlmostEqual(mtp_mb(info), 1643.0, places=1)

    def test_dspark_draft_counts_in_budget_and_peak(self):
        off = self._rec(self._info(False, self.DRAFT_MB))
        on = self._rec(self._info(True, self.DRAFT_MB))
        self.assertEqual(off["budget"]["mtp_mb"], 0)
        self.assertEqual(on["budget"]["mtp_mb"], self.DRAFT_MB)
        self.assertAlmostEqual(on["budget"]["peak_mb"] - off["budget"]["peak_mb"],
                               self.DRAFT_MB, delta=1)

    def test_dspark_note_mentions_dspark_and_mib(self):
        on = self._rec(self._info(True, self.DRAFT_MB, draft_type="dspark"))
        notes = on["notes"]
        self.assertTrue(any("DSpark" in n and str(self.DRAFT_MB) in n
                            and "已计入推荐预算" in n for n in notes), notes)
        self.assertTrue(any("草稿头" in n for n in notes), notes)
        off = self._rec(self._info(False, self.DRAFT_MB, draft_type="dspark"))
        self.assertFalse(any("DSpark" in n for n in off["notes"]), off["notes"])

    def test_mtp_note_still_mentions_mtp_and_mib(self):
        on = self._rec(self._info(True, self.DRAFT_MB, draft_type="mtp"))
        self.assertTrue(any("MTP" in n and str(self.DRAFT_MB) in n
                            for n in on["notes"]), on["notes"])

    def test_recommend_ui_strings_are_generic(self):
        self.assertIn("草稿头 {gb} GB", RENDER_JS)
        self.assertIn('"草稿头 {gb} GB":', I18N_EN)
        self.assertIn(" + 草稿头 {mb}", RECOMMEND_JS)
        self.assertIn('" + 草稿头 {mb}":', I18N_EN)
        self.assertIn("b.mtp_mb", RECOMMEND_JS)
        self.assertIn("草稿头开启时一键推荐计入", RENDER_FORM)
        self.assertNotIn("一键推荐未计入", RENDER_FORM)
        for key in ("草稿头文件额外占约 {gb} GB 显存/内存；草稿头开启时一键推荐计入",
                    "草稿头会额外占显存/内存（草稿头文件大小）；草稿头开启时一键推荐计入"):
            self.assertIn('"%s":' % key, I18N_EN, key)


# --------------------------------------------------------------------------- 8. UI 静态


class DSparkUiStaticTest(unittest.TestCase):
    """契约测试 8：控制台/新建卡 UI 接线、文案与 i18n。"""

    def _tag(self, tag_id: str) -> str:
        start = UI.index('id="%s"' % tag_id)
        begin = UI.rindex("<", 0, start)
        return UI[begin:UI.index(">", start) + 1]

    def test_file_card_has_draft_type_select_and_keeps_old_ids(self):
        for ident in ("mtp", "mtpModel", "mtpLbl", "mtpHint", "mtpVramHint",
                      "draftThreads", "draftThreadsBatch", "draftNMax", "draftNMin",
                      "btnPickMtp", "draftType", "draftTypeHint"):
            self.assertIn('id="%s"' % ident, UI, ident)
        # 位置仍在 mmprojItem 之后、engramItem 之前
        self.assertLess(UI.index('id="mmprojItem"'), UI.index('id="mtpItem"'))
        self.assertLess(UI.index('id="mtpItem"'), UI.index('id="engramItem"'))
        start = UI.index('id="mtpItem"')
        block = UI[start:UI.index('id="engramItem"', start)]
        self.assertIn('id="draftType"', block)
        self.assertIn('id="draftTypeHint"', block)
        for ident in ("mtpModel", "draftThreads", "draftThreadsBatch",
                      "draftNMax", "draftNMin"):
            self.assertIn('id="%s"' % ident, block)
        self.assertIn('<option value="mtp"', block)
        self.assertIn('<option value="dspark"', block)
        self.assertIn('<option value="eagle3"', block)
        self.assertIn("DSpark", block)

    def test_draft_head_labels_and_hints_are_generic(self):
        for needle in ("草稿头（投机解码）", "草稿头类型", "草稿头文件",
                       "草稿头线程", "草稿头 token", "draft_type"):
            self.assertIn(needle, UI, needle)
        self.assertIn("--spec-type draft-mtp | draft-dspark | draft-eagle3", UI)
        self.assertIn("--spec-draft-model", UI)
        self.assertIn('k">-td / -tbd', UI)
        self.assertIn("最多（留空=按类型：MTP 2 / Eagle3 3 / DSpark 7 或 block size）", UI)
        self.assertIn("最少（留空=0）", UI)
        self.assertIn("草稿线程（留空=跟随）", UI)
        self.assertIn("草稿批处理（留空=跟随）", UI)
        self.assertIn("MTP：可用模型内置 MTP 头（文件留空）或独立 MTP 文件；--spec-type draft-mtp",
                      UI)
        # DSpark 文案由 renderFormTexts 按 #draftType 当前值动态写入，不在初始 HTML 里
        dspark_hint = ("DSpark：需选独立草稿头文件（.gguf）；--spec-type draft-dspark；"
                       "draft_n_max 按草稿头 block size")
        self.assertIn(dspark_hint, I18N_EN)
        self.assertIn(dspark_hint, RENDER_FORM)
        self.assertIn("MTP：可用模型内置 MTP 头（文件留空）或独立 MTP 文件；--spec-type draft-mtp",
                      I18N_EN)
        self.assertNotIn("MTP 投机解码", UI)
        self.assertNotIn("MTP 草稿文件", UI)
        self.assertNotIn("MTP 草稿线程", UI)
        self.assertNotIn("MTP 草稿 token", UI)

    def test_draft_model_placeholder_and_i18n(self):
        tag = self._tag("mtpModel")
        self.assertIn("data-i18n-placeholder=", tag)
        self.assertIn("Qwen3.5-0.8B-DSpark.gguf", tag)
        self.assertIn("MTP 可留空=内置头；DSpark / Eagle3 必选", tag)
        self.assertIn("选择草稿头文件", ACTIONS)
        self.assertIn("选择草稿头文件", I18N_EN)
        self.assertIn("草稿头文件（可选；Eagle3 / DSpark 需选）", I18N_EN)
        self.assertIn("启用草稿头", I18N_EN)
        self.assertIn("不使用草稿头", I18N_EN)

    def test_form_fills_and_renders_draft_head_type(self):
        for needle in ("draftType", "draft_type", "draft_block_size", "draft_n_max"):
            self.assertIn(needle, RENDER_FORM, needle)
        self.assertIn("draftTypeEl.value = m.draft_type || \"mtp\"", RENDER_FORM)
        self.assertIn('$("#draftType")', RENDER_FORM)
        # 新动态文案
        for key in ("草稿头文件：{file}", "草稿头文件不存在",
                    "DSpark 需要选择草稿头文件", "Eagle3 需要选择草稿头文件",
                    "使用模型内置 MTP 头"):
            self.assertIn(key, RENDER_FORM, key)
            self.assertIn('"%s":' % key, I18N_EN, key)

    def test_actions_apply_sends_draft_type(self):
        self.assertIn('draft_type: $("#draftType").value', ACTIONS)
        for needle in ('mtp: $("#mtp").checked', 'mtp_model: $("#mtpModel").value.trim()',
                       'draft_threads: $("#draftThreads").value.trim()',
                       'draft_n_max: $("#draftNMax").value.trim()'):
            self.assertIn(needle, ACTIONS, needle)

    def test_actions_auto_detect_dspark_and_generic_copy(self):
        actions = ACTIONS
        self.assertIn("dspark", actions.lower())
        self.assertIn('replace(/^(?:mtp|dspark|eagle[-_.]?3)[-_.]?/i', actions.replace(" ", ""),
                      "附件名比对需剥掉 dspark 前缀")
        self.assertIn("没有发现同目录的 Engram / 草稿头 / 投影", actions)
        self.assertIn('"没有发现同目录的 Engram / 草稿头 / 投影":', I18N_EN)

    def test_dspark_files_are_excluded_from_main_dropdown(self):
        # 新建卡主模型下拉过滤 f.mtp（dspark 也是 mtp=true），草稿头不进主模型候选
        self.assertIn("!f.mmproj && !f.mtp", CARD)
        self.assertIn("DSpark", CARD, "新建卡弹窗应能识别 DSpark 草稿头类型")

    def test_new_card_modal_has_draft_type(self):
        for needle in ("nmDraftType", "nmMtp", "nmMtpOn", "nmMtpBrowse", "nmMtpHint"):
            self.assertIn(needle, CARD, needle)
        self.assertIn("draft_type", CARD)
        self.assertIn("draft_type: draftTypeSel.value", CARD)
        self.assertIn("草稿头文件（可选；Eagle3 / DSpark 需选）", CARD)
        self.assertIn("启用草稿头", CARD)
        self.assertIn("不使用草稿头", CARD)
        self.assertIn("DSpark", CARD)

    def test_eagle3_type_option_hints_and_detection(self):
        self.assertIn('<option value="eagle3"', UI)
        self.assertIn('<option value="eagle3"', CARD)
        eagle_hint = ("Eagle3：需选独立草稿头文件（.gguf）；--spec-type draft-eagle3；"
                      "draft_n_max 默认 3")
        self.assertIn(eagle_hint, I18N_EN)
        self.assertIn(eagle_hint, RENDER_FORM)
        self.assertIn("Eagle3 需要选择草稿头文件", I18N_EN)
        self.assertIn("eagle[-_ ]?3", RENDER_FORM)
        self.assertIn("Eagle3", CARD)

    def test_apply_payload_static_has_draft_type_and_type_hint_keys(self):
        for key in ("草稿头类型", "draft_type"):
            self.assertIn(key, UI)
        for needle in ("草稿头（投机解码）", "草稿头类型", "草稿头文件"):
            self.assertIn(f'data-i18n="{needle}"', UI, needle)
            self.assertIn(f'"{needle}":', I18N_EN, needle)
        self.assertIn('"draft_type":', (ROOT / "panel" / "assets" / "ui" / "i18n-en.js")
                      .read_text(encoding="utf-8"))

    def test_old_mtp_only_keys_are_removed(self):
        for key in ("MTP 草稿文件（可选）", "启用 MTP", "不使用 MTP",
                    "MTP 草稿文件：{file}", "没有发现同目录的 MTP 草稿文件",
                    "MTP 投机解码", "MTP 草稿文件", "MTP 草稿线程",
                    "MTP 草稿 token", "选择 MTP 草稿文件",
                    "草稿文件额外占约 {gb} GB 显存/内存；MTP 开启时一键推荐计入",
                    "MTP 会额外占显存/内存（草稿文件大小）；MTP 开启时一键推荐计入"):
            self.assertNotIn('"%s":' % key, I18N_EN, "旧的 MTP 专用死键应删除：" + key)
        # 仍在用的 MTP 词条保留
        self.assertIn('"使用模型内置 MTP 头":', I18N_EN)
        self.assertIn('"MTP":', I18N_EN)


if __name__ == "__main__":
    unittest.main()
