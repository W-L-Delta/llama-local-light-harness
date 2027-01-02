# -*- coding: utf-8 -*-
"""只读硬件探测：nvidia-smi 显存（超时/解析/缓存/失败降级）+ RAM/磁盘。

探测只调用只读查询命令，不启动/停止 llama-server，不修改配置。
显存探测失败（无 nvidia-smi、超时、输出无法解析）时 vram 两项为 None，
由 ResourceGovernor 按「显存未知」走保守准入；结果字典保留来源、状态和错误。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from typing import Any, Callable

MIB = 1024 ** 2
DEFAULT_VRAM_TIMEOUT = 4.0
VRAM_CACHE_TTL = 5.0
VRAM_FAILURE_TTL = 15.0
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_VRAM_CACHE: dict[str, Any] = {"key": None, "at": 0.0, "data": None}
_VRAM_LOCK = threading.Lock()


def clear_vram_cache() -> None:
    """清空显存探测缓存（测试/手工刷新用）。"""
    with _VRAM_LOCK:
        _VRAM_CACHE.update(key=None, at=0.0, data=None)


def _number(text: Any) -> float | None:
    token = "".join(ch for ch in str(text or "") if ch.isdigit() or ch in ".-")
    try:
        return float(token)
    except ValueError:
        return None


def parse_nvidia_smi(text: Any) -> dict[str, Any]:
    """解析 ``name, memory.total, memory.used`` 的 CSV（无表头，MiB）。

    多张 GPU 时总量/可用量求和；空行、坏行、非正总量忽略；used 超总量按总量封顶。
    """
    gpus: list[dict[str, Any]] = []
    total_mb = 0.0
    used_mb = 0.0
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3:
            continue
        total = _number(parts[1])
        used = _number(parts[2])
        if total is None or used is None or total <= 0:
            continue
        used = min(total, max(0.0, used))
        gpus.append({"name": parts[0],
                     "total_bytes": int(total * MIB),
                     "used_bytes": int(used * MIB)})
        total_mb += total
        used_mb += used
    if not gpus:
        return {"ok": False, "error": "nvidia-smi 输出里没有可解析的 GPU 显存行",
                "gpus": [], "count": 0, "total_bytes": None, "used_bytes": None,
                "available_bytes": None}
    total_bytes = int(total_mb * MIB)
    used_bytes = min(total_bytes, int(used_mb * MIB))
    return {"ok": True, "error": "", "gpus": gpus, "count": len(gpus),
            "total_bytes": total_bytes, "used_bytes": used_bytes,
            "available_bytes": max(0, total_bytes - used_bytes)}


def _decode(raw: Any) -> str:
    if isinstance(raw, bytes):
        for encoding in ("utf-8", "gbk"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", "replace")
    return str(raw or "")


def _run_nvidia_smi(timeout: float) -> str:
    done = subprocess.run(
        ["nvidia-smi", "--query-gpu=name,memory.total,memory.used",
         "--format=csv,noheader,nounits"],
        capture_output=True, timeout=timeout, creationflags=_CREATE_NO_WINDOW)
    if done.returncode != 0:
        raise OSError(f"nvidia-smi 退出码 {done.returncode}")
    return _decode(done.stdout)


def probe_vram(*, runner: Callable[[float], str] | None = None,
               timeout: float = DEFAULT_VRAM_TIMEOUT,
               use_cache: bool = True) -> dict[str, Any]:
    """读一次显存；失败不抛异常，返回带 status/source/error 的结果。"""
    limit = max(0.05, float(timeout or DEFAULT_VRAM_TIMEOUT))
    key = (id(runner) if runner is not None else "default", round(limit, 3))
    now = time.time()
    with _VRAM_LOCK:
        cached = _VRAM_CACHE.get("data")
        ttl = VRAM_CACHE_TTL if isinstance(cached, dict) and cached.get("status") == "ok" \
            else VRAM_FAILURE_TTL
        if (use_cache and _VRAM_CACHE.get("key") == key and cached is not None
                and (now - float(_VRAM_CACHE.get("at") or 0.0)) < ttl):
            out = dict(cached)
            out["cached"] = True
            return out
    status, error, text = "ok", "", ""
    try:
        text = (runner or _run_nvidia_smi)(limit)
    except subprocess.TimeoutExpired:
        status, error = "timeout", f"nvidia-smi 超过 {limit:g}s 未返回"
    except FileNotFoundError as exc:
        status, error = "unavailable", f"找不到 nvidia-smi：{exc}"
    except OSError as exc:
        status, error = "unavailable", f"nvidia-smi 无法执行：{exc}"
    except Exception as exc:  # noqa: BLE001 - 探测失败必须降级而不是打断状态接口
        status, error = "unavailable", f"nvidia-smi 失败：{type(exc).__name__}: {exc}"
    data: dict[str, Any] = {
        "status": status, "source": "nvidia-smi", "total": None, "used": None,
        "available": None, "gpus": [], "error": error, "timeout_seconds": limit,
        "at": now, "cached": False,
    }
    if status == "ok":
        parsed = parse_nvidia_smi(text)
        if parsed.get("ok"):
            data.update(total=parsed["total_bytes"], used=parsed["used_bytes"],
                        available=parsed["available_bytes"], gpus=parsed["gpus"])
        else:
            data["status"] = "parse_error"
            data["error"] = str(parsed.get("error") or "显存输出解析失败")
    with _VRAM_LOCK:
        _VRAM_CACHE.update(key=key, at=now, data=dict(data))
    return data


def read_memory_bytes() -> tuple[int | None, int | None]:
    """系统物理内存总量/可用量（字节）；读不到返回 (None, None)。"""
    if os.name == "nt":
        try:
            import ctypes

            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None, None
            return int(status.ullTotalPhys), int(status.ullAvailPhys)
        except Exception:  # noqa: BLE001 - 探测失败回退保守并发
            return None, None
    try:
        page = int(os.sysconf("SC_PAGE_SIZE"))
        return (int(os.sysconf("SC_PHYS_PAGES")) * page,
                int(os.sysconf("SC_AVPHYS_PAGES")) * page)
    except (AttributeError, OSError, ValueError):
        return None, None


def probe_default(disk_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """RAM/磁盘/显存一次只读探测；显存失败不影响 RAM 与磁盘字段。"""
    ram_total, ram_available = read_memory_bytes()
    disk_total = disk_available = None
    try:
        usage = shutil.disk_usage(os.fspath(disk_path) if disk_path is not None else os.getcwd())
        disk_total, disk_available = int(usage.total), int(usage.free)
    except OSError:
        pass
    vram = probe_vram()
    return {
        "ram_total": ram_total, "ram_available": ram_available,
        "vram_total": vram.get("total"), "vram_available": vram.get("available"),
        "disk_total": disk_total, "disk_available": disk_available,
        "source": "windows-stdlib" if os.name == "nt" else "posix-stdlib",
        "vram_source": str(vram.get("source") or ""),
        "probe_detail": {"vram": dict(vram)},
    }


__all__ = ["DEFAULT_VRAM_TIMEOUT", "VRAM_CACHE_TTL", "VRAM_FAILURE_TTL", "clear_vram_cache",
           "parse_nvidia_smi", "probe_default", "probe_vram", "read_memory_bytes"]
