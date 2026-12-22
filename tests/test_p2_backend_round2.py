# -*- coding: utf-8 -*-
"""P2 后端第二轮回归（2026-12 审计第 20–25 条）。

20. 相对路径也要先按 workspace 解析再判越界（``../../`` 越界写在宽松模式算 high）
21. 已存在的受保护目录同样不能设为工具工作区
22. build_models 下发 quant，一键推荐的质量档/激活权重按真实量化算
23. shell/read/grep 统一 utf-8 → gbk 回退解码；edit 仍严格拒绝非 UTF-8
24. ``[web] timeout_<引擎>`` 从 ini 一路透传到 WEB，真正影响 engine_timeout
25. 搜索引擎失败原因写进引擎健康度的 lastError
"""
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import app  # noqa: E402
import ctl  # noqa: E402
import models  # noqa: E402
import tools  # noqa: E402
from api import post_routes  # noqa: E402
from core import approval, panelsess, providers, search, tuning, webconf  # noqa: E402
from core.webconf import WEB  # noqa: E402


class _TmpDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="p2-round2-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))


# ---------------------------------------------------------------------------
# 20. 相对路径越界写
# ---------------------------------------------------------------------------
class RelativeWriteRiskTest(_TmpDirCase):
    """宽松（只问高危）模式：``../../`` 相对穿越必须判成越界 → high → 弹窗。"""

    def setUp(self):
        super().setUp()
        self.workspace = self.tmp / "ws"
        self.workspace.mkdir()
        for patch in (
            mock.patch.object(approval, "STATE_FILE", self.tmp / "approval-state.json"),
            mock.patch.object(approval, "AUDIT_FILE", self.tmp / "approval.log"),
            mock.patch.object(approval, "_ask_mode", lambda role: "risk"),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        approval._STATE = None
        approval._TICKETS.clear()
        self.addCleanup(setattr, approval, "_STATE", None)
        self.addCleanup(approval._TICKETS.clear)

    def check(self, path):
        return approval.check("c1", "write_file", {"path": path, "content": "x"},
                              "write", "", str(self.workspace))

    def test_relative_inside_stays_low_risk(self):
        for path in ("a.txt", "./a.txt", "sub/../a.txt", "sub/a.txt"):
            verdict = self.check(path)
            self.assertEqual(verdict["risk"], "mid", path)
            self.assertFalse(verdict["needs_confirm"], path)

    def test_relative_traversal_is_high_and_asks(self):
        for path in ("../outside.txt", "../../outside.txt", "sub/../../outside.txt"):
            verdict = self.check(path)
            self.assertEqual(verdict["risk"], "high", path)
            self.assertTrue(verdict["needs_confirm"], f"{path} 在宽松模式下必须弹窗")

    def test_absolute_paths_are_resolved_before_comparison(self):
        # 工作区内绝对路径以前被 str/Path 混用误判成越界（一直 high），现在按 realpath 比较
        self.assertEqual(self.check(str(self.workspace / "sub" / "a.txt"))["risk"], "mid")
        self.assertEqual(self.check(str(self.tmp / "outside.txt"))["risk"], "high")

    def test_outside_helper_contract(self):
        self.assertFalse(approval._outside("a.txt", str(self.workspace)))
        self.assertFalse(approval._outside("sub/../a.txt", str(self.workspace)))
        self.assertFalse(approval._outside(str(self.workspace / "a.txt"), str(self.workspace)))
        self.assertTrue(approval._outside("../../etc/passwd", str(self.workspace)))
        self.assertTrue(approval._outside(str(self.tmp / "x"), str(self.workspace)))
        self.assertFalse(approval._outside("", str(self.workspace)))
        self.assertFalse(approval._outside("../../x", ""))


# ---------------------------------------------------------------------------
# 21. 已存在的受保护目录不能当工作区
# ---------------------------------------------------------------------------
class ProtectedWorkspaceTest(_TmpDirCase):
    def test_existing_protected_dirs_rejected(self):
        if os.name == "nt":
            candidates = [
                Path(os.environ.get("SystemRoot") or r"C:\Windows"),
                Path(os.environ.get("ProgramFiles") or r"C:\Program Files"),
                Path.home(),
            ]
        else:
            candidates = [Path("/usr"), Path.home()]
            etc = Path("/etc")
            # macOS 的 /etc 是指向 /private/etc 的符号链接，受保护清单按真实路径比较
            # 会判定不在 /etc 底下（目标平台是 Windows / Linux，这里不测 macOS 的差异）
            if etc.exists() and etc.resolve() == etc:
                candidates.append(etc)
        for candidate in candidates:
            if not candidate.exists():
                continue
            with mock.patch.object(ctl, "update_conf") as upd:
                with self.assertRaises(ValueError) as ctx:
                    ctl.apply_tool_config({"workspace": str(candidate)})
            # 断言具体原因，而不是「有异常就算过」（原写法 assertTrue(str(exc)) 恒真）
            msg = str(ctx.exception)
            self.assertIn("目录", msg, candidate)
            self.assertIn(str(candidate), msg, candidate)
            upd.assert_not_called()

    def test_nonexistent_protected_dir_rejected_without_creating(self):
        if os.name == "nt":
            base = Path(os.environ.get("SystemRoot") or r"C:\Windows")
        else:
            base = Path("/usr")
        candidate = base / "tlh-should-not-exist"
        if candidate.exists():                      # pragma: no cover - 环境异常
            self.skipTest(f"{candidate} 意外存在")
        with mock.patch.object(ctl, "update_conf") as upd:
            with self.assertRaises(ValueError):
                ctl.apply_tool_config({"workspace": str(candidate)})
        upd.assert_not_called()
        self.assertFalse(candidate.exists(), "受保护路径不能因为校验失败被 mkdir 出来")

    def test_normal_existing_dir_still_allowed(self):
        target = self.tmp / "projects"
        target.mkdir()
        with mock.patch.object(ctl, "update_conf") as upd, \
             mock.patch.object(ctl, "tools_state", return_value={"workspace": str(target)}):
            out = ctl.apply_tool_config({"workspace": str(target)})
        upd.assert_called_once_with({"tools": {"workspace": str(target)}})
        self.assertEqual(out["workspace"], str(target))


# ---------------------------------------------------------------------------
# 22. build_models 下发 quant，tuning 使用它
# ---------------------------------------------------------------------------
class BuildModelsQuantTest(_TmpDirCase):
    def _info(self, name):
        path = self.tmp / name
        path.write_bytes(b"GGUF")
        return models.build_models({"model": {"model": str(path)}})["base"]

    def test_quant_from_filename(self):
        cases = {
            "Qwen3.5-9B-Q4_K_M.gguf": "Q4_K_M",
            "Qwen3.5-9B-Q8_0.gguf": "Q8_0",
            "Qwen4-35B-A3B-UD-IQ4_XS.gguf": "IQ4_XS",
            "DeepSeek-F16.gguf": "F16",
        }
        for name, want in cases.items():
            self.assertEqual(self._info(name)["quant"], want, name)

    def test_empty_slot_has_empty_quant(self):
        self.assertEqual(models.build_models({})["base"]["quant"], "")


class RecommendQuantTest(_TmpDirCase):
    """非 Q4 量化：quality/params 不能再按 0.58 bpp 硬估，激活权重同理。"""

    HW = {
        "gpu_name": "RTX 5060 Laptop", "vram_total_mb": 8000, "vram_used_mb": 0,
        "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
        "vram_free_mb": 6000, "ram_total_gb": 32, "ram_used_gb": 8,
        "ram_channels": 2, "ram_bw_gbs": 44.8, "cpu_threads": 8, "disk_free_gb": 100,
    }

    def _recommend(self, quant, size_mb, experts=0, experts_used=0,
                   label="Qwen3.5-9B"):
        info = {
            "path": "", "file": label + "-%s.gguf" % quant, "label": label,
            "quant": quant, "size": int(size_mb * 1024 * 1024),
            "ngl": 32, "ctx": 8192, "max_tokens": 4096, "sampling": {},
            "vision_ok": False, "mmproj": "",
        }
        meta = {"layers": 32, "experts": experts, "experts_used": experts_used}
        answers = {"purposes": ["chat"], "quality": 60, "ctx_per": 8192,
                   "sessions": 1, "offload": True}
        with mock.patch.object(tuning, "build_models", lambda values: {"base": info}), \
             mock.patch.object(tuning, "hardware_snapshot", lambda exclude_role="": dict(self.HW)), \
             mock.patch.object(tuning, "load_bench", lambda: {}), \
             mock.patch.object(tuning, "gguf_meta", lambda path: dict(meta)):
            return tuning.recommend_card({"model": "base", "answers": answers})

    def test_quality_and_params_use_real_quant(self):
        q8 = self._recommend("Q8_0", 3000)["estimate"]
        q4 = self._recommend("Q4_K_M", 3000)["estimate"]
        # 同一份权重：Q8 每参数 1.10 B，反推参数量应明显小于 Q4 的 0.58 B
        self.assertLess(q8["params_b"], q4["params_b"], (q8, q4))
        self.assertAlmostEqual(q8["params_b"], round(3000 * 1024 * 1024 / (1.10e9), 1), places=1)
        self.assertAlmostEqual(q4["params_b"], round(3000 * 1024 * 1024 / (0.58e9), 1), places=1)
        self.assertEqual(q8["quality_tier"], "低")
        self.assertEqual(q4["quality_tier"], "中")

    def test_active_weights_use_real_quant(self):
        q8 = self._recommend("Q8_0", 3000, experts=256, experts_used=8,
                             label="Qwen4-35B-A3B")
        q4 = self._recommend("Q4_K_M", 3000, experts=256, experts_used=8,
                             label="Qwen4-35B-A3B")
        self.assertIn("激活", q8["estimate"]["tps_src"])
        # 激活权重按 A3B × bpp 算：Q8 每 token 读得更多，估算速度应更慢
        self.assertGreater(q8["estimate"]["tps"], 0)
        self.assertLess(q8["estimate"]["tps"], q4["estimate"]["tps"], (q8, q4))


# ---------------------------------------------------------------------------
# 23. shell / read / grep 的编码
# ---------------------------------------------------------------------------
class ToolEncodingTest(_TmpDirCase):
    def setUp(self):
        super().setUp()
        self.workspace = self.tmp / "ws"
        self.workspace.mkdir()

    def _write_gbk(self, name, text):
        path = self.workspace / name
        path.write_bytes(text.encode("gbk"))
        return path

    def test_read_gbk_file_is_not_mojibake(self):
        self._write_gbk("gbk.txt", "中文标题\r\n第二行：GBK 内容\r\n")
        out = tools.run("read_file", {"path": "gbk.txt"}, "read", str(self.workspace))
        self.assertTrue(out["ok"], out)
        self.assertIn("中文标题", out["output"])
        self.assertIn("第二行：GBK 内容", out["output"])
        self.assertNotIn("\ufffd", out["output"])

    def test_utf8_file_still_reads_normally(self):
        (self.workspace / "utf8.txt").write_bytes("UTF-8 内容\n".encode("utf-8"))
        out = tools.run("read_file", {"path": "utf8.txt"}, "read", str(self.workspace))
        self.assertTrue(out["ok"], out)
        self.assertIn("UTF-8 内容", out["output"])

    def test_grep_gbk_file(self):
        self._write_gbk("gbk.txt", "第一行\n第二行：GBK 内容\n")
        out = tools.run("grep", {"pattern": "GBK 内容", "include": "*.txt"},
                        "read", str(self.workspace))
        self.assertTrue(out["ok"], out)
        self.assertIn("第二行：GBK 内容", out["output"])
        self.assertNotIn("\ufffd", out["output"])

    def _run_shell_with_payload(self, payload: bytes):
        class _FakePopen:
            def __init__(self, argv, **kwargs):
                kwargs["stdout"].write(payload)

            def wait(self, timeout=None):
                return 0

        with mock.patch.object(tools.subprocess, "Popen", _FakePopen):
            return tools._run_shell("echo ignored", str(self.workspace))

    def test_shell_output_gbk_is_decoded(self):
        code, body, timed_out = self._run_shell_with_payload("命令输出：测试通过\n".encode("gbk"))
        self.assertEqual(code, 0)
        self.assertFalse(timed_out)
        self.assertIn("命令输出：测试通过", body)
        self.assertNotIn("\ufffd", body)

    def test_shell_output_utf8_is_decoded(self):
        code, body, _ = self._run_shell_with_payload("命令输出：UTF-8 正常\n".encode("utf-8"))
        self.assertEqual(code, 0)
        self.assertIn("命令输出：UTF-8 正常", body)

    def test_edit_still_rejects_non_utf8(self):
        raw = "旧内容：中文\r\n".encode("gbk")
        path = self._write_gbk("gbk.txt", "旧内容：中文\r\n")
        out = tools.run("edit_file", {"path": "gbk.txt", "old": "旧内容：中文",
                                 "new": "新内容"}, "write", str(self.workspace))
        self.assertFalse(out["ok"], out)
        self.assertIn("UTF-8", out["error"])
        self.assertEqual(path.read_bytes(), raw, "edit 拒绝后原文件字节必须不变")


# ---------------------------------------------------------------------------
# 24. [web] timeout_<引擎> 接线
# ---------------------------------------------------------------------------
class WebEngineTimeoutConfigTest(unittest.TestCase):
    def setUp(self):
        self._saved = dict(WEB)
        self.addCleanup(self._restore)

    def _restore(self):
        WEB.clear()
        WEB.update(self._saved)

    def test_web_cfg_passes_engine_timeouts(self):
        cfg = panelsess.web_cfg({"web": {"timeout": "15", "timeout_searxng": "8",
                                         "timeout_arxiv": "5"}})
        self.assertEqual(cfg["timeout"], 15)
        self.assertEqual(cfg["timeout_searxng"], 8)
        self.assertEqual(cfg["timeout_arxiv"], 5)
        for engine in panelsess.WEB_ENGINE_TIMEOUTS:
            self.assertIn(f"timeout_{engine}", cfg)

    def test_unset_engine_timeout_falls_back(self):
        cfg = panelsess.web_cfg({})
        for engine in panelsess.WEB_ENGINE_TIMEOUTS:
            self.assertEqual(cfg[f"timeout_{engine}"], "", engine)

    def test_engine_timeout_is_clamped(self):
        cfg = panelsess.web_cfg({"web": {"timeout_wiki": "999", "timeout_hn": "1"}})
        self.assertEqual(cfg["timeout_wiki"], 120)
        self.assertEqual(cfg["timeout_hn"], 2)
        # 配置里写了非数字：按没配处理，回落到全局 timeout
        self.assertEqual(panelsess.web_cfg({"web": {"timeout_hn": "abc"}})["timeout_hn"], "")

    def test_set_web_config_accepts_and_providers_use_it(self):
        WEB["timeout"] = 15
        webconf.set_web_config(panelsess.web_cfg(
            {"web": {"timeout": "15", "timeout_searxng": "8"}}))
        self.assertEqual(providers.engine_timeout("searxng"), 8)
        self.assertEqual(providers.engine_timeout("wiki"), 15)
        webconf.set_web_config({"unknown_key": 1})
        self.assertNotIn("unknown_key", WEB, "set_web_config 不该放行未登记的键")


class _FakeHandler:
    def __init__(self):
        self.status = None
        self.payload = None

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status

    def _error(self, message, status=400):
        self.payload = {"error": message}
        self.status = status


class _WebConfigApp:
    def __init__(self, values=None):
        self.values = values if values is not None else {"web": {}}
        self.updates = None
        self.pushed = None
        self.local_tools = types.SimpleNamespace(
            set_web_config=self._set_web_config,
            clear_search_cache=lambda: None,
        )

    def _set_web_config(self, cfg):
        self.pushed = cfg

    def parse_conf(self):
        return self.values

    def web_cfg(self, values):
        return panelsess.web_cfg(values)

    def update_conf(self, updates):
        self.updates = updates
        for key, val in updates.get("web", {}).items():
            self.values.setdefault("web", {})[key] = val

    as_bool = staticmethod(app.as_bool)


class WebConfigRouteTimeoutTest(unittest.TestCase):
    def test_route_accepts_per_engine_timeouts(self):
        fake = _WebConfigApp()
        handler = _FakeHandler()
        post_routes.post_10_web_config(
            handler, "/api/web/config", {"timeout_searxng": 8, "timeout_wiki": 5}, fake)
        self.assertEqual(handler.status, 200, handler.payload)
        self.assertEqual(fake.updates["web"],
                         {"timeout_searxng": "8", "timeout_wiki": "5"})
        self.assertEqual(handler.payload["timeout_searxng"], 8)
        self.assertEqual(handler.payload["timeout_wiki"], 5)
        self.assertEqual(fake.pushed["timeout_searxng"], 8, "改完要就地推给 WEB")

    def test_empty_value_clears_override(self):
        fake = _WebConfigApp({"web": {"timeout_searxng": "8"}})
        handler = _FakeHandler()
        post_routes.post_10_web_config(
            handler, "/api/web/config", {"timeout_searxng": ""}, fake)
        self.assertEqual(handler.status, 200, handler.payload)
        self.assertEqual(fake.updates["web"], {"timeout_searxng": ""})
        self.assertEqual(handler.payload["timeout_searxng"], "")
        self.assertEqual(fake.pushed["timeout_searxng"], "")


# ---------------------------------------------------------------------------
# 25. 搜索引擎失败原因
# ---------------------------------------------------------------------------
class SearchLastErrorWiringTest(unittest.TestCase):
    def setUp(self):
        self._saved_web = dict(WEB)
        self._saved_state = dict(search._ENGINE_STATE)
        self.addCleanup(self._restore)
        search.clear_search_cache()
        self.addCleanup(search.clear_search_cache)
        WEB.update({
            "enabled": True, "engine": "bing", "fallback": "none",
            "scan_pages": 1, "max_results": 3, "fetch_pages": 0,
            "fetch_chars": 400, "jina": False, "site_api": False,
            "search_budget": 5, "searxng": "", "custom_api": "",
        })

    def _restore(self):
        WEB.clear()
        WEB.update(self._saved_web)
        search._ENGINE_STATE.clear()
        search._ENGINE_STATE.update(self._saved_state)

    def test_failure_reason_reaches_engine_status(self):
        with mock.patch.object(search, "_fetch_pool",
                               side_effect=RuntimeError("anti-bot 403")):
            with self.assertRaises(ValueError) as ctx:
                search.web_search("alpha beta")
        self.assertIn("anti-bot 403", str(ctx.exception))
        status = search.engine_status()["bing"]
        self.assertIn("anti-bot 403", status.get("lastError", ""),
                      "控制台必须能看到引擎失败原因")

    def test_responded_without_rows_also_records_reason(self):
        with mock.patch.object(search, "_fetch_pool", return_value=([], "")):
            text = search.web_search("alpha beta")
        self.assertIn("没有足够相关", text)
        status = search.engine_status()["bing"]
        self.assertEqual(status.get("lastError"), "有响应但没有结果")


if __name__ == "__main__":
    unittest.main()
