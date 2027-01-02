"""常驻池类接口：开关、模型集合、实例启动/停止。"""
from __future__ import annotations

from core import resource_runtime

from .post_sys import _tune_busy


def _job_busy(A) -> bool:
    """后台任务进行中？假 A 可能没有 JOB（只测配置分支的轻量桩），取不到按空闲。"""
    job = getattr(A, "JOB", None)
    if job is None:
        return False
    try:
        snapshot = job.snapshot()
    except Exception:  # noqa: BLE001
        return False
    return isinstance(snapshot, dict) and snapshot.get("running") is True


def post_5_pool(h, path, payload, A):
    # 精调/后台任务进行中不动池配置与实例：精调会临时停服务并测显存，外部再启停
    # 模型实例会污染候选测速，甚至和精调收尾互相抢端口/显存（与 restart/stop 对齐）。
    if _tune_busy(A):
        return h._error("自动精调进行中，完成后再修改常驻池", 409)
    if _job_busy(A):
        return h._error("已有操作在进行中", 409)
    values = A.parse_conf()
    old = A.pool_cfg(values)
    old_map = A.pool_port_map(values)      # 旧集合的端口：删角色时要按它停实例
    models = list(old["models"])
    port_base = old["port_base"]
    reassign = False
    updates = {"pool": {}}
    changed = False
    if "enabled" in payload:
        updates["pool"]["enabled"] = "true" if A.as_bool(payload.get("enabled")) else "false"
        changed = True
    if "models" in payload and isinstance(payload.get("models"), list):
        known = A.all_roles(values)
        clean = []
        for item in payload["models"]:
            role = str(item).strip().lower()
            if role in known and role not in clean:
                clean.append(role)
        models = clean
        changed = True
    if "port_base" in payload:
        port_base = max(1024, min(A.as_int(payload.get("port_base"), A.POOL_PORT_BASE), 65000))
        reassign = port_base != old["port_base"]
        changed = True
    if not changed:
        return h._error("缺少参数", 400)
    running = [role for role in old["models"]
               if old_map.get(role) and A.health(old_map[role])]
    if reassign and running:
        return h._error(
            "还有 " + str(len(running)) + " 个常驻实例在跑（" + "、".join(running) +
            "），改端口起点前先「停止全部实例」，否则旧端口上的实例会变成孤儿。", 409)
    new_map = A.plan_pool_ports(values, models, port_base, reassign=reassign)
    # 从集合里删掉的角色：先按旧端口停掉实例，再删端口映射
    for role in [r for r in old["models"] if r not in models]:
        port = old_map.get(role)
        if port and A.health(port):
            A.stop_pool_instance(port)
            A.log(f"pool role removed: {role} stopped on :{port}")
        resource_runtime.release_model_load(role)
    if models != old["models"]:
        updates["pool"]["models"] = ",".join(models)
    if reassign:
        updates["pool"]["port_base"] = str(port_base)
    # 端口映射固定落盘：增删集合都不再让老角色换端口
    updates["pool"]["ports"] = A.pool_ports_text(new_map)
    was_enabled = old["enabled"]
    A.backup_conf()
    try:
        A.update_conf(updates)
    except ValueError as exc:
        return h._error(str(exc), 400)
    now = A.pool_cfg(A.parse_conf())
    notice = ""
    # 开关切换时腾显存：开 → 停单实例；关 → 停所有实例，再把单实例拉回来
    if now["enabled"] and not was_enabled:
        try:
            done = A.subprocess.run(A.control_cmd("stop"), cwd=str(A.SCRIPTS),
                                    capture_output=True, timeout=120,
                                    creationflags=A.CREATE_NO_WINDOW)
            if getattr(done, "returncode", 1) == 0:
                resource_runtime.release_model_load()
            A.log("pool enabled: single instance stopped")
        except Exception as exc:  # noqa: BLE001
            A.log(f"pool enable: stop main failed: {exc}")
        notice = "已开启多模型常驻，8080 单实例已停止；勾选要常驻的模型逐个启动。"
    if was_enabled and not now["enabled"]:
        ports_now = A.pool_port_map(A.parse_conf())
        role_by_port = {port: role for role, port in ports_now.items()}
        for port in ports_now.values():
            was_running = A.health(port)
            stopped = A.stop_pool_instance(port)
            if stopped or not was_running:
                resource_runtime.release_model_load(role_by_port.get(port))
        for role in old["models"]:
            if role not in ports_now:
                resource_runtime.release_model_load(role)
        A.log("pool disabled: instances stopped")
        # 回到单实例模式：把 8080 拉起来，否则「关掉常驻」等于什么都不跑
        if A.JOB.start("pool-off", steps=[A.control_cmd("start")]):
            notice = "已关闭多模型常驻，实例已停止，正在恢复单实例 8080（约 20~40 秒）。"
        else:
            notice = "已关闭多模型常驻，实例已停止；单实例启动任务被占用，请手动点「重启」。"
            A.log("pool disabled: single-instance start skipped (job busy)")
    elif now["enabled"] and was_enabled and models != old["models"]:
        removed = [r for r in old["models"] if r not in models]
        if removed:
            notice = "已从常驻集合移除：" + "、".join(removed) + "（实例已停止）"
    A.log(f"pool config updated: {updates['pool']}")
    data = A.pool_cfg(A.parse_conf())
    data["instances"] = A.pool_instance_info(A.parse_conf())
    if notice:
        data["message"] = notice
    return h._json(data)


def post_6_pool_instance(h, path, payload, A):
    if _tune_busy(A):
        return h._error("自动精调进行中，完成后再操作常驻实例", 409)
    role = str(payload.get("role") or "").strip().lower()
    action = str(payload.get("action") or "start").strip().lower()
    if action not in ("start", "stop"):
        return h._error("action 只能是 start / stop", 400)
    try:
        command = A.pool_instance_cmd(role, action)
    except ValueError as exc:
        return h._error(str(exc), 400)
    port = 0
    if action == "start":
        values_now = A.parse_conf()
        port = A.pool_port_map(values_now).get(role) or 0
        info_now = A.pool_instance_info(values_now).get(role) or {}
        if info_now.get("running"):
            return h._json({"ok": True, "role": role, "action": action,
                               "output": "该实例已在运行，无需重复启动",
                               "instances": A.pool_instance_info(values_now)})
        if port and A.port_in_use(port):
            owner = A.port_owner_hint(port) or "未知程序"
            return h._error(
                f"端口 {port} 已被占用：{owner}。请先停掉它，或在配置里给 [pool] 换一个 port_base。", 409)
    before_gpu = ((A.gpu_info(force=True) or {}).get("used_mb") or 0) if action == "start" else 0
    before_ram = ((A.memory_info(0) or {}).get("used_gb") or 0) if action == "start" else 0
    A.log(f"pool instance {action}: {role} -> {' '.join(command[-3:])}")

    def _after_start(code: int) -> None:
        """任务结束后把「启动前后差值」记成实测占用（WDDM 下拿不到每进程显存）。"""
        if code != 0 or action != "start" or not port:
            return
        try:
            after_v = (A.gpu_info(force=True) or {}).get("used_mb") or 0
            after_r = (A.memory_info(0) or {}).get("used_gb") or 0
            dv = after_v - before_gpu
            dr = int(round((after_r - before_ram) * 1024))
            cache = A.load_vram_cache()
            entry = cache.get(str(port))
            if not isinstance(entry, dict):
                entry = {"vram": int(entry or 0)}
            if dv > 0:
                entry["vram"] = int(dv)
            if dr > 0:
                entry["ram"] = int(dr)
            cache[str(port)] = entry
            A.save_vram_cache(cache)
            A.log(f"pool usage measured: {role} vram+{dv} MiB ram+{dr} MiB")
        except Exception as exc:  # noqa: BLE001  收尾失败不影响任务结果
            A.log(f"pool usage measure failed: {exc}")

    # 不再在 handler 里同步等：旧实现 subprocess.run(timeout=280) 会把连接占死，
    # 还能和 /api/restart 并发抢同一个端口（审计 P1-10）。交给 JobRunner 后台跑，
    # 立即返回 202；实测显存等收尾放进 on_done，不丢数据。
    # DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB：面板重启不能把常驻实例一起带走。
    flags = (0x00000008 | 0x01000000) if A.IS_WIN else 0
    if not A.JOB.start("pool-instance", steps=[command], extra_flags=flags,
                       on_done=_after_start,
                       release_roles=[role] if action == "stop" else []):
        return h._error("已有操作在进行中，请稍候再试", 409)
    return h._json({"ok": True, "queued": True, "role": role, "action": action,
                    "message": "已提交后台任务；实例就绪后状态会自动刷新（进度见运行日志）",
                    "job": A.JOB.snapshot()}, 202)


ROUTES = {
    "/api/pool": post_5_pool,
    "/api/pool/instance": post_6_pool_instance,
}
