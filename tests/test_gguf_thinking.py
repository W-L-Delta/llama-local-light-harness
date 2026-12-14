# -*- coding: utf-8 -*-
"""思考模式能力探测（W2-02）：按 chat template 判定，不按模型名写死。

四种真实模板：
* Qwen4：`reasoning_effort not in ('xhigh','high','low','off')` → 四档
* Qwen3.5：只有 `enable_thinking` → off/on
* 两者都有 → 只走 reasoning_effort（不混发，W2-06）
* 都没有 → 不支持（UI 置灰）
"""
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.gguf import gguf_meta, thinking_capability  # noqa: E402


class CapabilityTest(unittest.TestCase):
    def test_qwen4_four_levels(self):
        # 真 Qwen4 模板同时支持 enable_thinking，所以 off 档保留（用布尔表达）
        tpl = ("{% if enable_thinking %}t{% endif %}"
               "{% if reasoning_effort is defined and reasoning_effort not in "
               "('xhigh','high','low','off') %}...{% endif %}")
        cap = thinking_capability(tpl)
        self.assertEqual(cap["thinking_kwarg"], "reasoning_effort")
        self.assertEqual(cap["thinking_levels"], ["xhigh", "high", "low", "off"])
        self.assertEqual(cap["thinking_off_kwarg"], "enable_thinking")

    def test_effort_only_template_cannot_offer_off(self):
        # 实测 effort=off 会 500：纯 effort 模板必须把 off 档去掉
        cap = thinking_capability("{% if reasoning_effort in ('low','high','off') %}x{% endif %}")
        self.assertNotIn("off", cap["thinking_levels"])
        self.assertEqual(cap["thinking_off_kwarg"], "")

    def test_custom_effort_set_from_template(self):
        cap = thinking_capability("{% if reasoning_effort in ('low','medium','high') %}x{% endif %}")
        self.assertEqual(cap["thinking_levels"], ["low", "medium", "high"])

    def test_boolean_template(self):
        cap = thinking_capability("{% if enable_thinking %}...{% endif %}")
        self.assertEqual(cap["thinking_kwarg"], "enable_thinking")
        self.assertEqual(cap["thinking_levels"], ["off", "on"])

    def test_bare_thinking_variable_is_a_switch(self):
        cap = thinking_capability("{% if thinking %}...{% endif %}")
        self.assertEqual(cap["thinking_kwarg"], "thinking")
        self.assertEqual(cap["thinking_levels"], ["off", "on"])
        self.assertEqual(cap["thinking_off_kwarg"], "thinking")

    def test_plain_word_thinking_is_not_a_switch(self):
        cap = thinking_capability(
            "{% for m in messages %}{{ m.content }} thinking about it {% endfor %}")
        self.assertEqual(cap["thinking_kwarg"], "")
        self.assertEqual(cap["thinking_levels"], [])

    def test_both_variables_use_effort_only(self):
        cap = thinking_capability(
            "{% if reasoning_effort %}e{% endif %}{% if enable_thinking %}t{% endif %}")
        self.assertEqual(cap["thinking_kwarg"], "reasoning_effort")
        self.assertNotIn("enable_thinking", cap["thinking_kwarg"])

    def test_unsupported_template(self):
        for tpl in ("", "{% for m in messages %}{{ m.content }}{% endfor %}", None):
            cap = thinking_capability(tpl)
            self.assertEqual(cap["thinking_kwarg"], "")
            self.assertEqual(cap["thinking_levels"], [])
            self.assertFalse(cap["thinking_auto"])

    def test_defaults_on_missing_meta(self):
        meta = gguf_meta("")
        self.assertEqual(meta["thinking_levels"], [])
        self.assertEqual(meta["thinking_kwarg"], "")


class RealModelTest(unittest.TestCase):
    MODEL = Path(os.environ.get("TLH_TEST_GGUF")
                 or r"C:\Temp\Qwen4-35B-A3B\Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf")

    @unittest.skipUnless(MODEL.exists(), "没有 Qwen4 GGUF（可设 TLH_TEST_GGUF）")
    def test_qwen4_gguf_reports_effort(self):
        meta = gguf_meta(str(self.MODEL))
        self.assertEqual(meta["thinking_kwarg"], "reasoning_effort", meta["thinking_levels"])
        self.assertIn("off", meta["thinking_levels"])
        self.assertIn("high", meta["thinking_levels"])


class ModelCardFieldsTest(unittest.TestCase):
    """W2-03：能力字段要出现在模型卡上（/api/state 的 models.*）。"""

    def _fields(self, meta, card=None):
        import modelcards
        values = {"base": dict(card or {})}
        with mock.patch.object(modelcards, "gguf_meta", return_value=meta):
            return modelcards.thinking_fields(values, "base", "m.gguf")

    def test_capable_card(self):
        fields = self._fields({"thinking_kwarg": "reasoning_effort",
                               "thinking_levels": ["off", "low", "high", "xhigh"],
                               "thinking_auto": True})
        self.assertTrue(fields["thinking_ok"])
        self.assertEqual(fields["thinking_kwarg"], "reasoning_effort")
        self.assertEqual(fields["thinking"], "auto")   # 默认档
        self.assertEqual(len(fields["thinking_levels"]), 4)

    def test_incapable_card(self):
        fields = self._fields({})
        self.assertFalse(fields["thinking_ok"])
        self.assertEqual(fields["thinking_levels"], [])
        self.assertEqual(fields["thinking_kwarg"], "")

    def test_card_setting_is_read(self):
        fields = self._fields({"thinking_levels": ["off", "on"]}, {"thinking": "on"})
        self.assertEqual(fields["thinking"], "on")


class ThinkingApiTest(unittest.TestCase):
    """W2-04：合法值写入、非法值 400 且不落盘、切模型回退 auto。"""

    def setUp(self):
        from api import post_models
        self.api = post_models

    def _app(self, levels):
        import types
        app = types.SimpleNamespace()
        app.parse_conf = lambda: {}
        app.all_roles = lambda values: {"base": {}, "qwen": {}}
        app.build_models = lambda values: {"base": {"thinking_levels": levels,
                                                    "thinking_kwarg": "reasoning_effort"}}
        app.backup_conf = mock.Mock()
        app.update_conf = mock.Mock()
        return app

    def _h(self):
        class H:
            out = None
            def _json(self, payload, status=200):
                self.out = (payload, status); return self.out
            def _error(self, message, status=400):
                self.out = ({"error": message}, status); return self.out
        return H()

    def test_valid_mode_is_saved(self):
        h, app = self._h(), self._app(["off", "low", "high", "xhigh"])
        self.api.post_24_model_thinking(h, "", {"model": "base", "thinking": "high"}, app)
        self.assertEqual(h.out[1], 200)
        app.update_conf.assert_called_once_with({"gpu": {"thinking": "high"}})

    def test_invalid_mode_is_400_and_not_saved(self):
        h, app = self._h(), self._app(["off", "on"])
        self.api.post_24_model_thinking(h, "", {"model": "base", "thinking": "xhigh"}, app)
        self.assertEqual(h.out[1], 400)
        app.update_conf.assert_not_called()

    def test_auto_always_allowed(self):
        h, app = self._h(), self._app([])
        self.api.post_24_model_thinking(h, "", {"model": "base", "thinking": "auto"}, app)
        self.assertEqual(h.out[1], 200)


class ThinkingFallbackTest(unittest.TestCase):
    def test_unsupported_saved_mode_falls_back_to_auto(self):
        import modelcards
        with mock.patch.object(modelcards, "gguf_meta",
                               return_value={"thinking_levels": ["off", "on"]}):
            fields = modelcards.thinking_fields({"base": {"thinking": "xhigh"}}, "base", "m.gguf")
        self.assertEqual(fields["thinking"], "auto")


class PropsThinkingTest(unittest.TestCase):
    """GGUF 读不到能力时，用运行中 llama-server 的 /props 补（新版 llama.cpp 的权威来源）。"""

    def _card(self, path):
        return {"exists": True, "path": path, "alias": "qwen4", "thinking": "high",
                "thinking_ok": False, "thinking_kwarg": "", "thinking_levels": [],
                "thinking_auto": False, "thinking_both": False,
                "thinking_off_kwarg": ""}

    def _run(self, props, card):
        from modelcards_build import _fill_thinking_from_props
        with mock.patch("core.llama_props.props", return_value=props):
            _fill_thinking_from_props(
                {"models": {"active": "base"}, "server": {"port": "8090"}},
                {"base": card})
        return card

    def test_props_template_fills_empty_capability(self):
        path = str(Path(__file__).resolve().parent / "fake-qwen4.gguf")
        card = self._card(path)
        tpl = ("{% if enable_thinking %}t{% endif %}"
               "{% if reasoning_effort not in ('xhigh','high','low','off') %}x{% endif %}")
        self._run({"model_path": path, "chat_template": tpl, "chat_template_caps": {}}, card)
        self.assertTrue(card["thinking_ok"])
        self.assertEqual(card["thinking_kwarg"], "reasoning_effort")
        self.assertEqual(card["thinking_levels"], ["xhigh", "high", "low", "off"])
        self.assertEqual(card["thinking"], "high")
        self.assertTrue(card["thinking_both"])
        self.assertEqual(card["thinking_off_kwarg"], "enable_thinking")

    def test_props_caps_fallback_without_template(self):
        path = str(Path(__file__).resolve().parent / "fake-qwen4.gguf")
        card = self._card(path)
        props = {
            "model_path": path, "chat_template": "",
            "chat_template_caps": {
                "supports_reasoning_effort": True,
                "reasoning_effort_levels": ["off", "low", "high", "medium"],
                "reasoning_effort_rejected": ["medium"],
            },
        }
        self._run(props, card)
        # caps 兜底：off 没有布尔变量可用，先不提供；被 rejected 的档位也不给
        self.assertEqual(card["thinking_levels"], ["low", "high"])
        self.assertEqual(card["thinking_kwarg"], "reasoning_effort")

    def test_other_model_is_not_overwritten(self):
        path = str(Path(__file__).resolve().parent / "fake-qwen4.gguf")
        card = self._card(path)
        self._run({"model_path": "Z:/another-model.gguf",
                   "chat_template": "{% if enable_thinking %}t{% endif %}"}, card)
        self.assertEqual(card["thinking_levels"], [])
        self.assertFalse(card["thinking_ok"])


class NoMixedKwargsTest(unittest.TestCase):
    """W2-06：模板双变量时只解析一个，并标记；API 不接受直接传 kwarg。"""

    def test_both_variables_are_flagged(self):
        cap = thinking_capability(
            "{% if reasoning_effort %}e{% endif %}{% if enable_thinking %}t{% endif %}")
        self.assertEqual(cap["thinking_kwarg"], "reasoning_effort")
        self.assertTrue(cap["thinking_both"])

    def test_single_variable_not_flagged(self):
        self.assertFalse(thinking_capability("{% if enable_thinking %}t{% endif %}")["thinking_both"])

    def test_card_exposes_flag(self):
        import modelcards
        with mock.patch.object(modelcards, "gguf_meta",
                               return_value={"thinking_levels": ["off", "high"],
                                             "thinking_kwarg": "reasoning_effort",
                                             "thinking_both": True}):
            fields = modelcards.thinking_fields({}, "base", "m.gguf")
        self.assertTrue(fields["thinking_both"])

    def test_api_rejects_direct_kwargs(self):
        from api import post_models
        class H:
            out = None
            def _json(self, payload, status=200): self.out = (payload, status); return self.out
            def _error(self, message, status=400): self.out = ({"error": message}, status); return self.out
        h = H()
        app = mock.Mock()
        post_models.post_24_model_thinking(
            h, "", {"model": "base", "thinking": "high",
                    "chat_template_kwargs": {"enable_thinking": True}}, app)
        self.assertEqual(h.out[1], 400)
        app.update_conf.assert_not_called()


if __name__ == "__main__":
    unittest.main()
