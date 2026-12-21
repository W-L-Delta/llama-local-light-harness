# -*- coding: utf-8 -*-
"""`/api/apply` 的 Engram 保存校验（W3-04）。

只测接线：`ops._apply` 必须在写 conf 之前拒掉坏路径和非法位置；外置表可以替代内置表；
老控制台不认识的键（没带 engram_*）不能把已有配置抹掉。
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build, kv_str  # noqa: E402
import ops  # noqa: E402
from core import gguf  # noqa: E402
from core.engram import ENGRAM_TENSOR  # noqa: E402

F16 = 1
IQ4_NL = 20
ENGRAM_DIMS = [128, 64]

BASE_PAYLOAD = {
    "model": "base", "ngl": 10, "ctx": 4096, "threads": 8, "parallel": 1,
    "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False,
}


class _Handler(ops.OpsMixin):
    def __init__(self):
        self.sent = None

    def _error(self, msg, code=400):
        self.sent = ("error", msg, code)
        return self.sent

    def _json(self, body, code=200):
        self.sent = ("json", body, code)
        return self.sent


class EngramApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="engram-apply-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()
        self.addCleanup(self._restore_cache)
        self.values = {"models": {"active": "base"}, "gpu": {}, "server": {"threads": "8"}}
        self.updates = []
        self.job_started = []
        self.h = _Handler()

        self._patches = [
            mock.patch.object(ops, "parse_conf", lambda *a, **k: self.values),
            mock.patch.object(ops, "all_roles",
                              lambda v: {"base": {"label": "Base", "switch": "base",
                                                  "file_key": "model", "alias_key": "alias"}}),
            mock.patch.object(ops, "build_models", self._fake_build_models),
            mock.patch.object(ops, "save_vision", lambda *a, **k: None),
            mock.patch.object(ops, "backup_conf", lambda: None),
            mock.patch.object(ops, "update_conf", lambda upd: self.updates.append(upd)),
            mock.patch.object(ops, "pool_cfg", lambda v: {"enabled": False}),
            mock.patch.object(ops.JOB, "snapshot", lambda: {"running": False}),
            mock.patch.object(ops.JOB, "start",
                              lambda *a, **k: self.job_started.append(a) or True),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        # 默认用「没有内置表」的普通模型；替代内置表的用例再切到 split 组
        self.clean_model = self._write(
            "Qwen2-9B-Q4_K_M.gguf", [("blk.0.attn_q.weight", [8, 8], F16)],
            [kv_str("general.architecture", "qwen2")])
        self.model_path = self.clean_model
        self.model_pair()

    def _restore_cache(self):
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def _write(self, name, tensors, pairs=()):
        path = self.tmp / name
        path.write_bytes(build(tensors, pairs))
        return path

    def model_pair(self):
        """主模型 split 1/2（无表）+ 2/2（有表），供外置表替代内置表的用例复用。"""
        self.part1 = self._write("Qwen4-UD-Q4_K_M-00001-of-00002.gguf",
                                 [("blk.0.attn_q.weight", [8, 8], F16)],
                                 [kv_str("general.architecture", "qwen4exp")])
        self.part2 = self._write("Qwen4-UD-Q4_K_M-00002-of-00002.gguf",
                                 [(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)])
        return self.part1, self.part2

    def _fake_build_models(self, _values):
        return {"base": {"path": str(self.model_path), "vision_ok": True}}

    def _table(self):
        return self._write("external-engram.gguf", [(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)])

    def _apply(self, **extra):
        payload = dict(BASE_PAYLOAD)
        payload.update(extra)
        return self.h._apply(payload)

    def test_apply_saves_engram_mode_and_path(self):
        table = self._table()
        result = self._apply(engram_mode="ssd", engram_path=str(table))
        self.assertEqual(result[0], "json", result)
        self.assertEqual(result[2], 202)
        self.assertEqual(len(self.updates), 1)
        self.assertEqual(self.updates[0]["gpu"]["engram_mode"], "ssd")
        self.assertEqual(self.updates[0]["gpu"]["engram_path"], str(table))
        self.assertTrue(self.job_started)

    def test_apply_accepts_external_table_overriding_embedded(self):
        table = self._table()
        self.model_path = self.part1        # split 组里带内置表
        result = self._apply(engram_mode="ram", engram_path=str(table))
        self.assertEqual(result[0], "json", result)
        self.assertEqual(result[2], 202)
        self.assertEqual(self.updates[0]["gpu"]["engram_mode"], "ram")
        self.assertEqual(self.updates[0]["gpu"]["engram_path"], str(table))
        self.assertTrue(self.job_started)

    def test_apply_rejects_missing_table(self):
        missing = self.tmp / "nope.gguf"
        result = self._apply(engram_mode="ssd", engram_path=str(missing))
        self.assertEqual(result[0], "error", result)
        self.assertIn("不存在", result[1])
        self.assertEqual(self.updates, [])

    def test_apply_rejects_bad_mode(self):
        result = self._apply(engram_mode="disk")
        self.assertEqual(result[0], "error", result)
        self.assertIn("ssd / ram / vram", result[1])
        self.assertEqual(self.updates, [])

    def test_apply_clears_external_when_sent_empty(self):
        result = self._apply(engram_mode="", engram_path="")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["engram_mode"], "")
        self.assertEqual(self.updates[0]["gpu"]["engram_path"], "")

    def test_apply_without_engram_keys_keeps_existing_conf(self):
        result = self._apply()
        self.assertEqual(result[0], "json", result)
        self.assertNotIn("engram_mode", self.updates[0]["gpu"])
        self.assertNotIn("engram_path", self.updates[0]["gpu"])

    def test_apply_empty_mode_ignores_stale_missing_path(self):
        # B-07：空 mode = 不启用外置表；旧路径失效也不能挡住「不启用」
        missing = self.tmp / "gone.gguf"
        result = self._apply(engram_mode="", engram_path=str(missing))
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["engram_mode"], "")
        self.assertEqual(self.updates[0]["gpu"]["engram_path"], str(missing))
        self.assertTrue(self.job_started)


if __name__ == "__main__":
    unittest.main()
