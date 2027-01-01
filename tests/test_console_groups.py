# -*- coding: utf-8 -*-
"""控制台两栏改版的结构守卫。

左栏 = 模型卡片 → 运行状态与测试 → 个性化设置 → harness（模型卡）→ harness（全局），
两个 harness 分组默认折叠且各自显示实时摘要。
右栏 = 粘性操作条 → 参数（开关/选择/数值 → 采样 → 额外启动参数）→ 文件。
底栏诊断仍是全宽最后。保留全部控件 id，JS 绑定不变；这里钉住模块归属、顺序和内部边界。
"""
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_en

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")

ORDER = ["modelsCard", "statusGroup", "lookCard", "modelHarnessGroup",
         "harnessGroup", "applyBar", "paramsCard", "filesCard", "diagGroup"]


def from_id(start_id: str, end_id: str | None = None) -> str:
    start = UI.index(f'id="{start_id}"')
    end = UI.index("</main>") if end_id is None else UI.index(f'id="{end_id}"', start)
    return UI[start:end]


class ConsoleGroupsTest(unittest.TestCase):
    def test_two_columns_and_top_level_order(self):
        positions = [UI.index(f'id="{name}"') for name in ORDER]
        self.assertEqual(positions, sorted(positions), "两栏模块应按新结构顺序出现")
        left = UI[UI.index('class="leftcol"'):UI.index('class="rightcol"')]
        right = UI[UI.index('class="rightcol"'):UI.index('id="diagGroup"')]
        for cid in ("modelsCard", "statusGroup", "lookCard",
                    "modelHarnessGroup", "harnessGroup"):
            self.assertIn(f'id="{cid}"', left)
        self.assertLess(left.index('id="lookCard"'), left.index('id="modelHarnessGroup"'))
        self.assertLess(left.index('id="modelHarnessGroup"'), left.index('id="harnessGroup"'))
        for cid in ("applyBar", "paramsCard", "filesCard"):
            self.assertIn(f'id="{cid}"', right)
        self.assertLess(right.index('id="applyBar"'), right.index('id="paramsCard"'))
        self.assertLess(right.index('id="paramsCard"'), right.index('id="filesCard"'))
        self.assertNotIn('id="harnessGroup"', right)

    def test_params_card_owns_three_startup_groups_sampling_extra_and_advanced(self):
        g = from_id("paramsCard", "filesCard")
        for marker in ('id="paramSwitches"', 'id="paramSelects"', 'id="paramNumerics"',
                       'id="advancedStartup"', 'id="paramSampling"', 'id="paramExtra"',
                       'id="extraArgs"'):
            self.assertIn(marker, g)
        self.assertLess(g.index('id="paramSwitches"'), g.index('id="paramSelects"'))
        self.assertLess(g.index('id="paramSelects"'), g.index('id="paramNumerics"'))
        self.assertLess(g.index('id="paramNumerics"'), g.index('id="paramSampling"'))
        self.assertLess(g.index('id="paramSampling"'), g.index('id="paramExtra"'))
        self.assertGreaterEqual(g.count('class="param-divider"'), 2,
                                "采样前/额外启动参数前应有明确的分割线")
        # 文件不再混在参数卡里
        for fid in ("modelFile", "mmprojFile", "mtpModel", "engramPath"):
            self.assertNotIn(f'id="{fid}"', g)

    def test_sampling_exposes_exactly_six_fields_and_folds_the_rest(self):
        g = from_id("paramsCard", "filesCard")
        main = g[g.index('class="sampler sampling-main"'):g.index('class="advanced"', g.index('class="sampler sampling-main"'))]
        ids = [ident for ident in ("sTemp", "sTopP", "sTopK", "sMinP", "sPres", "sRep",
                                   "sFreq", "sRepN", "sDry", "sSeed") if f'id="{ident}"' in main]
        self.assertEqual(ids, ["sTemp", "sTopP", "sTopK", "sMinP", "sPres", "sRep"])
        # 高级采样在同卡的后一个 details 里，收起其余所有采样控件
        advanced = g[g.rindex('<details class="advanced">'):]
        for ident in ("sFreq", "sRepN", "sDry", "sDryBase", "sDryAllowed", "sDryLastN",
                      "sSeed", "sTypical", "sNPredict", "sXtcP", "sXtcT",
                      "sMirostat", "sMirostatTau", "sMirostatEta"):
            self.assertIn(f'id="{ident}"', advanced)
        self.assertIn("高级采样", g)

    def test_files_card_owns_model_mmproj_draft_head_and_engram_in_order(self):
        g = from_id("filesCard", "diagGroup")
        ids = ["modelFileItem", "mmprojItem", "mtpItem", "engramItem"]
        for ident in ids:
            self.assertIn(f'id="{ident}"', g)
        self.assertEqual([g.index(f'id="{ident}"') for ident in ids],
                         sorted(g.index(f'id="{ident}"') for ident in ids))
        # 草稿头文件 + 类型选择 + 全部草稿头关联参数紧跟 mtpItem 行，不再散落在普通参数组
        mtp = g[g.index('id="mtpItem"'):g.index('id="engramItem"')]
        for ident in ("draftType", "draftTypeHint", "mtpModel", "draftThreads",
                      "draftThreadsBatch", "draftNMax", "draftNMin"):
            self.assertIn(f'id="{ident}"', mtp)
        mm = g[g.index('id="mmprojItem"'):g.index('id="mtpItem"')]
        self.assertIn('id="vision"', mm)
        self.assertIn('id="mmprojFile"', mm)

    def test_moe_fields_live_in_advanced_by_default_but_are_moved_by_js_for_moe(self):
        g = from_id("paramsCard", "filesCard")
        adv = g[g.index('id="advancedStartup"'):g.index('id="paramSampling"')]
        self.assertIn('id="moeSwitchField"', adv)
        self.assertIn('id="moeNumericField"', adv)
        js = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
        self.assertIn("function arrangeModelSpecificFields", js)
        self.assertIn("Number(m && m.experts) > 0", js)
        self.assertIn("appendChild(moeSwitch)", js)
        self.assertIn("appendChild(moeNum)", js)

    def test_model_harness_group_owns_tools_and_trust(self):
        g = from_id("modelHarnessGroup", "harnessGroup")
        self.assertIn('id="trustCard"', g)
        for ident in ("trustLevelSection", "toolModeSection", "toolFaceSection",
                      "permissionSection", "budgetSection", "toolSurfaceBox",
                      "maxRoundsRow", "trustBase"):
            self.assertIn(f'id="{ident}"', g)
        self.assertNotIn('id="sandboxCard"', g, "沙箱在 harness（全局）")
        self.assertNotIn('id="max_rounds"', g)
        self.assertNotIn('id="lookCard"', g)
        tag = UI[UI.rindex("<", 0, UI.index('id="modelHarnessGroup"')):UI.index('>', UI.index('id="modelHarnessGroup"')) + 1]
        self.assertIn("<details", tag)
        self.assertNotIn(" open", tag)
        for ident in ("mhTrust", "mhMode", "mhPerm", "mhRounds"):
            self.assertIn(f'id="{ident}"', g)

    def test_status_group_owns_service_and_test_only(self):
        g = from_id("statusGroup", "lookCard")
        for cid in ("statusCard", "testCard"):
            self.assertIn(f'id="{cid}"', g)
        self.assertNotIn('id="tipsCard"', UI, "调参参考卡已删除")
        self.assertNotIn('id="tipsList"', UI)
        self.assertNotIn('id="tipsMeta"', UI)

    def test_look_card_owns_model_prompt_and_sits_before_harness(self):
        start = UI.index('id="lookCard"')
        g = UI[start:UI.index("</section>", start)]
        self.assertIn('id="sModelPrompt"', g)
        self.assertIn('id="btnSavePrompt"', g)
        self.assertIn('data-i18n="个性化设置"', g)
        self.assertIn('id="sModelName"', g)
        self.assertIn('id="sModelAvatar"', g)
        self.assertNotIn("<details", g, "个性化设置不折成摘要")
        self.assertLess(UI.index('id="lookCard"'), UI.index('id="modelHarnessGroup"'))

    def test_harness_card_is_a_collapsible_global_group(self):
        g = from_id("harnessGroup", "diagGroup")
        self.assertIn("<details", UI[UI.rindex("<", 0, UI.index('id="harnessGroup"')):UI.index('>', UI.index('id="harnessGroup"')) + 1])
        self.assertNotIn(" open", UI[UI.rindex("<", 0, UI.index('id="harnessGroup"')):UI.index('>', UI.index('id="harnessGroup"')) + 1])
        for cid in ("requestCard", "sandboxCard"):
            self.assertIn(f'id="{cid}"', g)
        self.assertNotIn('id="maxRoundsRow"', g, "每卡轮次已迁入 harness（模型卡）")
        self.assertIn('id="harnessSummary"', g)
        self.assertIn('id="harnessDownload"', g)
        self.assertIn('data-i18n="harness 功能（全局）"', g)

    def test_diag_stays_full_width_below_both_columns(self):
        self.assertLess(UI.index('class="rightcol"'), UI.index('id="diagGroup"'))
        diag = UI[UI.index('id="diagGroup"'):UI.index("</main>")]
        self.assertIn("diag-body", diag)
        self.assertIn('id="auditCard"', diag)
        self.assertIn('id="logsCard"', diag)

    def test_new_and_existing_headings_are_translated(self):
        en = console_en()
        for key in ("个性化设置", "运行状态与测试", "参数", "文件",
                    "harness 功能（模型卡）", "harness 功能（全局）",
                    "工具与信任", "信任等级", "工具模式", "工具面", "权限", "运行预算",
                    "开关类参数", "选择类参数",
                    "数值 / 容量类参数", "高级启动参数", "诊断"):
            self.assertIn(f'data-i18n="{key}"', UI)
            self.assertIn(f'"{key}":', en, key)


if __name__ == "__main__":
    unittest.main()
