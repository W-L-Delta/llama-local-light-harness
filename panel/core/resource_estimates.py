# -*- coding: utf-8 -*-
"""资源需求估算（纯函数）：模型加载、Office/PDF 导出、归档与后台命令。

估算只读取参数与文件元数据，不启动进程、不写配置、不申请租约；真正的准入/排队/
拒绝由 ``resource_runtime``、``agent.resource_wire``、``background_jobs`` 与
``scheduler_exec`` 调 ResourceGovernor 完成。公式统一偏保守：元数据/探测缺失时
按可解释的上界回退，并把明细写进返回字典供状态与错误文案使用。
"""
from __future__ import annotations

import json
import os
import re
import zipfile
from pathlib import Path
from typing import Any, Mapping

MIB = 1024 ** 2
GIB = 1024 ** 3

# ---- [tools] resource_* 配置范围（后端校验与 UI 共用口径）----
POOL_CONFIG_KEYS = (
    "resource_read_pool", "resource_network_pool", "resource_exec_pool",
    "resource_heavy_pool", "resource_background_pool", "resource_storage_pool",
    "resource_model_pool", "resource_mcp_pool",
)
RESERVE_CONFIG_KEYS = (
    "resource_ram_reserve_mb", "resource_vram_reserve_mb", "resource_disk_reserve_mb",
)
BACKGROUND_CONFIG_KEYS = ("resource_background_ram_mb", "resource_background_ram_max_mb")
RESOURCE_CONFIG_RANGES: dict[str, tuple[int, int]] = {
    key: (0, 64) for key in POOL_CONFIG_KEYS
}
RESOURCE_CONFIG_RANGES.update({key: (0, 1048576) for key in RESERVE_CONFIG_KEYS})
RESOURCE_CONFIG_RANGES.update({
    "resource_background_ram_mb": (1, 4096),
    "resource_background_ram_max_mb": (1, 65536),
})
RESOURCE_CONFIG_KEYS = frozenset(RESOURCE_CONFIG_RANGES)

# ---- 后台/定时命令估算 ----
BACKGROUND_DEFAULT_RAM_MB = 32
BACKGROUND_MAX_RAM_MB = 512
BACKGROUND_RAM_MB_LIMIT = 4096
BACKGROUND_RAM_MAX_MB_LIMIT = 65536
SCHEDULER_LOG_CAP_BYTES = 8 * MIB
LOG_DIR_OVERHEAD_BYTES = 64 * 1024

# (命令片段匹配, 额外 MB, 展示名)。只做保守上界；普通 echo/ls 不命中。
_BG_RULES = (
    (r"(?:^|[\s;&|(])(?:pytest|unittest|ctest|npm\s+test|pnpm\s+test|yarn\s+test|"
     r"cargo\s+test|go\s+test|dotnet\s+test|make\s+(?:test|check))(?=$|[\s;&|)])", 256, "测试/校验"),
    (r"(?:^|[\s;&|(])(?:npm|pnpm|yarn)\s+(?:install|add|ci)(?=$|[\s;&|)])", 256, "包安装"),
    (r"(?:^|[\s;&|(])(?:pip|pip3|uv)\s+(?:install|sync)(?=$|[\s;&|)])", 256, "包安装"),
    (r"(?:^|[\s;&|(])(?:npm|pnpm|yarn)\s+(?:run\s+)?build(?=$|[\s;&|)])", 384, "构建"),
    (r"(?:^|[\s;&|(])(?:cargo|go|dotnet|mvn|gradle|msbuild|cmake|ninja|make)\b", 256, "构建"),
    (r"(?:^|[\s;&|(])(?:gcc|g\+\+|clang|cl|rustc|javac|tsc)(?=$|[\s;&|)])", 192, "编译"),
    (r"(?:^|[\s;&|(])(?:python|python3|py|node|ruby|php|java)(?=$|[\s;&|)])", 64, "解释器"),
    (r"(?:^|[\s;&|(])(?:ffmpeg|ffprobe)(?=$|[\s;&|)])", 384, "媒体转码"),
    (r"(?:^|[\s;&|(])(?:docker|podman|playwright|puppeteer|chrome|chromium|edge)(?=$|[\s;&|)])", 384, "容器/浏览器"),
    (r"(?:^|[\s;&|(])(?:7z|zip|unzip|tar|gzip|bzip2|xz)(?=$|[\s;&|)])", 128, "归档/压缩"),
    (r"(?:^|[\s;&|(])git\s+(?:clone|fetch|lfs|gc|repack)(?=$|[\s;&|)])", 128, "Git 大对象"),
)


def _int_or(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def background_settings(section: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """读取后台/定时命令估算的默认值与上限；非法值回退并记录 errors。"""
    errors: list[str] = []
    if section is None:
        try:
            from config import parse_conf

            values = parse_conf()
            section = values.get("tools") if isinstance(values, Mapping) else {}
        except Exception as exc:  # noqa: BLE001 - 配置读不出来时使用默认值
            section = {}
            errors.append(f"读取后台任务估算配置失败：{type(exc).__name__}: {exc}")
    if not isinstance(section, Mapping):
        section = {}
    defaults = {"default": BACKGROUND_DEFAULT_RAM_MB, "max": BACKGROUND_MAX_RAM_MB}
    specs = (
        ("resource_background_ram_mb", "default", 1, BACKGROUND_RAM_MB_LIMIT),
        ("resource_background_ram_max_mb", "max", 1, BACKGROUND_RAM_MAX_MB_LIMIT),
    )
    keys: dict[str, dict[str, Any]] = {}
    for key, which, lo, hi in specs:
        raw = section.get(key)
        text = "" if raw is None else str(raw).strip()
        item: dict[str, Any] = {"raw": text, "configured": bool(text), "error": ""}
        if text:
            try:
                value = int(text)
            except (TypeError, ValueError):
                item["error"] = "不是整数，回退默认值"
            else:
                if value < lo:
                    item["error"] = f"不能小于 {lo}，回退默认值"
                elif value > hi:
                    value = hi
                    item["error"] = f"超过上限 {hi}，按上限执行"
                if not item["error"]:
                    defaults[which] = value
        if item["error"]:
            errors.append(f"{key}: {item['error']}")
        keys[key] = item
    default_mb = defaults["default"]
    max_mb = max(default_mb, defaults["max"])
    return {"default_ram_mb": default_mb, "max_ram_mb": max_mb,
            "errors": errors, "keys": keys}


def estimate_background_job(command: Any, *, log_limit_bytes: Any = 1_000_000,
                            section: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """后台/定时命令的 RAM/disk 上界。

    RAM = 配置默认值 + 命令特征增量（测试/构建/解释器等），封顶于配置上限；
    disk = 日志输出上限 + 目录/取消标记开销。echo/ls 这类小命令只申请默认值，
    仍可立即执行；重命令在大内存压力下才排队。
    """
    settings = background_settings(section)
    text = str(command or "").lower()
    ram_mb = int(settings["default_ram_mb"])
    matched: list[str] = []
    for pattern, extra_mb, label in _BG_RULES:
        if re.search(pattern, text):
            ram_mb += int(extra_mb)
            matched.append(label)
    ram_mb = max(1, min(int(settings["max_ram_mb"]), ram_mb))
    disk = max(0, _int_or(log_limit_bytes, 0)) + LOG_DIR_OVERHEAD_BYTES
    return {"ram_bytes": ram_mb * MIB, "disk_bytes": disk, "ram_mb": ram_mb,
            "default_ram_mb": settings["default_ram_mb"],
            "max_ram_mb": settings["max_ram_mb"], "matched": matched,
            "errors": settings["errors"]}


# ---- 工具字节估算 ----
OFFICE_TOOLS = frozenset({
    "create_docx", "create_xlsx", "create_pptx",
    "edit_docx", "edit_xlsx", "edit_pptx", "export_pdf",
})
OFFICE_CREATE_TOOLS = frozenset({"create_docx", "create_xlsx", "create_pptx"})
OFFICE_EDIT_TOOLS = frozenset({"edit_docx", "edit_xlsx", "edit_pptx"})
_PAYLOAD_ARG_KEYS = (
    "content", "markdown", "csv", "blocks", "slides", "sheets", "operations", "ops",
    "set", "updates", "cells", "replace", "replacements", "placeholders", "tables",
    "title", "csv_name", "path", "output", "source", "input", "other", "a", "b",
)
IMAGE_ALLOWANCE_BYTES = 8 * MIB


def _safe_resolve(workspace: Any, raw: Any, level: Any) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        from core.paths import resolve_path

        return resolve_path(str(workspace or "."), text,
                            allow_outside=str(level or "").lower() == "full")
    except Exception:  # noqa: BLE001 - 路径不合法/越界时让工具自身报错
        return None


def _file_size(path: Path | None) -> int:
    if path is None:
        return 0
    try:
        return int(path.stat().st_size) if path.is_file() else 0
    except OSError:
        return 0


def _value_bytes(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value.encode("utf-8", "replace"))
    try:
        return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))
    except Exception:  # noqa: BLE001 - 序列化失败时退回字符串长度上界
        return len(str(value).encode("utf-8", "replace"))


def _args_payload_bytes(args: Mapping[str, Any]) -> int:
    return sum(_value_bytes(args.get(key)) for key in _PAYLOAD_ARG_KEYS)


def _image_refs(args: Mapping[str, Any]) -> int:
    count = 0
    for key in ("content", "markdown"):
        text = args.get(key)
        if isinstance(text, str):
            count += text.count("![")

    def walk(value: Any, depth: int = 0) -> int:
        if depth > 6:
            return 0
        if isinstance(value, Mapping):
            found = 1 if (value.get("type") == "image" or value.get("image")) else 0
            return found + sum(walk(item, depth + 1) for item in value.values())
        if isinstance(value, (list, tuple)):
            return sum(walk(item, depth + 1) for item in value)
        return 0

    for key in ("blocks", "slides", "operations", "ops"):
        count += walk(args.get(key))
    return max(0, count)


def _office_estimate(tool: str, args: Mapping[str, Any], workspace: Any,
                     level: Any) -> dict[str, Any]:
    payload = _args_payload_bytes(args)
    image_bytes = _image_refs(args) * IMAGE_ALLOWANCE_BYTES
    payload += image_bytes
    if tool == "export_pdf":
        source_raw = str(args.get("source") or args.get("input") or "").strip()
        output_raw = str(args.get("path") or args.get("output") or "").strip()
        if not source_raw and args.get("path") and args.get("output"):
            source_raw, output_raw = str(args.get("path")), str(args.get("output"))
        source = _safe_resolve(workspace, source_raw, level)
        output = _safe_resolve(workspace, output_raw, level)
        source_size = _file_size(source)
        dest_size = _file_size(output)
        suffix = source.suffix.lower() if source is not None else ""
        office_kind = suffix in (".docx", ".xlsx", ".pptx")
        html_bytes = payload + source_size * (8 if office_kind else 4)
        base_ram = (384 if office_kind else 160) * MIB
        ram = base_ram + html_bytes
        disk = 16 * MIB + source_size * 2 + html_bytes + dest_size
        return {"ram_bytes": int(ram), "disk_bytes": int(disk), "vram_bytes": 0,
                "tool": tool, "detail": {"kind": "export_pdf", "source_bytes": source_size,
                                          "dest_bytes": dest_size, "payload_bytes": payload,
                                          "image_bytes": image_bytes}}
    source_raw = str(args.get("path") or "").strip()
    output_raw = str(args.get("output") or "").strip() or source_raw
    source = _safe_resolve(workspace, source_raw, level)
    output = _safe_resolve(workspace, output_raw, level)
    source_size = _file_size(source)
    dest_size = _file_size(output)
    if tool in OFFICE_CREATE_TOOLS:
        ram = 48 * MIB + payload * 4
        disk = 16 * MIB + payload * 2 + dest_size
        kind = "office-create"
    else:
        ram = 64 * MIB + (source_size + dest_size + payload) * 2
        disk = 32 * MIB + source_size * 2 + dest_size * 2 + payload
        kind = "office-edit"
    return {"ram_bytes": int(ram), "disk_bytes": int(disk), "vram_bytes": 0,
            "tool": tool, "detail": {"kind": kind, "source_bytes": source_size,
                                      "dest_bytes": dest_size, "payload_bytes": payload,
                                      "image_bytes": image_bytes}}


def _archive_limits() -> tuple[int, int]:
    try:
        from tools_extra2_archive import MAX_ENTRIES, MAX_TOTAL_BYTES
    except Exception:  # noqa: BLE001 - 工具模块不可用时用保守默认
        MAX_ENTRIES, MAX_TOTAL_BYTES = 2000, 256 * MIB
    return int(MAX_ENTRIES), int(MAX_TOTAL_BYTES)


def _sum_sources(sources: list[str], workspace: Any, level: Any,
                 max_entries: int, max_total: int) -> tuple[int, int]:
    total = 0
    entries = 0
    seen: set[str] = set()

    def add_file(path: Path) -> bool:
        nonlocal total, entries
        if entries >= max_entries or total >= max_total:
            return False
        try:
            if path.is_symlink() or not path.is_file():
                return True
            size = int(path.stat().st_size)
        except OSError:
            return True
        total += max(0, size)
        entries += 1
        return total < max_total and entries < max_entries

    def walk(directory: Path) -> bool:
        nonlocal total, entries
        try:
            items = sorted(os.scandir(directory), key=lambda e: e.name.lower())
        except OSError:
            return True
        for item in items:
            if item.name.startswith(".tlh-sandbox-"):
                continue
            path = Path(item.path)
            if path.is_symlink():
                continue
            if item.is_dir(follow_symlinks=False):
                entries += 1
                if entries >= max_entries:
                    return False
                if not walk(path):
                    return False
            elif item.is_file(follow_symlinks=False):
                if not add_file(path):
                    return False
        return True

    for raw in sources:
        if entries >= max_entries or total >= max_total:
            break
        path = _safe_resolve(workspace, raw, level)
        if path is None or not path.exists() or path.is_symlink():
            continue
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            if not add_file(path):
                break
        elif path.is_dir():
            entries += 1
            if entries >= max_entries:
                break
            if not walk(path):
                break
    return min(total, max_total), min(entries, max_entries)


def _archive_estimate(args: Mapping[str, Any], workspace: Any, level: Any) -> dict[str, Any]:
    action = str(args.get("action") or "list").strip().lower()
    if action == "list":
        return {"ram_bytes": 0, "disk_bytes": 0, "vram_bytes": 0, "tool": "archive",
                "detail": {"kind": "archive-list"}}
    max_entries, max_total = _archive_limits()
    raw_path = str(args.get("path") or args.get("archive") or "").strip()
    if action == "extract":
        total = 0
        entries = 0
        target = _safe_resolve(workspace, raw_path, level)
        if target is not None and target.is_file():
            try:
                with zipfile.ZipFile(target, "r") as zf:
                    infos = zf.infolist()
                    entries = min(len(infos), max_entries)
                    for info in infos[:max_entries]:
                        if not info.is_dir():
                            total += max(0, int(info.file_size))
                        if total >= max_total:
                            total = max_total
                            break
            except Exception:  # noqa: BLE001 - 坏包由工具报错；估算退回 0
                total, entries = 0, 0
        ram = 32 * MIB + min(total, 64 * MIB) + entries * 2048
        disk = total + 4 * MIB
        return {"ram_bytes": int(ram), "disk_bytes": int(disk), "vram_bytes": 0,
                "tool": "archive", "detail": {"kind": "archive-extract", "entries": entries,
                                               "total_bytes": total}}
    if action == "create":
        raw_sources = args.get("sources")
        if raw_sources is None:
            raw_sources = args.get("source")
        if raw_sources is None:
            raw_sources = args.get("files")
        if isinstance(raw_sources, str):
            raw_sources = [raw_sources]
        if not isinstance(raw_sources, (list, tuple)):
            raw_sources = []
        sources = [str(item).strip() for item in raw_sources
                   if isinstance(item, str) and str(item).strip()]
        total, entries = _sum_sources(sources, workspace, level, max_entries, max_total)
        ram = 32 * MIB + min(total, 64 * MIB) + entries * 2048
        disk = total + 4 * MIB
        return {"ram_bytes": int(ram), "disk_bytes": int(disk), "vram_bytes": 0,
                "tool": "archive", "detail": {"kind": "archive-create", "entries": entries,
                                               "total_bytes": total}}
    return {"ram_bytes": 0, "disk_bytes": 0, "vram_bytes": 0, "tool": "archive",
            "detail": {"kind": "unknown"}}


def estimate_tool_bytes(tool: Any, args: Any, workspace: Any = "",
                        level: Any = "") -> dict[str, Any]:
    """executor 工具租约的字节上界；未知/失败返回 0（不阻断既有工具行为）。"""
    zero = {"ram_bytes": 0, "disk_bytes": 0, "vram_bytes": 0, "detail": {}}
    try:
        name = str(tool or "")
        data = args if isinstance(args, Mapping) else {}
        if name == "archive":
            return _archive_estimate(data, workspace, level)
        if name in OFFICE_TOOLS:
            return _office_estimate(name, data, workspace, level)
    except Exception:  # noqa: BLE001 - 估算失败不能挡住工具本身
        pass
    return zero


# ---- 模型加载估算 ----
def estimate_model_load(info: Any, meta: Any = None) -> dict[str, Any]:
    """模型加载的 RAM/VRAM 上界（字节）。

    公式：权重按 ``ngl``/``n_cpu_moe``/``cpu_moe`` 折 GPU/CPU；KV 用既有
    ``recommend.kv_cache_mb``（-c 是总量，槽位不重复乘 KV）；运行时余量包含
    计算缓冲、每槽固定开销与 15%/10% 比例余量；vision/draft/Engram/缓存也计入。
    GGUF 头不可读时使用 recommend 的保守 KV 回退；硬件探测缺失由
    ``resource_runtime.acquire_model_load`` 走 VRAM→RAM 的保守回退。
    """
    from core import recommend

    data = info if isinstance(info, Mapping) else {}
    meta_data = dict(meta) if isinstance(meta, Mapping) else {}
    layers = _int_or(meta_data.get("layers"), 0) or _int_or(data.get("layers"), 0)
    if layers <= 0:
        layers = recommend.DEFAULT_LAYERS
    meta_data["layers"] = layers
    ctx = max(512, _int_or(data.get("ctx"), 8192))
    slots = max(1, _int_or(data.get("parallel"), 1))
    ngl = _int_or(data.get("ngl"), layers)
    ctk = str(data.get("ctk") or "f16").strip().lower() or "f16"
    ctv = str(data.get("ctv") or "f16").strip().lower() or "f16"
    ubatch = _int_or(data.get("ubatch_size"), 512) or 512

    main_bytes = _int_or(data.get("size"), 0)
    if main_bytes <= 0:
        main_bytes = _int_or(data.get("weights_size"), 0)
    engram_mode = str(data.get("engram_mode") or "").strip().lower()
    engram_bytes = _int_or(data.get("engram_size"), 0) if engram_mode else 0
    vision_on = bool(data.get("vision"))
    mmproj_bytes = _int_or(data.get("mmproj_size"), 0) if vision_on else 0
    mtp_on = bool(data.get("mtp"))
    draft_file_bytes = _int_or(data.get("mtp_size"), 0) if mtp_on else 0
    known = main_bytes > 0

    experts = _int_or(meta_data.get("experts"), 0) or _int_or(data.get("experts"), 0)
    if bool(data.get("cpu_moe")):
        nmoe = layers
    else:
        nmoe = max(0, min(layers, _int_or(data.get("n_cpu_moe"), 0)))
    share = recommend.gpu_share(ngl, layers, nmoe=nmoe, experts=experts)
    kv_total_mb = float(recommend.kv_cache_mb(meta_data, ctx, ctk, ctv, ubatch_size=ubatch))
    kv_share = min(1.0, max(0.0, ngl / float(max(1, layers))))
    buffer_mb = float(recommend.compute_buffer_mb(ctx, meta_data))
    moe_cache_mb = max(0.0, float(_int_or(data.get("moe_cache_mib"), 0)))

    main_mb = (main_bytes + engram_bytes) / MIB
    mmproj_mb = mmproj_bytes / MIB
    draft_file_mb = draft_file_bytes / MIB
    draft_gpu_mb = float(recommend.mtp_mb(data, meta_data, ctx)) if mtp_on else 0.0
    mmproj_gpu_mb = mmproj_mb if ngl > 0 else 0.0
    mmproj_cpu_mb = 0.0 if ngl > 0 else mmproj_mb
    draft_cpu_mb = max(0.0, draft_file_mb - draft_gpu_mb)

    # LoRA：已启用项（含 scale=0、旧式 extra_args 里的 --lora*）按文件大小全额保守计入
    # 显存上界；RAM 上界也按全额另计（两者是独立预算，宁可高估不低估显存）。
    lora = data.get("lora_budget") if isinstance(data.get("lora_budget"), Mapping) else None
    if lora is None and (data.get("lora_enabled") or data.get("extra_args")):
        from core import lora_budget

        try:
            role = str(data.get("role") or "").strip().lower() or "base"
            section = "gpu" if role == "base" else role
            fake = {section: {
                "lora_enabled": ",".join(str(x) for x in (data.get("lora_enabled") or [])),
                "lora_scales": json.dumps(data.get("lora_scales") or {}, ensure_ascii=False),
                "extra_args": str(data.get("extra_args") or ""),
            }}
            lora = lora_budget.role_budget(fake, role)
        except lora_budget.LoraBudgetError:
            raise
    lora_bytes = int((lora or {}).get("total_bytes") or 0)
    lora_mb = lora_bytes / MIB
    weights_gpu_mb = main_mb * share + mmproj_gpu_mb + draft_gpu_mb + lora_mb
    weights_cpu_mb = main_mb * (1.0 - share) + mmproj_cpu_mb + draft_cpu_mb + lora_mb
    kv_gpu_mb = kv_total_mb * kv_share
    kv_cpu_mb = kv_total_mb - kv_gpu_mb
    gpu_core_mb = weights_gpu_mb + kv_gpu_mb + buffer_mb + moe_cache_mb
    gpu_margin_mb = max(128.0, gpu_core_mb * 0.15)
    ram_base_mb = 128.0 + 8.0 * slots
    ram_core_mb = weights_cpu_mb + kv_cpu_mb + ram_base_mb
    ram_margin_mb = max(64.0, ram_core_mb * 0.10)
    vram_mb = gpu_core_mb + gpu_margin_mb
    ram_mb = ram_core_mb + ram_margin_mb

    physical_weights = main_bytes + engram_bytes + mmproj_bytes + draft_file_bytes + lora_bytes
    return {
        "known": known,
        "role": str(data.get("role") or ""),
        "weights_bytes": int(physical_weights),
        "kv_bytes": int(kv_total_mb * MIB),
        "runtime_bytes": int((buffer_mb + gpu_margin_mb + ram_base_mb + ram_margin_mb) * MIB),
        "ram_bytes": int(ram_mb * MIB),
        "vram_bytes": int(vram_mb * MIB),
        "disk_bytes": 0,
        "slots": slots,
        "ctx": ctx,
        "layers": layers,
        "ngl": ngl,
        "ctk": ctk,
        "ctv": ctv,
        "gpu_share": round(share, 4),
        "weights_gpu_mb": round(weights_gpu_mb, 1),
        "weights_cpu_mb": round(weights_cpu_mb, 1),
        "kv_total_mb": round(kv_total_mb, 1),
        "kv_gpu_mb": round(kv_gpu_mb, 1),
        "kv_cpu_mb": round(kv_cpu_mb, 1),
        "buffer_mb": round(buffer_mb, 1),
        "runtime_gpu_mb": round(buffer_mb + gpu_margin_mb, 1),
        "runtime_ram_mb": round(ram_base_mb + ram_margin_mb, 1),
        "moe_cache_mb": round(moe_cache_mb, 1),
        "lora_bytes": lora_bytes,
        "lora_mb": round(lora_mb, 1),
        "lora_digest": str((lora or {}).get("fingerprint") or ""),
        "ram_mb": round(ram_mb, 1),
        "vram_mb": round(vram_mb, 1),
        "fallback_kv": not bool(
            meta_data.get("heads") and meta_data.get("embd") and meta_data.get("layers")),
    }
