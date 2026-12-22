# -*- coding: utf-8 -*-
"""精调候选会话：启动临时 llama-server、预热、三类探针与结果归一。"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from config import CONF
from core import tuner_cache
from core.engram import budget as engram_budget
from core.llama_bin import server_info
from core.panelhwinfo import gpu_info
from core.panelpaths import CREATE_NO_WINDOW, IS_WIN, ROOT
from core.proc_panel import http_json
from core.proc_server import health
from core.recommend import gpu_share, layer_count

from core.tuner_conf import (
    _free_port,
    _stop_process,
    _write_candidate_argv,
    spill_detected,
    write_candidate_conf,
)
from core.tuner_metrics import (
    _LONG_BASE,
    _f,
    _long_prompt,
    metrics_from_probes,
    parse_completion,
)
from core.tuner_search import normalized_params
from core.tuner_types import PROBES_VERSION, TuneError, WARMUP_REQUESTS

class _ProbeSession:
    """持有本次精调的 exe、硬件参数与当前候选进程。"""

    def __init__(self, role: str, values: dict, info: dict, meta: dict, hw: dict,
                 specs: list[dict], *, cancel_event: threading.Event,
                 deadline: float, log_fn):
        self.role = role
        self.values = values
        self.info = info
        self.meta = meta
        self.hw = hw
        self.specs = specs
        self.cancel_event = cancel_event
        self.deadline = deadline
        self.log = log_fn
        # 层数缺失时与推荐页共用 recommend.layer_count 的回退值，不能再另猜 99 层。
        self.layers = layer_count(meta)
        self.experts = int(meta.get("experts") or 0)
        self.ngl = int(info.get("ngl") or self.layers)
        self._lock = threading.Lock()
        self._proc = None
        self._log_path: Path | None = None
        self._tmp: Path | None = None
        self._current_spill: dict = {}
        self.build = ""

    # ---- 环境 ----
    def exe_path(self) -> str:
        info = server_info(self.values)
        path = str(info.get("path") or "")
        if not path or not info.get("executable"):
            raise TuneError("找不到可用的 llama-server：" + str(info.get("error") or ""))
        return path

    def _weight_gpu_mb(self, params: dict) -> float:
        p = normalized_params(params)
        nmoe = self.layers if p["cpu_moe"] else p["n_cpu_moe"]
        weights_mb = float(engram_budget(self.info)["weights_mb"])
        return weights_mb * gpu_share(self.ngl, self.layers, nmoe=nmoe,
                                      experts=self.experts)

    # ---- 进程 ----
    def kill_current(self) -> None:
        with self._lock:
            proc = self._proc
        _stop_process(proc)

    def _check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise TuneError("已取消")
        if time.time() > self.deadline:
            raise TuneError("时间预算用完")

    def _start(self, params: dict) -> tuple[int, Path]:
        self._check_cancel()
        port = _free_port(self.values)
        tmp = Path(tempfile.mkdtemp(prefix="tlh-tune-"))
        conf = tmp / "candidate.ini"
        write_candidate_conf(conf, CONF, self.role, params)
        try:
            argv = _write_candidate_argv(self.role, conf, port)
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        exe = self.exe_path()
        log_path = tmp / "server.log"
        env = tuner_cache.env_without_llama_args()
        try:
            before = gpu_info(force=True) or {}
            free_before = max(0.0, _f(before.get("total_mb")) - _f(before.get("used_mb")))
        except Exception:  # noqa: BLE001
            free_before = 0.0
        logf = open(log_path, "wb")
        kwargs = {"cwd": str(ROOT), "stdout": logf, "stderr": subprocess.STDOUT, "env": env}
        if IS_WIN:
            kwargs["creationflags"] = CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen([exe, *argv], **kwargs)
        except OSError as exc:
            logf.close()
            shutil.rmtree(tmp, ignore_errors=True)
            raise TuneError(f"启动候选 llama-server 失败：{exc}") from exc
        finally:
            try:
                logf.close()
            except OSError:
                pass
        with self._lock:
            self._proc = proc
            self._tmp = tmp
            self._log_path = log_path
        self.log(f"候选进程 PID {proc.pid} 端口 {port} 启动中…")
        self._wait_ready(proc, port, timeout=360)
        try:
            props = http_json(f"http://127.0.0.1:{port}/props", 3.0) or {}
        except Exception:  # noqa: BLE001
            props = {}
        build = str(props.get("build_info") or "")
        self.build = build
        spill = spill_detected(self._read_log(), free_before, self._weight_gpu_mb(params))
        self._current_spill = spill
        if spill.get("overflow"):
            raise TuneError("检测到显存溢出：" + str(spill.get("reason") or ""))
        return port, build

    def _read_log(self) -> str:
        path = self._log_path
        if not path:
            return ""
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _wait_ready(self, proc, port: int, timeout: float = 360.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if self.cancel_event.is_set():
                raise TuneError("已取消")
            if time.time() > self.deadline:
                raise TuneError("时间预算用完")
            if proc.poll() is not None:
                tail = self._read_log()[-1200:]
                raise TuneError(f"候选进程提前退出（code {proc.returncode}）：{tail}")
            if health(port):
                return
            time.sleep(0.5)
        raise TuneError("等待候选 llama-server 就绪超时")

    def _stop(self) -> None:
        with self._lock:
            proc, tmp = self._proc, self._tmp
            self._proc, self._tmp, self._log_path = None, None, None
        _stop_process(proc)
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    def _completion(self, port: int, prompt: str, n_predict: int, timeout: float) -> dict:
        started = time.time()
        data = http_json(f"http://127.0.0.1:{port}/completion", timeout=timeout, payload={
            "prompt": prompt, "n_predict": int(n_predict), "temperature": 0.0,
            "top_k": 1, "cache_prompt": False, "stream": False, "ignore_eos": True,
        })
        return parse_completion(data, time.time() - started)

    def _warmup(self, port: int) -> None:
        for _ in range(WARMUP_REQUESTS):
            self._check_cancel()
            self._completion(port, "Hello", 8, 120)

    def _tokenize_len(self, port: int, text: str) -> int:
        """用 llama-server 的 ``/tokenize`` 取真实 token 数；不支持时返回 0 走回退。"""
        try:
            data = http_json(f"http://127.0.0.1:{port}/tokenize", timeout=30.0,
                             payload={"content": text})
            tokens = data.get("tokens") if isinstance(data, dict) else None
            return len(tokens) if isinstance(tokens, list) else 0
        except Exception:  # noqa: BLE001
            return 0

    def _calibrated_long_prompt(self, port: int, spec: dict) -> str:
        """把长上下文 prompt 的实际 token 数校准到目标（ctx 的 55% 附近）。"""
        prompt = spec.get("prompt") or ""
        target = int(spec.get("target_tokens") or 0)
        if target <= 0:
            return prompt
        sample = _LONG_BASE * 3
        sample_n = self._tokenize_len(port, sample)
        if sample_n <= 0:
            return prompt
        chars_per_token = len(sample) / float(sample_n)
        prompt = _long_prompt(target, chars_per_token)
        for _ in range(2):
            n = self._tokenize_len(port, prompt)
            if n <= 0:
                break
            if 0.92 * target <= n <= 1.12 * target:
                break
            chars_per_token *= target / float(n)
            prompt = _long_prompt(target, chars_per_token)
        return prompt

    def measure(self, params: dict) -> dict:
        """一次候选会话：启动 → 2 次预热 → 丢弃首个正式结果 → 三类 probe → 停止。"""
        try:
            port, build = self._start(params)
        except Exception as exc:  # noqa: BLE001
            self._stop()
            return {"ok": False, "error": str(exc), "params": params}
        try:
            self._warmup(port)
            # 冷启动那次正式结果一律丢弃
            self._check_cancel()
            self._completion(port, self.specs[0]["prompt"], 16, float(self.specs[0]["timeout"]))
            probes = {}
            for spec in self.specs:
                self._check_cancel()
                prompt = spec["prompt"]
                if spec.get("target_tokens"):
                    prompt = self._calibrated_long_prompt(port, spec)
                result = self._completion(port, prompt, spec["n_predict"],
                                          float(spec["timeout"]))
                if not result.get("ok"):
                    result["error"] = result.get("error") or "probe 失败"
                    raise TuneError(f"{spec['name']} probe 失败：{result.get('error') or ''}")
                probes[spec["name"]] = result
            return {"ok": True, "params": normalized_params(params), "build": build,
                    "probes": probes, "metrics": metrics_from_probes(probes),
                    "spill": self._current_spill, "probe_version": PROBES_VERSION}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "params": normalized_params(params)}
        finally:
            self._stop()
