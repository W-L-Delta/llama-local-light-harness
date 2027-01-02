# -*- coding: utf-8 -*-
"""精调引擎：Tuner 会话状态机、参数还原与写回载荷构建。"""
from __future__ import annotations

import subprocess
import tempfile
import threading
import time

from config import parse_conf
from core import lora_budget, resource_runtime, tuner_cache
from core.llama_bin import server_info
from core.panelhwinfo import decode_bytes
from core.panelpaths import CREATE_NO_WINDOW, IS_WIN, ROOT, log as panel_log
from core.proc_pool import pool_cfg, pool_instance_cmd, port_in_use, stop_pool_instance
from core.proc_server import control_cmd, health, keepalive_state, server_port, set_keepalive
from core.recommend import layer_count
from core.tuning import apply_recommend, hardware_snapshot
from models import as_int, build_models, card_settings, gguf_meta

from core.tuner_conf import (
    _gate_context,
    _help_flags,
    _search_flags_in_extra,
    base_params_from_info,
)
from core.tuner_metrics import probe_specs
from core.tuner_search import normalized_params, run_search
from core.tuner_session import _ProbeSession
from core.tuner_types import (
    DEFAULT_DUEL_ROUNDS,
    DEFAULT_MAX_CANDIDATES,
    DEFAULT_MINUTES,
    DEFAULT_THRESHOLD_PCT,
    PROBES_VERSION,
    TuneBusy,
    TuneError,
)

# ---------------------------------------------------------------------------
#  精调会话（线程 + 状态）
# ---------------------------------------------------------------------------

class Tuner:
    def __init__(self):
        # 2026-12-24 审计 P0-1：cancel() 曾在持有非可重入 Lock 时调用 snapshot() 自死锁。
        # 改用 RLock 兜住同线程重入；cancel() 也已把 snapshot() 移到锁外，不再依赖重入。
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._session: _ProbeSession | None = None
        self._state = {
            "running": False, "role": "", "phase": "idle", "used": 0,
            "max_candidates": DEFAULT_MAX_CANDIDATES, "log": [], "result": None,
            "error": "", "started": 0, "finished": 0, "cancelling": False,
            "phase_finished": False,
        }

    def snapshot(self) -> dict:
        with self._lock:
            state = dict(self._state)
            state["log"] = list(state.get("log") or [])
            state["result"] = _copy_simple(state.get("result"))
            return state

    def _log(self, msg: str) -> None:
        line = time.strftime("%H:%M:%S ") + str(msg)
        with self._lock:
            lines = list(self._state.get("log") or [])
            lines.append(line)
            self._state["log"] = lines[-200:]
            panel_log("tune: " + str(msg))

    def _set(self, **kwargs) -> None:
        with self._lock:
            self._state.update(kwargs)

    def start(self, role: str, options: dict | None = None) -> dict:
        from core.jobrunner import JOB
        from models import all_roles as _all_roles
        options = options or {}
        role = str(role or "").strip().lower()
        # 先在锁内占住唯一槽位：parse_conf / build_models / _search_flags_in_extra 可能要读
        # GGUF 元数据、耗时几百毫秒。若把 running 置位留到这些工作之后，两个并发 start
        # 会同时通过检查并各自启动一个精调线程（审计 2026-12-19 #2）。
        with self._lock:
            if self._state.get("running"):
                raise TuneBusy("已有精调在进行中")
            previous_state = self._state
            previous_cancel = self._cancel
            previous_thread = self._thread
            reserved_state = {
                "running": True, "role": role, "phase": "准备", "used": 0,
                "max_candidates": DEFAULT_MAX_CANDIDATES, "log": [], "result": None,
                "error": "", "started": time.time(), "finished": 0,
                "cancelling": False, "phase_finished": False,
            }
            reserved_cancel = threading.Event()
            self._state = reserved_state
            self._cancel = reserved_cancel
        try:
            if JOB.snapshot().get("running"):
                raise TuneBusy("后台有启动/重启任务在进行，稍后再精调")
            values = parse_conf()
            if role not in _all_roles(values):
                raise TuneError("未知模型：" + role)
            info = build_models(values).get(role) or {}
            if not info.get("exists"):
                raise TuneError("这张模型卡没有可用的模型文件")
            flags = _search_flags_in_extra(values, role)
            if flags:
                raise TuneError("额外启动参数里手写了 %s；它们会覆盖模型卡字段，请先从 "
                                "extra_args（或 [extra] args）删掉再精调" % " / ".join(flags))
            try:
                lora_budget.role_budget(values, role)
            except lora_budget.LoraBudgetError as exc:
                raise TuneError("LoRA 配置无法计入精调预算，已拒绝精调：" + str(exc)) from exc
            try:
                minutes = max(0.5, min(120.0, float(options.get("minutes", DEFAULT_MINUTES))))
            except (TypeError, ValueError):
                minutes = DEFAULT_MINUTES
            try:
                max_candidates = max(1, min(40, int(options.get("max_candidates",
                                                                   DEFAULT_MAX_CANDIDATES))))
            except (TypeError, ValueError):
                max_candidates = DEFAULT_MAX_CANDIDATES
            try:
                duel_rounds = max(1, min(5, int(options.get("duel_rounds",
                                                              DEFAULT_DUEL_ROUNDS))))
            except (TypeError, ValueError):
                duel_rounds = DEFAULT_DUEL_ROUNDS
            try:
                threshold = max(0.0, min(50.0, float(options.get(
                    "threshold_pct", DEFAULT_THRESHOLD_PCT))))
            except (TypeError, ValueError):
                threshold = DEFAULT_THRESHOLD_PCT
            try:
                reserve = max(0.0, min(256.0, float(options.get("ram_reserve_gb", 3.0))))
            except (TypeError, ValueError):
                reserve = 3.0
            opts = {"minutes": minutes, "max_candidates": max_candidates,
                    "duel_rounds": duel_rounds, "threshold_pct": threshold,
                    "ram_reserve_gb": reserve,
                    "stop_service": bool(options.get("stop_service", True))}
            with self._lock:
                # 校验期间只可能是 cancel() 修改过 cancelling；占位状态仍是同一个对象。
                reserved_state["max_candidates"] = max_candidates
                thread = threading.Thread(target=self._run, args=(role, opts),
                                          name="tlh-tuner", daemon=True)
                self._thread = thread
                thread.start()
        except BaseException:
            with self._lock:
                # 只回滚自己占的槽位；异常路径不能把别人后来设置的状态覆盖掉。
                if self._state is reserved_state:
                    self._state = previous_state
                    self._cancel = previous_cancel
                    self._thread = previous_thread
            raise
        return self.snapshot()

    def cancel(self) -> dict:
        # 2026-12-24 审计 P0-1：不能在持锁（with self._lock）时调用 snapshot()，它会再次
        # 获取同一把锁；旧的非可重入 Lock 会让无任务 cancel 永久自死锁并占死并发槽。
        with self._lock:
            if self._state.get("running"):
                self._cancel.set()
                self._state["cancelling"] = True
                session = self._session
            else:
                session = None
        if session is not None:
            try:
                session.kill_current()
            except Exception:  # noqa: BLE001
                pass
        return self.snapshot()

    def _run(self, role: str, opts: dict) -> None:
        values = parse_conf()
        info = build_models(values).get(role) or {}
        hw = {}
        keepalive = None
        stopped: list[tuple[str, str]] = []
        tuning_lease = None
        lora = None
        try:
            meta = gguf_meta(str(info.get("path") or ""))
            hw = hardware_snapshot(exclude_role=role)
            lora = lora_budget.role_budget(values, role)
            self._log(lora_budget.lora_note(lora) or "未启用 LoRA")
            layers = layer_count(meta)
            experts = int(meta.get("experts") or 0)
            is_moe = experts > 1
            self._log(f"开始精调 {role}：{info.get('label') or role}")
            exe = server_info(values).get("path") or ""
            flags = _help_flags(exe) if exe else set()
            cache_supported = "--moe-cache-mib" in flags
            share_supported = "--moe-cache-cpu-share" in flags
            if is_moe and not cache_supported:
                self._log("当前 llama-server 构建不支持 --moe-cache-mib，跳过 MoE 缓存搜索")
            gate = _gate_context(values, role, info, meta, hw, opts["ram_reserve_gb"],
                                 lora=lora)
            self._log(f"可用显存 {gate['avail']} MiB；MoE={is_moe}；"
                      f"cache 搜索={is_moe and cache_supported}；"
                      f"CPU 份额搜索={is_moe and cache_supported and share_supported}")
            specs = probe_specs(as_int(info.get("ctx"), 8192),
                                as_int(info.get("parallel"), 1))
            self._log("probe：" + " / ".join(
                f"{s['name']}≈{s['prompt'][:0]}{len(s['prompt'])}字符×{s['n_predict']}"
                for s in specs))
            # 暂停保活，避免精调期间被自动拉起
            if opts.get("stop_service"):
                try:
                    ka = keepalive_state(force=True)
                    keepalive = {"was_on": bool(ka.get("enabled")), "changed": False}
                    if keepalive["was_on"]:
                        out = set_keepalive(False)
                        keepalive["changed"] = bool(out.get("ok"))
                        self._log("精调期间暂停保活" + ("" if out.get("ok") else "（失败，继续）"))
                except Exception as exc:  # noqa: BLE001
                    keepalive = {"was_on": False, "changed": False, "error": str(exc)}
                self._set(phase="暂停当前服务")
                stopped = self._stop_running(values)
                self._log(f"已暂时停止 {len(stopped)} 个运行中的 llama-server")
                self._release_stopped_loads(stopped)

            self._set(phase="模型加载资源准入")
            try:
                tuning_lease = resource_runtime.acquire_model_load(
                    role, values=values, info=info, owner="background", slot="tune")
            except Exception as exc:  # noqa: BLE001 - 准入失败必须让精调明确失败
                raise TuneError("模型加载资源准入未通过：" + str(exc)) from exc
            if tuning_lease is None:
                self._log("模型估算信息不足，跳过加载字节准入")
            else:
                self._log("精调期间已持有模型加载租约")

            deadline = time.time() + opts["minutes"] * 60.0
            session = _ProbeSession(role, values, info, meta, hw, specs,
                                    cancel_event=self._cancel, deadline=deadline,
                                    log_fn=self._log, lora=lora)
            self._session = session

            def evaluate(params: dict) -> dict:
                self._set(phase="测量候选")
                try:
                    return session.measure(params)
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": str(exc), "params": params}

            def duel(base_p: dict, cand_p: dict, rounds: int) -> dict:
                self._set(phase=f"最终复测（{rounds} 轮交替）")
                base_rounds, cand_rounds = [], []
                for r in range(rounds):
                    if self._cancel.is_set():
                        return {"ok": False, "error": "已取消"}
                    if time.time() > deadline:
                        return {"ok": False, "error": "时间预算用完"}
                    self._log(f"复测第 {r + 1}/{rounds} 轮：基线")
                    rb = evaluate(base_p)
                    if not rb.get("ok"):
                        return {"ok": False, "fatal": bool(rb.get("fatal")),
                                "error": "基线测量失败：" + str(rb.get("error"))}
                    self._log(f"复测第 {r + 1}/{rounds} 轮：候选")
                    rc = evaluate(cand_p)
                    if not rc.get("ok"):
                        return {"ok": False, "fatal": bool(rc.get("fatal")),
                                "error": "候选测量失败：" + str(rc.get("error"))}
                    base_rounds.append(rb.get("probes") or {})
                    cand_rounds.append(rc.get("probes") or {})
                return {"ok": True, "base_rounds": base_rounds,
                        "cand_rounds": cand_rounds}

            def budget_left() -> bool:
                return time.time() < deadline

            self._set(phase="搜索")
            result = run_search(
                gate["base"], layers=layers, moe=is_moe,
                cache_supported=cache_supported, share_supported=share_supported,
                headroom_mb=gate["headroom_mb"], ubatch_max=gate["ubatch_max"],
                max_candidates=opts["max_candidates"], threshold_pct=opts["threshold_pct"],
                duel_rounds=opts["duel_rounds"], fits=gate["fits"], evaluate=evaluate,
                duel=duel, budget_left=budget_left, is_cancelled=self._cancel.is_set,
                log=self._log,
                progress=lambda phase, used: self._set(phase=phase, used=used))
            if not result.get("ok"):
                raise TuneError(str(result.get("error") or "精调失败"))

            accepted = bool(result.get("accepted"))
            baseline = normalized_params(gate["base"])
            winner = normalized_params(result.get("winner") or baseline)
            base_actual = base_params_from_info(info)
            baseline_actual = _actual_params(baseline, base_actual)
            winner_actual = _actual_params(winner, base_actual)
            build = session.build or ""
            if accepted:
                fp = tuner_cache.make_fingerprint(info, hw, build, PROBES_VERSION,
                                                  lora_fp=lora["fingerprint"])
                now = int(time.time())
                payload = _card_apply_payload(values, role, info, winner_actual, {
                    "tuned_build": fp["build"], "tuned_at": str(now),
                    "tuned_fp": tuner_cache.cache_key(fp)})
                self._set(phase="写回精调结果")
                written = apply_recommend({"model": role, "apply": payload})
                if isinstance(written, dict) and written.get("need_confirm"):
                    raise TuneError("写回被阻断：额外启动参数与卡片参数冲突（"
                                    + str(written.get("conflicts")) + "）")
                old_entry = (tuner_cache.read_all() or {}).get(role) or {}
                old_rec = tuner_cache.tuned_record(old_entry)
                formula_baseline = old_rec.get("formula_baseline") or old_rec.get("baseline") or baseline_actual
                rec_entry = tuner_cache.tune_entry(
                    old_entry, fp, baseline_actual, winner_actual,
                    result.get("delta_pct", 0.0), result.get("probes") or {},
                    accepted=True)
                rec_entry["tune"]["formula_baseline"] = formula_baseline
                rec_entry["tune"]["reason"] = result.get("reason") or ""
                rec_entry["tune"]["threshold_pct"] = opts["threshold_pct"]
                rec_entry["tune"]["probes_version"] = PROBES_VERSION
                rec_entry["tune"]["lora"] = lora_budget.public_summary(lora)
                tuner_cache.merge_entry(role, rec_entry)
                result["written"] = winner_actual
                result["tuned_build"] = fp["build"]
            else:
                fp = tuner_cache.make_fingerprint(info, hw, build, PROBES_VERSION,
                                                  lora_fp=lora["fingerprint"])
                rec = {
                    "schema_version": tuner_cache.SCHEMA_VERSION,
                    "model_fp": fp["model_fp"], "hw_fp": fp["hw_fp"],
                    "build": fp["build"], "probes": fp["probes"],
                    "at": int(time.time()), "accepted": False,
                    "delta_pct": result.get("delta_pct", 0.0),
                    "baseline": baseline_actual,
                    "winner": winner_actual,
                    "reason": result.get("reason") or "",
                    "probe_results": result.get("probes") or {},
                    "threshold_pct": opts["threshold_pct"],
                    "probes_version": PROBES_VERSION,
                    "lora_fp": lora["fingerprint"],
                    "lora": lora_budget.public_summary(lora),
                }
                tuner_cache.merge_entry(role, {"last_tune": rec})
            result["baseline"] = baseline
            result["winner"] = winner
            result["lora"] = lora_budget.public_summary(lora)
            self._set(result=result, phase="完成", phase_finished=True)
            self._log("精调完成：" + str(result.get("reason") or ""))
        except Exception as exc:  # noqa: BLE001
            self._set(error=str(exc), phase="失败", phase_finished=True)
            self._log("精调失败：" + str(exc))
        finally:
            self._session = None
            self._cancel.clear()
            if tuning_lease is not None:
                tuning_lease.release()
                tuning_lease = None
            if opts.get("stop_service"):
                try:
                    self._set(phase="恢复服务")
                    self._restore_running(stopped, values, fallback_role=role)
                except Exception as exc:  # noqa: BLE001
                    self._log("恢复 llama-server 失败：" + str(exc))
            if keepalive and keepalive.get("was_on") and keepalive.get("changed"):
                try:
                    set_keepalive(True)
                    self._log("保活已恢复")
                except Exception as exc:  # noqa: BLE001
                    self._log("恢复保活失败：" + str(exc))
            with self._lock:
                cancelling = bool(self._state.get("cancelling"))
                self._state["running"] = False
                self._state["finished"] = time.time()
                self._state["cancelling"] = False
                if cancelling:
                    self._state["phase"] = "已取消"
                elif self._state.get("error"):
                    self._state["phase"] = "失败"
                else:
                    self._state["phase"] = "完成"

    def _stop_running(self, values: dict) -> list[tuple[str, str]]:
        stopped: list[tuple[str, str]] = []
        try:
            pool = pool_cfg(values)
        except Exception:  # noqa: BLE001
            pool = {"enabled": False, "models": []}
        if pool.get("enabled") and pool.get("models"):
            from core.proc_pool import pool_port_map
            ports = pool_port_map(values)
            for r in pool["models"]:
                port = int(ports.get(r) or 0)
                if not port or not (health(port) or port_in_use(port)):
                    continue
                if stop_pool_instance(port):
                    stopped.append(("pool", r))
                    self._wait_port_down(port)
            return stopped
        port = server_port(values)
        if health(port):
            cmd = control_cmd("stop")
            self._run_cmd(cmd, 120)
            if self._wait_port_down(port):
                stopped.append(("single", ""))
            else:
                raise TuneError("停不掉当前 llama-server（端口 %s 仍被占用）" % port)
        return stopped

    @staticmethod
    def _release_stopped_loads(stopped: list[tuple[str, str]]) -> None:
        if not stopped:
            return
        if any(kind == "pool" for kind, _ in stopped):
            for kind, role in stopped:
                if kind == "pool":
                    resource_runtime.release_model_load(role)
        else:
            resource_runtime.release_model_load()

    @staticmethod
    def _active_role(values: dict) -> str:
        try:
            return str((values.get("models") or {}).get("active") or "").strip().lower()
        except Exception:  # noqa: BLE001 - 配置形状异常时由调用方回退
            return ""

    def _restore_running(self, stopped: list[tuple[str, str]], values: dict | None = None,
                         fallback_role: str = "") -> None:
        for kind, role in stopped:
            target = role if kind == "pool" else (self._active_role(values or {}) or fallback_role)
            lease = None
            if target:
                try:
                    lease = resource_runtime.acquire_model_load(
                        target, values=values or {}, owner="continuation")
                except Exception as exc:  # noqa: BLE001 - 资源不足时不启动并明确告警
                    self._log(f"恢复 {target} 被模型加载资源准入阻止：{exc}")
                    continue
                if lease is not None:
                    resource_runtime.remember_model_load(target, lease)
            if kind == "pool":
                cmd = pool_instance_cmd(role, "start")
                try:
                    self._run_cmd(cmd, 300)
                except Exception:
                    if lease is not None:
                        resource_runtime.release_model_load(target)
                    raise
                self._log(f"已启动常驻实例 {role}")
            else:
                cmd = control_cmd("start")
                try:
                    self._run_cmd(cmd, 360)
                except Exception:
                    if lease is not None:
                        resource_runtime.release_model_load(target)
                    raise
                self._log("已恢复单实例 llama-server")

    def _run_cmd(self, cmd: list[str], timeout: float) -> None:
        """跑启动/停止命令；**不要用 capture_output**。

        ``-EnsureRunning`` 会派生长期运行的 llama-server；如果父进程把 stdout/stderr
        管道继承给子进程，``subprocess.run(capture_output=True)`` 会一直等到管道 EOF
        （即服务器退出）才返回，表现为「精调已结束但一直停在恢复服务」。改用临时
        文件收集输出，既不阻塞又能保留失败时的日志尾部。
        """
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            kwargs = {"cwd": str(ROOT), "stdout": out, "stderr": err,
                      "stdin": subprocess.DEVNULL, "timeout": timeout}
            if IS_WIN:
                kwargs["creationflags"] = CREATE_NO_WINDOW
            done = subprocess.run(cmd, **kwargs)
            if done.returncode != 0:
                out.seek(0)
                err.seek(0)
                tail = (decode_bytes(out.read()) + "\n" + decode_bytes(err.read())).strip()[-600:]
                raise TuneError("命令失败：" + tail)

    def _wait_port_down(self, port: int, timeout: float = 30.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if not port_in_use(port):
                return True
            time.sleep(0.4)
        return False


def _copy_simple(obj):
    if isinstance(obj, dict):
        return {k: _copy_simple(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_copy_simple(v) for v in obj]
    return obj


def _actual_params(params: dict, base_actual: dict) -> dict:
    """搜索内部口径（512 / 0）还原成配置口径（继承基线的空值）。"""
    p = normalized_params(params)
    base = normalized_params(base_actual)
    if p["ubatch_size"] == "512" and not base["ubatch_size"]:
        p["ubatch_size"] = ""
    if p["moe_cache_cpu_share"] in ("0", "0.0") and not base["moe_cache_cpu_share"]:
        p["moe_cache_cpu_share"] = ""
    return p


def _card_apply_payload(values: dict, role: str, info: dict, overrides: dict,
                        extra_apply: dict | None = None) -> dict:
    cur = card_settings(values, role)
    p = normalized_params(overrides)
    payload = {
        "n_gpu_layers": as_int(info.get("ngl"), 0),
        "ctx_size": as_int(info.get("ctx"), 8192),
        "parallel": as_int(cur.get("parallel"), 1),
        "cache_type_k": info.get("ctk") or "q8_0",
        "cache_type_v": info.get("ctv") or "q8_0",
        "flash_attn": "on" if cur.get("flash_attn") else "off",
        "max_tokens": as_int(info.get("max_tokens"), 4096),
        "vision": "true" if cur.get("vision") else "false",
        "web": "true" if cur.get("web") else "false",
        "extra_args": str(cur.get("extra_args") or ""),
        "cpu_moe": "true" if p["cpu_moe"] else "false",
        "n_cpu_moe": str(p["n_cpu_moe"]),
        "moe_cache_mib": str(p["moe_cache_mib"]),
        "moe_cache_cpu_share": p["moe_cache_cpu_share"],
        "ubatch_size": p["ubatch_size"],
        "engram_mode": str(info.get("engram_mode") or ""),
    }
    payload.update(info.get("sampling") or {})
    if extra_apply:
        payload.update(extra_apply)
    return payload
