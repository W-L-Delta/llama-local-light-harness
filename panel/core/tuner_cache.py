# -*- coding: utf-8 -*-
"""一键精调的缓存与指纹（CEN-02）。

bench.json 仍按模型角色存一条记录，但精调结果必须能回答「这是对哪台机器、哪个
GGUF、哪个 llama.cpp 构建、哪套探针测出来的」。这里统一生成指纹并把字段写进记录：

* ``model_fp``：模型路径 + 分片文件大小/mtime 的摘要（同路径换文件也会变）；
* ``hw_fp``：GPU 名 + 显存 + CPU 线程 + 内存容量/通道；
* ``build``：llama.cpp 构建号+commit（来自 ``/props`` 的 build_info 或 ``--version``）；
* ``probes``：探针集合的版本摘要（改了 prompt/长度要自动失效）；
* ``schema_version``：缓存结构版本。

只依赖标准库与 ``atomicfile``，不执行外部命令、不反向依赖 tuning/进程管理。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from core import atomicfile
from core.panelpaths import BENCH_FILE

SCHEMA_VERSION = 2


def _digest(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def build_key(raw) -> str:
    """把版本文本 / ``/props build_info`` / server_info 归一成一个构建键。

    识别 ``build 6112 (abc123)``、``b6112-abc123`` 等写法；识别不了就返回清理后的
    原文（最多 200 字符），未知返回 ``""``。
    """
    if isinstance(raw, dict):
        for key in ("running_version", "version", "version_raw", "build_info", "build"):
            text = str(raw.get(key) or "").strip()
            if text:
                raw = text
                break
        else:
            return ""
    text = str(raw or "").strip()
    if not text:
        return ""
    # 1) `/props build_info`：b6112-abcdef1234（commit 可能是任意字母数字）
    m = re.search(r"\bb(\d+)-([0-9A-Za-z]+)\b", text, re.I)
    if m:
        return f"b{int(m.group(1))}-{m.group(2).lower()}"
    # 2) `--version` 文本：`version: 6112 (abcdef1234)` / `build 6112 (commit abc)`
    num = None
    m = re.search(r"version\s*:\s*(\d+)", text, re.I) or re.search(
        r"build\s*[:#]?\s*(\d+)", text, re.I)
    if m:
        num = int(m.group(1))
    if num is not None:
        cm = re.search(r"\(([0-9a-fA-F]{6,40})\)", text)
        if not cm:
            cm = re.search(r"commit\s*[: ]?\s*([0-9a-fA-F]{6,40})", text, re.I)
        commit = (cm.group(1).lower() if cm else "")
        return f"b{num}-{commit}".rstrip("-")
    return " ".join(text.split())[:200]


def model_fingerprint(info) -> str:
    """模型指纹：路径 + 实际文件大小/mtime（路径可传 dict 或 str）。"""
    if isinstance(info, dict):
        path = str(info.get("path") or "")
        declared_size = int(info.get("size") or info.get("weights_size") or 0)
    else:
        path = str(info or "")
        declared_size = 0
    files = []
    if path:
        p = Path(path)
        candidates = [p]
        # 分片模型：同目录同前缀的其余分片也参与指纹（第一片没变、第二片被换也要失效）
        name = p.name
        if name.lower().endswith(".gguf") and "-of-" in name.lower():
            prefix = name.rsplit("-", 3)[0] if name.count("-") >= 3 else name[:-5]
            try:
                candidates = sorted(
                    q for q in p.parent.glob(prefix + "-*.gguf")
                    if q.is_file()
                ) or [p]
            except OSError:
                candidates = [p]
        for idx, q in enumerate(candidates):
            try:
                st = q.stat()
                files.append([str(q), int(st.st_size), int(st.st_mtime_ns)])
            except OSError:
                files.append([str(q), declared_size if idx == 0 else 0, 0])
    if not files:
        files = [[path, declared_size, 0]]
    return _digest({"path": path, "files": files})


def hw_fingerprint(hw: dict) -> str:
    """硬件指纹：GPU 名 + 显存 + CPU 线程 + 内存容量/通道（内存带宽取整后计入）。"""
    hw = hw or {}

    def num(value):
        try:
            return round(float(value or 0), 1)
        except (TypeError, ValueError):
            return 0.0

    parts = {
        "gpu": str(hw.get("gpu_name") or "").strip().lower(),
        "vram_mb": int(num(hw.get("vram_total_mb"))),
        "cpu_threads": int(num(hw.get("cpu_threads"))),
        "ram_gb": round(num(hw.get("ram_total_gb")), 1),
        "ram_channels": int(num(hw.get("ram_channels"))),
        "ram_bw_gbs": round(num(hw.get("ram_bw_gbs")), 0),
    }
    return _digest(parts)


def probes_fingerprint(probes) -> str:
    """探针集合指纹：字符串直接算，列表/字典按规范化 JSON 算。"""
    if isinstance(probes, str):
        return _digest({"probes": probes})
    return _digest({"probes": probes or []})


def make_fingerprint(info, hw: dict, build, probes, lora_fp: str = "") -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "model_fp": model_fingerprint(info),
        "hw_fp": hw_fingerprint(hw),
        "build": build_key(build),
        "probes": probes_fingerprint(probes),
        # LoRA 启用集合标识（集合+文件身份，不含 scale）：只改 scale 不让显存结果过期。
        "lora_fp": str(lora_fp or ""),
    }


def cache_key(fp: dict) -> str:
    """模型 × 硬件 × 构建 × 探针 的完整缓存键（前端/测试/排障用）。"""
    fp = fp or {}
    return "|".join(str(fp.get(k) or "") for k in
                    ("model_fp", "hw_fp", "build", "probes", "lora_fp", "schema_version"))


def read_all() -> dict:
    try:
        data = json.loads(BENCH_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def put_entry(role: str, entry: dict) -> None:
    # 读-改-写要在一把锁里完成：两个标签页同时测速会互相覆盖；
    # 就地 write_text 被中断还会把整个 bench.json 写空（历史实测速度全丢）。
    try:
        atomicfile.update_json(BENCH_FILE, lambda data: data.__setitem__(role, entry))
    except OSError:
        pass


def merge_entry(role: str, patch: dict) -> None:
    """在保留旧字段的前提下合并一条记录（不会把 ``tps`` 等实测历史抹掉）。"""
    try:
        def _mutate(data):
            old = data.get(role)
            entry = dict(old) if isinstance(old, dict) else {}
            entry.update(patch)
            data[role] = entry
        atomicfile.update_json(BENCH_FILE, _mutate)
    except OSError:
        pass


def clear_tune(role: str) -> None:
    """回退公式基线后清掉精调记录与元数据（保留手动实测 tps）。"""
    try:
        def _mutate(data):
            entry = data.get(role)
            if not isinstance(entry, dict):
                return
            for key in ("tune", "last_tune", "tuned_build", "tuned_at", "tuned_fp"):
                entry.pop(key, None)
            data[role] = entry
        atomicfile.update_json(BENCH_FILE, _mutate)
    except OSError:
        pass


def tuned_record(entry: dict) -> dict:
    """从 bench 记录里取精调结果（没有返回空 dict）。"""
    if not isinstance(entry, dict):
        return {}
    record = entry.get("tune")
    if isinstance(record, dict):
        return record
    # 兼容：旧记录把 tuned_* 字段平铺在顶层
    if entry.get("tuned_build") or entry.get("tuned_at"):
        return {k: entry.get(k) for k in
                ("tuned_build", "tuned_at", "tuned_fp", "model_fp", "hw_fp",
                 "build", "probes", "schema_version") if entry.get(k) is not None}
    return {}


def stale_reasons(entry: dict, fp: dict) -> list[str]:
    """精调结果相对当前指纹是否过期；没有精调记录时返回空列表（不算过期）。

    只比精调记录自己的指纹：后来的手动测速会把顶层 ``build`` 等字段刷新，
    不能因此掩盖「精调结果来自旧构建」这件事。
    """
    rec = tuned_record(entry)
    if not rec:
        return []
    fp = fp or {}
    reasons: list[str] = []
    old_build = build_key(rec.get("build") or rec.get("tuned_build"))
    new_build = build_key(fp.get("build"))
    if old_build and new_build and old_build != new_build:
        reasons.append(f"llama.cpp 构建已变化（记录 {old_build} → 当前 {new_build}）")
    for key, label in (("model_fp", "模型文件"), ("hw_fp", "硬件/内存配置"),
                       ("probes", "测速探针版本"), ("lora_fp", "LoRA 启用集合/文件")):
        old_v = str(rec.get(key) or "")
        new_v = str(fp.get(key) or "")
        if old_v and new_v and old_v != new_v:
            reasons.append(f"{label}已变化")
    return reasons


def tune_entry(entry: dict, fingerprint: dict, baseline: dict, winner: dict,
               delta_pct: float, probes: dict, accepted: bool) -> dict:
    """构造要合并进 bench 记录的精调字段（顶层带指纹）。"""
    now = int(time.time())
    record = {
        "schema_version": SCHEMA_VERSION,
        "model_fp": fingerprint.get("model_fp", ""),
        "hw_fp": fingerprint.get("hw_fp", ""),
        "build": fingerprint.get("build", ""),
        "probes": fingerprint.get("probes", ""),
        "lora_fp": fingerprint.get("lora_fp", ""),
        "at": now,
        "accepted": bool(accepted),
        "delta_pct": round(float(delta_pct), 2),
        "baseline": baseline,
        "winner": winner,
        "probe_results": probes,
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "model_fp": record["model_fp"],
        "hw_fp": record["hw_fp"],
        "build": record["build"],
        "probes": record["probes"],
        "lora_fp": record["lora_fp"],
        "tuned_build": record["build"],
        "tuned_at": now,
        "tuned_fp": cache_key(fingerprint),
        "tune": record,
    }


def env_without_llama_args(env: dict | None = None) -> dict:
    """清掉 ``LLAMA_ARG_*``：它们会悄悄盖掉命令行参数（llama-autotune 的坑）。"""
    base = dict(os.environ if env is None else env)
    return {k: v for k, v in base.items() if not k.upper().startswith("LLAMA_ARG_")}
