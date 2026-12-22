# -*- coding: utf-8 -*-
"""`-t / --threads` 按卡覆盖（W7-04）。

原来只有 `[server] threads` 一项，改一张卡会连带影响所有卡；现在卡段优先、回落 `[server]`，
启动器与 `build_models` 用同一口径，控制台按卡显示/保存。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build  # noqa: E402
import models  # noqa: E402
import ops  # noqa: E402

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_en

ROOT = Path(__file__).resolve().parents[1]
PS1 = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")
SH_PATH = ROOT / "scripts" / "start-llama.sh"
SH = SH_PATH.read_text(encoding="utf-8") if SH_PATH.exists() else ""
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
I18N_EN = console_en()


class ThreadsPerCardModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="threads-card-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))

    def _info(self, **sections):
        values = {"model": {"model": str(self.model)}}
        values.update(sections)
        return models.build_models(values)["base"]

    def test_card_value_wins(self):
        self.assertEqual(self._info(gpu={"threads": "3"}, server={"threads": "8"})["threads"], 3)

    def test_server_fallback(self):
        self.assertEqual(self._info(gpu={}, server={"threads": "8"})["threads"], 8)

    def test_default_is_eight(self):
        self.assertEqual(self._info(gpu={}, server={})["threads"], 8)

    def test_out_of_range_is_clamped(self):
        self.assertEqual(self._info(gpu={"threads": "0"})["threads"], 1)
        self.assertEqual(self._info(gpu={"threads": "999"})["threads"], 64)


class ThreadsPerCardWiringTest(unittest.TestCase):
    def test_ps1_uses_card_then_server(self):
        self.assertIn("Get-Val $conf $section 'threads'", PS1)
        self.assertIn("Get-Val $conf 'server' 'threads'", PS1)

    def test_sh_uses_card_then_server(self):
        if not SH:
            self.skipTest("main 分支没有 scripts/start-llama.sh")
        self.assertIn('gvr "$section" server threads 8', SH)

    def test_console_shows_effective_value_per_card(self):
        self.assertIn("m.threads || d.settings.threads", FORM)
        self.assertIn('data-i18n="线程">线程</span>', UI)
        self.assertIn('"线程":', I18N_EN)


class ThreadsPerCardApplyTest(unittest.TestCase):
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
        self.tmp = Path(tempfile.mkdtemp(prefix="threads-apply-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))
        self.values = {"models": {"active": "base"}, "gpu": {}, "server": {"threads": "8"}}
        self.updates = []
        self.h = self._Handler()
        patches = [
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
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _apply(self, **extra):
        payload = {"model": "base", "ngl": 10, "ctx": 4096, "threads": 8, "parallel": 1,
                   "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False}
        payload.update(extra)
        return self.h._apply(payload)

    def test_threads_go_to_the_card_section(self):
        result = self._apply(threads=3)
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["threads"], "3")
        # 不再写 [server]：否则每张卡都被钉成同一个值
        self.assertNotIn("server", self.updates[0])

    def test_range_is_still_enforced(self):
        for bad in (0, 65, -1):
            result = self._apply(threads=bad)
            self.assertEqual(result[0], "error", (bad, result))
            self.assertIn("1..64", result[1])
        self.assertEqual(self.updates, [])

    def test_pool_apply_only_restarts_this_card(self):
        self.values["pool"] = {"enabled": "true"}
        with mock.patch.object(ops, "pool_cfg", lambda v: {"enabled": True, "models": ["base"]}), \
                mock.patch.object(ops, "pool_port_map", lambda v: {"base": 18081}), \
                mock.patch.object(ops, "health", lambda port: True), \
                mock.patch.object(ops, "pool_instance_cmd", lambda r, a: [a, r]):
            result = self._apply(threads=3)
        self.assertEqual(result[0], "json", result)
        self.assertTrue(result[1].get("pool"))
        self.assertEqual(result[1]["restarted"], ["base:18081"])


if __name__ == "__main__":
    unittest.main()
