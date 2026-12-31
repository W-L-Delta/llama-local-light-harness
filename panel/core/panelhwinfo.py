"""显存 / 内存探测与估算、GPU 进程占用（从 app.py 抽出）。

只依赖 subprocess/nvidia-smi 与 panelpaths 里的常量，不反向依赖进程管理。
"""
from __future__ import annotations

import csv
import ctypes
import io
import json
import os
import re
import subprocess
import time
from pathlib import Path

from config import PANEL_DIR, cfg_get
from core import atomicfile
from core.engram import budget as engram_budget
from core.gguf import gguf_meta
from core.panelpaths import CREATE_NO_WINDOW, IS_WIN
from core.recommend import kv_cache_mb, mtp_mb

def decode_bytes(b: bytes) -> str:
    for enc in ("utf-8", "gbk"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


VRAM_CACHE = PANEL_DIR / "data" / "pool-vram.json"


_NMOE_RE = re.compile(r"--n-cpu-moe(?:=|\s+)(\d+)")
_NMOE_FLAG_RE = re.compile(r"--n-cpu-moe(?:\s|=|$)")


def _extra_args(values: dict, role: str) -> str:
    section = "gpu" if role == "base" else role
    return str(cfg_get(values, section, "extra_args", "") or "")


def _nmoe_count(extra: str) -> int | None:
    """解析 ``--n-cpu-moe`` 的层数。

    None = 没有这个参数；-1 = 有 flag 但没带值（配置写坏了，按全部专家下 CPU 保守估）。
    """
    m = _NMOE_RE.search(extra or "")
    if m:
        return int(m.group(1))
    return -1 if _NMOE_FLAG_RE.search(extra or "") else None


def _conf_truthy(values: dict, role: str, key: str) -> bool:
    """卡段的一等布尔字段（W7-07：``cpu_moe`` 等），跟启动器同一口径。"""
    section = "gpu" if role == "base" else role
    return str(cfg_get(values, section, key, "false") or "").strip().lower() in (
        "true", "1", "yes", "on")


def _conf_nmoe(values: dict, role: str) -> int:
    """卡段的 ``n_cpu_moe``（0 = 不启用）。"""
    section = "gpu" if role == "base" else role
    try:
        return int(str(cfg_get(values, section, "n_cpu_moe", "0") or "0").strip())
    except (TypeError, ValueError):
        return 0


def _conf_moe_cache_mib(values: dict, role: str) -> int:
    """卡段/``[server]`` 的 ``moe_cache_mib``（CEN-01，0 = 不启用）。"""
    section = "gpu" if role == "base" else role
    raw = cfg_get(values, section, "moe_cache_mib", "")
    if str(raw or "").strip() == "":
        raw = cfg_get(values, "server", "moe_cache_mib", "0")
    try:
        return max(0, int(str(raw or "0").strip()))
    except (TypeError, ValueError):
        return 0


def _extra_moe_cache_mib(values: dict, role: str) -> int | None:
    """extra_args 里手写的 ``--moe-cache-mib``（启动器手写优先）。"""
    m = re.search(r"--moe-cache-mib(?:=|\s+)(\d+)", _extra_args(values, role) or "")
    return int(m.group(1)) if m else None


def _model_layers(info: dict) -> int:
    """模型层数：优先用调用方给的，其次读 GGUF 头（gguf_meta 自己带缓存）。"""
    try:
        layers = int((info or {}).get("layers") or 0)
    except (TypeError, ValueError):
        layers = 0
    if layers > 0:
        return layers
    try:
        meta = gguf_meta(str((info or {}).get("path") or ""))
        return int((meta or {}).get("layers") or 0)
    except Exception:  # noqa: BLE001
        return 0


def _moe_weights_split(values: dict, role: str, info: dict) -> tuple[float, float, float]:
    """MoE 卸载时权重怎么分：(GPU 占比, 内存占比, 内存侧 KV 的层数基准)。

    - ``--cpu-moe`` / ``--override-tensor`` / 卡段 ``cpu_moe = true``：专家整块下 CPU，
      沿用实测口径（GPU 约文件体积的 5%，内存约 90%；KV 层数基准保持原来的 48 层经验值）。
    - ``--n-cpu-moe N`` / 卡段 ``n_cpu_moe = N``：只有前 N 层的专家下 CPU，按 N/层数
      线性折算——比例 1 时正好退化成 ``--cpu-moe`` 的 0.05/0.9；注意力/输出层仍按比例留在 GPU。
    """
    extra = _extra_args(values, role)
    layers = _model_layers(info)
    if (_conf_truthy(values, role, "cpu_moe") or "--cpu-moe" in extra
            or "--override-tensor" in extra):
        return 0.05, 0.9, 48.0
    conf_nmoe = _conf_nmoe(values, role)
    nmoe = conf_nmoe if conf_nmoe > 0 else _nmoe_count(extra)
    if nmoe is None:
        return 1.0, 0.0, 0.0
    ratio = 1.0
    if nmoe >= 0 and layers > 0:
        ratio = max(0.0, min(1.0, nmoe / float(layers)))
    return max(0.05, 1.0 - 0.95 * ratio), 0.9 * ratio, float(layers or 48)


def estimate_vram_mb(values: dict, role: str, info: dict) -> int:
    """粗估某个实例占多少显存。

    以前这里用的是 `(ctx/1024) * ngl * 0.45` 的经验公式，和 `recommend.kv_cache_mb()`
    的字节级公式在 q8_0 下差约 2.4 倍，控制台于是同时存在两个互相矛盾的 KV 数字
    （审计 P1-2）。现在统一走 `kv_cache_mb()`，只按「实际留在 GPU 的层」折 KV。
    """
    ctx = int(info.get("ctx") or 0)
    ngl = int(info.get("ngl") or 0)
    meta = dict(gguf_meta(str(info.get("path") or "")) or {})
    layers = int(meta.get("layers") or 0) or _model_layers(info)
    if layers > 0 and not meta.get("layers"):
        # 模型卡已知层数时喂回 meta：否则 kv_cache_mb 的兜底公式按 32 层算，
        # 和「同一口径」的要求正好相反（读不到 GGUF 头的老模型卡会低估 KV）。
        meta["layers"] = layers
    ctk = str(info.get("ctk") or "q8_0")
    ctv = str(info.get("ctv") or "q8_0")
    kv_mb = kv_cache_mb(meta, ctx, ctk, ctv)
    if layers > 0 and ngl < layers:
        kv_mb *= ngl / layers
    gpu_frac, _, _ = _moe_weights_split(values, role, info)
    # Engram（W3-05）：按 ssd/ram/vram 拆预算；没配置时 budget() 退回「表当普通权重」的旧口径
    split = engram_budget(info)
    weights_mb = split["weights_mb"] * gpu_frac
    cache_mb = _extra_moe_cache_mib(values, role)
    if cache_mb is None:
        cache_mb = _conf_moe_cache_mib(values, role)
    return int(weights_mb + kv_mb + split["gpu_mb"]
               + mtp_mb(info, meta, ctx) + max(0, cache_mb))


def estimate_ram_mb(values: dict, role: str, info: dict) -> int:
    """粗估某个实例占多少系统内存。

    - MoE 专家下 CPU：专家权重按 ``--n-cpu-moe N``（N/层数）或 ``--cpu-moe``
      （整块 90%）放在内存里，没上 GPU 的层 KV 也在内存里
    - 普通模型：权重走 mmap（页面缓存，可回收），只按 10% 计工作集
    """
    split = engram_budget(info)
    size_mb = split["weights_mb"]
    ctx = float(info.get("ctx") or 0)
    ngl = float(info.get("ngl") or 0)
    _, ram_frac, kv_layers = _moe_weights_split(values, role, info)
    if ram_frac > 0:
        weights = size_mb * ram_frac
        kv = (ctx / 1024.0) * max(0.0, kv_layers - ngl) * 0.45
    else:
        weights = size_mb * 0.1
        kv = 0.0
    return int(weights + kv + split["ram_mb"])


def load_vram_cache() -> dict:
    try:
        data = json.loads(VRAM_CACHE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def vram_cache_measured(port: int) -> dict:
    """兼容旧版纯整数缓存 {port: mb} 与新版 {port: {vram, ram}}。"""
    entry = load_vram_cache().get(str(port))
    if isinstance(entry, dict):
        return {"vram": int(entry.get("vram") or 0), "ram": int(entry.get("ram") or 0)}
    if isinstance(entry, (int, float)):
        return {"vram": int(entry), "ram": 0}
    return {"vram": 0, "ram": 0}


def save_vram_cache(data: dict) -> None:
    try:
        atomicfile.write_json(VRAM_CACHE, data)
    except OSError:
        pass


def gpu_process_mem(force: bool = False) -> dict:
    """每个 PID 的显存占用（MiB）。取不到就返回空字典。同样缓存，避免轮询时反复拉 nvidia-smi。"""
    now = time.time()
    if not force and _GPUP_CACHE["at"] and (now - _GPUP_CACHE["at"]) < GPU_TTL:
        return _GPUP_CACHE["data"]
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True, timeout=6, creationflags=CREATE_NO_WINDOW)
    except Exception:  # noqa: BLE001
        out = None
    mem = {}
    if out is not None:
        for line in decode_bytes(out.stdout).splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                mem[int(parts[0])] = int(parts[1])
    _GPUP_CACHE["at"] = now
    _GPUP_CACHE["data"] = mem
    return mem


_CH_CACHE = {"at": 0.0, "data": None}


def _linux_process_names(pids) -> dict:
    out = {}
    for pid in pids:
        try:
            comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            comm = ""
        if comm:
            out[pid] = comm
            continue
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            continue
        args = [a for a in raw.decode("utf-8", "replace").split("\0") if a]
        if args:
            out[pid] = os.path.basename(args[0])
    return out


def _windows_process_names(pids) -> dict:
    try:
        done = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                              timeout=8, creationflags=CREATE_NO_WINDOW)
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    try:
        for row in csv.reader(io.StringIO(decode_bytes(done.stdout))):
            if len(row) < 2:
                continue
            try:
                pid = int(row[1].strip())
            except (TypeError, ValueError):
                continue
            if pid in pids and row[0].strip():
                out[pid] = row[0].strip()
    except Exception:  # noqa: BLE001
        return out
    return out


_PROC_NAME_CACHE = {"at": 0.0, "key": frozenset(), "data": {}}
PROC_NAME_TTL = 15.0


def process_names(pids, force: bool = False) -> dict:
    """把 PID 解析成进程名（pid→name，取不到的 PID 不放进结果）。

    nvidia-smi 的 compute-apps 只给 PID，界面需要名字才好认。这里只做展示，
    不参与「是不是本机服务」的判断——那个必须按 PID 排除。Windows 一次
    ``tasklist`` 批量解析，Linux 读 /proc/<pid>/comm（再退 cmdline）。
    结果缓存 15 秒：/api/tuning-reference 接口保留供手动/兼容调用，当前没有前端
    定时轮询；不缓存时每次调用都会重新拉一遍进程表。
    """
    wanted = set()
    for raw in pids or ():
        try:
            pid = int(raw)
        except (TypeError, ValueError):
            continue
        if pid > 0:
            wanted.add(pid)
    if not wanted:
        return {}
    now = time.time()
    cache = _PROC_NAME_CACHE
    if (not force and cache["key"] and (now - cache["at"]) < PROC_NAME_TTL
            and wanted <= cache["key"]):
        return {pid: cache["data"][pid] for pid in wanted if pid in cache["data"]}
    found = _linux_process_names(wanted) if not IS_WIN else _windows_process_names(wanted)
    cache["at"] = now
    cache["key"] = frozenset(wanted)
    cache["data"] = dict(found)
    return found


def memory_channels(force: bool = False) -> dict:
    """内存通道数与理论带宽（GB/s）。

    MoE 把专家放 CPU 时，真正的瓶颈是内存带宽：单通道和双通道能差一倍，
    所以估算必须知道这个数。探不到就返回 count=0，调用方回退到保守系数。

    返回 {count, speed_mts, bandwidth_gbs, source}
    """
    import subprocess
    import time as _t

    if not force and _CH_CACHE["data"] and _t.time() - _CH_CACHE["at"] < 600:
        return dict(_CH_CACHE["data"])
    out = {"count": 0, "speed_mts": 0, "bandwidth_gbs": 0.0, "source": "unknown"}
    try:
        if IS_WIN:
            ps = ("Get-CimInstance Win32_PhysicalMemory | "
                  "Select-Object Capacity,Speed | ConvertTo-Json -Compress")
            done = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                  capture_output=True, text=True, timeout=8,
                                  creationflags=CREATE_NO_WINDOW)
            import json as _json
            raw = (done.stdout or "").strip() or "[]"
            rows = _json.loads(raw)
            if isinstance(rows, dict):
                rows = [rows]
            rows = [r for r in rows if int(r.get("Capacity") or 0) > 0]
            if rows:
                out["count"] = len(rows)
                speeds = [int(r.get("Speed") or 0) for r in rows if int(r.get("Speed") or 0) > 0]
                out["speed_mts"] = max(speeds) if speeds else 0
                out["source"] = "Win32_PhysicalMemory"
        else:
            done = subprocess.run(["dmidecode", "-t", "memory"],
                                  capture_output=True, text=True, timeout=6)
            if done.returncode == 0:
                size = speed = 0
                cnt = 0
                for line in done.stdout.splitlines():
                    s = line.strip()
                    if s.startswith("Size:") and "No Module" not in s and "Unknown" not in s:
                        cnt += 1
                    elif s.startswith("Speed:") and "MT/s" in s:
                        try:
                            speed = max(speed, int(s.split()[1]))
                        except (IndexError, ValueError):
                            pass
                size = cnt
                if size:
                    out.update(count=size, speed_mts=speed, source="dmidecode")
    except Exception:  # noqa: BLE001
        pass
    if out["count"] and out["speed_mts"]:
        # DDR: 带宽 = MT/s × 8 Byte × 通道数 / 1000
        out["bandwidth_gbs"] = round(out["speed_mts"] * 8 * out["count"] / 1000.0, 1)
    _CH_CACHE["at"] = _t.time()
    _CH_CACHE["data"] = dict(out)
    return out


def parse_meminfo(text):
    """把 /proc/meminfo 的文本解析成 {字段: 字节}。

    单独拆出来是为了能在 Windows 开发机上直接单测（不读真 /proc、不打桩 Path）。
    带 ``kB`` 单位的按 1024 换算；HugePages_* 这类纯计数保持原值。
    """
    out = {}
    for line in str(text or "").splitlines():
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        parts = rest.split()
        if not parts:
            continue
        try:
            n = int(parts[0])
        except ValueError:
            continue
        unit = parts[1].lower() if len(parts) > 1 else ""
        out[key.strip()] = n * 1024 if unit == "kb" else n
    return out


def memory_info(pid: int = 0):
    """系统内存占用（GB）+ llama-server 进程工作集，用于面板的内存条。

    返回里既有 ``used_gb``（total − MemAvailable，**不可回收**的部分）也有
    ``cached_gb``（MemAvailable − MemFree，可回收的 page cache，mmap 的模型文件
    就落在这里）。只报 used 会让人误以为内存没被用：mmap 时模型页全在 cache 里，
    used 一直很低、条子却快满了（F-02）。
    """
    info = {
        "total_gb": 0.0, "used_gb": 0.0, "percent": 0, "proc_gb": 0.0,
        "available_gb": 0.0, "free_gb": 0.0, "cached_gb": 0.0,
    }
    gb = 1024.0 ** 3
    if not IS_WIN:
        try:
            vals = parse_meminfo(Path("/proc/meminfo").read_text())
            total = vals.get("MemTotal", 0)
            free = vals.get("MemFree", 0)
            avail = vals.get("MemAvailable", free)
            if total:
                info["total_gb"] = round(total / gb, 1)
                # used 口径保持不变（total - available）：调参预算 / 常驻增量都按它算
                info["used_gb"] = round((total - avail) / gb, 1)
                info["available_gb"] = round(avail / gb, 1)
                info["free_gb"] = round(free / gb, 1)
                info["cached_gb"] = round(max(0, avail - free) / gb, 1)
                info["percent"] = int(round((total - avail) * 100.0 / total))
            if pid:
                for line in Path(f"/proc/{int(pid)}/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        info["proc_gb"] = round(int(line.split()[1]) * 1024 / gb, 1)
                        break
        except Exception:
            pass
        return info
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            info["total_gb"] = round(st.ullTotalPhys / gb, 1)
            info["used_gb"] = round((st.ullTotalPhys - st.ullAvailPhys) / gb, 1)
            info["available_gb"] = round(st.ullAvailPhys / gb, 1)
            info["free_gb"] = round(st.ullAvailPhys / gb, 1)
            # Windows 的 standby 列表没有等价于 MemAvailable 的便宜接口；
            # 保持 0，前端就不画「可回收缓存」段（Linux 才有）。
            info["cached_gb"] = 0.0
            info["percent"] = int(st.dwMemoryLoad)
    except Exception:
        pass

    if pid:
        try:
            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if handle:
                try:
                    counters = PROCESS_MEMORY_COUNTERS()
                    counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                    if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                        info["proc_gb"] = round(counters.WorkingSetSize / gb, 2)
                finally:
                    ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass
    return info

def gpu_info(force: bool = False):
    """GPU 名称/总显存/已用显存。缓存 2.5s：面板每 2.5s 轮询，不缓存等于一直拉 nvidia-smi。

    需要精确读数的地方（测显存增量、一键推荐）传 force=True。
    """
    now = time.time()
    if not force and _GPU_CACHE["at"] and (now - _GPU_CACHE["at"]) < GPU_TTL:
        return _GPU_CACHE["data"]
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4, creationflags=CREATE_NO_WINDOW,
        )
        line = out.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        data = {"name": parts[0], "total_mb": int(float(parts[1])), "used_mb": int(float(parts[2]))}
    except Exception:
        data = None
    _GPU_CACHE["at"] = now
    _GPU_CACHE["data"] = data
    return data

_GPU_CACHE = {"at": 0.0, "data": None}
_GPUP_CACHE = {"at": 0.0, "data": {}}
GPU_TTL = 2.5
