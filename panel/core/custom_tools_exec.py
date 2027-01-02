# -*- coding: utf-8 -*-
"""自定义工具执行面：只经现有平台 ``core.sandbox`` worker 运行作者的 Python 脚本。

约束（设计 §7.1 / §8.4 / §14.2 第 8 条）：

- 面板进程只读取源码做静态校验，绝不 import / exec 工具代码，也不在沙箱失败时回落；
- 走 ``sandbox.run_tool("run_python", ...)`` → 平台 worker → 沙箱子进程；脚本按契约
  “stdin 读 JSON 参数 → stdout 输出结果 / 非零退出即错误”运行；
- 权限固定 ``full``（没有只读沙箱档案），四档免询问 0 由工具记录声明；
- 统一返回结构化结果：stdout / stderr / exit_code / 耗时 / 超时 / 截断 / 取消 / 错误码；
- 试运行（``trial_run``）与真实调用共用 ``execute_record``，只多了 ``trial`` 标记与
  “允许运行已停用工具”的差别，便于管理页预演而不进入模型对话；
- 审计摘要只含工具名、参数长度/摘要、耗时、输出字符数、退出码等，不含参数值或输出正文；
- 不自动触发快照：作者可在 manifest 的 ``writes`` 声明写入参数，接入方用
  ``declared_write_targets`` / ``snapshot_requested`` 决定是否接入快照与产物上报。

已知边界：外层复用现有 ``run_python``（worker 侧硬超时 60 秒、输出合并为文本），所以
工具超时被夹到 ``SAFE_INNER_TIMEOUT_MS``；真正的内存配额/只读档案/细粒度取消仍需平台
后续支持。沙箱不支持或未启用时一律返回结构化失败，不执行、不回落。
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
from core.paths import resolve_path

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

TOOL_SOURCE = __TLH_TOOL_SOURCE__
ARGS_JSON = __TLH_ARGS_JSON__
TIMEOUT_MS = __TLH_TIMEOUT_MS__
OUTPUT_CHARS = __TLH_OUTPUT_CHARS__
MARKER = "__TLH_CUSTOM_TOOL_RESULT__"


def _emit(obj):
    sys.stdout.write("\n" + MARKER + json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _kill(proc):
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except Exception:
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), 9)
        except Exception:
            pass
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


def main():
    started = time.monotonic()
    workdir = tempfile.mkdtemp(prefix="tlh-custom-")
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
        kwargs = {}
        if os.name == "posix":
            kwargs["start_new_session"] = True
        timed_out = False
        exit_code = -1
        with open(infile, "rb") as fin, open(outfile, "wb") as fout, open(errfile, "wb") as ferr:
            proc = subprocess.Popen(
                [sys.executable or "python", "-I", "-X", "utf8", script],
                stdin=fin, stdout=fout, stderr=ferr, cwd=os.getcwd(), env=env, **kwargs)
            try:
                exit_code = int(proc.wait(timeout=TIMEOUT_MS / 1000.0))
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill(proc)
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
    result.update({
        "tool": str(record.get("name") or ""),
        "slug": str(record.get("slug") or ""),
        "origin": str(record.get("origin") or "user"),
        "permission": PERMISSION,
        "level": PERMISSION,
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
            timeout=(effective_timeout / 1000.0 + 10.0))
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
                    should_stop: Callable[[], Any] | None = None) -> dict[str, Any]:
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
    return execute_record(record, source, args, workspace, trial=trial, should_stop=should_stop)


def trial_run(name_or_slug: str, args: Any, workspace: Any, *, store: CustomToolStore | None = None,
              root: Any = None, should_stop: Callable[[], Any] | None = None) -> dict[str, Any]:
    """试运行：与真实调用同一执行函数，返回结构化结果，不进入模型对话。"""
    return run_custom_tool(name_or_slug, args, workspace, store=store, root=root,
                           trial=True, should_stop=should_stop)


def snapshot_requested(record: Mapping[str, Any]) -> bool:
    """作者是否在 manifest 的 writes.snapshot 里请求自动快照（仅声明，引擎不自动执行）。"""
    writes = record.get("writes") if isinstance(record, Mapping) else None
    return bool(writes.get("snapshot")) if isinstance(writes, Mapping) else False


def declared_write_targets(record: Mapping[str, Any], args: Any, workspace: Any) -> list[str]:
    """按 manifest 的 writes.params 解析出工作区内的目标路径（相对 POSIX 路径）。

    只做声明解析，不写文件、不调用快照；越界/符号链接逃逸/空值一律跳过。接入方可用它
    决定是否在调用前接入 ``core.checkpoints`` 或产物上报。
    """
    if not isinstance(record, Mapping) or not isinstance(args, Mapping):
        return []
    writes = record.get("writes")
    params = writes.get("params") if isinstance(writes, Mapping) else None
    if not isinstance(params, (list, tuple)):
        return []
    ws = str(workspace or "").strip()
    if not ws:
        return []
    try:
        root = Path(ws).resolve()
    except OSError:
        return []
    targets: list[str] = []
    for key in params:
        if not isinstance(key, str):
            continue
        raw = args.get(key)
        values = [raw] if isinstance(raw, str) else raw if isinstance(raw, (list, tuple)) else []
        for value in values:
            if not isinstance(value, str) or not value.strip():
                continue
            try:
                target = resolve_path(ws, value, allow_outside=False)
                relative = target.resolve().relative_to(root).as_posix()
            except (PermissionError, ValueError, OSError):
                continue
            if relative and relative not in targets:
                targets.append(relative)
    return targets
