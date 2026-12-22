# -*- coding: utf-8 -*-
"""调参参考的 MoE 提示必须认出卡的一等字段 cpu_moe / n_cpu_moe。

回归：一键推荐把 MoE 设置写成一等字段（extra_args 为空），旧代码只扫 extra_args，
应用推荐后左侧「调参参考」仍永久显示「可试 --n-cpu-moe」。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuning  # noqa: E402

MIB = 1024 * 1024
HW = {
    "gpu_name": "RTX", "vram_total_mb": 24576, "vram_used_mb": 0,
    "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
    "vram_free_mb": 24000, "ram_total_gb": 64, "ram_used_gb": 8,
    "ram_channels": 2, "ram_bw_gbs": 80.0, "cpu_threads": 16, "disk_free_gb": 100,
}
META = {"layers": 40, "heads": 32, "heads_kv": 8, "embd": 4096,
        "experts": 128, "experts_used": 128, "ctx_train": 0}


def _info(**over):
    info = {
        "path": "", "label": "MoE", "quant": "Q4_K_M", "ngl": 40, "ctx": 8192,
        "ctk": "q8_0", "ctv": "q8_0", "vision_ok": False,
        "size": 4096 * MIB, "weights_size": 4096 * MIB,
        "engram_present": False, "engram_size": 0, "engram_mode": "",
        "mtp": False, "mtp_size": 0, "mmproj_size": 0,
        "parallel": 1, "extra_args": "", "cpu_moe": False, "n_cpu_moe": 0,
    }
    info.update(over)
    return info


def _ref(info, cur, meta=None):
    cur = dict({"parallel": 1, "flash_attn": True, "vision": False,
                "web": False, "extra_args": ""}, **cur)
    with mock.patch.object(tuning, "parse_conf", return_value={}), \
         mock.patch.object(tuning, "all_roles", return_value={"base": {}}), \
         mock.patch.object(tuning, "build_models", return_value={"base": info}), \
         mock.patch.object(tuning, "gguf_meta", return_value=meta or META), \
         mock.patch.object(tuning, "card_settings", return_value=cur), \
         mock.patch.object(tuning, "hardware_snapshot", return_value=HW), \
         mock.patch.object(tuning, "load_bench", return_value={}):
        return tuning.tuning_reference("base")


def _codes(ref):
    return [it["code"] for it in ref["items"]]


class TuningMoeHintTest(unittest.TestCase):
    def test_cpu_moe_first_class_field_hides_the_hint(self):
        ref = _ref(_info(cpu_moe=True), {"cpu_moe": None})
        self.assertIn("moe_active", _codes(ref))
        self.assertNotIn("moe_hint", _codes(ref))

    def test_n_cpu_moe_first_class_field_hides_the_hint(self):
        ref = _ref(_info(n_cpu_moe=12), {})
        self.assertIn("moe_active", _codes(ref))
        self.assertNotIn("moe_hint", _codes(ref))

    def test_legacy_extra_args_still_recognised(self):
        ref = _ref(_info(extra_args="--n-cpu-moe 12", cpu_moe=False, n_cpu_moe=0),
                   {"extra_args": "--n-cpu-moe 12"})
        self.assertIn("moe_active", _codes(ref))
        self.assertNotIn("moe_hint", _codes(ref))
        ref2 = _ref(_info(extra_args="--cpu-moe", cpu_moe=False, n_cpu_moe=0),
                    {"extra_args": "--cpu-moe"})
        self.assertIn("moe_active", _codes(ref2))

    def test_no_cpu_moe_still_shows_the_hint(self):
        ref = _ref(_info(), {})
        self.assertIn("moe_hint", _codes(ref))
        self.assertNotIn("moe_active", _codes(ref))

    def test_cur_cpu_moe_field_also_recognised(self):
        # 未来/其他调用方若把一等字段直接放进 cur，也应按已启用处理。
        ref = _ref(_info(), {"cpu_moe": True})
        self.assertIn("moe_active", _codes(ref))
        self.assertNotIn("moe_hint", _codes(ref))

    def test_active_tip_wording_is_not_tied_to_extra_args(self):
        # 2026-12-22 调参参考卡删除后，这段提示文案已从控制台与词表移除（FE-08 清死数据）；
        # 后端仍输出 moe_active code（见上面的 code 断言），旧文案不能残留在界面/词表里。
        status = (ROOT / "panel" / "assets" / "ui" / "render-status.js").read_text(encoding="utf-8")
        advice = (ROOT / "panel" / "assets" / "ui" / "i18n-advice.js").read_text(encoding="utf-8")
        new = "已启用 CPU MoE（--cpu-moe / --n-cpu-moe）：专家在 CPU，优先保证注意力层在 GPU。"
        self.assertNotIn(new, status, "调参参考死文案应已清理")
        self.assertNotIn(new, advice, "调参参考死词条应已清理")
        self.assertNotIn("已使用 --n-cpu-moe：专家在 CPU", status)
        self.assertNotIn("已使用 --n-cpu-moe：专家在 CPU", advice)


if __name__ == "__main__":
    unittest.main()
