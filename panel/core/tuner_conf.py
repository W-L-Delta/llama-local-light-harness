# -*- coding: utf-8 -*-
"""精调临时配置、候选进程参数、溢出判定与显存/内存闸门。"""
from __future__ import annotations

import re
import subprocess
import threading
from pathlib import Path

from config import HEADER_RE, KV_RE, ROOT, cfg_get, resolve_path
from core.engram import budget as engram_budget
from core import lora_budget
from core.llama_bin import server_info
from core.panelhwinfo import decode_bytes
from core.panelpaths import CREATE_NO_WINDOW, IS_WIN
from core.proc_pool import pool_cfg, port_in_use
from core.proc_server import launcher_cmd, server_port
from core.recommend import (compute_buffer_mb, gpu_share, kv_cache_mb, layer_count,
                            moe_ram_budget, mtp_mb, need_mb)
from models import as_int, card_settings, image_size

from core.tuner_metrics import _f
from core.tuner_search import normalized_params, search_params_from_base
from core.tuner_types import _RESERVED_FLAGS, TuneError

# ---------------------------------------------------------------------------
#  临时配置 + 候选进程 + 测速
# ---------------------------------------------------------------------------

_BUFFER_RE = re.compile(r"buffer size\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*MiB", re.I)
_SPILL_RE = re.compile(r"(out of memory|failed to allocate|cudaMalloc failed|"
                       r"CUDA error:.*memory|ggml_backend_cuda.*failed)", re.I)


def rewrite_conf_text(text: str, updates: dict) -> str:
    """按 section/key 改值（用于生成一次性候选 conf；不改正式配置）。"""
    newline = "\r\n" if "\r\n" in text else "\n"
    pending = {str(k).lower(): {str(kk).lower(): str(vv) for kk, vv in v.items()}
               for k, v in (updates or {}).items()}
    found: set[tuple[str, str]] = set()
    out: list[str] = []
    section = "global"
    last_pos: dict[str, int] = {}
    for line in text.splitlines():
        header = HEADER_RE.match(line)
        if header:
            section = header.group(1).strip().lower()
            out.append(line)
            last_pos[section] = len(out) - 1
            continue
        m = KV_RE.match(line)
        if m and section in pending:
            key = m.group(2).strip().lower()
            if key in pending[section]:
                found.add((section, key))
                line = f"{m.group(1)}{m.group(2)}{m.group(3)}{pending[section][key]}"
        out.append(line)
        last_pos[section] = len(out) - 1
    inserts = []
    for sec, items in pending.items():
        missing = {k: v for k, v in items.items() if (sec, k) not in found}
        if not missing:
            continue
        lines = [f"{k} = {v}" for k, v in missing.items()]
        if sec in last_pos:
            inserts.append((last_pos[sec] + 1, lines))
        else:
            inserts.append((len(out), ["", f"[{sec}]"] + lines))
    for pos, lines in sorted(inserts, key=lambda x: x[0], reverse=True):
        out[pos:pos] = lines
    body = newline.join(out)
    if text.endswith(("\n", "\r\n")):
        body += newline
    return body


def _section_for(role: str) -> str:
    return "gpu" if role == "base" else role


def _params_conf_updates(role: str, params: dict) -> dict:
    p = normalized_params(params)
    return {_section_for(role): {
        "cpu_moe": "true" if p["cpu_moe"] else "false",
        "n_cpu_moe": str(p["n_cpu_moe"]),
        "moe_cache_mib": str(p["moe_cache_mib"]),
        "moe_cache_cpu_share": p["moe_cache_cpu_share"],
        "ubatch_size": p["ubatch_size"],
    }}


def write_candidate_conf(dst: Path, conf_path: Path, role: str, params: dict) -> None:
    raw = conf_path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    body = rewrite_conf_text(text, _params_conf_updates(role, params))
    data = body.encode("utf-8")
    dst.write_bytes((b"\xef\xbb\xbf" + data) if bom else data)


def _free_port(values: dict, start: int = 18090) -> int:
    # 仅在单个 Tuner 的唯一候选流程里调用（Tuner.start 已先占位串行化，审计 #2），
    # 因此不会有两个精调线程同时“查空闲→启动”。外部进程在探测后抢占端口的窗口
    # 属于 OS 级固有 TOCTOU，启动失败会由候选进程提前退出的错误路径暴露。
    taken = {server_port(values)}
    try:
        pool = pool_cfg(values)
        if pool.get("enabled"):
            from core.proc_pool import pool_port_map
            taken |= set(pool_port_map(values).values())
    except Exception:  # noqa: BLE001
        pass
    for port in range(int(start), 65000):
        if port in taken:
            continue
        if not port_in_use(port):
            return port
    raise TuneError("找不到可用的临时端口（18090..65000）")


def _write_candidate_argv(role: str, conf: Path, port: int) -> list[str]:
    if IS_WIN:
        args = ["-PrintArgs", "-ConfOverride", str(conf), "-InstanceRole", role,
                "-InstancePort", str(port)]
    else:
        # 参数解析里 --instance-role/--instance-port 会把 ACTION 改成 instance；
        # --print-args 必须放最后才会进入只打印 argv 的 printargs 分支（INSTANCE_* 仍生效）。
        args = ["--conf", str(conf), "--instance-role", role,
                "--instance-port", str(port), "--print-args"]
    cmd = launcher_cmd(args)
    kwargs = {"cwd": str(ROOT), "capture_output": True, "timeout": 180}
    if IS_WIN:
        kwargs["creationflags"] = CREATE_NO_WINDOW
    done = subprocess.run(cmd, **kwargs)
    if done.returncode != 0:
        raise TuneError("启动器生成候选参数失败：" + decode_bytes(done.stderr or b"")[-500:])
    argv = [ln.rstrip("\r\n") for ln in decode_bytes(done.stdout or b"").splitlines()
            if ln.strip()]
    if not argv:
        raise TuneError("启动器没有输出候选 argv")
    return argv


def _stop_process(proc) -> None:
    """终止候选进程并等待退出（Windows 用 terminate + wait，不发送 SIGINT）。"""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=15)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            proc.kill()
            proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass
    except OSError:
        pass


def parse_buffer_mb(log_text: str) -> float:
    total = 0.0
    for m in _BUFFER_RE.finditer(log_text or ""):
        total += _f(m.group(1))
    return total


def spill_detected(log_text: str, free_before_mb: float, weights_gpu_mb: float) -> dict:
    """日志里的 GPU buffer 总量 + 权重估算 vs 启动前空闲显存 → 溢出判定。

    Windows CUDA Sysmem Fallback 可能显示「显存正常、无报错」但实际把权重换出；
    这里用 spilltune 的思路做二次检查（阈值放宽 768 MiB，避免公式误差误杀）。
    """
    buffers = parse_buffer_mb(log_text)
    free = max(0.0, _f(free_before_mb))
    weights = max(0.0, _f(weights_gpu_mb))
    detail = {
        "buffers_mb": round(buffers, 1), "weights_gpu_mb": round(weights, 1),
        "free_before_mb": round(free, 1), "overflow": False, "reason": "",
    }
    if _SPILL_RE.search(log_text or ""):
        detail["overflow"] = True
        detail["reason"] = "日志出现显存分配失败/溢出关键字"
        return detail
    if buffers <= 0 or free <= 0:
        detail["reason"] = "日志里没有 buffer size 或拿不到空闲显存，跳过二次判定"
        return detail
    if weights + buffers > free + 768.0:
        detail["overflow"] = True
        detail["reason"] = (f"GPU 权重+缓冲约 {weights + buffers:.0f} MiB > "
                            f"启动前空闲 {free:.0f} MiB + 768 MiB 余量")
    return detail


def _search_flags_in_extra(values: dict, role: str) -> list[str]:
    section = _section_for(role)
    texts = [str(cfg_get(values, section, "extra_args", "") or ""),
             str(cfg_get(values, "extra", "args", "") or "")]
    found = []
    for text in texts:
        tokens = text.split()
        for tok in tokens:
            low = tok.lower()
            base = low.split("=", 1)[0]
            if base in _RESERVED_FLAGS and base not in found:
                found.append(base)
    return found


def _help_flags(exe: str) -> set[str]:
    try:
        st = Path(exe).stat()
        key = (str(exe), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        key = (str(exe), 0, 0)
    with _HELP_LOCK:
        if key in _HELP_CACHE:
            return set(_HELP_CACHE[key])
    try:
        kwargs = {"capture_output": True, "timeout": 20}
        if IS_WIN:
            kwargs["creationflags"] = CREATE_NO_WINDOW
        done = subprocess.run([exe, "--help"], **kwargs)
        text = decode_bytes(done.stdout or b"") + "\n" + decode_bytes(done.stderr or b"")
    except Exception:  # noqa: BLE001
        text = ""
    flags = set(re.findall(r"--[a-z0-9][a-z0-9-]*", text))
    with _HELP_LOCK:
        if len(_HELP_CACHE) > 32:
            _HELP_CACHE.clear()
        _HELP_CACHE[key] = frozenset(flags)
    return flags


_HELP_LOCK = threading.Lock()
_HELP_CACHE: dict[tuple, frozenset] = {}


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in ("true", "1", "yes", "on")


def base_params_from_info(info: dict) -> dict:
    """从模型卡当前生效值取精调基线（启动器口径：n_cpu_moe 优先于 cpu_moe）。"""
    n_cpu = max(0, as_int(info.get("n_cpu_moe"), 0))
    cpu = bool(info.get("cpu_moe")) and n_cpu == 0
    return normalized_params({
        "cpu_moe": cpu, "n_cpu_moe": n_cpu,
        "moe_cache_mib": as_int(info.get("moe_cache_mib"), 0),
        "moe_cache_cpu_share": str(info.get("moe_cache_cpu_share") or ""),
        "ubatch_size": str(info.get("ubatch_size") or ""),
    })


def _gate_context(values: dict, role: str, info: dict, meta: dict, hw: dict,
                  ram_reserve_gb: float, lora: dict | None = None):
    # 与推荐页同一个层数来源（缺 layers 时回退 DEFAULT_LAYERS），避免预算口径漂移。
    lora = lora if lora is not None else lora_budget.role_budget(values, role)
    lora_mb = float(lora.get("total_mb") or 0)
    layers = layer_count(meta)
    experts = int(meta.get("experts") or 0)
    ctx = max(512, as_int(info.get("ctx"), 8192))
    ctk = str(info.get("ctk") or "q8_0")
    ctv = str(info.get("ctv") or "q8_0")
    split = engram_budget(info)
    weights_mb = float(split["weights_mb"])
    draft_mb = mtp_mb(info, meta, as_int(info.get("ctx"), 0))
    cur = card_settings(values, role)
    mmproj_mb = 0.0
    if info.get("vision_ok") and info.get("mmproj") and cur.get("vision"):
        p = resolve_path(info["mmproj"])
        mmproj_mb = image_size(p) / (1024 * 1024) if p.exists() else 0.0
    avail = int(hw.get("vram_free_mb") or 0)
    ngl = int(info.get("ngl") or layers) or layers
    base_buffer = compute_buffer_mb(ctx, meta)

    def need(p: dict, *, cache: float | None = None, ubatch: int | None = None) -> float:
        p = normalized_params(p)
        nmoe = layers if p["cpu_moe"] else p["n_cpu_moe"]
        ub = ubatch if ubatch is not None else (int(p["ubatch_size"]) if p["ubatch_size"].isdigit() else 512)
        buf = base_buffer * max(1.0, ub / 512.0)
        # SWA 模型的 KV 随 ubatch 增大（n_swa + n_ubatch cells），预算闸门要一起算。
        kv_now = kv_cache_mb(meta, ctx, ctk, ctv, ubatch_size=ub)
        return need_mb(weights_mb, kv_now, ngl, layers, nmoe=nmoe, experts=experts,
                       buffer_mb=buf, mmproj_mb=mmproj_mb,
                       extra_gpu_mb=float(split["gpu_mb"]), draft_mb=draft_mb,
                       moe_cache_mib=(p["moe_cache_mib"] if cache is None else cache),
                       lora_mb=lora_mb)

    def fits(p: dict) -> tuple[bool, str]:
        p = normalized_params(p)
        used = need(p)
        if used > avail:
            return False, f"显存超出 {used - avail:.0f} MiB（需 {used:.0f} / 可用 {avail}）"
        if experts > 1 and hw.get("ram_total_gb"):
            nmoe = layers if p["cpu_moe"] else p["n_cpu_moe"]
            share = gpu_share(ngl, layers, nmoe=nmoe, experts=experts)
            ram = moe_ram_budget(weights_mb, share, hw.get("ram_total_gb"),
                                 ram_used_gb=hw.get("ram_used_gb"),
                                 system_room_gb=ram_reserve_gb, lora_mb=lora_mb)
            if ram["ram_total_mb"] and ram["ram_spill_mb"] > 0:
                return False, (f"内存溢出 {ram['ram_spill_mb'] / 1024:.1f} GB"
                               f"（CPU 专家约 {ram['experts_ram_mb'] / 1024:.1f} GB）")
        return True, ""

    base = search_params_from_base(base_params_from_info(info))
    headroom = max(0.0, avail - need(base, cache=0.0))
    headroom = min(headroom, 1048576.0)
    batch = as_int(info.get("batch_size"), 0) or 2048
    ubatch_max = min(2048, max(256, batch))
    return {"fits": fits, "need": need, "avail": avail, "layers": layers,
            "experts": experts, "headroom_mb": headroom, "ubatch_max": ubatch_max,
            "base": base, "weights_mb": weights_mb, "ngl": ngl,
            "lora_mb": lora_mb, "lora": lora}
