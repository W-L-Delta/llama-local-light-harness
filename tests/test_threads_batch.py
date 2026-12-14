# -*- coding: utf-8 -*-
"""`-tb / --threads-batch` 一等字段（W7-01）。

约定：卡段优先、回落 `[server]`；**空 = 不传**（llama.cpp 自动跟随 `--threads`）；
保存时只接受 1..256 的整数。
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
import modelcards  # noqa: E402
import models  # noqa: E402
import ops  # noqa: E402
import param_meta  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PS1 = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")
# main 分支按设计没有 Linux 启动器（7 个 Linux-only 文件之一）：没有就跳过 sh 相关断言
SH_PATH = ROOT / "scripts" / "start-llama.sh"
SH = SH_PATH.read_text(encoding="utf-8") if SH_PATH.exists() else ""
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
ACTIONS = actions_source()
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
I18N_EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")


class ThreadsBatchModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tb-model-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))

    def _info(self, **sections):
        values = {"model": {"model": str(self.model)}}
        for name, data in sections.items():
            values[name] = data
        return models.build_models(values)["base"]

    def test_card_value_wins(self):
        info = self._info(gpu={"threads_batch": "6"}, server={"threads_batch": "12"})
        self.assertEqual(info["threads_batch"], "6")

    def test_falls_back_to_server(self):
        info = self._info(gpu={}, server={"threads_batch": "12"})
        self.assertEqual(info["threads_batch"], "12")

    def test_empty_means_follow_threads(self):
        info = self._info(gpu={}, server={})
        self.assertEqual(info["threads_batch"], "")

    def test_param_meta_marks_restart(self):
        self.assertEqual(param_meta.applies_of("threads_batch"), param_meta.RESTART)
        self.assertEqual(param_meta.group_of("threads_batch"), param_meta.RESTART)


class ThreadsBatchWiringTest(unittest.TestCase):
    def test_both_launchers_emit_the_flag_and_read_both_sections(self):
        for text, name in ((PS1, "ps1"), (SH, "sh")):
            if not text:
                continue        # main 分支没有 Linux 启动器
            self.assertIn("--threads-batch", text, name)
            self.assertIn("threads_batch", text, name)

    def test_ps1_falls_back_to_server(self):
        self.assertIn("Get-Val $conf 'server' 'threads_batch'", PS1)
        self.assertIn("Get-Val $conf $section 'threads_batch'", PS1)

    def test_sh_falls_back_to_server(self):
        if not SH:
            self.skipTest("main 分支没有 scripts/start-llama.sh")
        self.assertIn('gvr "$section" server threads_batch', SH)

    def test_console_has_the_field(self):
        self.assertIn('id="threadsBatch"', UI)
        self.assertIn('threads_batch: $("#threadsBatch").value.trim()', ACTIONS)
        self.assertIn("m.threads_batch", FORM)
        self.assertIn('"批处理（留空=跟随）"', I18N_EN)


class ThreadsBatchApplyTest(unittest.TestCase):
    """`ops._apply` 的校验：非法值 400，空串=清空（跟随），没带键就不写。"""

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
        self.tmp = Path(tempfile.mkdtemp(prefix="tb-apply-"))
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

    def test_valid_value_is_written(self):
        result = self._apply(threads_batch="6")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["threads_batch"], "6")

    def test_empty_clears_to_follow(self):
        result = self._apply(threads_batch="")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["threads_batch"], "")

    def test_out_of_range_or_non_numeric_is_rejected(self):
        for bad in ("0", "257", "abc", "6.5", "-1"):
            result = self._apply(threads_batch=bad)
            self.assertEqual(result[0], "error", (bad, result))
            self.assertIn("1..256", result[1], bad)
        self.assertEqual(self.updates, [])

    def test_missing_key_does_not_touch_existing_conf(self):
        result = self._apply()
        self.assertEqual(result[0], "json", result)
        self.assertNotIn("threads_batch", self.updates[0]["gpu"])


class ThreadsBatchDefaultsTest(unittest.TestCase):
    def test_example_conf_does_not_hardcode_a_value(self):
        """初始模板不写 threads_batch：空 = 跟随 threads，别替用户钉死一个数。"""
        text = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8")
        matches = re.findall(r"(?m)^\s*threads_batch\s*=", text)
        self.assertEqual(matches, [])


if __name__ == "__main__":
    unittest.main()
