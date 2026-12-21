# -*- coding: utf-8 -*-
"""`build_models` 的 Engram 字段（W3-02 / W3-04 / B-07）。

验收口径：`size` 仍是整组总量（前端兼容），`weights_size = size - engram_size`
（内置表），`engram_*` 八个字段原样下发；`engram_mode` 只做归一，不猜默认。
B-07：外置表只在 `engram_mode` 非空时生效；空 mode 时 `engram_path` 被忽略
（`engram_present/engram_external=False`，配置原值仍在 `engram_path_cfg`）。
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build, kv_str, kv_u32  # noqa: E402
import modelcards  # noqa: E402
import models  # noqa: E402
import modelsidecar  # noqa: E402
from core import gguf  # noqa: E402
from core.engram import ENGRAM_TENSOR, external_table_info  # noqa: E402

F16 = 1
IQ4_NL = 20
# 小号表：dims [128, 64] → 8192 元素 / 32 × 18 = 4608 字节（真实 Qwen4 是 11.52GB）
ENGRAM_DIMS = [128, 64]
ENGRAM_BYTES = 128 * 64 // 32 * 18


class EngramFieldsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="engram-fields-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.models_dir = self.dir / "models"
        self.models_dir.mkdir()
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()
        self._saved = {name: getattr(modelsidecar, name) for name in
                       ("PROMPTS_FILE", "NAMES_FILE", "VISION_FILE", "AVATARS_FILE")}
        self._saved_root = modelcards.ROOT
        modelcards.ROOT = self.dir
        for name in ("PROMPTS_FILE", "NAMES_FILE", "VISION_FILE", "AVATARS_FILE"):
            setattr(modelsidecar, name, self.dir / f"{name.lower()}.json")
        self.addCleanup(self._restore)

    def _restore(self):
        modelcards.ROOT = self._saved_root
        for name, value in self._saved.items():
            setattr(modelsidecar, name, value)
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def _pair(self, with_engram=True, part1_pad=20_000, part2_pad=6_000):
        p1 = self.models_dir / "Qwen4-UD-Q4_K_M-00001-of-00002.gguf"
        p2 = self.models_dir / "Qwen4-UD-Q4_K_M-00002-of-00002.gguf"
        p1.write_bytes(build([("blk.0.attn_q.weight", [8, 8], F16)],
                             [kv_str("general.architecture", "qwen4exp")]) + b"\0" * part1_pad)
        tensors = ([(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)] if with_engram
                   else [("blk.1.attn_q.weight", [8, 8], F16)])
        p2.write_bytes(build(tensors, [kv_u32("split.no", 1), kv_u32("split.count", 2)])
                       + b"\0" * part2_pad)
        return p1, p2

    def _info(self, path, **card):
        values = {"model": {"model": str(path)}, "gpu": dict(card)}
        return models.build_models(values)["base"]

    def test_embedded_engram_fields_and_weights_size(self):
        p1, p2 = self._pair()
        info = self._info(p1, engram_mode="ssd")
        self.assertEqual(info["size"], p1.stat().st_size + p2.stat().st_size)
        self.assertTrue(info["engram_present"])
        self.assertTrue(info["engram_embedded"])
        self.assertTrue(info["engram_ok"])
        self.assertEqual(info["engram_path"], str(p2))
        self.assertEqual(info["engram_size"], ENGRAM_BYTES)
        self.assertEqual(info["engram_quant"], "IQ4_NL")
        self.assertEqual(info["engram_split"], 2)
        self.assertEqual(info["engram_mode"], "ssd")
        self.assertEqual(info["weights_size"], info["size"] - ENGRAM_BYTES)

    def test_model_without_engram_keeps_size_and_has_empty_fields(self):
        p1, _p2 = self._pair(with_engram=False)
        info = self._info(p1)
        self.assertFalse(info["engram_present"])
        self.assertFalse(info["engram_embedded"])
        self.assertTrue(info["engram_ok"])      # 头读成功，只是没有表
        self.assertEqual(info["engram_path"], "")
        self.assertEqual(info["engram_size"], 0)
        self.assertEqual(info["engram_quant"], "")
        self.assertEqual(info["engram_split"], 0)
        self.assertEqual(info["engram_mode"], "")
        self.assertEqual(info["weights_size"], info["size"])

    def test_single_file_model_subtracts_its_embedded_table(self):
        path = self.models_dir / "Qwen4-Single-Q4_K_M.gguf"
        path.write_bytes(build([(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)],
                               [kv_str("general.architecture", "qwen4exp")]) + b"\0" * 10_000)
        info = self._info(path)
        self.assertTrue(info["engram_present"])
        self.assertTrue(info["engram_embedded"])
        self.assertEqual(info["engram_split"], 0)
        self.assertEqual(info["weights_size"], info["size"] - ENGRAM_BYTES)

    def test_mode_is_normalised_but_not_invented(self):
        p1, _p2 = self._pair()
        self.assertEqual(self._info(p1, engram_mode="VRAM")["engram_mode"], "vram")
        self.assertEqual(self._info(p1, engram_mode=" ram ")["engram_mode"], "ram")
        self.assertEqual(self._info(p1, engram_mode="disk")["engram_mode"], "")
        self.assertEqual(self._info(p1)["engram_mode"], "")

    def test_weights_size_never_goes_negative(self):
        # 文件比表还小（坏文件/极小夹具）：权重不能是负数
        p1, _p2 = self._pair(part1_pad=0, part2_pad=0)
        info = self._info(p1)
        self.assertTrue(info["engram_present"])
        self.assertLess(info["size"], ENGRAM_BYTES)
        self.assertEqual(info["weights_size"], 0)

    def test_corrupt_model_is_not_present_and_does_not_crash(self):
        bad = self.models_dir / "broken.gguf"
        bad.write_bytes(b"not a gguf at all")
        info = self._info(bad)
        self.assertFalse(info["engram_present"])
        self.assertFalse(info["engram_ok"])
        self.assertEqual(info["weights_size"], info["size"])

    # ---- 外置表（W3-04） ----
    def _table(self, name="engram-IQ4_NL.gguf", qtype=IQ4_NL):
        path = self.models_dir / name
        path.write_bytes(build([(ENGRAM_TENSOR, ENGRAM_DIMS, qtype)]))
        return path

    def test_external_table_fields(self):
        model = self._pair(with_engram=False)[0]
        table = self._table()
        info = self._info(model, engram_mode="ssd", engram_path=str(table))
        self.assertTrue(info["engram_present"])
        self.assertFalse(info["engram_embedded"])
        self.assertTrue(info["engram_external"])
        self.assertFalse(info["engram_override_embedded"])
        self.assertFalse(info["engram_conflict"])
        self.assertEqual(info["engram_error"], "")
        self.assertEqual(info["engram_path"], str(table))
        self.assertEqual(info["engram_size"], ENGRAM_BYTES)
        self.assertEqual(info["engram_quant"], "IQ4_NL")
        self.assertEqual(info["engram_split"], 0)
        # 外置表不在模型文件里：weights_size 不扣
        self.assertEqual(info["weights_size"], info["size"])

    def test_external_table_without_mode_is_ignored(self):
        """B-07：engram_mode 为空 = 禁用外置 Engram；路径被忽略，配置原值仍回显。"""
        model = self._pair(with_engram=False)[0]
        table = self._table()
        info = self._info(model, engram_path=str(table))
        self.assertFalse(info["engram_present"])
        self.assertFalse(info["engram_external"])
        self.assertEqual(info["engram_path"], "")
        self.assertEqual(info["engram_path_cfg"], str(table))   # 表单回显原值
        self.assertEqual(info["engram_size"], 0)
        self.assertEqual(info["engram_quant"], "")
        self.assertEqual(info["engram_error"], "")
        self.assertEqual(info["weights_size"], info["size"])

    def test_external_table_without_mode_ignores_invalid_path(self):
        model = self._pair(with_engram=False)[0]
        missing = self.models_dir / "nope-engram.gguf"
        info = self._info(model, engram_path=str(missing))
        self.assertFalse(info["engram_present"])
        self.assertFalse(info["engram_external"])
        self.assertEqual(info["engram_error"], "")       # 未启用就不报旧路径的错
        self.assertEqual(info["engram_path_cfg"], str(missing))

    def test_external_table_overrides_embedded_table(self):
        model, _p2 = self._pair(with_engram=True)
        table = self._table("engram-Q8_0.gguf", F16)
        ext = external_table_info(str(table))
        info = self._info(model, engram_mode="ssd", engram_path=str(table))
        # 启用了外置表：内置表不再生效；字段全取外置表（这里用不同精度证明没串成旧表）。
        self.assertTrue(info["engram_present"])
        self.assertFalse(info["engram_embedded"])
        self.assertTrue(info["engram_external"])
        self.assertTrue(info["engram_override_embedded"])
        self.assertFalse(info["engram_conflict"])
        self.assertEqual(info["engram_error"], "")
        self.assertEqual(info["engram_path"], str(table))
        self.assertEqual(info["engram_size"], int(ext["size"]))
        self.assertEqual(info["engram_quant"], "F16")
        self.assertEqual(info["engram_split"], 0)
        self.assertEqual(info["engram_mode"], "ssd")
        # 原内置表不再加载，其字节仍要扣掉；外置表在大模型文件之外，另算 engram_size。
        self.assertEqual(info["weights_size"], info["size"] - ENGRAM_BYTES)

    def test_external_table_without_mode_falls_back_to_embedded(self):
        model, _p2 = self._pair(with_engram=True)
        table = self._table()
        info = self._info(model, engram_path=str(table))
        self.assertTrue(info["engram_embedded"])
        self.assertFalse(info["engram_external"])
        self.assertFalse(info["engram_override_embedded"])
        self.assertFalse(info["engram_conflict"])
        self.assertEqual(info["engram_error"], "")
        self.assertEqual(info["weights_size"], info["size"] - ENGRAM_BYTES)

    def test_missing_external_table_is_reported_not_faked(self):
        model = self._pair(with_engram=False)[0]
        missing = self.models_dir / "nope-engram.gguf"
        info = self._info(model, engram_mode="ssd", engram_path=str(missing))
        self.assertFalse(info["engram_present"])
        self.assertTrue(info["engram_external"])
        self.assertIn("不存在", info["engram_error"])
        self.assertEqual(info["engram_size"], 0)
        self.assertEqual(info["weights_size"], info["size"])


if __name__ == "__main__":
    unittest.main()
