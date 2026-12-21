# -*- coding: utf-8 -*-
"""`POST /api/model/engram` + 控制台 Engram 卡（W3-07）。

只写 conf、不自动重启；非法位置/外置表在写之前被拒绝：
- mode 只收 ""/ssd/ram/vram；
- path 非空必须通过 `validate_external`（存在、是 GGUF、有表、不是主模型/分片；允许替代内置表）；
- path 不传时保留卡上原值。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build  # noqa: E402
import models  # noqa: E402
from api import post_models  # noqa: E402

ENGRAM = "per_layer_token_embd.weight"
ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
ACTIONS = actions_source()
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
I18N_EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.json").read_text(encoding="utf-8") \
    if (ROOT / "panel" / "assets" / "ui" / "i18n-en.json").exists() \
    else (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")


class _Handler:
    def __init__(self):
        self.sent = None

    def _error(self, msg, code=400):
        self.sent = ("error", msg, code)
        return self.sent

    def _json(self, body, code=200):
        self.sent = ("json", body, code)
        return self.sent


class EngramApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="engram-api-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([("blk.0.attn_q.weight", [4, 4], 0)]))
        self.table = self.tmp / "engram-q8.gguf"
        self.table.write_bytes(build([(ENGRAM, [128, 64], 20)]))
        self.model_embedded = self.tmp / "embedded.gguf"
        self.model_embedded.write_bytes(build([(ENGRAM, [128, 64], 20)]))
        self.updates = []
        self.h = _Handler()

    def _A(self, info=None, role="base"):
        info = info or {"path": str(self.model), "engram_mode": "", "engram_path_cfg": ""}
        return SimpleNamespace(
            parse_conf=lambda: {"models": {"active": role}},
            all_roles=lambda values: {role: {}},
            build_models=lambda values: {role: dict(info)},
            backup_conf=lambda: None,
            update_conf=lambda upd: self.updates.append(upd),
        )

    def _call(self, payload, info=None, A=None):
        return post_models.post_25_model_engram(self.h, "/api/model/engram", payload,
                                                A or self._A(info))

    def test_sets_mode_and_keeps_existing_path(self):
        info = {"path": str(self.model), "engram_mode": "ssd",
                "engram_path_cfg": str(self.table)}
        result = self._call({"model": "base", "mode": "ram"}, info)
        self.assertEqual(result[0], "json", result)
        self.assertTrue(result[1]["restart_required"])
        self.assertEqual(result[1]["engram_mode"], "ram")
        self.assertEqual(self.updates[0]["gpu"]["engram_mode"], "ram")
        self.assertEqual(self.updates[0]["gpu"]["engram_path"], str(self.table))

    def test_accepts_a_valid_external_table(self):
        result = self._call({"model": "base", "mode": "ssd",
                             "path": str(self.table)})
        self.assertEqual(result[0], "json", result)
        written = self.updates[0]["gpu"]
        self.assertEqual(written["engram_mode"], "ssd")
        self.assertEqual(written["engram_path"], str(self.table))
        self.assertEqual(result[1]["engram_path"], str(self.table))

    def test_empty_path_clears_the_external_table(self):
        info = {"path": str(self.model), "engram_mode": "ssd",
                "engram_path_cfg": str(self.table)}
        result = self._call({"model": "base", "mode": "ssd", "path": ""}, info)
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["engram_path"], "")

    def test_disabling_ignores_a_stale_missing_path(self):
        # B-07：空 mode = 不启用外置表；禁用时不校验旧路径（否则失效路径会卡住「不启用」）
        gone = self.tmp / "gone.gguf"
        info = {"path": str(self.model), "engram_mode": "ssd",
                "engram_path_cfg": str(gone)}
        result = self._call({"model": "base", "mode": ""}, info)
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["engram_mode"], "")
        self.assertEqual(self.updates[0]["gpu"]["engram_path"], str(gone))

    def test_rejects_bad_mode(self):
        result = self._call({"model": "base", "mode": "gpu"})
        self.assertEqual(result[0], "error", result)
        self.assertIn("ssd / ram / vram", result[1])
        self.assertEqual(self.updates, [])

    def test_rejects_unknown_role(self):
        result = self._call({"model": "nope", "mode": "ssd"})
        self.assertEqual(result[0], "error", result)
        self.assertIn("未知模型", result[1])
        self.assertEqual(self.updates, [])

    def test_rejects_a_missing_table(self):
        result = self._call({"model": "base", "mode": "ram",
                             "path": str(self.tmp / "nope.gguf")})
        self.assertEqual(result[0], "error", result)
        self.assertIn("不存在", result[1])
        self.assertEqual(self.updates, [])

    def test_accepts_external_table_when_model_has_embedded_table(self):
        info = {"path": str(self.model_embedded), "engram_mode": "",
                "engram_path_cfg": ""}
        result = self._call({"model": "base", "mode": "ssd",
                             "path": str(self.table)}, info)
        self.assertEqual(result[0], "json", result)
        written = self.updates[0]["gpu"]
        self.assertEqual(written["engram_mode"], "ssd")
        self.assertEqual(written["engram_path"], str(self.table))

    def test_route_is_registered(self):
        self.assertIs(post_models.ROUTES["/api/model/engram"],
                      post_models.post_25_model_engram)


class EngramPathCfgTest(unittest.TestCase):
    def test_build_models_exposes_the_raw_path_and_the_resolved_one(self):
        tmp = Path(tempfile.mkdtemp(prefix="engram-cfg-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        model = tmp / "m.gguf"
        model.write_bytes(build([("blk.0.attn_q.weight", [4, 4], 0)]))
        table = tmp / "table.gguf"
        table.write_bytes(build([(ENGRAM, [128, 64], 20)]))
        raw = str(table)
        values = {"model": {"model": str(model)},
                  "gpu": {"engram_path": raw, "engram_mode": "ssd"}}
        info = models.build_models(values)["base"]
        self.assertEqual(info["engram_path_cfg"], raw)
        self.assertTrue(info["engram_external"])
        self.assertEqual(Path(info["engram_path"]), table)
        self.assertEqual(info["engram_mode"], "ssd")


class EngramUiTest(unittest.TestCase):
    def test_console_wiring(self):
        for el in ("engramMode", "engramPath", "engramClear", "engramSave", "engramStatus"):
            self.assertIn('id="%s"' % el, UI, el)
        self.assertIn("/api/model/engram", ACTIONS)
        self.assertIn("engram_path_cfg", FORM)
        self.assertIn("engram_override_embedded", FORM)
        self.assertIn("m.engram_mode", FORM)

    def test_i18n_keys_exist(self):
        for zh in ("Engram", "不启用", "SSD 分页", "清空外置表", "保存 Engram",
                   "未检测到 Engram 表", "外置表替代内置表",
                   "内置 · {quant} · {gb} GB", "外置 · {quant} · {gb} GB",
                   "--ple：{path}"):
            self.assertIn('"%s"' % zh, I18N_EN, zh)


if __name__ == "__main__":
    unittest.main()
