# -*- coding: utf-8 -*-
"""草稿头（MTP / DSpark）合并契约测试：字段 / apply / 扫描 / extra_args。

对应 `.tmp/audit-2026-12-24/draft-head-contract.md` 测试 1、2、4、5：

1. `_mtp_fields` / `core.drafthead`：默认 mtp、dspark 开关规则、`draft_type`、
   `draft_block_size`、`draft_n_max` 默认（mtp 2、dspark block/7）、MTP 内置头合法；
2. `/api/apply`：`draft_type` 写入/校验、dspark 文件校验、默认 n_max、最小 payload 保留；
4. 扫描：`dspark` 文件标记为草稿头（`mtp` + `dspark`），不进主模型下拉；
5. `extra_args`：`--spec-type draft-dspark`、草稿头标签、默认 7、冲突检测。

新建卡/启动器见 test_draft_head_dspark_cards.py；推荐与 UI 静态见
test_draft_head_dspark_ui.py（三份合计覆盖契约测试 1–8）。
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:  # `-m unittest tests.x` / `discover -s tests` 两种入口
    pass
except ImportError:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from _gguf import build, kv_str, kv_u32  # noqa: E402
import modelcards  # noqa: E402
import models  # noqa: E402
import modelsidecar  # noqa: E402
import ops  # noqa: E402
from api import post_models  # noqa: E402
from core import drafthead, extra_args, gguf  # noqa: E402

F16 = 1


def _main_gguf() -> bytes:
    return build([("blk.0.attn_q.weight", [8, 8], F16)],
                 [kv_str("general.architecture", "qwen3"),
                  kv_u32("qwen3.block_count", 8)])


def _draft_gguf(block=0, meta_key="dflash.block_size") -> bytes:
    pairs = [kv_str("general.architecture", "qwen3")]
    if block:
        pairs.append(kv_u32(meta_key, block))
    return build([("blk.0.attn_q.weight", [4, 4], F16)], pairs)


def _norm(path) -> str:
    return str(path).replace("/", os.sep).replace("\\", os.sep)


# --------------------------------------------------------------------------- 1. 字段/工具


class DraftHeadHelpersTest(unittest.TestCase):
    """`panel/core/drafthead.py` 的公开常量与纯函数。"""

    def test_constants(self):
        self.assertEqual(tuple(drafthead.DRAFT_TYPES), ("mtp", "dspark", "eagle3"))
        self.assertEqual(drafthead.DEFAULT_DSPARK_N_MAX, 7)

    def test_normalize_draft_type(self):
        for raw in (None, "", "mtp", "bogus", "ds"):
            self.assertEqual(drafthead.normalize_draft_type(raw), "mtp", raw)
        self.assertEqual(drafthead.normalize_draft_type("dspark"), "dspark")
        self.assertEqual(drafthead.normalize_draft_type("eagle3"), "eagle3")

    def test_default_draft_n_max(self):
        self.assertEqual(drafthead.default_draft_n_max("mtp"), "2")
        self.assertEqual(drafthead.default_draft_n_max("mtp", 5), "2")
        self.assertEqual(drafthead.default_draft_n_max("dspark"), "7")
        self.assertEqual(drafthead.default_draft_n_max("dspark", 0), "7")
        self.assertEqual(drafthead.default_draft_n_max("dspark", 5), "5")
        self.assertEqual(drafthead.default_draft_n_max("eagle3"), "3")
        self.assertEqual(drafthead.default_draft_n_max("eagle3", 9), "3")

    def test_looks_like_draft_head_name(self):
        yes = ("Qwen3.5-0.8B-DSpark.gguf", "dspark_qwen3_8b_block7.gguf",
               "dspark.gguf", "mtp-Qwen3.5-9B-Q4_K_M.gguf", "mtp.gguf", "mtpQwen.gguf",
               "eagle3-gpt-oss-20b-BF16.gguf", "EAGLE-3-x.gguf")
        no = ("Qwen3.5-9B-Q4_K_M.gguf", "mmproj-F16.gguf", "engram-Qwen-Q8_0.gguf",
              "Qwen-mtp.gguf", "projector.gguf")
        for name in yes:
            self.assertTrue(drafthead.looks_like_draft_head_name(name), name)
        for name in no:
            self.assertFalse(drafthead.looks_like_draft_head_name(name), name)
        self.assertTrue(drafthead.is_eagle3_filename("eagle3-gpt-oss-20b-BF16.gguf"))
        self.assertFalse(drafthead.is_eagle3_filename("eagle2-old.gguf"))

    def test_is_dspark_filename(self):
        for name in ("Qwen3.5-0.8B-DSpark.gguf", "DSPARK-Qwen.gguf",
                     "dspark_qwen3_8b_block7.gguf"):
            self.assertTrue(drafthead.is_dspark_filename(name), name)
        for name in ("mtp-Qwen.gguf", "Qwen3.5-9B-Q4_K_M.gguf", "mmproj-DSpark.gguf"):
            # mmproj 不是 DSpark 草稿头文件名判定由调用方先判 mmproj；这里只要求普通名字为假
            if "mmproj" in name:
                continue
            self.assertFalse(drafthead.is_dspark_filename(name), name)


class DraftHeadFieldsTest(unittest.TestCase):
    """契约测试 1：`_mtp_fields` 经 `build_models` 暴露的字段与默认值。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dspark-fields-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()
        self.addCleanup(self._restore)
        self.model = self.tmp / "Qwen3.5-9B-Q4_K_M.gguf"
        self.model.write_bytes(_main_gguf())
        self.draft5 = self.tmp / "Qwen3.5-0.8B-DSpark.gguf"
        self.draft5.write_bytes(_draft_gguf(5))
        self.draft7 = self.tmp / "dspark_qwen3_8b_block7.gguf"
        self.draft7.write_bytes(_draft_gguf(7))
        self.draft_nometa = self.tmp / "Qwen3.5-0.8B-DSpark-nometa.gguf"
        self.draft_nometa.write_bytes(_draft_gguf(0))
        self.draft_compat = self.tmp / "dspark-compat.gguf"
        self.draft_compat.write_bytes(_draft_gguf(6, "dspark.block_size"))
        self.mtp = self.tmp / "mtp-Qwen3.5-9B-Q4_K_M.gguf"
        self.mtp.write_bytes(b"mtp-draft-bytes")

    def _restore(self):
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def _info(self, **gpu):
        values = {"model": {"model": str(self.model)}, "gpu": gpu}
        return models.build_models(values)["base"]

    def test_default_is_mtp_with_legacy_defaults(self):
        info = self._info()
        self.assertEqual(info["draft_type"], "mtp")
        self.assertFalse(info["mtp"])
        self.assertFalse(info["mtp_wanted"])
        self.assertEqual(info["draft_block_size"], 0)
        self.assertEqual(info["draft_n_max"], "2")

    def test_mtp_builtin_head_stays_enabled_without_file(self):
        info = self._info(mtp="true")
        self.assertEqual(info["draft_type"], "mtp")
        self.assertTrue(info["mtp"])
        self.assertTrue(info["mtp_wanted"])
        self.assertFalse(info["mtp_ok"])
        self.assertEqual(info["mtp_model"], "")
        self.assertEqual(info["mtp_size"], 0)
        self.assertEqual(info["draft_n_max"], "2")

    def test_mtp_with_file_keeps_n_max_2_and_ignores_dflash_block(self):
        info = self._info(mtp="true", mtp_model=str(self.draft5))
        self.assertEqual(info["draft_type"], "mtp")
        self.assertTrue(info["mtp"])
        self.assertTrue(info["mtp_ok"])
        self.assertEqual(info["mtp_size"], self.draft5.stat().st_size)
        self.assertEqual(info["draft_block_size"], 0)
        self.assertEqual(info["draft_n_max"], "2")

    def test_dspark_with_file_uses_dflash_block_size(self):
        info = self._info(draft_type="dspark", mtp="true", mtp_model=str(self.draft5))
        self.assertEqual(info["draft_type"], "dspark")
        self.assertTrue(info["mtp"])
        self.assertTrue(info["mtp_ok"])
        self.assertEqual(info["mtp_size"], self.draft5.stat().st_size)
        self.assertEqual(info["draft_block_size"], 5)
        self.assertEqual(info["draft_n_max"], "5")

    def test_dspark_without_block_meta_falls_back_to_7(self):
        info = self._info(draft_type="dspark", mtp="true", mtp_model=str(self.draft_nometa))
        self.assertEqual(info["draft_block_size"], 0)
        self.assertEqual(info["draft_n_max"], "7")
        info = self._info(draft_type="dspark", mtp="true", mtp_model=str(self.draft7))
        self.assertEqual(info["draft_block_size"], 7)
        self.assertEqual(info["draft_n_max"], "7")

    def test_dspark_reads_compat_block_size_key(self):
        info = self._info(draft_type="dspark", mtp="true", mtp_model=str(self.draft_compat))
        self.assertEqual(info["draft_block_size"], 6)
        self.assertEqual(info["draft_n_max"], "6")

    def test_dspark_explicit_n_max_is_preserved(self):
        info = self._info(draft_type="dspark", mtp="true", mtp_model=str(self.draft5),
                          draft_n_max="9")
        self.assertEqual(info["draft_n_max"], "9")

    def test_dspark_without_file_is_off_even_when_switch_on(self):
        info = self._info(draft_type="dspark", mtp="true")
        self.assertEqual(info["draft_type"], "dspark")
        self.assertFalse(info["mtp"])
        self.assertTrue(info["mtp_wanted"])
        self.assertFalse(info["mtp_ok"])
        self.assertEqual(info["draft_block_size"], 0)
        self.assertEqual(info["draft_n_max"], "7")
        info = self._info(draft_type="dspark", mtp="true",
                          mtp_model=str(self.tmp / "nope.gguf"))
        self.assertFalse(info["mtp"])
        self.assertFalse(info["mtp_ok"])

    def test_invalid_draft_type_falls_back_to_mtp(self):
        info = self._info(draft_type="bogus", mtp="true")
        self.assertEqual(info["draft_type"], "mtp")
        self.assertTrue(info["mtp"], "非法 draft_type 按 mtp；无文件内置头合法")

    def test_eagle3_requires_file_and_defaults_n_max_3(self):
        info = self._info(draft_type="eagle3", mtp="true")
        self.assertEqual(info["draft_type"], "eagle3")
        self.assertFalse(info["mtp"])
        self.assertEqual(info["draft_n_max"], "3")
        info = self._info(draft_type="eagle3", mtp="true", mtp_model=str(self.mtp),
                          draft_block_size=5)
        self.assertTrue(info["mtp"])
        self.assertEqual(info["mtp_size"], self.mtp.stat().st_size)
        self.assertEqual(info["draft_n_max"], "3")
        self.assertEqual(info["draft_block_size"], 0)


class GgufDraftBlockSizeTest(unittest.TestCase):
    """`gguf_meta()` 读取 `dflash.block_size`（兼容 `dspark.block_size`）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dspark-meta-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def test_block_size_meta(self):
        p5 = self.tmp / "dspark5.gguf"
        p5.write_bytes(_draft_gguf(5))
        p_none = self.tmp / "dspark-none.gguf"
        p_none.write_bytes(_draft_gguf(0))
        p_compat = self.tmp / "dspark-compat.gguf"
        p_compat.write_bytes(_draft_gguf(6, "dspark.block_size"))
        self.assertEqual(gguf.gguf_meta(str(p5))["draft_block_size"], 5)
        self.assertEqual(gguf.gguf_meta(str(p_none))["draft_block_size"], 0)
        self.assertEqual(gguf.gguf_meta(str(p_compat))["draft_block_size"], 6)
        self.assertEqual(gguf.gguf_meta(str(self.tmp / "nope.gguf"))["draft_block_size"], 0)


# --------------------------------------------------------------------------- 2. /api/apply


class _ApplyHandler(ops.OpsMixin):
    def __init__(self):
        self.sent = None

    def _error(self, msg, code=400):
        self.sent = ("error", msg, code)
        return self.sent

    def _json(self, body, code=200):
        self.sent = ("json", body, code)
        return self.sent


class DSparkApplyTest(unittest.TestCase):
    """契约测试 2：`/api/apply` 的 draft_type 写入/校验与默认 n_max。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dspark-apply-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(_main_gguf())
        self.draft = self.tmp / "Qwen3.5-0.8B-DSpark.gguf"
        self.draft.write_bytes(_draft_gguf(5))
        self.draft_nometa = self.tmp / "Qwen3.5-0.8B-DSpark-nometa.gguf"
        self.draft_nometa.write_bytes(_draft_gguf(0))
        self.mtp = self.tmp / "mtp-Qwen3.5-9B.gguf"
        self.mtp.write_bytes(b"mtp-draft")
        self.updates = []
        self.info = {
            "path": str(self.model), "vision_ok": True,
            "draft_type": "mtp", "draft_block_size": 0,
            "mtp": False, "mtp_wanted": False, "mtp_model": "", "mtp_ok": False,
            "mtp_size": 0, "draft_threads": "", "draft_threads_batch": "",
            "draft_n_max": "2", "draft_n_min": "",
        }
        self.h = _ApplyHandler()
        patches = [
            mock.patch.object(ops, "parse_conf", lambda *a, **k: {
                "models": {"active": "base"}, "gpu": {}, "server": {}}),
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
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _payload(self, **extra):
        payload = {"model": "base", "ngl": 10, "ctx": 4096, "threads": 8, "parallel": 1,
                   "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False}
        payload.update(extra)
        return payload

    def _apply(self, **extra):
        return self.h._apply(self._payload(**extra))

    def _written(self):
        return self.updates[-1]["gpu"]

    def test_dspark_with_file_is_accepted_and_defaults_n_max_to_block(self):
        self.info["draft_block_size"] = 5
        result = self._apply(draft_type="dspark", mtp=True, mtp_model=str(self.draft),
                             draft_n_max="")
        self.assertEqual(result[0], "json", result)
        written = self._written()
        self.assertEqual(written["draft_type"], "dspark")
        self.assertEqual(written["mtp"], "true")
        self.assertEqual(written["mtp_model"], _norm(self.draft))
        self.assertEqual(written["draft_n_max"], "5")

    def test_dspark_default_n_max_is_7_when_block_unknown(self):
        self.info["draft_block_size"] = 0
        result = self._apply(draft_type="dspark", mtp=True,
                             mtp_model=str(self.draft_nometa), draft_n_max="")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self._written()["draft_n_max"], "7")

    def test_dspark_without_file_is_rejected_when_enabled(self):
        result = self._apply(draft_type="dspark", mtp=True, mtp_model="")
        self.assertEqual(result[0], "error", result)
        self.assertEqual(result[2], 400)
        self.assertIn("DSpark 草稿头需要选择草稿头文件（.gguf）", result[1])
        self.assertEqual(self.updates, [])

    def test_dspark_without_file_is_allowed_when_disabled(self):
        result = self._apply(draft_type="dspark", mtp=False, mtp_model="")
        self.assertEqual(result[0], "json", result)
        written = self._written()
        self.assertEqual(written["draft_type"], "dspark")
        self.assertEqual(written["mtp"], "false")
        self.assertEqual(written["mtp_model"], "")

    def test_invalid_draft_type_is_rejected_without_writing(self):
        result = self._apply(draft_type="bogus", mtp=False)
        self.assertEqual(result[0], "error", result)
        self.assertEqual(result[2], 400)
        self.assertIn("草稿头类型只能是 mtp / dspark / eagle3：bogus", result[1])
        self.assertEqual(self.updates, [])

    def test_minimal_payload_does_not_write_draft_type(self):
        result = self._apply()
        self.assertEqual(result[0], "json", result)
        written = self._written()
        for key in ("draft_type", "mtp", "mtp_model", "draft_n_max", "draft_threads",
                    "draft_threads_batch", "draft_n_min"):
            self.assertNotIn(key, written)

    def test_switch_type_keeps_shared_draft_file(self):
        # 卡上原本是 mtp + 独立文件；只切类型到 dspark，不带 mtp_model 键，共享文件保留
        self.info.update({"draft_type": "mtp", "draft_block_size": 5,
                          "mtp": True, "mtp_ok": True, "mtp_model": str(self.draft)})
        result = self._apply(draft_type="dspark", mtp=True, draft_n_max="")
        self.assertEqual(result[0], "json", result)
        written = self._written()
        self.assertEqual(written["draft_type"], "dspark")
        self.assertNotIn("mtp_model", written, "没带 mtp_model 键不应改动共享文件")
        self.assertEqual(written["draft_n_max"], "5")

    def test_switch_type_from_dspark_back_to_mtp(self):
        self.info.update({"draft_type": "dspark", "draft_block_size": 5,
                          "mtp": True, "mtp_ok": True, "mtp_model": str(self.draft),
                          "draft_n_max": "5"})
        result = self._apply(draft_type="mtp", mtp=True)
        self.assertEqual(result[0], "json", result)
        written = self._written()
        self.assertEqual(written["draft_type"], "mtp")
        self.assertNotIn("mtp_model", written)
        self.assertNotIn("draft_n_max", written)

    def test_missing_draft_file_error_message_is_generic(self):
        result = self._apply(draft_type="dspark", mtp=True,
                             mtp_model=str(self.tmp / "nope.gguf"))
        self.assertEqual(result[0], "error", result)
        self.assertIn("草稿头文件不存在或不是 .gguf：", result[1])
        self.assertNotIn("MTP", result[1])
        self.assertEqual(self.updates, [])
        result = self._apply(mtp=True, mtp_model=str(self.tmp / "nope2.gguf"))
        self.assertEqual(result[0], "error", result)
        self.assertIn("草稿头文件不存在或不是 .gguf：", result[1])
        self.assertEqual(self.updates, [])

    def test_legacy_mtp_apply_behaviour_is_unchanged(self):
        result = self._apply(mtp=True, mtp_model="", draft_n_max="")
        self.assertEqual(result[0], "json", result)
        written = self._written()
        self.assertEqual(written["mtp"], "true")
        self.assertEqual(written["mtp_model"], "")
        self.assertEqual(written["draft_n_max"], "2")
        self.assertNotIn("draft_type", written)
        # MTP 旧配置带独立文件 + 空 n_max 仍是 2
        self.updates.clear()
        result = self._apply(mtp=True, mtp_model=str(self.mtp), draft_n_max="")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self._written()["draft_n_max"], "2")

    def test_min_max_validation_uses_effective_dspark_default(self):
        # block=5 → 生效默认 max=5；默认 n_min=6 应被拒
        self.info["draft_block_size"] = 5
        result = self._apply(draft_type="dspark", mtp=True, mtp_model=str(self.draft),
                             draft_n_max="", draft_n_min="6")
        self.assertEqual(result[0], "error", result)
        self.assertIn("不能大于最多", result[1])
        self.assertEqual(self.updates, [])
        # 显式 max=8 后 n_min=6 通过
        result = self._apply(draft_type="dspark", mtp=True, mtp_model=str(self.draft),
                             draft_n_max="8", draft_n_min="6")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self._written()["draft_n_max"], "8")
        self.assertEqual(self._written()["draft_n_min"], "6")

    def test_eagle3_apply_requires_file_and_defaults_3(self):
        result = self._apply(draft_type="eagle3", mtp=True, mtp_model="")
        self.assertEqual(result[0], "error", result)
        self.assertIn("Eagle3 草稿头需要选择草稿头文件（.gguf）", result[1])
        self.assertEqual(self.updates, [])
        result = self._apply(draft_type="eagle3", mtp=True, mtp_model=str(self.draft),
                             draft_n_max="")
        self.assertEqual(result[0], "json", result)
        written = self._written()
        self.assertEqual(written["draft_type"], "eagle3")
        self.assertEqual(written["draft_n_max"], "3")


# --------------------------------------------------------------------------- 4. 扫描


class DSparkScanTest(unittest.TestCase):
    """契约测试 4：dspark 文件名被标记为草稿头附件，不进主模型下拉。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dspark-scan-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.models_dir = self.dir / "models"
        self.models_dir.mkdir()
        self.main = self.models_dir / "Qwen3.5-9B-Q4_K_M.gguf"
        self.main.write_bytes(_main_gguf())
        self.draft = self.models_dir / "Qwen3.5-0.8B-DSpark.gguf"
        self.draft.write_bytes(_draft_gguf(7))
        self.draft2 = self.models_dir / "dspark_qwen3_8b_block7.gguf"
        self.draft2.write_bytes(_draft_gguf(7))
        self.mtp = self.models_dir / "mtp-Qwen3.5-9B-Q4_K_M.gguf"
        self.mtp.write_bytes(b"mtp")
        self.eagle3 = self.models_dir / "eagle3-gpt-oss-20b-BF16.gguf"
        self.eagle3.write_bytes(b"eagle3")
        self.not_mtp = self.models_dir / "Qwen3.5-9B-mtp.gguf"
        self.not_mtp.write_bytes(b"m")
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

    def test_scan_marks_dspark_and_mtp_files(self):
        scan = modelcards.scan_models({"model": {"model": str(self.main)}})
        by_name = {f["name"]: f for f in scan["files"]}
        for entry in scan["files"]:
            self.assertIn("dspark", entry, "扫描条目应带 dspark 标记：" + entry["name"])
        for name in (self.draft.name, self.draft2.name):
            self.assertTrue(by_name[name]["mtp"], name)
            self.assertTrue(by_name[name]["dspark"], name)
        self.assertTrue(by_name[self.mtp.name]["mtp"])
        self.assertFalse(by_name[self.mtp.name]["dspark"])
        self.assertFalse(by_name[self.main.name]["mtp"])
        self.assertFalse(by_name[self.main.name]["dspark"])
        # 扫描沿用旧宽松 MTP 规则：文件名含 mtp 即视为草稿头附件（即使不在开头）
        self.assertTrue(by_name[self.not_mtp.name]["mtp"])
        self.assertFalse(by_name[self.not_mtp.name]["dspark"])
        self.assertTrue(by_name[self.eagle3.name]["mtp"])
        self.assertTrue(by_name[self.eagle3.name]["eagle3"])
        self.assertFalse(by_name[self.eagle3.name]["dspark"])
        self.assertFalse(by_name[self.main.name]["eagle3"])


# --------------------------------------------------------------------------- 5. extra_args


def _eff(**over):
    base = {
        "model": "C:/models/m.gguf", "ctx": 8192, "ngl": 40, "threads": 8,
        "parallel": 1, "threads_batch": "", "batch_size": "", "ubatch_size": "",
        "cont_batching": True, "ctk": "q8_0", "ctv": "q8_0", "fa": True,
        "sampling": {}, "mtp": True, "mtp_model": "C:/models/Qwen3.5-0.8B-DSpark.gguf",
        "draft_type": "dspark", "draft_n_max": "7", "draft_n_min": "",
        "draft_threads": "", "draft_threads_batch": "", "draft_block_size": 0,
        "thinking_budget": 0, "no_kv_offload": False, "no_op_offload": False,
        "mlock": False, "no_mmap": False, "cpu_moe": False, "n_cpu_moe": 0,
        "engram_mode": "", "engram_path": "",
    }
    base.update(over)
    return base


class DSparkExtraArgsTest(unittest.TestCase):
    """契约测试 5：extra_args 的草稿头标签、spec-type 与冲突检测。"""

    def test_dspark_card_flags(self):
        flags = extra_args.card_flags(_eff())
        self.assertEqual(flags["--spec-type"], ("draft-dspark", "草稿头"))
        self.assertEqual(flags["--spec-draft-model"][0], "C:/models/Qwen3.5-0.8B-DSpark.gguf")
        self.assertEqual(flags["--spec-draft-model"][1], "草稿头")
        self.assertEqual(flags["--spec-draft-n-max"], ("7", "草稿头"))

    def test_dspark_all_draft_flags_use_generic_label(self):
        flags = extra_args.card_flags(_eff(
            draft_threads="4", draft_threads_batch="5", draft_n_min="1"))
        for flag in ("--spec-type", "--spec-draft-model", "--spec-draft-n-max",
                     "--spec-draft-n-min", "--threads-draft", "--threads-batch-draft"):
            self.assertIn(flag, flags)
            self.assertEqual(flags[flag][1], "草稿头", flag)

    def test_dspark_empty_n_max_defaults_to_7(self):
        flags = extra_args.card_flags(_eff(draft_n_max=""))
        self.assertEqual(flags["--spec-draft-n-max"][0], "7")
        flags = extra_args.card_flags(_eff(draft_n_max="", draft_block_size=5))
        self.assertEqual(flags["--spec-draft-n-max"][0], "5")

    def test_mtp_card_flags_keep_draft_mtp_and_default_2(self):
        flags = extra_args.card_flags(_eff(
            draft_type="mtp", mtp_model="C:/models/mtp.gguf", draft_n_max=""))
        self.assertEqual(flags["--spec-type"], ("draft-mtp", "草稿头"))
        self.assertEqual(flags["--spec-draft-model"], ("C:/models/mtp.gguf", "草稿头"))
        self.assertEqual(flags["--spec-draft-n-max"], ("2", "草稿头"))

    def test_eagle3_card_flags(self):
        flags = extra_args.card_flags(_eff(
            draft_type="eagle3", mtp_model="C:/models/eagle3-x.gguf", draft_n_max=""))
        self.assertEqual(flags["--spec-type"], ("draft-eagle3", "草稿头"))
        self.assertEqual(flags["--spec-draft-model"], ("C:/models/eagle3-x.gguf", "草稿头"))
        self.assertEqual(flags["--spec-draft-n-max"], ("3", "草稿头"))

    def test_alias_labels_are_generic(self):
        for flag in ("--spec-type", "--spec-draft-model", "--spec-draft-n-max",
                     "--spec-draft-n-min", "--threads-draft", "-td",
                     "--threads-batch-draft", "-tbd"):
            self.assertEqual(extra_args._ALIASES[flag][1], "草稿头", flag)

    def test_dspark_conflicts_are_detected(self):
        rows = extra_args.conflicts(_eff(), "--spec-type draft-mtp")
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["flag"], "--spec-type")
        self.assertEqual(rows[0]["label"], "草稿头")
        self.assertEqual(rows[0]["card"], "draft-dspark")
        self.assertEqual(rows[0]["extra"], "draft-mtp")
        self.assertEqual(extra_args.conflicts(_eff(), "--spec-type draft-dspark"), [])
        rows = extra_args.conflicts(_eff(), "--spec-draft-model other.gguf")
        self.assertEqual([r["flag"] for r in rows], ["--spec-draft-model"])
        self.assertEqual(rows[0]["label"], "草稿头")
        rows = extra_args.conflicts(_eff(), "--spec-draft-n-max 5")
        self.assertEqual(rows[0]["flag"], "--spec-draft-n-max")
        self.assertEqual(rows[0]["card"], "7")
        self.assertEqual(rows[0]["extra"], "5")
        self.assertEqual(extra_args.conflicts(_eff(), "--spec-draft-n-max 7"), [])

    def test_mtp_conflict_behaviour_is_unchanged(self):
        eff = _eff(draft_type="mtp", mtp_model="C:/models/mtp.gguf", draft_n_max="4")
        rows = extra_args.conflicts(eff, "--spec-type draft-mtp --spec-draft-n-max 4")
        self.assertEqual(rows, [])
        rows = extra_args.conflicts(eff, "--spec-type draft-dspark")
        self.assertEqual([r["flag"] for r in rows], ["--spec-type"])
        self.assertEqual(rows[0]["card"], "draft-mtp")
        builtin = {"mtp": True, "mtp_model": "", "draft_n_max": "4", "draft_type": "mtp"}
        rows = extra_args.conflicts(builtin, "--spec-draft-n-max 2")
        self.assertEqual([r["flag"] for r in rows], ["--spec-draft-n-max"])


if __name__ == "__main__":
    unittest.main()
