# -*- coding: utf-8 -*-
r"""Windows 原生沙箱适配器：AppContainer + 工作区 ACL + 受限 worker。

只做原生实现：Windows AppContainer 是安全边界；Job Object 只负责收尸/资源，
不当作隔离。L3（更严格的 LPAC）待接入前只报告 fs/net 能力，由 core 降级提示。

实现按职责拆在同目录子模块，本文件保留 ``WindowsBackend`` 与公开门面：
* ``win_api``      Win32 绑定、SID/ACL、管道/句柄/进程环境辅助；
* ``win_alias``    C:\TLH-Sandbox 下工作区别名（Win32 reparse point junction）；
* ``win_profiles`` profile/SID 状态账本、注册表映射、授权与 profile 管理；
* ``win_cleanup``  单条/全量清理与统计。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess  # noqa: F401  测试会 patch win_mod.subprocess.run 检查不调用外部命令
import sys
import tempfile
import threading
import time
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any, Mapping

from .contract import ProbeResult, RunSpec, SandboxError, SANDBOX_TMP_PREFIX
from .win_alias import (
    _alias_path,
    _alias_root,
    _create_junction,
    _discard_alias_dir,
    _ensure_alias,
    _is_junction,
    _junction_target,
    _list_alias_junctions,
    _mount_point_reparse_data,
    _remove_alias,
    _set_mount_point,
)
from .win_api import (
    ACTIVE_PROCESS_LIMIT,
    CREATE_NO_WINDOW,
    CREATE_SUSPENDED,
    CREATE_UNICODE_ENVIRONMENT,
    EXTENDED_STARTUPINFO_PRESENT,
    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    STARTF_USESTDHANDLES,
    WAIT_TIMEOUT,
    _PROCESS_INFORMATION,
    _STARTUPINFOEXW,
    WORKER,
    PANEL_DIR,
    _CAPABILITY_SIDS,
    _NETWORK_CAPS,
    _advapi32,
    _kernel32,
    _ole32,
    _userenv,
    _build_sec_cap,
    _close_handle,
    _create_job,
    _env_block,
    _free_sid,
    _grant,
    _icacls,
    _make_attr_list,
    _make_pipe,
    _profile_sid,
    _read_file,
    _reader_file,
    _set_job_memory,
    _sid_to_string,
    _string_to_sid,
    _worker_env,
    _write_file,
    _writer_file,
)
from .win_cleanup import (
    _SUMMARY_KEYS,
    _as_paths,
    _cleanup_record,
    _empty_all_stats,
    _empty_summary,
    _failed_record,
    _merge_summaries,
    _summarize,
    cleanup_all,
)
from .win_readonly import (
    cleanup_profiles as cleanup_readonly_profiles,
    ensure_profile as ensure_readonly_profile,
    prepare_temp as prepare_readonly_temp,
)
from .win_profiles import (
    RECENT_PROFILE_SECONDS,
    STATE_FILE,
    STATE_VERSION,
    _PROFILES,
    _PROFILE_LOCK,
    _PROFILE_PREFIX,
    _TLH_PREFIXES,
    _Profile,
    _dedup_paths,
    _delete_profile,
    _ensure_profile,
    _is_tlh_record,
    _mapping_monikers,
    _owned_names,
    _panel_acl_targets,
    _profile_name,
    _python_dirs,
    _read_state_file,
    _record_acl_targets,
    _remove_sid_ace,
    _shared_acl_targets,
    _skip_stale_profile,
    _state_add,
    _state_remove_matching,
    _tlh_registry_profiles,
    _write_state_file,
)

def _alias_from_profile_name(name: str) -> str:
    """由 ``TLHSandbox<24hex>`` 推导出 ``C:\\TLH-Sandbox\\<24hex>`` 别名 junction。

    别名目录与 profile 名用同一段工作区哈希（24 位 hex）。只有目录确实存在且
    名字严格匹配时才返回；后续 ``_remove_alias`` 还会校验它在别名根内且是 junction。
    """
    prefix = _PROFILE_PREFIX.lower()
    text = str(name or "")
    if not text.lower().startswith(prefix):
        return ""
    key = text[len(prefix):].lower()
    if not re.fullmatch(r"[0-9a-f]{24}", key):
        return ""
    candidate = _alias_root() / key
    return str(candidate) if os.path.lexists(candidate) else ""


class WindowsBackend:
    name = "windows_appcontainer"

    def cleanup(self) -> dict[str, Any]:
        """回收本进程 `_PROFILES` 里创建的 profile/SID/别名/ACE。

        幂等、best-effort、不抛异常；清空本进程缓存。若 profile 删除失败（例如
        仍有 worker 占着），状态记录会保留，供下次 cleanup/启动清理重试；下次
        run 会按同一 profile/SID 重新授权，不会复用已被撤掉 ACL 的缓存。
        状态文件里不属于本进程的记录不动。
        """
        try:
            with _PROFILE_LOCK:
                records = [{"name": prof.name, "sid": prof.sid,
                            "workspace": prof.workspace, "alias": prof.alias}
                           for prof in _PROFILES.values()]
                _PROFILES.clear()
                results: list[dict[str, Any]] = []
                for rec in records:
                    try:
                        results.append(_cleanup_record(rec, prune_state=True,
                                                       delete_alias=True))
                    except Exception as exc:  # noqa: BLE001
                        results.append(_failed_record(rec, exc))
                out = _summarize(results)
            return _merge_summaries(out, cleanup_readonly_profiles())
        except Exception as exc:  # noqa: BLE001
            out = _empty_summary()
            out["errors"].append(f"cleanup 失败：{type(exc).__name__}: {exc}")
            return out

    def cleanup_stale(self) -> dict[str, Any]:
        """按状态文件 + 注册表 Mappings 对账回收 TLH 遗留资源（启动清理用）。

        识别口径：状态文件里属于 TLH 的记录，加上注册表 Mappings 中 Moniker 以
        ``TLHSandbox`` / ``TLHProbe`` 开头的 TLH profile。状态文件丢失（或旧安装、
        临时测试工作区留下的 orphan profile）时，仍会按注册表里的 TLH SID 尝试
        移除共享目标与 ``C:\\TLH-Sandbox`` 上的显式 ACE，并删除该 TLH profile。

        只处理 TLH 自己的 SID，不碰 DSH / 其它 AppContainer；进程内正在用的
        profile、其它存活进程拥有的、近期创建且非本进程创建的 profile 会保守跳过；
        旧孤儿（旧创建时间或已退出进程）仍会回收。幂等、不抛异常。
        """
        try:
            now = time.time()
            records = _read_state_file()
            owned_names = _owned_names()
            active_names = {p.name.lower() for p in _PROFILES.values()}
            active_sids = {p.sid for p in _PROFILES.values()}
            mappings = _mapping_monikers()
            results: list[dict[str, Any]] = []
            skipped = 0
            covered_sids: set[str] = set()
            covered_names: set[str] = set()

            def _skip(name: str, sid: str, rec: dict[str, Any] | None, alias: str) -> bool:
                return bool(_skip_stale_profile(
                    name=name, sid=sid, rec=rec, alias=alias, now=now,
                    recent_seconds=RECENT_PROFILE_SECONDS, active_names=active_names,
                    active_sids=active_sids, owned_names=owned_names))

            for name, rec in records.items():
                sid = str(rec.get("sid") or "")
                if not _is_tlh_record(rec, mappings):
                    skipped += 1
                    continue
                alias = str(rec.get("alias") or "") or _alias_from_profile_name(name)
                if _skip(name, sid, rec, alias):
                    skipped += 1
                    covered_names.add(name.lower())
                    covered_sids.add(sid)
                    continue
                item = dict(rec)
                item.setdefault("name", name)
                covered_names.add(name.lower())
                covered_sids.add(sid)
                try:
                    results.append(_cleanup_record(item, prune_state=True, delete_alias=True))
                except Exception as exc:  # noqa: BLE001
                    results.append(_failed_record(item, exc))
            # 对账：注册表里有、状态文件里没有的 TLH profile（含旧版只授权未记账的）
            # 只对 TLH 自己的 SID 清共享目标 + 别名根 ACE，并删除该 TLH profile。
            for item in _tlh_registry_profiles():
                name = str(item.get("name") or "")
                sid = str(item.get("sid") or "")
                if not name or not sid:
                    continue
                if sid in covered_sids or name.lower() in covered_names:
                    continue
                # 状态丢失时 workspace 无从得知，但别名目录名就是 profile 名去掉
                # TLHSandbox 前缀的 24 位哈希，可据此安全删掉对应 junction。
                alias = _alias_from_profile_name(name)
                if _skip(name, sid, None, alias):
                    skipped += 1
                    continue
                covered_names.add(name.lower())
                covered_sids.add(sid)
                item = dict(item)
                if alias:
                    item["alias"] = alias
                try:
                    results.append(_cleanup_record(item, prune_state=False,
                                                   delete_alias=bool(alias)))
                except Exception as exc:  # noqa: BLE001
                    results.append(_failed_record(item, exc))
            out = _summarize(results)
            out["skipped"] = skipped
            return out
        except Exception as exc:  # noqa: BLE001
            out = _empty_summary()
            out["errors"].append(f"cleanup_stale 失败：{type(exc).__name__}: {exc}")
            return out

    def cleanup_on_exit(self) -> dict[str, Any]:
        """退出清理：本进程创建的 + 状态文件里仍记着的本安装资源；不抛异常。"""
        return _merge_summaries(self.cleanup(), self.cleanup_stale())

    def probe(self) -> ProbeResult:
        reasons: dict[str, str] = {}
        features = {
            "fs_isolation": False,
            "net_isolation": False,
            "privilege_hardening": False,
        }
        # 做一次真实的 profile 创建/删除探测；API 不存在/被策略拒绝就如实降级。
        probe_name = "TLHProbe" + uuid.uuid4().hex[:12]
        try:
            _profile_sid(probe_name)
            features["fs_isolation"] = True
            features["net_isolation"] = True
        except Exception as exc:  # noqa: BLE001
            reason = str(exc)
            reasons["fs_isolation"] = reason
            reasons["net_isolation"] = reason
        finally:
            try:
                _userenv.DeleteAppContainerProfile(probe_name)
            except Exception:  # noqa: BLE001
                pass
        reasons["privilege_hardening"] = (
            "LPAC 下 Python worker 当前会启动失败（加载阶段 ACCESS_DENIED）；L3 暂不可用")
        details = {"mechanism": "AppContainer + workspace ACL"}
        try:
            build = int(sys.getwindowsversion().build)
            details["windows_build"] = str(build)
            if build < 26300:
                # PowerShell #27253: Windows PowerShell 5.1 在 AppContainer 里
                # 把 C:\ 根不可读当成盘不存在，跳过模块自动加载；文件/网络隔离
                # 和 cmd.exe 等外部命令仍正常。Windows 11 26H2 (26300+) 已不再有
                # 这个 PowerShell 初始化问题。
                details["shell_note"] = (
                    "Windows 构建较旧：沙箱内 PowerShell 模块可能无法加载、"
                    "部分 cmdlet 不可用（文件/网络隔离与 cmd.exe 外部命令仍可用；"
                    "Windows 11 26H2/build 26300+ 已修复）")
        except Exception:  # noqa: BLE001
            pass
        return ProbeResult(backend=self.name, features=features, reasons=reasons,
                           details=details)

    def run(self, spec: RunSpec) -> Mapping[str, Any]:
        if spec.sandbox_level not in ("L1", "L2", "L3"):
            raise SandboxError(f"Windows 沙箱不支持级别 {spec.sandbox_level}")
        ws = os.path.abspath(spec.workspace)
        result: dict[str, Any] = {}
        memory_mb = int(spec.memory_mb or 0)
        if spec.profile == "readonly":
            profile = ensure_readonly_profile(ws)
            tmp = prepare_readonly_temp(ws, profile)
            self._launch(profile, spec, [], tmp, result, lpac=False,
                         shell_workspace="", memory_mb=memory_mb)
            return result
        profile = _ensure_profile(ws)
        caps = list(_NETWORK_CAPS) if spec.sandbox_level == "L1" else []
        tmp = tempfile.mkdtemp(prefix=SANDBOX_TMP_PREFIX, dir=ws)
        self._launch(profile, spec, caps, tmp, result,
                     lpac=spec.sandbox_level == "L3", shell_workspace=profile.alias,
                     memory_mb=memory_mb)
        return result

    def _launch(self, profile: _Profile, spec: RunSpec, caps: list[str],
                tmp: str, result: dict[str, Any], *, lpac: bool = False,
                shell_workspace: str = "", memory_mb: int = 0) -> None:
        # AppContainer 会把 TEMP/LOCALAPPDATA 重定向到 <tmp>\Packages\<profile>\AC；
        # 这个目录由系统按需生成，但 `AC\Temp` 不会自动建。PowerShell 7 启动时
        # 会检查 %TEMP% 是否存在，不存在就打印一条 "specified drive root ... does
        # not exist" 警告，污染 run_command 输出；先建好（失败也无妨，回退会自己报错）。
        try:
            (Path(tmp) / "Packages" / profile.name / "AC" / "Temp").mkdir(
                parents=True, exist_ok=True)
        except OSError:
            pass
        env = _worker_env(tmp)
        stdin_r = stdin_w = stdout_r = stdout_w = stderr_r = stderr_w = None
        app_psid = None
        cap_psids: list[ctypes.c_void_p] = []
        cap_arr = None
        attr = None
        attr_buf = None
        arr = None
        policy = None
        pi = _PROCESS_INFORMATION()
        job = None
        in_file = out_file = err_file = None
        try:
            stdin_r, stdin_w = _make_pipe()
            stdout_r, stdout_w = _make_pipe()
            stderr_r, stderr_w = _make_pipe()
            child_handles = (stdin_r, stdout_w, stderr_w)
            app_psid, cap_psids, sec, cap_arr = _build_sec_cap(profile.sid, caps)
            si = _STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(si)
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            si.StartupInfo.hStdInput = stdin_r
            si.StartupInfo.hStdOutput = stdout_w
            si.StartupInfo.hStdError = stderr_w
            attr, attr_buf, arr, policy = _make_attr_list(
                _kernel32, sec, child_handles, lpac=lpac)
            si.lpAttributeList = attr
            cmdline = ctypes.create_unicode_buffer(
                f'"{sys.executable}" -I -B "{WORKER}"')
            envp = _env_block(env)
            flags = (EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
                     | CREATE_NO_WINDOW | CREATE_SUSPENDED)
            ok = _kernel32.CreateProcessW(
                sys.executable, cmdline, None, None, True, flags,
                ctypes.cast(envp, ctypes.c_void_p), spec.workspace, ctypes.byref(si),
                ctypes.byref(pi))
            if not ok:
                raise SandboxError(f"CreateProcessW(AppContainer) 失败：{ctypes.get_last_error()}")
            # 子端只在子进程里用，父进程立即关闭。
            for h in child_handles:
                _close_handle(h)
            stdin_r = stdout_w = stderr_w = None
            job = _create_job()
            if not job or not _kernel32.AssignProcessToJobObject(job, pi.hProcess):
                err = ctypes.get_last_error()
                _kernel32.TerminateProcess(pi.hProcess, 1)
                raise SandboxError(f"AssignProcessToJobObject 失败：{err}")
            if memory_mb > 0 and not _set_job_memory(job, memory_mb * 1024 * 1024):
                err = ctypes.get_last_error()
                _kernel32.TerminateProcess(pi.hProcess, 1)
                raise SandboxError(
                    f"Job Object 内存限制（{memory_mb} MiB）设置失败：{err}")
            if _kernel32.ResumeThread(pi.hThread) == 0xFFFFFFFF:
                err = ctypes.get_last_error()
                _kernel32.TerminateJobObject(job, 1)
                raise SandboxError(f"ResumeThread 失败：{err}")
            _close_handle(pi.hThread)
            pi.hThread = None

            # 转成 Python 文件对象后句柄所有权归文件对象；finally 里不再重复 CloseHandle。
            raw_in, stdin_w = stdin_w, None
            in_file = _writer_file(raw_in)
            raw_out, stdout_r = stdout_r, None
            out_file = _reader_file(raw_out)
            raw_err, stderr_r = stderr_r, None
            err_file = _reader_file(raw_err)

            req = json.dumps({
                "name": spec.tool, "args": dict(spec.args or {}),
                "permission": spec.permission, "workspace": spec.workspace,
                "shell_workspace": shell_workspace,
            }, ensure_ascii=False).encode("utf-8") + b"\n"
            out_box: list[bytes] = []
            err_box: list[bytes] = []
            threads = []
            for fh, box in ((out_file, out_box), (err_file, err_box)):
                t = threading.Thread(target=lambda h=fh, b=box: b.append(_read_file(h)),
                                     daemon=True)
                t.start()
                threads.append(t)
            wt = threading.Thread(target=_write_file, args=(in_file, req), daemon=True)
            wt.start()

            timeout_ms = max(1000, int(float(spec.timeout) * 1000))
            wait = _kernel32.WaitForSingleObject(pi.hProcess, timeout_ms)
            timed_out = wait == WAIT_TIMEOUT
            # 即使 worker 正常退出，也终止整个 job，收掉它留下的后台子进程。
            _kernel32.TerminateJobObject(job, 1)
            if timed_out:
                _kernel32.WaitForSingleObject(pi.hProcess, 5000)
            wt.join(3)
            for t in threads:
                t.join(5)
            code = wintypes.DWORD()
            _kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
            stdout = b"".join(out_box).decode("utf-8", errors="replace")
            stderr = b"".join(err_box).decode("utf-8", errors="replace")
            parsed = _parse_result(stdout)
            if timed_out:
                raise SandboxError(f"沙箱执行超时（{spec.timeout:.0f}s）")
            if parsed is None:
                raise SandboxError(
                    f"沙箱 worker 没有返回结果（exit={code.value}）：{stderr[-300:]}")
            if parsed.get("_sandbox_setup_error"):
                raise SandboxError(str(parsed.get("error") or "sandbox setup failed"))
            result.update(parsed)
        finally:
            if job:
                _kernel32.TerminateJobObject(job, 1)
                _close_handle(job)
            if attr:
                _kernel32.DeleteProcThreadAttributeList(attr)
            for h in (stdin_r, stdin_w, stdout_r, stdout_w, stderr_r, stderr_w):
                if h is not None:
                    _close_handle(h)
            for fh in (in_file, out_file, err_file):
                if fh is not None:
                    try:
                        fh.close()
                    except OSError:
                        pass
            if pi.hProcess:
                _close_handle(pi.hProcess)
            if pi.hThread:
                _close_handle(pi.hThread)
            _free_sid(app_psid)
            for p in cap_psids:
                _free_sid(p)
            shutil.rmtree(tmp, ignore_errors=True)


def _parse_result(stdout: str) -> dict[str, Any] | None:
    for line in reversed([x for x in stdout.splitlines() if x.strip()]):
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(obj, dict):
            return obj
    return None
