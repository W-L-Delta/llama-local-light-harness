# -*- coding: utf-8 -*-
"""2026-12-23 后端审计修复回归（续）：持久化/原子写/取消传播/层数与池忙守卫（BE-05 ~ BE-09）。

前半（BE-01 ~ BE-04）在 `test_audit_backend_2026_12_23.py`；这里单独成文件以保持单文件
< 600 行（`tests/test_module_sizes.py` 的模块化守卫）。同样只用临时目录 + 假件。
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from _audit_backend_helpers import AuditStoreCase, seed_store  # noqa: E402
from agent import sessions  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402
from agent.executor import ExecutionCancelled, Executor  # noqa: E402
from agent.view import SessionView  # noqa: E402
from api import post_pool  # noqa: E402
import config  # noqa: E402
import tools  # noqa: E402
from core import atomicfile, panelsess, recommend, tuner, tuner_conf, tuner_runner  # noqa: E402
from core.engram import budget as engram_budget  # noqa: E402

OLD_ROUND = [
    {"role": "user", "content": "旧问"},
    {"role": "assistant", "content": "旧答"},
]


class StoreRobustnessTest(AuditStoreCase):
    """BE-05：损坏消息文件备份 + 写路径拒绝覆盖；瞬时读失败重试不丢历史。"""

    def test_corrupt_message_file_is_backed_up_and_overwrite_refused(self):
        seed_store(OLD_ROUND)
        path = panelsess.MSG_DIR / "c1.json"
        corrupt = path.read_bytes()[:-7]      # 尾部截断：JSON 不再合法
        path.write_bytes(corrupt)

        data = panelsess.load_sessions()
        self.assertEqual(data["workspaces"][0]["convs"][0]["messages"], [],
                         "纯读遇到损坏仍按空会话展示，不抛 500")
        backups = list(panelsess.MSG_DIR.glob("c1.corrupt-*.json"))
        self.assertEqual(len(backups), 1, "损坏文件必须先留档")
        self.assertEqual(backups[0].read_bytes(), corrupt)

        with self.assertRaises(sessions.SessionWriteError) as ctx:
            sessions.append("c1", {"role": "user", "content": "新消息"})
        self.assertIn("损坏", str(ctx.exception))
        self.assertEqual(path.read_bytes(), corrupt, "拒绝覆盖：原损坏文件不能被新消息替换")

        # 再读一次不会重复备份同一份坏内容
        panelsess.load_sessions()
        self.assertEqual(len(list(panelsess.MSG_DIR.glob("c1.corrupt-*.json"))), 1)

        # 浏览器整包 save_sessions 同样必须拒绝，而不是把空历史+新消息写进去
        index = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        payload = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": "c1",
            "baseUpdatedAt": index["updatedAt"], "updatedAt": int(time.time() * 1000),
            "workspaces": [{
                "id": "w1", "name": "测试", "folder": "D:/ws", "includeListing": False,
                "convs": [{"id": "c1", "title": "新会话", "perm": "read", "model": "qwen",
                           "messages": [{"role": "user", "content": "覆盖"}]}],
            }],
        }
        with self.assertRaises(panelsess.SessionCorrupt):
            panelsess.save_sessions(payload)
        self.assertEqual(path.read_bytes(), corrupt)

    def test_transient_read_failure_retries_then_succeeds(self):
        seed_store(OLD_ROUND)
        target = panelsess.MSG_DIR / "c1.json"
        real = Path.read_text
        calls = {"n": 0}

        def flaky(path_self, *a, **k):
            if Path(path_self) == target:
                calls["n"] += 1
                if calls["n"] < 3:
                    raise PermissionError(13, "file in use")
            return real(path_self, *a, **k)

        with mock.patch.object(Path, "read_text", flaky):
            msgs = sessions.load_messages("c1")
        self.assertEqual([m["content"] for m in msgs], ["旧问", "旧答"],
                         "瞬时 PermissionError 不能当空会话")
        self.assertEqual(calls["n"], 3, "应重试到成功")

    def test_persistent_read_failure_raises_not_empty(self):
        seed_store(OLD_ROUND)
        target = panelsess.MSG_DIR / "c1.json"
        real = Path.read_text

        def locked(path_self, *a, **k):
            if Path(path_self) == target:
                raise PermissionError(13, "locked")
            return real(path_self, *a, **k)

        with mock.patch.object(Path, "read_text", locked):
            with self.assertRaises(OSError):
                sessions.load_messages("c1")
        # 原文件仍完整（读失败不等于空会话，更不会被覆盖）
        self.assertEqual(
            [m["content"] for m in json.loads(target.read_text(encoding="utf-8"))["messages"]],
            ["旧问", "旧答"])


class AtomicReplaceRetryTest(unittest.TestCase):
    """BE-06：config / modellook 的 os.replace 瞬时失败重试。"""

    def _flaky_replace(self, calls, fail_times=2):
        real = os.replace

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] <= fail_times:
                raise PermissionError(13, "file in use")
            return real(src, dst)

        return flaky

    def test_config_update_retries_transient_replace_failure(self):
        tmp = Path(tempfile.mkdtemp(prefix="audit-conf-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        conf = tmp / "llama.conf.ini"
        conf.write_text("[gpu]\nalias = old\n", encoding="utf-8")
        calls = {"n": 0}
        with mock.patch.object(config, "CONF", conf), \
                mock.patch.object(atomicfile.os, "replace",
                                  self._flaky_replace(calls)):
            config.update_conf({"gpu": {"alias": "new"}})
        self.assertEqual(calls["n"], 3, "前两次 WinError 5 要重试")
        self.assertIn("alias = new", conf.read_text(encoding="utf-8"))
        self.assertEqual(list(tmp.glob("*.tmp")), [])

    def test_modellook_write_retries_transient_replace_failure(self):
        tmp = Path(tempfile.mkdtemp(prefix="audit-look-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        look = tmp / "model-themes.json"
        calls = {"n": 0}
        from core import modellook

        with mock.patch.object(modellook, "LOOK_FILE", look), \
                mock.patch.object(atomicfile.os, "replace",
                                  self._flaky_replace(calls)):
            data = modellook.save_color("base", theme="#112233")
        self.assertEqual(calls["n"], 3)
        self.assertEqual(data["base"]["theme"], "#112233")
        self.assertEqual(json.loads(look.read_text(encoding="utf-8"))["base"]["theme"],
                         "#112233")
        self.assertEqual(list(tmp.glob("*.tmp")), [])


class CancelPropagationTest(unittest.TestCase):
    """BE-07：审批后/执行后检查取消；run_command/run_python 子进程可被终止。"""

    def _view(self, ws):
        return SessionView(
            conv="c1", perm="full", effective_perm="full", workspace=str(ws), workspace_note="",
            role="base", alias="qwen", max_tokens=1024,
            tool_names=("read_file", "write_file", "run_command", "run_python"),
            all_tools=("read_file", "write_file", "run_command", "run_python"),
            tool_levels={"read_file": "read", "write_file": "write",
                         "run_command": "full", "run_python": "full"},
        )

    def test_executor_discards_result_when_cancelled_during_execution(self):
        ws = tempfile.mkdtemp(prefix="audit-exec-")
        self.addCleanup(shutil.rmtree, ws, ignore_errors=True)
        signal = CancelSignal()

        def runner(_payload):
            signal.abort("操作者停止")
            return {"ok": True, "output": "迟到结果"}

        ex = Executor(self._view(ws), headless=False, runner=runner)
        with self.assertRaises(ExecutionCancelled):
            ex.run("read_file", {}, signal=signal)
        self.assertEqual(ex.calls, 1, "工具确实执行过，但结果必须作废")

    def test_resume_after_approval_does_not_execute_when_cancelled(self):
        ws = tempfile.mkdtemp(prefix="audit-approval-")
        self.addCleanup(shutil.rmtree, ws, ignore_errors=True)
        signal = CancelSignal()
        called = []

        def requester(*_a, **_k):
            return {"ticket": "t1", "expires_at": int(time.time()) + 60}

        def waiter(_ticket, should_stop=None):
            signal.abort("操作者停止")        # 点“允许”的同一瞬间又点了停止
            return "allow"

        ex = Executor(self._view(ws), headless=False, allow_write=True, interactive=True,
                      precheck=lambda *a, **k: {"needs_confirm": True, "reason": "写文件"},
                      requester=requester, waiter=waiter,
                      runner=lambda p: called.append(p) or {"ok": True, "output": "写了"})
        pending = ex.run("write_file", {"path": "a.txt", "content": "x"}, signal=signal)
        self.assertTrue(pending.pending)
        with self.assertRaises(ExecutionCancelled):
            ex.resume(pending.pending, signal=signal)
        self.assertEqual(called, [], "审批 allow 后已取消：不能再启动工具")

    def test_run_python_process_is_killed_on_cancel(self):
        ws = tempfile.mkdtemp(prefix="audit-cancel-")
        self.addCleanup(shutil.rmtree, ws, ignore_errors=True)
        flag = {"stop": False}
        threading.Thread(target=lambda: (time.sleep(0.15), flag.__setitem__("stop", True)),
                         daemon=True).start()
        t0 = time.monotonic()
        rc, _body, timed_out = tools._run_python(
            "import time\ntime.sleep(5)\nprint('done')", ws,
            should_stop=lambda: flag["stop"])
        elapsed = time.monotonic() - t0
        self.assertFalse(timed_out, "取消不是超时")
        self.assertLess(elapsed, 3.0, f"取消后应很快返回，实际 {elapsed:.2f}s")
        self.assertNotEqual(rc, 0, "被取消的进程不应正常退出")

    def test_run_command_process_is_killed_on_cancel(self):
        ws = tempfile.mkdtemp(prefix="audit-cancel-sh-")
        self.addCleanup(shutil.rmtree, ws, ignore_errors=True)
        flag = {"stop": False}
        threading.Thread(target=lambda: (time.sleep(0.15), flag.__setitem__("stop", True)),
                         daemon=True).start()
        cmd = "Start-Sleep -Seconds 5" if tools.IS_WIN else "exec sleep 5"
        t0 = time.monotonic()
        _code, _body, timed_out = tools._run_shell(
            cmd, ws, should_stop=lambda: flag["stop"])
        elapsed = time.monotonic() - t0
        self.assertFalse(timed_out, "取消不是超时")
        self.assertLess(elapsed, 4.0, f"取消后应很快返回，实际 {elapsed:.2f}s")


class LayerFallbackTest(unittest.TestCase):
    """BE-08：精调路径层数回退与推荐路径统一为 recommend.layer_count(meta)=32。"""

    def test_probe_session_uses_shared_fallback(self):
        s = tuner._ProbeSession(
            "base", {}, {}, {}, {}, [],
            cancel_event=threading.Event(), deadline=time.time() + 10,
            log_fn=lambda _m: None)
        self.assertEqual(s.layers, recommend.layer_count({}))
        self.assertEqual(s.layers, 32)
        self.assertEqual(s.ngl, 32)

    def test_gate_context_uses_shared_fallback(self):
        meta = {}
        info = {"ctx": 8192, "ngl": 30, "ctk": "q8_0", "ctv": "q8_0", "path": "",
                "size": 10 * 1024 ** 3, "batch_size": "", "vision_ok": False,
                "cpu_moe": True, "n_cpu_moe": 0}
        hw = {"vram_total_mb": 8000, "vram_used_mb": 0, "vram_free_mb": 8000,
              "ram_total_gb": 0, "ram_used_gb": 0}
        with mock.patch.object(tuner_conf, "card_settings", return_value={"vision": False}):
            gate = tuner._gate_context({"gpu": {}}, "base", info, meta, hw, 3.0)
        self.assertEqual(gate["layers"], 32)
        splits = engram_budget(info)
        p = {"cpu_moe": True, "n_cpu_moe": 0, "moe_cache_mib": 0,
             "moe_cache_cpu_share": "", "ubatch_size": "512"}
        expected = recommend.need_mb(
            float(splits["weights_mb"]),
            recommend.kv_cache_mb(meta, 8192, "q8_0", "q8_0", ubatch_size=512),
            30, recommend.layer_count(meta), nmoe=32, experts=0,
            buffer_mb=recommend.compute_buffer_mb(8192), mmproj_mb=0.0,
            extra_gpu_mb=float(splits["gpu_mb"]), draft_mb=0.0, moe_cache_mib=0)
        self.assertAlmostEqual(gate["need"](p), expected, places=3,
                               msg="闸门 need() 与推荐页按同一层数口径")

    def test_runner_passes_shared_fallback_to_search(self):
        captured = {}

        def fake_search(_base, **kwargs):
            captured.update(kwargs)
            return {"ok": False, "error": "stop-after-capture"}

        opts = {"minutes": 1, "max_candidates": 1, "duel_rounds": 1,
                "threshold_pct": 4.0, "ram_reserve_gb": 3.0, "stop_service": False}
        runner = tuner_runner.Tuner()
        gate = {"avail": 0, "base": {}, "headroom_mb": 0, "ubatch_max": 2048,
                "fits": lambda *a, **k: (True, "")}
        with mock.patch.object(tuner_runner, "parse_conf", return_value={}), \
                mock.patch.object(tuner_runner, "build_models",
                                  return_value={"base": {"path": "m.gguf", "exists": True}}), \
                mock.patch.object(tuner_runner, "gguf_meta", return_value={}), \
                mock.patch.object(tuner_runner, "hardware_snapshot", return_value={}), \
                mock.patch.object(tuner_runner, "server_info", return_value={"path": ""}), \
                mock.patch.object(tuner_runner, "_gate_context", return_value=gate), \
                mock.patch.object(tuner_runner, "probe_specs",
                                  return_value=[{"name": "short", "prompt": "p",
                                                 "n_predict": 1, "timeout": 1}]), \
                mock.patch.object(tuner_runner, "run_search", fake_search), \
                mock.patch.object(tuner_runner, "panel_log", lambda *a, **k: None):
            runner._run("base", opts)
        self.assertEqual(captured.get("layers"), 32,
                         "meta 缺 layers 时搜索候选也必须按 32 层，不能按 99")


class _PoolHandler:
    def __init__(self):
        self.out = None

    def _json(self, payload, status=200):
        self.out = (payload, status)
        return self.out

    def _error(self, message, status=400):
        self.out = ({"error": message}, status)
        return self.out


class PoolBusyGuardTest(unittest.TestCase):
    """BE-09：精调/JOB 忙时池路由 409，且不写配置、不停实例、不启动任务。"""

    def _app(self, *, tune=False, job=False):
        app = mock.Mock()
        app.TUNER = mock.Mock()
        app.TUNER.snapshot.return_value = {"running": tune}
        app.JOB = mock.Mock()
        app.JOB.snapshot.return_value = {"running": job}
        app.JOB.start.return_value = True
        return app

    def test_pool_config_refuses_when_tuning_or_job_running(self):
        for tune, job in ((True, False), (False, True)):
            with self.subTest(tune=tune, job=job):
                app = self._app(tune=tune, job=job)
                h = _PoolHandler()
                post_pool.post_5_pool(h, "/api/pool", {"enabled": "true"}, app)
                self.assertEqual(h.out[1], 409, h.out)
                app.parse_conf.assert_not_called()
                app.update_conf.assert_not_called()
                app.backup_conf.assert_not_called()
                app.JOB.start.assert_not_called()

    def test_pool_instance_refuses_while_tuning(self):
        app = self._app(tune=True)
        app.pool_instance_cmd.return_value = ["start-llama.ps1"]
        h = _PoolHandler()
        post_pool.post_6_pool_instance(h, "/api/pool/instance",
                                       {"role": "base", "action": "start"}, app)
        self.assertEqual(h.out[1], 409, h.out)
        self.assertIn("精调", h.out[0]["error"])
        app.pool_instance_cmd.assert_not_called()
        app.JOB.start.assert_not_called()

    def test_tune_busy_helper_ignores_unconfigured_mock_app(self):
        from api.post_sys import _tune_busy

        self.assertFalse(_tune_busy(mock.Mock()),
                         "mock.Mock() 的自动属性不能被误判为精调进行中")


if __name__ == "__main__":
    unittest.main()
