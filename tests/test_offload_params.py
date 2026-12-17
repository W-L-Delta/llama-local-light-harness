# -*- coding: utf-8 -*-
"""卸载 / 内存参数（W7-07）：`--no-kv-offload`、`--no-op-offload`、`--mlock`、
`--no-mmap`、`--cpu-moe`、`--n-cpu-moe` 一等字段。

约定：卡段布尔优先、回落 `[server]`；`--cpu-moe` 与 `--n-cpu-moe` 二选一；
`--n-cpu-moe` 取 0..256（0 = 不启用）；extra_args 里手写过的同名 flag 优先。
"""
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
CARD = (ROOT / "panel" / "assets" / "ui" / "render-card.js").read_text(encoding="utf-8")
I18N_EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")

BOOL_KEYS = ("no_kv_offload", "no_op_offload", "mlock", "no_mmap", "cpu_moe")


class OffloadModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="offload-model-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))

    def _info(self, **sections):
        values = {"model": {"model": str(self.model)}}
        values.update(sections)
        return models.build_models(values)["base"]

    def test_defaults_off(self):
        info = self._info(gpu={}, server={})
        for key in BOOL_KEYS:
            self.assertFalse(info[key], key)
        self.assertEqual(info["n_cpu_moe"], 0)

    def test_card_values_win(self):
        info = self._info(
            gpu={"no_kv_offload": "true", "mlock": "on", "no_mmap": "1", "n_cpu_moe": "7"},
            server={"no_kv_offload": "false", "mlock": "false", "n_cpu_moe": "3"})
        self.assertTrue(info["no_kv_offload"])
        self.assertTrue(info["mlock"])
        self.assertTrue(info["no_mmap"])
        self.assertEqual(info["n_cpu_moe"], 7)

    def test_server_fallback(self):
        info = self._info(gpu={}, server={"no_op_offload": "yes", "cpu_moe": "true"})
        self.assertTrue(info["no_op_offload"])
        self.assertTrue(info["cpu_moe"])

    def test_n_cpu_moe_is_clamped(self):
        self.assertEqual(self._info(gpu={"n_cpu_moe": "-3"})["n_cpu_moe"], 0)
        self.assertEqual(self._info(gpu={"n_cpu_moe": "999"})["n_cpu_moe"], 256)

    def test_param_meta_marks_restart(self):
        for key in BOOL_KEYS + ("n_cpu_moe",):
            self.assertEqual(param_meta.applies_of(key), param_meta.RESTART, key)


class OffloadWiringTest(unittest.TestCase):
    def test_launchers_emit_the_flags(self):
        for text, name in ((PS1, "ps1"), (SH, "sh")):
            if not text:
                continue
            for flag in ("--no-kv-offload", "--no-op-offload", "--mlock",
                         "--no-mmap", "--cpu-moe", "--n-cpu-moe"):
                self.assertIn(flag, text, name)

    def test_console_fields(self):
        for el in ("noKvOffload", "noOpOffload", "mlock", "noMmap", "cpuMoe", "nCpuMoe"):
            self.assertIn('id="%s"' % el, UI, el)
        for key in BOOL_KEYS:
            self.assertIn(key, ACTIONS, key)
        self.assertIn("n_cpu_moe", ACTIONS)
        self.assertIn("no_kv_offload", FORM)
        self.assertIn("m.n_cpu_moe", FORM)
        for zh in ("卸载 / 内存", "KV 不进显存", "输出层不上卡", "锁定内存",
                   "不用 mmap", "专家全放内存", "专家放内存的层数（0=不启用）",
                   "MoE 专家放内存"):
            self.assertIn('"%s"' % zh, I18N_EN, zh)

    def test_new_card_has_cpu_moe_controls(self):
        self.assertIn('id="nmCpuMoe"', CARD)
        self.assertIn('id="nmNCpuMoe"', CARD)
        self.assertIn("cpu_moe: nmCpuCount > 0 ? false", CARD)
        self.assertIn("n_cpu_moe: nmCpuCount", CARD)
        for zh in ("专家全放内存（MoE；显存不足时推荐）",
                   "专家放内存层数（可选；0=全部）",
                   "MoE 新卡默认把专家放内存；稠密模型自动忽略。与上面的开关二选一"):
            self.assertIn('"%s"' % zh, I18N_EN, zh)


class OffloadApplyTest(unittest.TestCase):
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
        self.tmp = Path(tempfile.mkdtemp(prefix="offload-apply-"))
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

    def test_flags_are_written_as_conf_bools(self):
        result = self._apply(no_kv_offload=True, mlock=False,
                             no_mmap=True, cpu_moe=True, n_cpu_moe=0)
        self.assertEqual(result[0], "json", result)
        gpu = self.updates[0]["gpu"]
        self.assertEqual(gpu["no_kv_offload"], "true")
        self.assertEqual(gpu["mlock"], "false")
        self.assertEqual(gpu["no_mmap"], "true")
        self.assertEqual(gpu["cpu_moe"], "true")

    def test_n_cpu_moe_is_written(self):
        result = self._apply(n_cpu_moe="7")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["n_cpu_moe"], "7")
        result = self._apply(n_cpu_moe="")
        self.assertEqual(self.updates[1]["gpu"]["n_cpu_moe"], "0")

    def test_bad_boolean_is_rejected(self):
        result = self._apply(mlock="maybe")
        self.assertEqual(result[0], "error", result)
        self.assertIn("true / false", result[1])
        self.assertEqual(self.updates, [])

    def test_n_cpu_moe_range_is_enforced(self):
        for bad in ("-1", "257", "abc", "3.5"):
            result = self._apply(n_cpu_moe=bad)
            self.assertEqual(result[0], "error", (bad, result))
            self.assertIn("0..256", result[1])
        self.assertEqual(self.updates, [])

    def test_cpu_moe_and_n_cpu_moe_conflict(self):
        result = self._apply(cpu_moe=True, n_cpu_moe="7")
        self.assertEqual(result[0], "error", result)
        self.assertIn("二选一", result[1])
        self.assertEqual(self.updates, [])

    def test_missing_keys_do_not_touch_conf(self):
        result = self._apply()
        self.assertEqual(result[0], "json", result)
        for key in BOOL_KEYS + ("n_cpu_moe",):
            self.assertNotIn(key, self.updates[0]["gpu"])


class OffloadExampleConfTest(unittest.TestCase):
    def test_example_conf_keeps_them_unset(self):
        text = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8")
        for key in BOOL_KEYS + ("n_cpu_moe",):
            self.assertNotRegex(text, r"(?m)^\s*%s\s*=" % key)


if __name__ == "__main__":
    unittest.main()
