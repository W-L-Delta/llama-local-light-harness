# -*- coding: utf-8 -*-
"""工具权限上限从「一键推荐」搬到「模型权限」卡（2026-12-05 实测）。

推荐弹窗只回答「这张卡怎么跑」；工具权限是安全策略，应该和信任等级放一起。
顺手把卡名从「模型信任等级」改成「模型权限」（卡里现在管两件事）。
后端也要改：推荐写卡时**不能**再顺手把 tools_level 覆盖掉。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
from core import tuning, tuning_apply  # noqa: E402

UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
REC = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")


class TrustToolsUiTest(unittest.TestCase):
    def test_tools_select_lives_in_permission_card(self):
        self.assertIn('id="trustTools"', UI)
        self.assertIn("工具与信任", UI)
        self.assertIn("工具权限上限", UI)
        group = UI[UI.index('id="modelHarnessGroup"'):UI.index('id="harnessGroup"')]
        self.assertIn('id="permissionSection"', group)

    def test_recommend_dialog_no_longer_has_tools(self):
        self.assertNotIn('id="recTools"', REC)
        self.assertNotIn("tools_level", REC, "推荐弹窗不该再读写 tools_level")


class SetTrustTest(unittest.TestCase):
    def _values(self):
        return {"models": {"active": "base"}, "model": {"model": "m.gguf"}}

    def test_tools_only_update(self):
        with mock.patch.object(ctl, "parse_conf", return_value=self._values()), \
             mock.patch.object(ctl, "all_roles", return_value=["base"]), \
             mock.patch.object(ctl, "backup_conf"), \
             mock.patch.object(ctl, "update_conf") as upd, \
             mock.patch.object(ctl, "trust_policy", return_value={}), \
             mock.patch.object(ctl, "log"):
            res = ctl.set_trust({"model": "base", "tools_level": "write"})
        self.assertTrue(res["ok"])
        self.assertEqual(upd.call_args[0][0], {"gpu": {"tools_level": "write"}})

    def test_trust_and_tools_together(self):
        with mock.patch.object(ctl, "parse_conf", return_value=self._values()), \
             mock.patch.object(ctl, "all_roles", return_value=["base"]), \
             mock.patch.object(ctl, "backup_conf"), \
             mock.patch.object(ctl, "update_conf") as upd, \
             mock.patch.object(ctl, "trust_policy", return_value={}), \
             mock.patch.object(ctl, "log"):
            ctl.set_trust({"model": "base", "trust": "lenient", "tools_level": "read"})
        self.assertEqual(
            upd.call_args[0][0],
            {"gpu": {"trust": "t3", "tools_level": "read"}},
            "旧 lenient 读侧归一为 T3，不再写已废弃的 trust_ask")

    def test_bad_tools_level_rejected(self):
        with mock.patch.object(ctl, "parse_conf", return_value=self._values()), \
             mock.patch.object(ctl, "all_roles", return_value=["base"]):
            with self.assertRaises(ValueError):
                ctl.set_trust({"model": "base", "tools_level": "root"})

    def test_empty_payload_rejected(self):
        with mock.patch.object(ctl, "parse_conf", return_value=self._values()), \
             mock.patch.object(ctl, "all_roles", return_value=["base"]):
            with self.assertRaises(ValueError):
                ctl.set_trust({"model": "base"})


class ApplyRecommendTest(unittest.TestCase):
    def test_apply_no_longer_writes_tools_level(self):
        values = {"models": {"active": "base"}}
        payload = {"model": "base", "apply": {
            "n_gpu_layers": "10", "ctx_size": "4096", "parallel": "1",
            "max_tokens": "512", "cache_type_k": "q8_0", "cache_type_v": "q8_0",
            "flash_attn": "on", "vision": "false", "web": "false", "extra_args": "",
        }}
        with mock.patch.object(tuning_apply, "parse_conf", return_value=values), \
             mock.patch.object(tuning_apply, "all_roles", return_value=["base"]), \
             mock.patch.object(tuning_apply, "build_models", return_value={"base": {"vision_ok": False}}), \
             mock.patch.object(tuning_apply, "backup_conf"), \
             mock.patch.object(tuning_apply, "update_conf") as upd, \
             mock.patch.object(tuning_apply, "log"):
            res = tuning_apply.apply_recommend(payload)
        self.assertNotIn("tools_level", res["written"])
        self.assertNotIn("tools_level", upd.call_args[0][0]["gpu"])


if __name__ == "__main__":
    unittest.main()
