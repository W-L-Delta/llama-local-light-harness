# -*- coding: utf-8 -*-
"""外置 Engram 表校验（W3-04）：存在/扩展名/路径字符/主模型与分片冲突/A+B 互斥。

`validate_external` 返回空串表示通过；所有失败都要求是**可读的中文句子**，因为会直接回给操作者。
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build, kv_str  # noqa: E402
from core import gguf  # noqa: E402
from core.engram import ENGRAM_TENSOR, external_table_info, validate_external  # noqa: E402

F16 = 1
IQ4_NL = 20
ENGRAM_DIMS = [128, 64]
ENGRAM_BYTES = 128 * 64 // 32 * 18


class ExternalTableValidateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="engram-ext-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()

    def tearDown(self):
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def _write(self, name, tensors=(), pairs=()):
        path = self.tmp / name
        path.write_bytes(build(tensors, pairs))
        return path

    def _table(self, name="engram-IQ4_NL.gguf"):
        return self._write(name, [(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)])

    def _model(self, name="Qwen4-UD-Q4_K_M.gguf", with_engram=False):
        tensors = ([(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)] if with_engram
                   else [("blk.0.attn_q.weight", [8, 8], F16)])
        return self._write(name, tensors, [kv_str("general.architecture", "qwen4exp")])

    def _pair(self, with_engram=True):
        p1 = self._write("Qwen4-UD-Q4_K_M-00001-of-00002.gguf",
                         [("blk.0.attn_q.weight", [8, 8], F16)],
                         [kv_str("general.architecture", "qwen4exp")])
        tensors = ([(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)] if with_engram
                   else [("blk.1.attn_q.weight", [8, 8], F16)])
        p2 = self._write("Qwen4-UD-Q4_K_M-00002-of-00002.gguf", tensors)
        return p1, p2

    # ---- 通过 ----
    def test_empty_path_passes(self):
        self.assertEqual(validate_external("", ""), "")

    def test_valid_external_table_passes(self):
        model = self._model()
        self.assertEqual(validate_external(str(model), str(self._table())), "")

    def test_accepts_no_model_context(self):
        # 卡还没选模型时也能先校验文件本身
        self.assertEqual(validate_external("", str(self._table())), "")

    # ---- 路径与文件 ----
    def test_missing_file(self):
        msg = validate_external("", str(self.tmp / "nope.gguf"))
        self.assertIn("不存在", msg)

    def test_wrong_suffix(self):
        p = self._write("table.bin", [(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)])
        self.assertIn("必须是 .gguf", validate_external("", str(p)))

    def test_space_in_path_is_rejected(self):
        p = self._write("with space.gguf", [(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)])
        self.assertIn("不能包含空格", validate_external("", str(p)))

    def test_comma_or_quote_in_path_is_rejected(self):
        p = self._write("a,b.gguf", [(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)])
        self.assertIn("引号或逗号", validate_external("", str(p)))
        self.assertIn("引号或逗号", validate_external("", str(p) + '"'))

    # ---- 内容 ----
    def test_corrupt_gguf(self):
        p = self.tmp / "broken.gguf"
        p.write_bytes(b"not a gguf")
        self.assertIn("读不出来", validate_external("", str(p)))

    def test_gguf_without_engram_tensor(self):
        p = self._write("not-table.gguf", [("blk.0.attn_q.weight", [8, 8], F16)])
        self.assertIn("没有 Engram 表", validate_external("", str(p)))

    # ---- 与主模型的关系 ----
    def test_model_itself_is_rejected(self):
        model = self._model()
        self.assertIn("不能是主模型文件本身", validate_external(str(model), str(model)))

    def test_model_shard_is_rejected(self):
        _p1, p2 = self._pair()
        self.assertIn("不能是主模型的分片", validate_external(str(_p1), str(p2)))

    def test_external_table_may_override_embedded_table(self):
        # 允许外置表替代内置表（llama.cpp --ple 的 PLE-only 额外 shard 会覆盖内置表）。
        p1, _p2 = self._pair(with_engram=True)
        msg = validate_external(str(p1), str(self._table()))
        self.assertEqual(msg, "")

    def test_model_without_embedded_table_accepts_external(self):
        p1, _p2 = self._pair(with_engram=False)
        self.assertEqual(validate_external(str(p1), str(self._table())), "")


class ExternalTableInfoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="engram-ext-info-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()

    def tearDown(self):
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def test_reports_size_quant_and_dims(self):
        path = self.tmp / "engram-Q8_0.gguf"
        path.write_bytes(build([(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)]))
        info = external_table_info(str(path))
        self.assertTrue(info["ok"])
        self.assertTrue(info["present"])
        self.assertEqual(info["size"], ENGRAM_BYTES)
        self.assertEqual(info["quant"], "IQ4_NL")
        self.assertEqual(info["dims"], ENGRAM_DIMS)
        self.assertEqual(info["error"], "")

    def test_missing_or_empty_is_safe(self):
        self.assertFalse(external_table_info("")["ok"])
        self.assertFalse(external_table_info(str(self.tmp / "nope.gguf"))["present"])


if __name__ == "__main__":
    unittest.main()
