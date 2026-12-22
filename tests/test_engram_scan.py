# -*- coding: utf-8 -*-
"""扫描页的 Engram 附件识别（W3-03）。

验收：带 `per_layer_token_embd` 的分片不再作为「模型」展示；名字像表的外置文件
（`engram-*.gguf`）同样标附件，且不因为读不出 tensor 就漏标。
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import render_card_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import render_card_source

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build, kv_str, kv_u32  # noqa: E402
import modelcards  # noqa: E402
import modelsidecar  # noqa: E402
from core import gguf  # noqa: E402
from core.engram import ENGRAM_TENSOR  # noqa: E402

F16 = 1
IQ4_NL = 20
ENGRAM_DIMS = [128, 64]
ENGRAM_BYTES = 128 * 64 // 32 * 18      # 4608


class ScanEngramTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="scan-engram-"))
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

    def _write(self, name, tensors, pairs=(), pad=0):
        path = self.models_dir / name
        path.write_bytes(build(tensors, pairs) + b"\0" * pad)
        return path

    def _scan(self):
        scan = modelcards.scan_models({})
        return {f["name"]: f for f in scan["files"]}

    def test_split_part_with_table_is_an_attachment(self):
        p1 = self._write("Qwen4-UD-Q4_K_M-00001-of-00002.gguf",
                         [("blk.0.attn_q.weight", [8, 8], F16)],
                         [kv_str("general.architecture", "qwen4exp")], pad=2_000)
        p2 = self._write("Qwen4-UD-Q4_K_M-00002-of-00002.gguf",
                         [(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)],
                         [kv_u32("split.no", 1), kv_u32("split.count", 2)], pad=2_000)
        files = self._scan()
        part1, part2 = files[p1.name], files[p2.name]
        self.assertFalse(part1["engram"])
        self.assertEqual(part1["engram_of"], "")
        self.assertTrue(part2["engram"])
        self.assertTrue(part2["engram_confirmed"])
        self.assertEqual(part2["engram_size"], ENGRAM_BYTES)
        self.assertEqual(part2["engram_quant"], "IQ4_NL")
        self.assertEqual(part2["engram_of"], "models/" + p1.name)
        # 分片信息不受影响：part2 仍然不是 primary（双保险）
        self.assertFalse(part2["split_primary"])

    def test_named_external_table_is_an_attachment_even_if_unreadable(self):
        # 名字已经说明它是表；读不出 tensor 也要标附件，不能当模型让人选
        self._write("engram-Q8_0.gguf", [], [], pad=0).write_bytes(b"not a gguf")
        files = self._scan()
        entry = files["engram-Q8_0.gguf"]
        self.assertTrue(entry["engram"])
        self.assertFalse(entry["engram_confirmed"])
        self.assertEqual(entry["engram_size"], 0)
        self.assertEqual(entry["engram_of"], "")

    def test_named_external_table_reports_real_quant(self):
        self._write("Qwen4-engram-IQ4_NL.gguf", [(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)], [], pad=1_000)
        entry = self._scan()["Qwen4-engram-IQ4_NL.gguf"]
        self.assertTrue(entry["engram"])
        self.assertTrue(entry["engram_confirmed"])
        self.assertEqual(entry["engram_quant"], "IQ4_NL")
        self.assertEqual(entry["engram_size"], ENGRAM_BYTES)

    def test_single_file_model_with_table_stays_a_model(self):
        """单文件模型即使内嵌整张表，它本身就是模型：不能当附件藏起来（卡片会扣 weights_size）。"""
        self._write("Qwen4-Single-Q4_K_M.gguf", [(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)],
                    [kv_str("general.architecture", "qwen4exp")], pad=2_000)
        entry = self._scan()["Qwen4-Single-Q4_K_M.gguf"]
        self.assertFalse(entry["engram"])
        self.assertTrue(entry["split_primary"])

    def test_plain_split_part_two_is_not_engram(self):
        self._write("Plain-00001-of-00002.gguf", [("blk.0.attn_q.weight", [8, 8], F16)], [], pad=500)
        self._write("Plain-00002-of-00002.gguf", [("blk.9.attn_q.weight", [8, 8], F16)], [], pad=500)
        entry = self._scan()["Plain-00002-of-00002.gguf"]
        self.assertFalse(entry["engram"])
        self.assertFalse(entry["split_primary"])


class ScanUiFilterTest(unittest.TestCase):
    """静态守卫：新建模型卡的下拉必须把 Engram/投影/MTP 附件过滤掉（W3-03 的可见结果）。

    2026-12-13 起独立的「扫描 models 目录」列表已删除，筛只剩新建卡弹窗这一处。
    """

    def test_new_model_dialog_filters_engram(self):
        js = render_card_source()
        self.assertIn("!f.engram", js)
        self.assertIn("!f.mmproj", js)
        self.assertIn("!f.mtp", js)
        self.assertIn("f.split_primary !== false", js)


if __name__ == "__main__":
    unittest.main()
