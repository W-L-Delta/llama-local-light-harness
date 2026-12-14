# -*- coding: utf-8 -*-
"""`-b / -ub / --cont-batching` 一等字段（W7-02 / W7-03）。

约定：卡段优先、回落 `[server]`；批大小留空 = 不传（llama.cpp 默认 2048 / 512）；
连续批处理默认开、只有显式 false 才发 `--no-cont-batching`；`ubatch <= batch` 保存时校验。
"""
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build  # noqa: E402
import models  # noqa: E402
import ops  # noqa: E402
import param_meta  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PS1 = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")
SH_PATH = ROOT / "scripts" / "start-llama.sh"
SH = SH_PATH.read_text(encoding="utf-8") if SH_PATH.exists() else ""
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
ACTIONS = actions_source()
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
I18N_EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")


class BatchModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="batch-model-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))

    def _info(self, **sections):
        values = {"model": {"model": str(self.model)}}
        values.update(sections)
        return models.build_models(values)["base"]

    def test_card_values_win(self):
        info = self._info(gpu={"batch_size": "1024", "ubatch_size": "256", "cont_batching": "false"},
                          server={"batch_size": "4096", "ubatch_size": "512", "cont_batching": "true"})
        self.assertEqual(info["batch_size"], "1024")
        self.assertEqual(info["ubatch_size"], "256")
        self.assertFalse(info["cont_batching"])

    def test_server_fallback(self):
        info = self._info(gpu={}, server={"batch_size": "4096", "ubatch_size": "512", "cont_batching": "false"})
        self.assertEqual(info["batch_size"], "4096")
        self.assertEqual(info["ubatch_size"], "512")
        self.assertFalse(info["cont_batching"])

    def test_defaults_are_empty_and_cont_on(self):
        info = self._info(gpu={}, server={})
        self.assertEqual(info["batch_size"], "")
        self.assertEqual(info["ubatch_size"], "")
        self.assertTrue(info["cont_batching"])

    def test_cont_batching_accepts_common_truthy_values(self):
        for raw in ("on", "1", "yes", "TRUE"):
            info = self._info(gpu={"cont_batching": raw})
            self.assertTrue(info["cont_batching"], raw)

    def test_param_meta_marks_restart(self):
        for key in ("batch_size", "ubatch_size", "cont_batching"):
            self.assertEqual(param_meta.applies_of(key), param_meta.RESTART, key)


class BatchWiringTest(unittest.TestCase):
    def test_launchers_emit_the_flags(self):
        for text, name in ((PS1, "ps1"), (SH, "sh")):
            if not text:
                continue
            for flag in ("--batch-size", "--ubatch-size", "--no-cont-batching"):
                self.assertIn(flag, text, name)

    def test_ps1_reads_card_then_server(self):
        self.assertIn("Get-Val $conf $section 'batch_size'", PS1)
        self.assertIn("Get-Val $conf 'server' 'batch_size'", PS1)
        self.assertIn("Get-Val $conf 'server' 'ubatch_size'", PS1)
        self.assertIn("Get-Val $conf 'server' 'cont_batching'", PS1)

    def test_sh_reads_card_then_server(self):
        if not SH:
            self.skipTest("main 分支没有 scripts/start-llama.sh")
        self.assertIn('gvr "$section" server batch_size', SH)
        self.assertIn('gvr "$section" server ubatch_size', SH)
        self.assertIn('gvr "$section" server cont_batching', SH)

    def test_console_fields(self):
        self.assertIn('id="batchSize"', UI)
        self.assertIn('id="ubatchSize"', UI)
        self.assertIn('id="contBatching"', UI)
        self.assertIn('batch_size: $("#batchSize").value.trim()', ACTIONS)
        self.assertIn('ubatch_size: $("#ubatchSize").value.trim()', ACTIONS)
        self.assertIn('cont_batching: $("#contBatching").checked', ACTIONS)
        self.assertIn("m.batch_size", FORM)
        self.assertIn("m.ubatch_size", FORM)
        self.assertIn("m.cont_batching", FORM)
        for key in ('"批处理"', '"批"', '"微批"', '"连续批处理"'):
            self.assertIn(key, I18N_EN, key)


class BatchApplyTest(unittest.TestCase):
    class _Handler(ops.OpsMixin):
        def __init__(self):
            self.sent = None

        def _error(self, msg, code=400):
            self.sent = ("error", msg, code)
            return self.sent

        def _json(self, body, code=200):
            self.sent = ("json", body, code)
            return self.sent

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="batch-apply-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))
        self.values = {"models": {"active": "base"}, "gpu": {}, "server": {"threads": "8"}}
        self.updates = []
        self.h = self._Handler()
        self._patches = [
            mock.patch.object(ops, "parse_conf", lambda *a, **k: self.values),
            mock.patch.object(ops, "all_roles",
                              lambda v: {"base": {"label": "Base", "switch": "base",
                                                  "file_key": "model", "alias_key": "alias"}}),
            mock.patch.object(ops, "build_models",
                              lambda v: {"base": {"path": str(self.model), "vision_ok": True}}),
            mock.patch.object(ops, "save_vision", lambda *a, **k: None),
            mock.patch.object(ops, "backup_conf", lambda: None),
            mock.patch.object(ops, "update_conf", lambda upd: self.updates.append(upd)),
            mock.patch.object(ops, "pool_cfg", lambda v: {"enabled": False}),
            mock.patch.object(ops.JOB, "snapshot", lambda: {"running": False}),
            mock.patch.object(ops.JOB, "start", lambda *a, **k: True),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def _apply(self, **extra):
        payload = {"model": "base", "ngl": 10, "ctx": 4096, "threads": 8, "parallel": 1,
                   "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False}
        payload.update(extra)
        return self.h._apply(payload)

    def test_valid_values_are_written(self):
        result = self._apply(batch_size="1024", ubatch_size="256", cont_batching=False)
        self.assertEqual(result[0], "json", result)
        gpu = self.updates[0]["gpu"]
        self.assertEqual(gpu["batch_size"], "1024")
        self.assertEqual(gpu["ubatch_size"], "256")
        self.assertEqual(gpu["cont_batching"], "false")

    def test_cont_batching_true_is_written_when_sent(self):
        result = self._apply(cont_batching=True)
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["cont_batching"], "true")

    def test_empty_clears_to_defaults(self):
        result = self._apply(batch_size="", ubatch_size="")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["batch_size"], "")
        self.assertEqual(self.updates[0]["gpu"]["ubatch_size"], "")

    def test_range_is_enforced(self):
        for key in ("batch_size", "ubatch_size"):
            for bad in ("0", "8193", "abc", "1.5"):
                result = self._apply(**{key: bad})
                self.assertEqual(result[0], "error", (key, bad, result))
                self.assertIn("1..8192", result[1], (key, bad))
        self.assertEqual(self.updates, [])

    def test_ubatch_larger_than_batch_is_rejected(self):
        result = self._apply(batch_size="1024", ubatch_size="2048")
        self.assertEqual(result[0], "error", result)
        self.assertIn("不能大于", result[1])
        self.assertEqual(self.updates, [])

    def test_ubatch_compared_against_existing_batch(self):
        self.values["gpu"]["batch_size"] = "1024"
        result = self._apply(ubatch_size="2048")
        self.assertEqual(result[0], "error", result)
        self.assertIn("1024", result[1])
        self.assertEqual(self.updates, [])

    def test_small_batch_without_ubatch_is_rejected_with_hint(self):
        result = self._apply(batch_size="256")
        self.assertEqual(result[0], "error", result)
        self.assertIn("微批", result[1])
        self.assertEqual(self.updates, [])

    def test_ubatch_beyond_default_batch_is_rejected(self):
        result = self._apply(ubatch_size="4096")
        self.assertEqual(result[0], "error", result)
        self.assertIn("2048", result[1])

    def test_invalid_cont_batching_value_is_rejected(self):
        result = self._apply(cont_batching="maybe")
        self.assertEqual(result[0], "error", result)
        self.assertIn("true / false", result[1])

    def test_missing_keys_do_not_touch_conf(self):
        result = self._apply()
        self.assertEqual(result[0], "json", result)
        for key in ("batch_size", "ubatch_size", "cont_batching"):
            self.assertNotIn(key, self.updates[0]["gpu"])


class BatchExampleConfTest(unittest.TestCase):
    def test_example_conf_keeps_them_unset(self):
        text = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8")
        for key in ("batch_size", "ubatch_size", "cont_batching"):
            self.assertEqual(re.findall(r"(?m)^\s*%s\s*=" % key, text), [], key)


if __name__ == "__main__":
    unittest.main()
