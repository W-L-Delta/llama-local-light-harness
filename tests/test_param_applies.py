# -*- coding: utf-8 -*-
"""守卫：参数按「生效方式」分类，别再把启动参数和请求参数混在一起。

背景（2026-12）：控制台的「模型参数」板块把两类参数放在一起，分不清改完
要不要重启。最坑的是采样参数——看着像请求级，实际是启动参数（`--temp` 等）。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import param_meta  # noqa: E402
from modelcards import SAMPLING_KEYS  # noqa: E402


class ParamAppliesTest(unittest.TestCase):
    def test_launcher_args_are_restart(self):
        for key in ("n_gpu_layers", "ctx_size", "threads", "parallel",
                    "cache_type_k", "cache_type_v", "flash_attn",
                    "mmproj", "mtp", "mtp_model", "draft_type", "extra_args"):
            self.assertEqual(param_meta.applies_of(key), param_meta.RESTART, key)

    def test_sampling_params_are_restart(self):
        # 它们被 start-llama.sh 映射成 --temp / --top-p …，属于启动参数
        for key in SAMPLING_KEYS:
            self.assertEqual(param_meta.applies_of(key), param_meta.RESTART, key)

    def test_request_level_params(self):
        for key in ("max_tokens", "tools_level", "web"):
            self.assertEqual(param_meta.applies_of(key), param_meta.REQUEST, key)

    def test_display_params(self):
        for key in ("label", "avatar", "theme", "background"):
            self.assertEqual(param_meta.applies_of(key), param_meta.DISPLAY, key)

    def test_unknown_defaults_to_restart(self):
        # 新参数没登记时宁可保守（提示要重启），也不要谎称「即时生效」
        self.assertEqual(param_meta.applies_of("something_new"), param_meta.RESTART)


if __name__ == "__main__":
    unittest.main()
