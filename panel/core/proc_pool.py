"""多模型常驻池：配置解析、端口分配与探测、实例状态与启停命令。"""
from __future__ import annotations

import re
import subprocess

from config import PANEL_DIR, cfg_get, parse_conf
from core.panelhwinfo import (decode_bytes, estimate_ram_mb, estimate_vram_mb,
                              gpu_process_mem, vram_cache_measured)
from core.panelpaths import CREATE_NO_WINDOW, IS_WIN, LAUNCHER, SCRIPTS
from core.proc_panel import pid_is_llama_server
from core.proc_server import health, launcher_cmd, server_port
from models import all_roles, as_int, build_models

POOL_PORT_BASE = 8081          # 多模型常驻：实例端口从这里开始分配


def pool_cfg(values: dict) -> dict:
    """[pool] 段：多模型常驻的开关、常驻集合、端口起点与固定端口映射。

    读侧也要防御（B-09）：`[pool] ports` 可能来自手改 ini 或旧版/写坏的配置，
    这里统一过滤——端口只收 1..65535、同端口只留先出现的角色（其余走自动补位）、
    排除 `[server] port`（单实例端口，常驻模式也不该被占）。非法项直接忽略，
    不能让 99999/重复端口原样传给启动器直到启动失败才暴露。
    """
    models = [x.strip().lower() for x in
              cfg_get(values, "pool", "models", "").split(",") if x.strip()]
    known = all_roles(values)
    clean = []
    for role in models:
        if role in known and role not in clean:   # 去重保序：重复项会让端口错位
            clean.append(role)
    base = as_int(cfg_get(values, "pool", "port_base", str(POOL_PORT_BASE)), POOL_PORT_BASE)
    base = max(1024, min(base, 65000))
    # 端口冲突要按生效值算；pool_cfg 自己不能反过来调 pool_port_map（会递归）
    reserved = server_port(values)
    ports = {}
    used: set[int] = set()
    for item in cfg_get(values, "pool", "ports", "").split(","):
        role, _, port = item.partition(":")
        role = role.strip().lower()
        port = port.strip()
        if not (role and port.isdigit()):
            continue
        num = int(port)
        if not 1 <= num <= 65535:
            continue
        if num == reserved:
            continue
        if role in ports or num in used:
            continue
        ports[role] = num
        used.add(num)
    # 只保留还在集合里的角色：删掉的槽位不能继续占端口
    ports = {r: p for r, p in ports.items() if r in clean}
    return {
        "enabled": cfg_get(values, "pool", "enabled", "false").strip().lower() in ("true", "1", "yes", "on"),
        "models": clean,
        "port_base": base,
        "ports": ports,
    }


def pool_port_map(values: dict) -> dict:
    """常驻实例的端口：优先用 [pool] ports 里记下的固定映射。

    没有映射的角色（老配置 / 刚开常驻）按 port_base 顺序补，跳过已映射的、
    单实例的、以及比上限还大的端口。分配只在改配置时落盘（plan_pool_ports），
    这里的兜底保证「配置没写 ports」也能跑，且不会因为集合增删就漂移。
    """
    cfg = pool_cfg(values)
    out = dict(cfg["ports"])
    used = set(out.values()) | {server_port(values)}
    next_port = cfg["port_base"]
    for role in cfg["models"]:
        if role in out:
            continue
        while next_port in used and next_port < 65000:
            next_port += 1
        out[role] = next_port
        used.add(next_port)
        next_port += 1
    return out


def plan_pool_ports(values: dict, models: list[str], port_base: int | None = None,
                    reassign: bool = False) -> dict:
    """算出新集合的端口映射（只在改 [pool] 配置时调用）。

    默认保住幸存角色的老端口，只给新角色找空位；``reassign=True``（改了
    port_base）时全部按新起点重排。会 bind 探测排除被别的程序占着的端口。
    """
    cfg = pool_cfg(values)
    base = cfg["port_base"] if port_base is None else max(1024, min(int(port_base), 65000))
    keep = {} if reassign else pool_port_map(values)
    out: dict[str, int] = {}
    used = {server_port(values)}
    for role in models:
        port = keep.get(role)
        if port and port not in used:
            out[role] = port
            used.add(port)
    next_port = base
    for role in models:
        if role in out:
            continue
        while next_port in used or port_in_use(next_port):
            next_port += 1
            if next_port > 65535:
                # 没有上界时这里会一直加到 socket.bind 抛 OverflowError（审计 P2-8）
                raise ValueError(
                    "没有可用端口：常驻实例太多或 port_base 太靠后，"
                    "请在控制台把 [pool] port_base 调小")
        out[role] = next_port
        used.add(next_port)
        next_port += 1
    return {role: out[role] for role in models}


def pool_ports_text(ports: dict) -> str:
    """端口映射写回 [pool] ports 的格式：role:port,role:port"""
    return ",".join(f"{role}:{port}" for role, port in ports.items())


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """端口是否已被占用（能 bind 成功就算空闲）。非法端口一律按「占用」处理。"""
    import socket as _socket
    try:
        port = int(port)
    except (TypeError, ValueError):
        return True
    if not (1 <= port <= 65535):
        return True
    sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        return False
    except (OSError, OverflowError):
        return True
    finally:
        try:
            sock.close()
        except OSError:
            pass


def port_owner_hint(port: int) -> str:
    """尽力找出占用端口的进程名/PID（找不到就返回空串）。"""
    if IS_WIN:
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True,
                                 timeout=8, creationflags=CREATE_NO_WINDOW)
            text = decode_bytes(out.stdout)
            for line in text.splitlines():
                if f":{port} " in line and "LISTENING" in line.upper():
                    pid = line.split()[-1]
                    if pid.isdigit():
                        name = ""
                        try:
                            p = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                                               capture_output=True, timeout=8,
                                               creationflags=CREATE_NO_WINDOW)
                            parts = decode_bytes(p.stdout).split()
                            name = parts[0] if parts else ""
                        except Exception:  # noqa: BLE001
                            pass
                        return f"{name} (PID {pid})".strip()
        except Exception:  # noqa: BLE001
            return ""
        return ""
    try:
        out = subprocess.run(["ss", "-ltnp"], capture_output=True, timeout=8)
        text = decode_bytes(out.stdout)
        for line in text.splitlines():
            if f":{port} " in line or line.rstrip().endswith(f":{port}"):
                m = re.search(r'\("([^"]+)",pid=(\d+)', line)
                if m:
                    return f"{m.group(1)} (PID {m.group(2)})"
    except Exception:  # noqa: BLE001
        pass
    return ""


def pool_instance_info(values: dict) -> dict:
    cfg = pool_cfg(values)
    enabled = bool(cfg["enabled"])
    ports = pool_port_map(values)
    models = build_models(values)
    # 常驻关着就不做任何端口探测：以前每次 /api/state 都会对 8081 这类没监听的端口
    # 做连接尝试，白等几百毫秒。仍返回条目（running=False），前端显示逻辑不变。
    mem = gpu_process_mem() if enabled else {}
    out = {}
    for role, port in ports.items():
        info = models.get(role) or {}
        alive = health(port) if enabled else False
        pid = 0
        try:
            raw = (PANEL_DIR.parent / "logs" / f"llama-server-{port}.pid")
            pid = int(raw.read_text(encoding="utf-8-sig").strip())
        except (OSError, ValueError):
            pid = 0
        # PID 文件可能是上次运行的残留：只有「实例在跑」且「这个 PID 确实是 llama-server」
        # 才认它。否则拿残留 PID 去查显存，会把浏览器/游戏的占用报成实例占用（审计 P1-1）。
        if not (alive and pid > 0 and pid_is_llama_server(pid)):
            pid = 0
        # 端口探测只做一次：以前 port_busy 与 port_owner 各调一次 port_in_use，
        # 没运行时每轮 /api/state 就多两次 bind + 一次 netstat/tasklist（审计 P2-1）。
        busy = bool(enabled and (not alive) and port_in_use(port))
        owner = port_owner_hint(port) if busy else ""
        out[role] = {
            "role": role,
            "port": port,
            "base": f"http://127.0.0.1:{port}",
            "running": bool(alive),
            "pid": pid,
            "vram_mb": mem.get(pid, 0) if pid else 0,
            "vram_est_mb": estimate_vram_mb(values, role, info),
            "vram_measured_mb": vram_cache_measured(port)["vram"],
            "ram_est_mb": estimate_ram_mb(values, role, info),
            "ram_measured_mb": vram_cache_measured(port)["ram"],
            "port_busy": busy,
            "port_owner": owner,
            "label": info.get("label") or role,
            "alias": info.get("alias") or role,
            "size": info.get("size") or 0,
            "ctx": info.get("ctx") or 0,
            "ngl": info.get("ngl") or 0,
        }
    return out


def stop_instance_cmd(port: int) -> list:
    """按端口停一个常驻实例。

    角色被从常驻集合里删掉之后，pool_port_map 里已经没有它了，但进程还在
    （旧端口上的孤儿），所以删除流程必须先按旧端口停掉，而不是靠角色名找。
    """
    if IS_WIN:
        return launcher_cmd(["-StopInstance", str(port)])
    return ["bash", str(LAUNCHER), "--stop-instance", str(port)]


def stop_pool_instance(port: int, timeout: int = 90) -> bool:
    """按端口停实例，失败不抛异常（调用方只关心停掉没）。"""
    try:
        done = subprocess.run(stop_instance_cmd(port), cwd=str(SCRIPTS),
                              capture_output=True, timeout=timeout,
                              creationflags=CREATE_NO_WINDOW)
        return done.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def pool_instance_cmd(role: str, action: str) -> list:
    """返回启动/停止某个常驻实例的命令。"""
    values = parse_conf()
    ports = pool_port_map(values)
    port = ports.get(role)
    if not port:
        raise ValueError(f"「{role}」不在常驻集合里")
    if action == "start":
        if IS_WIN:
            return launcher_cmd(["-InstanceRole", role, "-InstancePort", str(port)])
        return ["bash", str(LAUNCHER), "--instance-role", role, "--instance-port", str(port)]
    return stop_instance_cmd(port)
