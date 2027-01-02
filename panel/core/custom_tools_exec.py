# -*- coding: utf-8 -*-
"""自定义工具执行面：只经现有平台 ``core.sandbox`` worker 运行作者的 Python 脚本。

约束（设计 §7.1 / §8.4 / §14.2 第 8 条）：

- 面板进程只读取源码做静态校验，绝不 import / exec 工具代码，也不在沙箱失败时回落；
- 走 ``sandbox.run_tool("run_python", ...)`` → 平台 worker → 沙箱子进程；脚本按契约
  “stdin 读 JSON 参数 → stdout 输出结果 / 非零退出即错误”运行；
- 权限固定 ``full``、四档免询问 0 由工具记录声明；manifest 的 ``sandbox_profile`` 决定
  执行档案（``readonly``：工作区只读 + 私有临时目录 + 禁网；``workspace``：可写工作区），
  ``memory_mb`` 落为平台内存配额（Windows Job Object / Linux RLIMIT_AS）；平台不支持时
  fail-closed，不回落面板进程；
- 统一返回结构化结果：stdout / stderr / exit_code / 耗时 / 超时 / 截断 / 取消 / 错误码；
- 试运行（``trial_run``）与真实调用共用 ``execute_record``，只多了 ``trial`` 标记与
  “允许运行已停用工具”的差别，便于管理页预演而不进入模型对话；
- 审计摘要只含工具名、参数长度/摘要、耗时、输出字符数、退出码等，不含参数值或输出正文；
- ``writes.snapshot=true`` 时在真实调用前自动快照声明路径（``run_custom_tool`` 内完成）；
  ``writes.params`` 声明的路径同时用于产物报告。快照失败一律拒绝执行，不伪报成功。

已知边界：外层复用现有 ``run_python``（worker 侧硬超时 60 秒、输出合并为文本），所以
工具超时被夹到 ``SAFE_INNER_TIMEOUT_MS``；内存配额与只读档案由平台原生机制落实，
细粒度取消仍需平台后续支持。沙箱不支持或未启用时一律返回结构化失败，不执行、不回落。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

from core import sandbox
from core.custom_tools import CustomToolStore
from core.custom_tools_policy import (
    DEFAULT_MEMORY_MB,
    SANDBOX_PROFILES,
    default_sandbox_profile,
)
from core.custom_tools_schema import (
    DEFAULT_OUTPUT_CHARS,
    DEFAULT_TIMEOUT_MS,
    MAX_ARGS_BYTES,
    MAX_OUTPUT_CHARS,
    MIN_OUTPUT_CHARS,
    PERMISSION,
    CustomToolError,
    validate_args,
)
from core.custom_tools_writes import (
    declared_write_targets,
    finish_writes,
    prepare_writes,
    snapshot_requested,
)
__all__ = [
    "MARKER", "SAFE_INNER_TIMEOUT_MS", "audit_summary", "build_runner_code",
    "declared_write_targets", "execute_record", "parse_runner_envelope",
    "run_custom_tool", "snapshot_requested", "trial_run",
]

MARKER = "__TLH_CUSTOM_TOOL_RESULT__"
# 外层 run_python 的硬超时是 60 秒；留 5 秒给启动/收尾，保证工具超时一定先由内层报告。
SAFE_INNER_TIMEOUT_MS = 55000

_RUNNER_TEMPLATE = r'''# -*- coding: utf-8 -*-
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

TOOL_SOURCE = __TLH_TOOL_SOURCE__
ARGS_JSON = __TLH_ARGS_JSON__
TIMEOUT_MS = __TLH_TIMEOUT_MS__
OUTPUT_CHARS = __TLH_OUTPUT_CHARS__
MARKER = "__TLH_CUSTOM_TOOL_RESULT__"


def _emit(obj):
    sys.stdout.write("\n" + MARKER + json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _kill(proc, new_session=False):
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except Exception:
            pass
    elif new_session:
        try:
            os.killpg(os.getpgid(proc.pid), 9)
        except Exception:
            pass
    # 沙箱的 seccomp 可能拒绝 setsid/setpgid；没有新会话时只杀直接子进程，
    # 残留孙进程由外层 sandbox worker 退出时按进程组回收。
    try:
        proc.kill()
    except Exception:
        pass


def _read_limited(path, cap):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            raw = fh.read(cap * 4 + 8)
        text = raw.decode("utf-8", errors="replace")
        truncated = size > len(raw) or len(text) > cap
        return text[:cap], bool(truncated)
    except OSError:
        return "", False


def _make_workdir():
    # Windows AppContainer 下 tempfile.mkdtemp 的 0o700 创建会被拒绝（WinError 5），
    # 改用默认权限 os.mkdir；POSIX 仍保持 0o700。
    base = tempfile.gettempdir()
    for _ in range(10):
        path = os.path.join(base, "tlh-custom-" + uuid.uuid4().hex)
        try:
            if os.name == "nt":
                os.mkdir(path)
            else:
                os.mkdir(path, 0o700)
            return path
        except FileExistsError:
            continue
    raise RuntimeError("cannot create temporary work directory")


def main():
    started = time.monotonic()
    workdir = _make_workdir()
    try:
        script = os.path.join(workdir, "tool.py")
        infile = os.path.join(workdir, "args.json")
        outfile = os.path.join(workdir, "stdout.txt")
        errfile = os.path.join(workdir, "stderr.txt")
        with open(script, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(TOOL_SOURCE)
        with open(infile, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(ARGS_JSON)
        env = dict(os.environ)
        timed_out = False
        exit_code = -1
        with open(infile, "rb") as fin, open(outfile, "wb") as fout, open(errfile, "wb") as ferr:
            argv = [sys.executable or "python", "-I", "-X", "utf8", script]
            new_session = False
            if os.name == "posix":
                try:
                    proc = subprocess.Popen(argv, stdin=fin, stdout=fout, stderr=ferr,
                                            cwd=os.getcwd(), env=env,
                                            start_new_session=True)
                    new_session = True
                except OSError:
                    proc = subprocess.Popen(argv, stdin=fin, stdout=fout, stderr=ferr,
                                            cwd=os.getcwd(), env=env)
            else:
                proc = subprocess.Popen(argv, stdin=fin, stdout=fout, stderr=ferr,
                                        cwd=os.getcwd(), env=env)
            try:
                exit_code = int(proc.wait(timeout=TIMEOUT_MS / 1000.0))
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill(proc, new_session)
                try:
                    exit_code = int(proc.wait(timeout=5))
                except Exception:
                    exit_code = -9
        stdout, out_truncated = _read_limited(outfile, OUTPUT_CHARS)
        stderr, err_truncated = _read_limited(errfile, OUTPUT_CHARS)
        _emit({
            "runner_ok": True,
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "truncated": {"stdout": out_truncated, "stderr": err_truncated},
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        })
    except Exception as exc:
        _emit({
            "runner_ok": False,
            "error": type(exc).__name__ + ": " + str(exc)[:500],
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        })
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


main()
'''


def build_runner_code(source: str, args_json: str, timeout_ms: int, output_chars: int) -> str:
    """生成沙箱内运行器源码；工具源码与参数用 ASCII 转义内嵌，避免占位符二次替换。"""
    values = {
        "__TLH_TOOL_SOURCE__": ascii(source),
        "__TLH_ARGS_JSON__": ascii(args_json),
        "__TLH_TIMEOUT_MS__": str(int(timeout_ms)),
        "__TLH_OUTPUT_CHARS__": str(int(output_chars)),
    }
    parts = re.split(r"(__TLH_[A-Z_]+__)", _RUNNER_TEMPLATE)
    return "".join(values.get(part, part) for part in parts)


def parse_runner_envelope(output: Any) -> dict[str, Any] | None:
    """从 run_python 的文本输出里找出运行器的结果信封（单个 JSON 行）。"""
    if not isinstance(output, str) or MARKER not in output:
        return None
    for line in reversed(output.splitlines()):
        index = line.find(MARKER)
        if index < 0:
            continue
        try:
            obj = json.loads(line[index + len(MARKER):].strip())
        except (TypeError, ValueError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _base_result(name: str, trial: bool) -> dict[str, Any]:
    return {
        "ok": False,
        "tool": str(name or ""),
        "slug": "",
        # 设计 §7.1 的固定来源徽标值（机器契约字段）
        "origin": "user",
        "permission": PERMISSION,
        "level": PERMISSION,
        "sandbox_profile": "workspace",
        "memory_mb": 0,
        "trial": bool(trial),
        "stdout": "",
        "stderr": "",
        "exit_code": None,
        "elapsed_ms": 0,
        "configured_timeout_ms": 0,
        "timeout_ms": 0,
        "runner_elapsed_ms": None,
        "truncated": False,
        "truncated_streams": {"stdout": False, "stderr": False},
        "timed_out": False,
        "cancelled": False,
        "error_code": "",
        "error": "",
    }


def _apply_identity(result: dict[str, Any], record: Mapping[str, Any]) -> None:
    configured = record.get("timeout_ms")
    if isinstance(configured, bool) or not isinstance(configured, int):
        configured = DEFAULT_TIMEOUT_MS
    writes = record.get("writes") if isinstance(record.get("writes"), Mapping) else {}
    write_params = list(writes.get("params") or [])
    profile = str(record.get("sandbox_profile") or "").strip().lower()
    if profile not in SANDBOX_PROFILES:
        profile = default_sandbox_profile(write_params, bool(writes.get("snapshot")))
    memory_mb = record.get("memory_mb")
    if isinstance(memory_mb, bool) or not isinstance(memory_mb, int) or memory_mb <= 0:
        memory_mb = DEFAULT_MEMORY_MB
    result.update({
        "tool": str(record.get("name") or ""),
        "slug": str(record.get("slug") or ""),
        "origin": str(record.get("origin") or "user"),
        "permission": PERMISSION,
        "level": PERMISSION,
        "sandbox_profile": profile,
        "memory_mb": memory_mb,
        "configured_timeout_ms": configured,
        "timeout_ms": min(configured, SAFE_INNER_TIMEOUT_MS),
    })


def _cancelled(should_stop: Any) -> bool:
    if not callable(should_stop):
        return False
    try:
        return bool(should_stop())
    except Exception:  # noqa: BLE001 - 取消回调异常不拖垮本次判断
        return False


def audit_summary(tool: str, args: Any, result: Mapping[str, Any],
                  *, trial: bool = False) -> dict[str, Any]:
    """审计摘要：只有名称/计数/摘要哈希，不含参数值、输出正文或原始错误文本。"""
    digest = ""
    arg_count = 0
    arg_bytes = 0
    if isinstance(args, Mapping):
        arg_count = len(args)
        try:
            canonical = json.dumps(
                {str(key): value for key, value in args.items()},
                ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                allow_nan=False, default=str,
            ).encode("utf-8")
            digest = hashlib.sha256(canonical).hexdigest()[:16]
            arg_bytes = len(canonical)
        except (TypeError, ValueError):
            digest = ""
    return {
        "event": "custom-tool-call",
        "tool": str(tool or ""),
        "origin": "user",
        "level": PERMISSION,
        "sandbox_profile": str(result.get("sandbox_profile") or ""),
        "memory_mb": int(result.get("memory_mb") or 0),
        "trial": bool(trial),
        "ok": bool(result.get("ok")),
        "error_code": str(result.get("error_code") or ""),
        "exit_code": result.get("exit_code"),
        "timed_out": bool(result.get("timed_out")),
        "truncated": bool(result.get("truncated")),
        "elapsed_ms": int(result.get("elapsed_ms") or 0),
        "stdout_chars": len(str(result.get("stdout") or "")),
        "stderr_chars": len(str(result.get("stderr") or "")),
        "args_count": arg_count,
        "args_bytes": arg_bytes,
        "args_digest": digest,
    }


def _finish(result: dict[str, Any], args: Any, started: float) -> dict[str, Any]:
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    result["audit"] = audit_summary(str(result.get("tool") or ""), args, result,
                                    trial=bool(result.get("trial")))
    return result


def _fail(result: dict[str, Any], code: str, message: str, args: Any,
          started: float) -> dict[str, Any]:
    result["error_code"] = code
    result["error"] = message
    return _finish(result, args, started)


def _sandbox_failure_text(exc: Exception, code: str) -> str:
    if code == "sandbox_unavailable":
        return f"沙箱不可用，自定义工具不会在面板进程执行：{exc}"
    if code == "sandbox_consent_required":
        return f"沙箱需要操作者先确认降级风险：{exc}"
    return f"沙箱执行失败（不回落到面板进程）：{exc}"


def execute_record(record: Mapping[str, Any], source: str, args: Any, workspace: Any, *,
                   trial: bool = False, should_stop: Callable[[], Any] | None = None) -> dict[str, Any]:
    """执行一条已校验的工具记录与源码；试运行与真实调用共用这个函数，永不抛异常。"""
    started = time.monotonic()
    if not isinstance(record, Mapping):
        result = _base_result("", trial)
        return _fail(result, "invalid_tool", "工具记录无效", args, started)
    result = _base_result(str(record.get("name") or ""), trial)
    _apply_identity(result, record)
    if _cancelled(should_stop):
        result["cancelled"] = True
        return _fail(result, "cancelled", "已取消：工具未执行", args, started)
    if not isinstance(source, str) or not source.strip():
        return _fail(result, "invalid_code", "tool.py 源码为空，无法执行", args, started)
    ws = str(workspace or "").strip()
    if not ws:
        return _fail(result, "invalid_workspace", "缺少工作区路径", args, started)
    try:
        if not Path(ws).is_dir():
            return _fail(result, "invalid_workspace", f"工作区目录不存在：{ws}", args, started)
    except OSError as exc:
        return _fail(result, "invalid_workspace", f"工作区不可用：{exc}", args, started)
    ws = os.path.abspath(ws)
    if not isinstance(args, Mapping):
        return _fail(result, "invalid_args", "参数必须是 JSON 对象", args, started)
    args_dict = dict(args)
    try:
        args_text = json.dumps(
            args_dict, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        return _fail(result, "invalid_args", f"参数无法序列化为 JSON：{exc}", args, started)
    if len(args_text.encode("utf-8")) > MAX_ARGS_BYTES:
        return _fail(result, "invalid_args",
                     f"参数过大（上限 {MAX_ARGS_BYTES} 字节）", args, started)
    schema = record.get("params") if isinstance(record.get("params"), Mapping) else {
        "type": "object", "properties": {}}
    arg_errors = validate_args(schema, args_dict)
    if arg_errors:
        message = "参数校验失败：" + "；".join(arg_errors[:4])
        if len(arg_errors) > 4:
            message += "…"
        return _fail(result, "invalid_args", message, args, started)
    output_chars = record.get("output_chars")
    if isinstance(output_chars, bool) or not isinstance(output_chars, int):
        output_chars = DEFAULT_OUTPUT_CHARS
    output_chars = min(max(output_chars, MIN_OUTPUT_CHARS), MAX_OUTPUT_CHARS)
    effective_timeout = int(result["timeout_ms"])
    runner = build_runner_code(source, args_text, effective_timeout, output_chars)
    try:
        outer = sandbox.run_tool(
            "run_python", {"code": runner}, ws, PERMISSION,
            timeout=(effective_timeout / 1000.0 + 10.0),
            profile=str(result.get("sandbox_profile") or "workspace"),
            memory_mb=int(result.get("memory_mb") or DEFAULT_MEMORY_MB))
    except sandbox.SandboxConsentRequired as exc:
        return _fail(result, "sandbox_consent_required",
                     _sandbox_failure_text(exc, "sandbox_consent_required"), args, started)
    except sandbox.SandboxUnavailable as exc:
        return _fail(result, "sandbox_unavailable",
                     _sandbox_failure_text(exc, "sandbox_unavailable"), args, started)
    except sandbox.SandboxError as exc:
        return _fail(result, "sandbox_error", _sandbox_failure_text(exc, "sandbox_error"),
                     args, started)
    except Exception as exc:  # noqa: BLE001 - 沙箱调用异常一律结构化失败，不回落
        return _fail(result, "sandbox_error",
                     f"沙箱调用异常（不回落到面板进程）：{type(exc).__name__}: {exc}",
                     args, started)
    if not isinstance(outer, Mapping):
        return _fail(result, "sandbox_protocol_error", "沙箱返回了非法结果", args, started)
    result["isolation"] = {
        "profile": str(result.get("sandbox_profile") or "workspace"),
        "filesystem": "read_only" if result.get("sandbox_profile") == "readonly"
        else "workspace_write",
        "network": "denied" if result.get("sandbox_profile") == "readonly"
        else "sandbox_policy",
        "memory_mb": int(result.get("memory_mb") or 0),
        "memory_enforced": True,
    }
    raw_output = outer.get("output")
    output = raw_output if isinstance(raw_output, str) else ("" if raw_output is None else str(raw_output))
    envelope = parse_runner_envelope(output)
    if envelope is None:
        if outer.get("ok") is False:
            error_text = str(outer.get("error") or "沙箱工具执行失败")
            lowered = error_text.lower()
            if "超时" in error_text or "timeout" in lowered:
                result["timed_out"] = True
                return _fail(result, "timeout",
                             f"沙箱执行超时（{effective_timeout} ms）：{error_text}", args, started)
            return _fail(result, "sandbox_tool_error", error_text, args, started)
        tail = output[-300:] if output else "（空）"
        return _fail(result, "sandbox_protocol_error",
                     f"沙箱没有返回自定义工具结果信封；原始输出尾部：{tail}", args, started)
    if not envelope.get("runner_ok"):
        return _fail(result, "runner_error",
                     "工具运行器异常：" + str(envelope.get("error") or "未知错误")[:500],
                     args, started)
    stdout = str(envelope.get("stdout") or "")
    stderr = str(envelope.get("stderr") or "")
    out_cut = len(stdout) > output_chars
    err_cut = len(stderr) > output_chars
    if out_cut:
        stdout = stdout[:output_chars]
    if err_cut:
        stderr = stderr[:output_chars]
    flags = envelope.get("truncated") if isinstance(envelope.get("truncated"), Mapping) else {}
    out_truncated = bool(flags.get("stdout")) or out_cut
    err_truncated = bool(flags.get("stderr")) or err_cut
    exit_code = envelope.get("exit_code")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        exit_code = None
    timed_out = bool(envelope.get("timed_out"))
    runner_elapsed = envelope.get("elapsed_ms")
    if isinstance(runner_elapsed, bool) or not isinstance(runner_elapsed, int):
        runner_elapsed = None
    result.update({
        "stdout": stdout,
        "stderr": stderr,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "truncated_streams": {"stdout": out_truncated, "stderr": err_truncated},
        "truncated": out_truncated or err_truncated,
        "runner_elapsed_ms": runner_elapsed,
    })
    if timed_out:
        return _fail(result, "timeout",
                     f"工具超时（{effective_timeout} ms），子进程已被终止", args, started)
    if exit_code is None:
        return _fail(result, "sandbox_protocol_error", "沙箱结果缺少退出码", args, started)
    if exit_code != 0:
        return _fail(result, "nonzero_exit",
                     f"工具以退出码 {exit_code} 结束；错误详情见 stderr", args, started)
    result["ok"] = True
    return _finish(result, args, started)


def run_custom_tool(name_or_slug: str, args: Any, workspace: Any, *, store: CustomToolStore | None = None,
                     root: Any = None, trial: bool = False,
                     should_stop: Callable[[], Any] | None = None,
                     conv: str = "") -> dict[str, Any]:
    """加载并执行一个自定义工具；``trial=True`` 时允许执行已停用工具（试运行）。"""
    started = time.monotonic()
    result = _base_result(str(name_or_slug or ""), trial)
    if _cancelled(should_stop):
        result["cancelled"] = True
        return _fail(result, "cancelled", "已取消：工具未执行", args, started)
    try:
        tool_store = store if store is not None else CustomToolStore(root=root)
        record = tool_store.load(name_or_slug)
        source = tool_store.read_source(record["name"])
    except CustomToolError as exc:
        return _fail(result, exc.code or "invalid_tool", str(exc), args, started)
    except Exception as exc:  # noqa: BLE001 - 存储/读盘异常也返回结构化失败
        return _fail(result, "store_error",
                     f"读取自定义工具失败：{type(exc).__name__}: {exc}", args, started)
    _apply_identity(result, record)
    if not record.get("enabled") and not trial:
        return _fail(result, "disabled",
                     f"自定义工具已停用：{record['name']}（在「我的工具」里启用后才能调用）",
                     args, started)
    state = prepare_writes(record, args, workspace, conv, trial=trial)
    if state.get("error"):
        result["snapshot"] = state.get("snapshot")
        result["artifacts"] = []
        result["changed"] = False
        return _fail(result, "snapshot_failed", str(state["error"]), args, started)
    executed = execute_record(record, source, args, workspace, trial=trial,
                              should_stop=should_stop)
    changed, artifacts = finish_writes(state, workspace, bool(executed.get("ok")))
    if state.get("snapshot") is not None:
        executed["snapshot"] = state["snapshot"]
    executed["artifacts"] = artifacts
    if changed is not None:
        executed["changed"] = changed
    return executed


def trial_run(name_or_slug: str, args: Any, workspace: Any, *, store: CustomToolStore | None = None,
              root: Any = None, should_stop: Callable[[], Any] | None = None) -> dict[str, Any]:
    """试运行：与真实调用同一执行函数，返回结构化结果，不进入模型对话。"""
    return run_custom_tool(name_or_slug, args, workspace, store=store, root=root,
                           trial=True, should_stop=should_stop)
