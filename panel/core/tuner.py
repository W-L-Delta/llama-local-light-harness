# -*- coding: utf-8 -*-
"""一键精调（CEN-03/CEN-04/CEN-05）门面与对外入口。

实现按职责拆在同目录子模块：
* ``tuner_types``    常量与异常；
* ``tuner_metrics``  探针 fixture、响应指标、duel 判定（纯函数）；
* ``tuner_search``   参数归一化、候选生成与搜索主循环（纯函数 + 依赖注入）；
* ``tuner_conf``     临时配置、候选进程 argv、溢出判定、显存/内存闸门；
* ``tuner_session``  候选会话（启动、预热、探针、停止）；
* ``tuner_runner``   Tuner 状态机与写回载荷。

本模块保留对外入口与概览（``TUNER`` / ``tune_*`` / ``_tune_overview``），并 re-export
拆分前的模块级名字，``from core.tuner import ...`` 与既有测试不用改导入。
设计约束：不新增 llama-bench 依赖；用临时端口起候选 llama-server 走 ``/completion``；
先丢弃 2 次预热并弃首个正式结果；三类 probe（短问答/长上下文续写/工具调用多轮）；
基线与候选交替测 >=3 轮，配对中位数领先 >4% 才写回；只搜索 ``moe-cache-mib`` /
``n-cpu-moe`` / ``ubatch`` 与条件项 ``moe-cache-cpu-share``；候选先过显存/内存闸门；
Windows 用 ``terminate()`` + wait 结束候选；一次性临时 conf 不写正式配置；精调期间暂停
保活与运行中的 llama-server，结束后恢复。
"""
from __future__ import annotations

from config import cfg_get, parse_conf
from core import lora_budget, tuner_cache
from core.llama_bin import server_info
from core.tuning import apply_recommend, hardware_snapshot
from models import all_roles, build_models

from core.tuner_conf import (
    _BUFFER_RE,
    _HELP_CACHE,
    _HELP_LOCK,
    _SPILL_RE,
    _free_port,
    _gate_context,
    _help_flags,
    _params_conf_updates,
    _search_flags_in_extra,
    _section_for,
    _stop_process,
    _truthy,
    _write_candidate_argv,
    base_params_from_info,
    parse_buffer_mb,
    rewrite_conf_text,
    spill_detected,
    write_candidate_conf,
)
from core.tuner_metrics import (
    _LONG_BASE,
    _SHORT_PROMPT,
    _TOOLS_PROMPT,
    _f,
    _long_prompt,
    _median,
    _target_chars,
    duel_verdict,
    metrics_from_probes,
    parse_completion,
    probe_metric,
    probe_specs,
    score_metrics,
    summarize_probe_rounds,
)
from core.tuner_runner import (
    Tuner,
    _actual_params,
    _card_apply_payload,
    _copy_simple,
)
from core.tuner_search import (
    _geomean,
    _share_value,
    _with_layers,
    cache_candidates,
    describe_params,
    make_candidate,
    nmoe_candidates,
    nmoe_neighbors,
    normalized_params,
    params_key,
    run_search,
    search_params_from_base,
    share_candidates,
    ubatch_candidates,
)
from core.tuner_session import _ProbeSession
from core.tuner_types import (
    _RESERVED_FLAGS,
    DEFAULT_DUEL_ROUNDS,
    DEFAULT_MAX_CANDIDATES,
    DEFAULT_MINUTES,
    DEFAULT_THRESHOLD_PCT,
    PROBE_NAMES,
    PROBES_VERSION,
    TuneBusy,
    TuneError,
    WARMUP_REQUESTS,
)

def _tune_overview(role: str) -> dict:
    values = parse_conf()
    roles = all_roles(values)
    role = str(role or "").strip().lower()
    if role not in roles:
        raise ValueError("未知模型：" + role)
    info = build_models(values).get(role) or {}
    hw = hardware_snapshot(exclude_role=role)
    si = server_info(values) or {}
    build = si.get("running_version") or si.get("version") or si.get("version_raw") or ""
    lora = None
    lora_problem = ""
    try:
        lora = lora_budget.role_budget(values, role)
        lora_fp = lora["fingerprint"]
    except lora_budget.LoraBudgetError as exc:
        lora_fp = ""
        lora_problem = str(exc)
    fp = tuner_cache.make_fingerprint(info, hw, build, PROBES_VERSION, lora_fp=lora_fp)
    entry = (tuner_cache.read_all() or {}).get(role) or {}
    tune = tuner_cache.tuned_record(entry)
    reasons = tuner_cache.stale_reasons(entry, fp)
    if lora_problem and tune:
        reasons.append("LoRA 配置无法核对：" + lora_problem)
    if tune and isinstance(tune.get("winner"), dict) and tune.get("winner"):
        try:
            if params_key(base_params_from_info(info)) != params_key(tune.get("winner")):
                reasons.append("模型卡上的精调参数已被改动（与上次精调结果不一致）")
        except Exception:  # noqa: BLE001 - 旧记录缺字段时不阻断状态返回
            pass
    rec = tune or {}
    baseline = rec.get("formula_baseline") or rec.get("baseline") or {}
    return {
        "role": role,
        "tuned": tune or None,
        "last_tune": entry.get("last_tune") if isinstance(entry.get("last_tune"), dict) else None,
        "stale": bool(reasons),
        "stale_reasons": reasons,
        "current_build": tuner_cache.build_key(build),
        "fingerprint": fp,
        "has_baseline": bool(baseline),
        "baseline": baseline,
        "threshold_pct": DEFAULT_THRESHOLD_PCT,
        "probes_version": PROBES_VERSION,
        "lora": lora_budget.public_summary(lora) if lora is not None else None,
    }


# ---------------------------------------------------------------------------
#  对外入口（app 命名空间；路由调用）
# ---------------------------------------------------------------------------

TUNER = Tuner()


def tune_start(role: str = "", options: dict | None = None) -> dict:
    role = str(role or "").strip().lower()
    if not role:
        role = str(cfg_get(parse_conf(), "models", "active", "base") or "base")
    state = TUNER.start(role, options or {})
    return {"ok": True, "state": state}


def tune_status(role: str = "") -> dict:
    state = TUNER.snapshot()
    overview = None
    # 精调进行中不探测硬件/服务器：轮询每 1.5s 一次，此时还会把候选进程误当外来占用
    if role and not state.get("running"):
        try:
            overview = _tune_overview(role)
        except ValueError:
            overview = None
    state["overview"] = overview
    return state


def tune_cancel() -> dict:
    return {"ok": True, "state": TUNER.cancel()}


def tune_revert(role: str = "") -> dict:
    role = str(role or "").strip().lower()
    values = parse_conf()
    if role not in all_roles(values):
        raise ValueError("未知模型：" + role)
    entry = (tuner_cache.read_all() or {}).get(role) or {}
    rec = tuner_cache.tuned_record(entry)
    if not rec:
        raise ValueError("这张卡还没有已采纳的精调结果，无法回退")
    baseline = rec.get("formula_baseline") or rec.get("baseline")
    if not isinstance(baseline, dict):
        raise ValueError("精调记录里没有可用的公式基线")
    info = build_models(values).get(role) or {}
    base_p = normalized_params(baseline)
    payload = _card_apply_payload(values, role, info, base_p, {
        "tuned_build": "", "tuned_at": "", "tuned_fp": "",
    })
    result = apply_recommend({"model": role, "apply": payload})
    if isinstance(result, dict) and result.get("need_confirm"):
        return result
    tuner_cache.clear_tune(role)
    return {"ok": True, "role": role, "reverted_to": base_p,
            "written": (result or {}).get("written")}
