# -*- coding: utf-8 -*-
"""草稿头（MTP / DSpark）合并契约测试：新建卡 / 换主模型 / 启动器。

对应 `.tmp/audit-2026-12-24/draft-head-contract.md` 测试 3、6：

3. `/api/models/new`：dspark 落盘字段、缺文件拒绝、MTP 内置头仍允许、草稿头不能当主模型；
6. 启动器：DSpark 参数（PowerShell；有 Linux 启动器时两端逐字一致）、缺文件跳过、MTP 不变。

字段/apply/扫描/extra_args 见 test_draft_head_dspark.py；推荐与 UI 静态见
test_draft_head_dspark_ui.py（三份合计覆盖契约测试 1–8）。
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:  # `-m unittest tests.x` / `discover -s tests` 两种入口
    from tests._launcher_parity import CONF, _find_bash, _find_powershell
except ImportError:
    from _launcher_parity import CONF, _find_bash, _find_powershell

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from _gguf import build, kv_str, kv_u32  # noqa: E402
import models  # noqa: E402
from api import post_models  # noqa: E402
from core import gguf  # noqa: E402

F16 = 1
PS1 = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")
SH_PATH = ROOT / "scripts" / "start-llama.sh"
SH = SH_PATH.read_text(encoding="utf-8") if SH_PATH.exists() else ""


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


# --------------------------------------------------------------------------- 3. /api/models/new


class _H:
    """新建/换主模型路由的测试 handler：与 engram_closeout 同口径返回 (code, body)。"""

    def __init__(self):
        self.sent = None

    def _error(self, msg, code=400):
        self.sent = (code, msg)
        return self.sent

    def _json(self, body, code=200):
        self.sent = (code, body)
        return self.sent


class DSparkNewCardTest(unittest.TestCase):
    """契约测试 3：新建卡与更换主模型文件。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dspark-newcard-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()
        self.addCleanup(self._restore)
        self.main = self.tmp / "Qwen3.5-9B-Q4_K_M.gguf"
        self.main.write_bytes(_main_gguf())
        self.draft5 = self.tmp / "Qwen3.5-0.8B-DSpark.gguf"
        self.draft5.write_bytes(_draft_gguf(5))
        self.draft_nometa = self.tmp / "Qwen3.5-0.8B-DSpark-nometa.gguf"
        self.draft_nometa.write_bytes(_draft_gguf(0))
        self.mtp = self.tmp / "mtp-Qwen3.5-9B-Q4_K_M.gguf"
        self.mtp.write_bytes(b"mtp-draft")
        self.mm = self.tmp / "mmproj-Qwen3.5-F16.gguf"
        self.mm.write_bytes(build([], [kv_str("general.architecture", "clip")]))
        self.engram = self.tmp / "engram-Qwen3.5-Q8_0.gguf"
        self.engram.write_bytes(build([], [kv_str("general.architecture", "qwen3")]))
        self.updates = []
        self.h = _H()

    def _restore(self):
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def _A(self):
        updates, tmp = self.updates, self.tmp
        real_meta = gguf.gguf_meta

        def resolve(rel):
            p = Path(str(rel))
            return p if p.is_absolute() else tmp / p

        def meta(path):
            return real_meta(str(path))

        class A:
            ROLE_KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
            RESERVED_SECTIONS = set()
            TRUST_LEVELS = ("conservative", "standard", "lenient", "custom")
            TRUST_ASK_MODES = ("always", "kind", "risk", "never")
            os = os
            re = re
            as_int = staticmethod(models.as_int)
            parse_conf = staticmethod(lambda: {})
            all_roles = staticmethod(lambda values: {})
            resolve_path = staticmethod(resolve)
            split_of = staticmethod(models.split_of)
            gguf_meta = staticmethod(meta)
            trust_from_file = staticmethod(lambda rel: {"level": "standard"})
            backup_conf = staticmethod(lambda: None)
            update_conf = staticmethod(lambda upd: updates.append(upd))
            log = staticmethod(lambda msg: None)

        return A

    def _new(self, payload, A=None):
        return post_models.post_7_models_new(self.h, "/api/models/new", payload, A or self._A())

    def _assert_norms(self):
        return _norm(self.main)

    def test_dspark_card_writes_type_switch_file_and_block_nmax(self):
        code, body = self._new({"key": "ds", "label": "DSpark", "file": str(self.main),
                                "mtp": str(self.draft5), "mtp_on": True,
                                "draft_type": "dspark"})
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]
        self.assertEqual(upd["model"]["ds"], _norm(self.main))
        self.assertEqual(upd["ds"]["draft_type"], "dspark")
        self.assertEqual(upd["ds"]["mtp"], "true")
        self.assertEqual(upd["ds"]["mtp_model"], _norm(self.draft5))
        self.assertEqual(upd["ds"]["draft_n_max"], "5")
        # 行为级：按落盘结果重新出卡
        values = {"model": {"ds": _norm(self.main)}, "ds": dict(upd["ds"])}
        info = models.build_models(values)["ds"]
        self.assertEqual(info["draft_type"], "dspark")
        self.assertTrue(info["mtp"])
        self.assertTrue(info["mtp_ok"])
        self.assertEqual(info["draft_block_size"], 5)
        self.assertEqual(info["draft_n_max"], "5")
        self.assertEqual(info["mtp_size"], self.draft5.stat().st_size)

    def test_dspark_card_without_block_meta_defaults_nmax_7(self):
        code, body = self._new({"key": "ds", "file": str(self.main),
                                "mtp": str(self.draft_nometa), "mtp_on": True,
                                "draft_type": "dspark"})
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]["ds"]
        self.assertEqual(upd["draft_n_max"], "7")
        self.assertEqual(upd["draft_type"], "dspark")

    def test_dspark_requires_file_when_mtp_on(self):
        code, body = self._new({"key": "ds", "file": str(self.main),
                                "mtp_on": True, "draft_type": "dspark"})
        self.assertEqual(code, 400, body)
        self.assertIn("DSpark 草稿头需要选择草稿头文件（.gguf）", body)
        self.assertEqual(self.updates, [])

    def test_eagle3_card_writes_type_and_default_nmax_3(self):
        code, body = self._new({"key": "e3", "file": str(self.main),
                                "mtp": str(self.draft5), "mtp_on": True,
                                "draft_type": "eagle3"})
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]["e3"]
        self.assertEqual(upd["draft_type"], "eagle3")
        self.assertEqual(upd["draft_n_max"], "3")
        self.assertEqual(upd["mtp"], "true")
        self.assertEqual(upd["mtp_model"], _norm(self.draft5))
        code, body = self._new({"key": "e3", "file": str(self.main),
                                "mtp_on": True, "draft_type": "eagle3"})
        self.assertEqual(code, 400, body)
        self.assertIn("Eagle3 草稿头需要选择草稿头文件（.gguf）", body)

    def test_dspark_without_file_can_be_created_disabled(self):
        code, body = self._new({"key": "ds", "file": str(self.main),
                                "mtp_on": False, "draft_type": "dspark"})
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]["ds"]
        self.assertEqual(upd["draft_type"], "dspark")
        self.assertEqual(upd["mtp"], "false")
        self.assertNotIn("mtp_model", upd)

    def test_invalid_draft_type_is_rejected(self):
        code, body = self._new({"key": "ds", "file": str(self.main),
                                "mtp_on": False, "draft_type": "bogus"})
        self.assertEqual(code, 400, body)
        self.assertIn("草稿头类型只能是 mtp / dspark / eagle3：bogus", body)
        self.assertEqual(self.updates, [])

    def test_legacy_payload_without_draft_type_does_not_write_it(self):
        code, body = self._new({"key": "qwen3", "file": str(self.main),
                                "mtp": str(self.mtp), "mtp_on": True})
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]["qwen3"]
        self.assertNotIn("draft_type", upd)
        self.assertEqual(upd["mtp"], "true")
        self.assertEqual(upd["mtp_model"], _norm(self.mtp))

    def test_mtp_builtin_head_is_still_allowed(self):
        code, body = self._new({"key": "qwen3", "file": str(self.main), "mtp_on": True})
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]["qwen3"]
        self.assertEqual(upd["mtp"], "true")
        self.assertNotIn("mtp_model", upd)

    def test_dspark_draft_file_validation_errors_are_generic(self):
        code, body = self._new({"key": "ds", "file": str(self.main),
                                "mtp": str(self.tmp / "nope.gguf"), "mtp_on": True,
                                "draft_type": "dspark"})
        self.assertEqual(code, 400, body)
        self.assertIn("草稿头文件不存在或不是 .gguf：", body)
        for attach in (self.mm, self.engram):
            code, body = self._new({"key": "ds", "file": str(self.main),
                                    "mtp": str(attach), "mtp_on": True,
                                    "draft_type": "dspark"})
            self.assertEqual(code, 400, body)
            self.assertIn("这看起来是投影/Engram 附件，不能当草稿头文件：", body)
        self.assertEqual(self.updates, [])

    def test_dspark_file_is_rejected_as_main_model(self):
        code, body = self._new({"key": "ds", "file": str(self.draft5)})
        self.assertEqual(code, 400, body)
        self.assertIn("这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）", body)
        code, body = self._new({"key": "mt", "file": str(self.mtp)})
        self.assertEqual(code, 400, body)
        self.assertIn("这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）", body)
        self.assertEqual(self.updates, [])


class DSparkReplaceModelFileTest(unittest.TestCase):
    """更换已有模型卡的主模型文件：MTP / DSpark 草稿头都拒绝。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dspark-replace-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(_main_gguf())
        self.dspark = self.tmp / "Qwen3.5-0.8B-DSpark.gguf"
        self.dspark.write_bytes(_draft_gguf(5))
        self.mtp = self.tmp / "mtp-Qwen.gguf"
        self.mtp.write_bytes(b"mtp")
        self.mm = self.tmp / "mmproj-Qwen.gguf"
        self.mm.write_bytes(b"mm")
        self.updates = []
        self.h = _H()

    def _A(self):
        updates = self.updates

        class A:
            parse_conf = staticmethod(lambda: {"models": {"active": "base"},
                                               "model": {"model": str(self.model)}})
            all_roles = staticmethod(lambda values: {"base": {"file_key": "model"}})
            resolve_path = staticmethod(lambda rel: Path(str(rel)))
            split_of = staticmethod(models.split_of)
            os = os
            backup_conf = staticmethod(lambda: None)
            update_conf = staticmethod(lambda upd: updates.append(upd))
            log = staticmethod(lambda msg: None)
            build_models = staticmethod(
                lambda values: {"base": {"path": str(self.model), "vision_ok": True}})

        return A

    def _replace(self, path):
        return post_models.post_model_file(
            self.h, "/api/model/file", {"role": "base", "file": str(path)}, self._A())

    def test_dspark_file_is_rejected_as_replacement_main_model(self):
        code, body = self._replace(self.dspark)
        self.assertEqual(code, 400, body)
        self.assertIn("这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）", body)
        self.assertEqual(self.updates, [])

    def test_mtp_file_is_rejected_with_generic_message(self):
        code, body = self._replace(self.mtp)
        self.assertEqual(code, 400, body)
        self.assertIn("这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）", body)
        self.assertEqual(self.updates, [])

    def test_mmproj_rejection_still_works(self):
        code, body = self._replace(self.mm)
        self.assertEqual(code, 400, body)
        self.assertIn("视觉投影", body)


# --------------------------------------------------------------------------- 6. 启动器


@unittest.skipUnless(bool(_find_powershell()), "需要 PowerShell（Linux CI 没有 PowerShell）")
class DSparkLauncherPsTest(unittest.TestCase):
    """契约测试 6：PowerShell 启动器的 DSpark / MTP 输出（Linux 启动器存在时另测两端一致）。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="dspark-launch-"))
        cls.pwsh = _find_powershell()
        cls.bash = _find_bash()
        cls.model = cls.tmp / "m.gguf"
        cls.model.write_text("not-a-real-model", encoding="ascii")
        cls.draft = cls.tmp / "Qwen3.5-0.8B-DSpark.gguf"
        cls.draft.write_text("draft", encoding="ascii")
        cls.mtp = cls.tmp / "mtp-Qwen3.5-9B.gguf"
        cls.mtp.write_text("mtp-draft", encoding="ascii")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _conf(self, name, gpu_lines):
        text = CONF.format(model=str(self.model).replace("\\", "/"))
        text = text.replace("[gpu]\n", "[gpu]\n" + gpu_lines)
        conf = self.tmp / (name + ".ini")
        conf.write_text(text, encoding="utf-8")
        return conf

    def _run(self, cmd):
        env = dict(os.environ)
        if self.bash and self.bash.lower().endswith("bash.exe"):
            env["PATH"] = str(Path(self.bash).parent) + os.pathsep + env.get("PATH", "")
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=120)
        self.assertEqual(proc.returncode, 0,
                         "命令失败: %s\nstderr=%s" % (cmd, proc.stderr[-800:]))
        return proc.stdout.split(), proc.stdout + "\n" + proc.stderr

    def _ps(self, conf):
        return self._run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                          "-File", "scripts/start-llama.ps1",
                          "-PrintArgs", "-ConfOverride", str(conf)])

    def _sh(self, conf):
        return self._run([self.bash, "scripts/start-llama.sh",
                          "--conf", str(conf), "--print-args"])

    def test_dspark_emits_spec_type_file_and_nmax(self):
        conf = self._conf("dspark", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
            "draft_threads = 4\n"
            "draft_threads_batch = 5\n"
            "draft_n_max = 7\n"
            "draft_n_min = 1\n"
        ) % str(self.draft).replace("\\", "/"))
        tokens, text = self._ps(conf)
        self.assertIn("draft-dspark", tokens, text)
        self.assertNotIn("draft-mtp", tokens)
        self.assertEqual(tokens[tokens.index("--spec-type") + 1], "draft-dspark")
        self.assertEqual(tokens[tokens.index("--spec-draft-model") + 1],
                         str(self.draft).replace("\\", "/"))
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "7")
        self.assertEqual(tokens[tokens.index("--threads-draft") + 1], "4")
        self.assertEqual(tokens[tokens.index("--threads-batch-draft") + 1], "5")
        self.assertEqual(tokens[tokens.index("--spec-draft-n-min") + 1], "1")

    def test_dspark_empty_nmax_defaults_to_7(self):
        conf = self._conf("dspark-default", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
        ) % str(self.draft).replace("\\", "/"))
        tokens, text = self._ps(conf)
        self.assertIn("draft-dspark", tokens, text)
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "7")

    def test_dspark_missing_file_skips_entire_draft_segment(self):
        conf = self._conf("dspark-missing", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
            "draft_n_max = 7\n"
        ) % str(self.tmp / "nope.gguf").replace("\\", "/"))
        tokens, text = self._ps(conf)
        self.assertNotIn("--spec-type", tokens, text)
        self.assertNotIn("draft-dspark", tokens, text)
        self.assertNotIn("--spec-draft-model", tokens, text)
        self.assertNotIn("--spec-draft-n-max", tokens, text)
        self.assertIn("草稿头", text, "缺文件警告应使用通用「草稿头」文案")

    def test_dspark_nmax_2_warns_about_block_size_but_still_prints_args(self):
        conf = self._conf("dspark-nmax2", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
            "draft_n_max = 2\n"
        ) % str(self.draft).replace("\\", "/"))
        tokens, text = self._ps(conf)
        self.assertIn("draft-dspark", tokens, text)
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "2")
        self.assertTrue("block size" in text or "草稿头" in text,
                        "draft_n_max=2 的 DSpark 应给出按 block size 调整的提示：" + text)

    def test_mtp_legacy_output_unchanged_with_file_and_builtin(self):
        conf = self._conf("mtp-legacy", (
            "draft_type = mtp\n"
            "mtp = true\n"
            "mtp_model = %s\n"
        ) % str(self.mtp).replace("\\", "/"))
        tokens, text = self._ps(conf)
        self.assertIn("draft-mtp", tokens, text)
        self.assertEqual(tokens[tokens.index("--spec-draft-model") + 1],
                         str(self.mtp).replace("\\", "/"))
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "2")
        # 旧配置没有 draft_type 键 + 无草稿文件 = 内置 MTP 头，合法且仍发 draft-mtp
        conf = self._conf("mtp-builtin", "mtp = true\n")
        tokens, text = self._ps(conf)
        self.assertIn("draft-mtp", tokens, text)
        self.assertNotIn("--spec-draft-model", tokens, text)
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "2")

    def test_mtp_missing_file_is_skipped_with_generic_warning(self):
        conf = self._conf("mtp-missing", (
            "draft_type = mtp\n"
            "mtp = true\n"
            "mtp_model = %s\n"
        ) % str(self.tmp / "nope-mtp.gguf").replace("\\", "/"))
        tokens, text = self._ps(conf)
        self.assertNotIn("--spec-type", tokens, text)
        self.assertNotIn("draft-mtp", tokens, text)
        self.assertIn("草稿头", text)

    def test_eagle3_emits_spec_type_and_default_nmax_3(self):
        conf = self._conf("eagle3", (
            "draft_type = eagle3\n"
            "mtp = true\n"
            "mtp_model = %s\n"
        ) % str(self.draft).replace("\\", "/"))
        tokens, text = self._ps(conf)
        self.assertIn("draft-eagle3", tokens, text)
        self.assertEqual(tokens[tokens.index("--spec-type") + 1], "draft-eagle3")
        self.assertEqual(tokens[tokens.index("--spec-draft-model") + 1],
                         str(self.draft).replace("\\", "/"))
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "3")
        conf = self._conf("eagle3-missing", "draft_type = eagle3\nmtp = true\n")
        tokens, text = self._ps(conf)
        self.assertNotIn("--spec-type", tokens, text)

    def test_launcher_sources_cover_dspark(self):
        for text, name in ((PS1, "ps1"), (SH, "sh")):
            if not text:
                continue
            for needle in ("draft-dspark", "draft_type", "--spec-type",
                           "--spec-draft-model", "--spec-draft-n-max",
                           "draft_threads", "draft_n_min"):
                self.assertIn(needle, text, (name, needle))

    @unittest.skipUnless(bool(_find_powershell() and _find_bash() and SH_PATH.exists()),
                         "需要 PowerShell + bash + Linux 启动器（当前分支没有 scripts/start-llama.sh）")
    def test_dspark_args_match_between_ps_and_sh(self):
        conf = self._conf("dspark-parity", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
            "draft_n_max = 7\n"
            "draft_threads = 4\n"
            "draft_n_min = 1\n"
        ) % str(self.draft).replace("\\", "/"))
        ps, _ = self._ps(conf)
        sh, _ = self._sh(conf)
        self.assertEqual(sh, ps, "DSpark 参数两端必须逐字一致")
        for tokens in (sh, ps):
            self.assertIn("draft-dspark", tokens)
            self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "7")

    @unittest.skipUnless(bool(_find_powershell() and _find_bash() and SH_PATH.exists()),
                         "需要 PowerShell + bash + Linux 启动器（当前分支没有 scripts/start-llama.sh）")
    def test_dspark_missing_file_parity(self):
        conf = self._conf("dspark-missing-parity", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
            "draft_n_max = 7\n"
        ) % str(self.tmp / "nope-parity.gguf").replace("\\", "/"))
        ps, _ = self._ps(conf)
        sh, _ = self._sh(conf)
        self.assertEqual(sh, ps, "缺文件跳过时两端仍须一致")
        self.assertNotIn("draft-dspark", sh)


@unittest.skipUnless(bool(_find_bash() and SH_PATH.exists()),
                     "需要 bash + Linux 启动器（当前分支没有 scripts/start-llama.sh）")
class DSparkLauncherShTest(unittest.TestCase):
    """Linux 启动器单独覆盖（Ubuntu CI 没有 PowerShell，不能只靠两端 parity）。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="dspark-sh-"))
        cls.bash = _find_bash()
        cls.model = cls.tmp / "m.gguf"
        cls.model.write_text("not-a-real-model", encoding="ascii")
        cls.draft = cls.tmp / "Qwen3.5-0.8B-DSpark.gguf"
        cls.draft.write_text("draft", encoding="ascii")
        cls.mtp = cls.tmp / "mtp-Qwen3.5-9B.gguf"
        cls.mtp.write_text("mtp-draft", encoding="ascii")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _conf(self, name, gpu_lines):
        text = CONF.format(model=str(self.model).replace("\\", "/"))
        text = text.replace("[gpu]\n", "[gpu]\n" + gpu_lines)
        conf = self.tmp / (name + ".ini")
        conf.write_text(text, encoding="utf-8")
        return conf

    def _sh(self, conf):
        env = dict(os.environ)
        if self.bash and self.bash.lower().endswith("bash.exe"):
            env["PATH"] = str(Path(self.bash).parent) + os.pathsep + env.get("PATH", "")
        proc = subprocess.run([self.bash, "scripts/start-llama.sh",
                               "--conf", str(conf), "--print-args"],
                              cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, "命令失败:\nstderr=%s" % proc.stderr[-800:])
        return proc.stdout.split(), proc.stdout + "\n" + proc.stderr

    def test_dspark_args_and_params(self):
        conf = self._conf("dspark", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
            "draft_threads = 4\n"
            "draft_threads_batch = 5\n"
            "draft_n_max = 7\n"
            "draft_n_min = 1\n"
        ) % str(self.draft).replace("\\", "/"))
        tokens, text = self._sh(conf)
        self.assertEqual(tokens[tokens.index("--spec-type") + 1], "draft-dspark", text)
        self.assertNotIn("draft-mtp", tokens)
        self.assertEqual(tokens[tokens.index("--spec-draft-model") + 1],
                         str(self.draft).replace("\\", "/"))
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "7")
        self.assertEqual(tokens[tokens.index("--threads-draft") + 1], "4")
        self.assertEqual(tokens[tokens.index("--threads-batch-draft") + 1], "5")
        self.assertEqual(tokens[tokens.index("--spec-draft-n-min") + 1], "1")

    def test_dspark_empty_nmax_defaults_to_7(self):
        conf = self._conf("dspark-default", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
        ) % str(self.draft).replace("\\", "/"))
        tokens, text = self._sh(conf)
        self.assertIn("draft-dspark", tokens, text)
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "7")

    def test_dspark_missing_file_skips_entire_draft_segment(self):
        conf = self._conf("dspark-missing", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
            "draft_n_max = 7\n"
        ) % str(self.tmp / "nope.gguf").replace("\\", "/"))
        tokens, text = self._sh(conf)
        for flag in ("--spec-type", "draft-dspark", "--spec-draft-model", "--spec-draft-n-max"):
            self.assertNotIn(flag, tokens, text)
        self.assertIn("草稿头", text)

    def test_dspark_nmax2_warns_but_still_prints_args(self):
        conf = self._conf("dspark-nmax2", (
            "draft_type = dspark\n"
            "mtp = true\n"
            "mtp_model = %s\n"
            "draft_n_max = 2\n"
        ) % str(self.draft).replace("\\", "/"))
        tokens, text = self._sh(conf)
        self.assertIn("draft-dspark", tokens, text)
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "2")
        self.assertTrue("block size" in text or "草稿头" in text, text)

    def test_mtp_builtin_head_unchanged(self):
        conf = self._conf("mtp-builtin", "mtp = true\n")
        tokens, text = self._sh(conf)
        self.assertIn("draft-mtp", tokens, text)
        self.assertNotIn("--spec-draft-model", tokens)
        self.assertEqual(tokens[tokens.index("--spec-draft-n-max") + 1], "2")


if __name__ == "__main__":
    unittest.main()
