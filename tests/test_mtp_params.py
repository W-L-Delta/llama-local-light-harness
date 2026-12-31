# -*- coding: utf-8 -*-
"""W7-06：草稿头参数（-td / -tbd / --spec-draft-n-max / --spec-draft-n-min）。

约定：按卡字段（base 是 [gpu]）；线程留空=跟随、draft_n_min 留空=不传；
draft_n_max 留空时 MTP 沿用固定默认 2，DSpark 按 GGUF block size（读不到 7）。
MTP 与 DSpark 共用一套开关/文件/草稿参数；dspark 专项用例见
tests/test_draft_head_dspark.py。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:  # `-m unittest tests.x` 与 `discover -s tests` 两种入口
    from tests._console import actions_source, console_en
except ImportError:
    from _console import actions_source, console_en

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build, kv_u32  # noqa: E402
from core import extra_args  # noqa: E402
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
I18N_EN = console_en()
ARCH = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
CONFIG = (ROOT / "docs" / "CONFIG.md").read_text(encoding="utf-8")


class MtpDraftModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mtp-model-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))

    def _info(self, **sections):
        values = {"model": {"model": str(self.model)}}
        values.update(sections)
        return models.build_models(values)["base"]

    def test_defaults(self):
        info = self._info(gpu={})
        self.assertEqual(info["draft_threads"], "")
        self.assertEqual(info["draft_threads_batch"], "")
        self.assertEqual(info["draft_n_max"], "2")
        self.assertEqual(info["draft_n_min"], "")

    def test_card_values_are_read(self):
        info = self._info(gpu={
            "draft_threads": "4", "draft_threads_batch": "5",
            "draft_n_max": "6", "draft_n_min": "1",
        })
        self.assertEqual(info["draft_threads"], "4")
        self.assertEqual(info["draft_threads_batch"], "5")
        self.assertEqual(info["draft_n_max"], "6")
        self.assertEqual(info["draft_n_min"], "1")

    def test_param_meta_marks_restart(self):
        for key in ("draft_threads", "draft_threads_batch", "draft_n_max", "draft_n_min",
                    "draft_type"):
            self.assertEqual(param_meta.applies_of(key), param_meta.RESTART, key)


class MtpDraftWiringTest(unittest.TestCase):
    def test_both_launchers_emit_the_flags(self):
        for text, name in ((PS1, "ps1"), (SH, "sh")):
            if not text:
                continue        # main 分支没有 Linux 启动器
            for needle in ("--threads-draft", "--threads-batch-draft",
                           "--spec-draft-n-max", "--spec-draft-n-min",
                           "draft_threads", "draft_threads_batch",
                           "draft_n_max", "draft_n_min"):
                self.assertIn(needle, text, (name, needle))

    def test_console_fields_and_payload(self):
        for el in ("draftThreads", "draftThreadsBatch", "draftNMax", "draftNMin",
                   "draftType", "draftTypeHint"):
            self.assertIn('id="%s"' % el, UI)
        for payload in ('draft_threads: $("#draftThreads").value.trim()',
                        'draft_threads_batch: $("#draftThreadsBatch").value.trim()',
                        'draft_n_max: $("#draftNMax").value.trim()',
                        'draft_n_min: $("#draftNMin").value.trim()',
                        'draft_type: $("#draftType").value'):
            self.assertIn(payload, ACTIONS)
        for field in ("m.draft_threads", "m.draft_threads_batch",
                      "m.draft_n_max", "m.draft_n_min", "m.draft_type"):
            self.assertIn(field, FORM)
        for key in ("草稿头线程", "草稿头 token",
                    "草稿线程（留空=跟随）", "草稿批处理（留空=跟随）",
                    "最多（留空=按类型：MTP 2 / Eagle3 3 / DSpark 7 或 block size）", "最少（留空=0）"):
            self.assertIn('"%s"' % key, I18N_EN, key)

    def test_docs_cover_the_fields(self):
        for key in ("draft_threads", "draft_threads_batch", "draft_n_max", "draft_n_min",
                    "draft_type"):
            self.assertIn(key, ARCH)
            self.assertIn(key, CONFIG)
        self.assertIn("W7-06", ARCH)
        self.assertIn("DSpark", ARCH)
        self.assertIn("DSpark", CONFIG)


class MtpDraftApplyTest(unittest.TestCase):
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
        self.tmp = Path(tempfile.mkdtemp(prefix="mtp-apply-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))
        self.draft = self.tmp / "Qwen3.5-0.8B-DSpark.gguf"
        self.draft.write_bytes(build([], [kv_u32("dflash.block_size", 5)]))
        self.info = {"path": str(self.model), "vision_ok": True,
                     "draft_type": "mtp", "draft_block_size": 0,
                     "mtp": False, "mtp_model": "", "mtp_ok": False,
                     "draft_threads": "2", "draft_threads_batch": "",
                     "draft_n_max": "2", "draft_n_min": ""}
        self.values = {"models": {"active": "base"}, "gpu": {}, "server": {}}
        self.updates = []
        self.h = self._Handler()
        self._patches = [
            mock.patch.object(ops, "parse_conf", lambda *a, **k: self.values),
            mock.patch.object(ops, "all_roles",
                              lambda v: {"base": {"label": "Base", "switch": "base",
                                                  "file_key": "model", "alias_key": "alias"}}),
            mock.patch.object(ops, "build_models", lambda v: {"base": self.info}),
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
                   "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False,
                   "mtp": True, "mtp_model": ""}
        payload.update(extra)
        return self.h._apply(payload)

    def test_valid_values_are_written_to_the_card(self):
        result = self._apply(draft_threads="4", draft_threads_batch="5",
                             draft_n_max="4", draft_n_min="1")
        self.assertEqual(result[0], "json", result)
        written = self.updates[0]["gpu"]
        self.assertEqual(written["draft_threads"], "4")
        self.assertEqual(written["draft_threads_batch"], "5")
        self.assertEqual(written["draft_n_max"], "4")
        self.assertEqual(written["draft_n_min"], "1")

    def test_empty_values_clear_or_restore_default(self):
        result = self._apply(draft_threads="", draft_threads_batch="",
                             draft_n_max="", draft_n_min="")
        self.assertEqual(result[0], "json", result)
        written = self.updates[0]["gpu"]
        self.assertEqual(written["draft_threads"], "")
        self.assertEqual(written["draft_threads_batch"], "")
        self.assertEqual(written["draft_n_max"], "2")
        self.assertEqual(written["draft_n_min"], "")

    def test_invalid_values_are_rejected_without_writing(self):
        cases = (
            {"draft_threads": "0"}, {"draft_threads": "257"},
            {"draft_threads": "abc"}, {"draft_threads_batch": "abc"},
            {"draft_n_max": "0"}, {"draft_n_max": "257"},
            {"draft_n_max": "abc"}, {"draft_n_min": "-1"},
            {"draft_n_min": "257"}, {"draft_n_min": "abc"},
        )
        for extra in cases:
            result = self._apply(**extra)
            self.assertEqual(result[0], "error", (extra, result))
        self.assertEqual(self.updates, [])

    def test_draft_min_cannot_exceed_max(self):
        result = self._apply(draft_n_min="3")          # max 未带键，卡片默认 2
        self.assertEqual(result[0], "error", result)
        self.assertIn("不能大于最多", result[1])
        self.assertEqual(self.updates, [])
        # 同时把 max 提到 4 即通过
        result = self._apply(draft_n_max="4", draft_n_min="3")
        self.assertEqual(result[0], "json", result)

    def test_missing_keys_do_not_touch_existing_conf(self):
        result = self._apply()
        self.assertEqual(result[0], "json", result)
        written = self.updates[0]["gpu"]
        for key in ("draft_threads", "draft_threads_batch", "draft_n_max", "draft_n_min"):
            self.assertNotIn(key, written)

    def test_minimal_payload_does_not_clear_mtp_or_extra_args(self):
        """B-10：最小 payload（不带 mtp/mtp_model/extra_args 键）不能清掉卡上的值。"""
        payload = {"model": "base", "ngl": 10, "ctx": 4096, "threads": 8, "parallel": 1,
                   "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False}
        result = self.h._apply(payload)
        self.assertEqual(result[0], "json", result)
        written = self.updates[0]["gpu"]
        for key in ("mtp", "mtp_model", "extra_args"):
            self.assertNotIn(key, written)

    def test_present_keys_are_still_written(self):
        """B-10 另一面：带了键就照写（前端总是带全量键）。"""
        result = self._apply()     # 带 mtp=true / mtp_model=""；不带 extra_args
        self.assertEqual(result[0], "json", result)
        written = self.updates[0]["gpu"]
        self.assertEqual(written["mtp"], "true")
        self.assertEqual(written["mtp_model"], "")
        self.assertNotIn("extra_args", written)

    def test_builtin_mtp_apply_is_accepted_without_draft_file(self):
        """B-06：mtp=true 且 mtp_model 为空 = 内置 MTP 头，apply 与新建卡口径一致。"""
        result = self._apply(mtp=True, mtp_model="")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["mtp"], "true")
        self.assertEqual(self.updates[0]["gpu"]["mtp_model"], "")

    def test_missing_draft_file_is_rejected_when_mtp_on(self):
        result = self._apply(mtp=True, mtp_model=str(self.tmp / "nope.gguf"))
        self.assertEqual(result[0], "error", result)
        self.assertIn("草稿头文件不存在或不是 .gguf", result[1])
        self.assertEqual(self.updates, [])

    def test_dspark_with_file_defaults_to_block_size_and_writes_type(self):
        self.info["draft_block_size"] = 5
        result = self._apply(draft_type="dspark", mtp=True, mtp_model=str(self.draft),
                             draft_n_max="")
        self.assertEqual(result[0], "json", result)
        written = self.updates[0]["gpu"]
        self.assertEqual(written["draft_type"], "dspark")
        self.assertEqual(written["mtp"], "true")
        self.assertEqual(written["draft_n_max"], "5")

    def test_dspark_without_file_is_rejected_when_on(self):
        result = self._apply(draft_type="dspark", mtp=True, mtp_model="")
        self.assertEqual(result[0], "error", result)
        self.assertIn("DSpark 草稿头需要选择草稿头文件（.gguf）", result[1])
        self.assertEqual(self.updates, [])

    def test_invalid_draft_type_is_rejected(self):
        result = self._apply(draft_type="bogus")
        self.assertEqual(result[0], "error", result)
        self.assertIn("草稿头类型只能是 mtp / dspark / eagle3：bogus", result[1])
        self.assertEqual(self.updates, [])


class MtpDraftConflictTest(unittest.TestCase):
    def _effective(self, **extra):
        data = {"mtp": True, "mtp_model": "mtp.gguf",
                "draft_threads": "4", "draft_threads_batch": "5",
                "draft_n_max": "4", "draft_n_min": "1"}
        data.update(extra)
        return data

    def test_new_flags_participate_in_conflict_detection(self):
        extra = ("--threads-draft 6 --threads-batch-draft 7 "
                 "--spec-draft-n-max 3 --spec-draft-n-min 2")
        rows = extra_args.conflicts(self._effective(), extra)
        by_flag = {r["flag"]: r for r in rows}
        self.assertEqual(by_flag["--threads-draft"]["extra"], "6")
        self.assertEqual(by_flag["--threads-batch-draft"]["extra"], "7")
        self.assertEqual(by_flag["--spec-draft-n-max"]["extra"], "3")
        self.assertEqual(by_flag["--spec-draft-n-min"]["extra"], "2")

    def test_short_aliases_map_to_the_same_flags(self):
        rows = extra_args.conflicts(self._effective(), "-td 6 -tbd 7")
        flags = {r["flag"] for r in rows}
        self.assertEqual(flags, {"--threads-draft", "--threads-batch-draft"})

    def test_same_values_do_not_conflict(self):
        extra = ("--threads-draft 4 --threads-batch-draft 5 "
                 "--spec-draft-n-max 4 --spec-draft-n-min 1")
        self.assertEqual(extra_args.conflicts(self._effective(), extra), [])

    def test_builtin_mtp_still_checks_default_n_max(self):
        # 内置 MTP 头（没有 mtp_model）也会带 --spec-draft-n-max
        eff = {"mtp": True, "mtp_model": "", "draft_n_max": "4"}
        rows = extra_args.conflicts(eff, "--spec-draft-n-max 2")
        self.assertEqual([r["flag"] for r in rows], ["--spec-draft-n-max"])


if __name__ == "__main__":
    unittest.main()
