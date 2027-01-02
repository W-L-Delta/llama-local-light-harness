# -*- coding: utf-8 -*-
"""stdio MCP JSON-RPC 客户端：按需启动、请求/响应、stderr 采集、超时与清理。

约束：

- 只有 ``initialize`` / ``list_tools`` / ``call_tool`` 被调用时才启动进程；
  不会在导入、构造或注册表读取时自动拉起 server；
- 每个客户端实例同一时刻只处理一个操作（本地锁），运行时另有每 server 的
  并发门（默认 1）；
- 请求 id 单调递增，响应按 id 匹配；超时/取消会尽力终止整个进程树，且不自动重试；
- stdout 单条消息有字节上限，stderr 先脱敏再按字符数截断；
- 本地 read/write 档案必须由真实沙箱承载（见 ``mcp_profile`` 与
  ``core.sandbox.mcp``）；沙箱启动失败直接拒绝，不回落宿主。
- 本地 stdio 默认空闲 300 秒自动退出（仅清理本客户端启动的进程树与临时
  目录），下次调用按需重启；``idle_timeout_s=0`` 可显式禁用。
"""
from __future__ import annotations

import codecs
import copy
import json
import math
import os
import queue
import signal
import subprocess
import threading
import time
from typing import Any, Callable, Mapping

from core.mcp_idle import IdleExitMixin
from core.mcp_errors import (McpCancelled, McpConfigError, McpError, McpProcessError,
                             McpProtocolError, McpRequestError, McpTimeoutError)
from core.mcp_profile import McpLaunchPlan, McpSandbox, build_launch_plan
from core.mcp_protocol import (CLIENT_INFO, DEFAULT_IDLE_TIMEOUT_S, MAX_IDLE_TIMEOUT_S,
                               MAX_LIST_PAGES, MAX_MESSAGE_BYTES, MAX_STDERR_CHARS,
                               MAX_TOOLS, PROTOCOL_VERSION, check_pinned_version,
                               jsonrpc_error, jsonrpc_notification, jsonrpc_request)
from core.mcp_refs import redact_text
from core.panelpaths import CREATE_NO_WINDOW
from core.platform import IS_WIN


def _kill_tree(proc: subprocess.Popen) -> None:
    """尽力终止进程树；Windows 用 taskkill /T，POSIX 用独立会话的进程组。"""
    terminate = getattr(proc, "terminate_tree", None)
    if callable(terminate):
        try:
            terminate()
            return
        except Exception:  # noqa: BLE001 - 平台清理失败时继续走下面的兜底
            pass
    if proc.poll() is not None:
        return
    if IS_WIN:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:  # noqa: BLE001 - 失败时下面还有 proc.kill 兜底
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


class StdioMcpClient(IdleExitMixin):
    """本地 stdio MCP server 的最小真实客户端。"""

    def __init__(self, config: Mapping[str, Any], *,
                 sandbox: McpSandbox | None = None,
                 environ: Mapping[str, str] | None = None,
                 secret_lookup: Callable[[str], str | None] | None = None,
                 on_stderr: Callable[[str], None] | None = None,
                 max_stderr_chars: int = MAX_STDERR_CHARS,
                 max_message_bytes: int = MAX_MESSAGE_BYTES):
        self._config = dict(config)
        self._server = str(config.get("id") or "mcp")
        self._timeout = float(config.get("timeout") or 30.0)
        raw_idle = config.get("idle_timeout_s", DEFAULT_IDLE_TIMEOUT_S)
        if isinstance(raw_idle, bool) or not isinstance(raw_idle, (int, float)) \
                or not math.isfinite(float(raw_idle)) or float(raw_idle) < 0 \
                or float(raw_idle) > MAX_IDLE_TIMEOUT_S:
            raise McpConfigError(
                f"idle_timeout_s 必须是 0 或不超过 {MAX_IDLE_TIMEOUT_S:g} 秒的数字"
            )
        self._idle_timeout_s = float(raw_idle)
        self._idle_timer: threading.Timer | None = None
        self._last_activity = 0.0
        self._idle_exit_count = 0
        self._active_ops = 0
        self._sandbox = sandbox
        self._plan: McpLaunchPlan = build_launch_plan(
            config, sandbox=sandbox, environ=environ, secret_lookup=secret_lookup)
        self.secret_values: tuple[str, ...] = self._plan.secret_values
        self._on_stderr = on_stderr
        self._max_stderr_chars = max(1, int(max_stderr_chars))
        self._max_message_bytes = max(1024, int(max_message_bytes))
        self._op_lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._stderr_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._initialized = False
        self._init_result: dict | None = None
        self._pending: dict[Any, queue.Queue] = {}
        self._next_id = 0
        self._reader_error: Exception | None = None
        self._stderr_parts: list[str] = []
        self._stderr_len = 0
        self._stderr_truncated = False

    # ---- 只读状态 -------------------------------------------------------
    @property
    def mode(self) -> str:
        return self._plan.mode

    @property
    def pid(self) -> int | None:
        proc = self._proc
        return proc.pid if proc is not None else None

    @property
    def is_running(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def stderr_text(self) -> str:
        with self._stderr_lock:
            return "".join(self._stderr_parts)

    def stderr_info(self) -> dict[str, Any]:
        with self._stderr_lock:
            return {"text": "".join(self._stderr_parts),
                    "truncated": bool(self._stderr_truncated),
                    "chars": self._stderr_len, "limit": self._max_stderr_chars}

    def __enter__(self) -> "StdioMcpClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ---- 公共操作 -------------------------------------------------------
    def initialize(self, *, timeout: float | None = None,
                   cancel: threading.Event | None = None) -> dict:
        with self._op_lock:
            self._active_ops += 1
            try:
                return self._initialize_locked(timeout=timeout, cancel=cancel)
            finally:
                self._active_ops -= 1
                self._after_operation_locked()

    def list_tools(self, *, timeout: float | None = None,
                   cancel: threading.Event | None = None) -> list:
        with self._op_lock:
            self._active_ops += 1
            try:
                self._ensure_started_locked(timeout=timeout, cancel=cancel)
                tools: list = []
                cursor: str | None = None
                for _page in range(MAX_LIST_PAGES):
                    params = {"cursor": cursor} if cursor else {}
                    result = self._rpc_locked("tools/list", params,
                                              timeout=timeout, cancel=cancel)
                    if not isinstance(result, Mapping) or not isinstance(result.get("tools"), list):
                        raise McpProtocolError("tools/list 的 result 非法")
                    tools.extend(result["tools"])
                    if len(tools) > MAX_TOOLS:
                        raise McpProtocolError(f"工具数量超过上限 {MAX_TOOLS}")
                    next_cursor = result.get("nextCursor")
                    if not next_cursor:
                        return tools
                    if not isinstance(next_cursor, str):
                        raise McpProtocolError("tools/list 的 nextCursor 非法")
                    cursor = next_cursor
                raise McpProtocolError(f"tools/list 分页超过上限 {MAX_LIST_PAGES}")
            except McpRequestError:
                raise
            except McpError:
                self._terminate_locked()
                raise
            except Exception:
                self._terminate_locked()
                raise
            finally:
                self._active_ops -= 1
                self._after_operation_locked()

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None, *,
                  timeout: float | None = None,
                  cancel: threading.Event | None = None) -> Any:
        if not isinstance(name, str) or not name.strip():
            raise McpProtocolError("工具名必须是非空字符串")
        if arguments is not None and not isinstance(arguments, Mapping):
            raise McpProtocolError("工具参数必须是对象")
        with self._op_lock:
            self._active_ops += 1
            try:
                self._ensure_started_locked(timeout=timeout, cancel=cancel)
                return self._rpc_locked(
                    "tools/call", {"name": name, "arguments": dict(arguments or {})},
                    timeout=timeout, cancel=cancel)
            except McpRequestError:
                raise
            except McpError:
                self._terminate_locked()
                raise
            except Exception:
                self._terminate_locked()
                raise
            finally:
                self._active_ops -= 1
                self._after_operation_locked()

    def close(self) -> None:
        with self._op_lock:
            self._terminate_locked()

    # ---- 启动/初始化 ----------------------------------------------------
    def _healthy_locked(self) -> bool:
        proc = self._proc
        return bool(self._initialized and proc is not None and proc.poll() is None
                    and self._reader_error is None)

    def _ensure_started_locked(self, *, timeout: float | None = None,
                               cancel: threading.Event | None = None) -> None:
        if self._healthy_locked():
            return
        self._initialize_locked(timeout=timeout, cancel=cancel)

    def _initialize_locked(self, *, timeout: float | None = None,
                           cancel: threading.Event | None = None) -> dict:
        if self._healthy_locked():
            return copy.deepcopy(self._init_result or {})
        if self._proc is not None:
            self._terminate_locked()
        self._start_locked()
        try:
            result = self._rpc_locked(
                "initialize",
                {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                 "clientInfo": dict(CLIENT_INFO)},
                timeout=timeout, cancel=cancel)
            if not isinstance(result, Mapping):
                raise McpProtocolError("initialize 的 result 不是对象")
            check_pinned_version(self._config, result)
            self._send_message(jsonrpc_notification("notifications/initialized"))
            self._initialized = True
            self._init_result = dict(result)
            return copy.deepcopy(self._init_result)
        except Exception:
            self._terminate_locked()
            raise

    def _start_locked(self) -> None:
        plan = self._plan
        launcher = getattr(self._sandbox, "spawn", None) if plan.mode == "sandbox" else None
        if callable(launcher):
            try:
                proc = launcher(plan)
            except Exception as exc:  # noqa: BLE001 - 沙箱失败一律拒绝，不回落到宿主
                message = redact_text(
                    f"MCP server {self._server} 沙箱启动失败：{type(exc).__name__}: {exc}",
                    self.secret_values)
                raise McpProcessError(message + "；已拒绝启动且不会回落到宿主") from exc
            if proc is None or getattr(proc, "stdin", None) is None \
                    or getattr(proc, "stdout", None) is None:
                try:
                    if proc is not None and callable(getattr(proc, "kill", None)):
                        proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                raise McpProcessError(
                    f"MCP server {self._server} 的沙箱启动器没有返回可用的 stdio 进程；拒绝启动")
        else:
            kwargs: dict[str, Any] = {
                "stdin": subprocess.PIPE, "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE, "cwd": plan.cwd,
                "env": dict(plan.env),
            }
            if IS_WIN:
                kwargs["creationflags"] = CREATE_NO_WINDOW
            else:
                kwargs["start_new_session"] = True
            try:
                proc = subprocess.Popen(list(plan.argv), **kwargs)
            except (OSError, ValueError) as exc:
                raise McpProcessError(
                    f"MCP server {self._server} 启动失败：{type(exc).__name__}") from exc
        with self._pending_lock:
            self._reader_error = None
            self._initialized = False
            self._init_result = None
        with self._stderr_lock:
            self._stderr_parts = []
            self._stderr_len = 0
            self._stderr_truncated = False
        self._proc = proc
        self._reader_thread = threading.Thread(
            target=self._reader_loop, args=(proc,), name=f"mcp-{self._server}-out",
            daemon=True)
        self._stderr_thread = threading.Thread(
            target=self._stderr_loop, args=(proc,), name=f"mcp-{self._server}-err",
            daemon=True)
        self._reader_thread.start()
        self._stderr_thread.start()

    # ---- JSON-RPC 收发 --------------------------------------------------
    def _send_message(self, message: Mapping[str, Any]) -> None:
        try:
            data = (json.dumps(message, ensure_ascii=False, separators=(",", ":"))
                    + "\n").encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise McpProtocolError("JSON-RPC 请求无法序列化") from exc
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise McpProcessError("MCP server 进程未启动")
        with self._write_lock:
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (OSError, ValueError, BrokenPipeError) as exc:
                raise McpProcessError("写入 MCP server 失败（进程可能已退出）") from exc

    def _notify_cancel(self, request_id: Any, reason: str) -> None:
        try:
            self._send_message(jsonrpc_notification(
                "notifications/cancelled",
                {"requestId": request_id, "reason": reason}))
        except Exception:  # noqa: BLE001 - 进程可能已退出；取消通知是尽力而为
            pass

    def _rpc_locked(self, method: str, params: Mapping[str, Any], *,
                    timeout: float | None = None,
                    cancel: threading.Event | None = None) -> Any:
        with self._pending_lock:
            self._next_id += 1
            request_id = self._next_id
            waiter: queue.Queue = queue.Queue(maxsize=1)
            self._pending[request_id] = waiter
        try:
            self._send_message(jsonrpc_request(request_id, method, params))
            limit = self._timeout if timeout is None else max(0.001, float(timeout))
            deadline = time.monotonic() + limit
            while True:
                if cancel is not None and cancel.is_set():
                    self._notify_cancel(request_id, "cancelled")
                    self._terminate_locked()
                    raise McpCancelled(f"MCP 请求已取消（{method}）；未自动重试")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._notify_cancel(request_id, "timeout")
                    self._terminate_locked()
                    raise McpTimeoutError(
                        f"MCP 请求超时（{method}，{limit:g} 秒）；进程树已终止，未自动重试")
                try:
                    item = waiter.get(timeout=min(remaining, 0.05))
                except queue.Empty:
                    continue
                if isinstance(item, BaseException):
                    raise item
                if not isinstance(item, Mapping):
                    raise McpProtocolError("JSON-RPC 响应不是对象")
                if isinstance(item.get("error"), Mapping):
                    error = item["error"]
                    message = redact_text(str(error.get("message") or "")[:500],
                                          self.secret_values)
                    raise McpRequestError(
                        f"MCP 请求失败（{method}）：{message or '未知错误'}",
                        rpc_code=error.get("code"), rpc_message=message)
                if "result" in item:
                    return item["result"]
                raise McpProtocolError("JSON-RPC 响应缺少 result/error")
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)

    def _fail_all(self, exc: Exception) -> None:
        with self._pending_lock:
            self._reader_error = exc
            waiters = list(self._pending.values())
            self._pending.clear()
        for waiter in waiters:
            try:
                waiter.put_nowait(exc)
            except queue.Full:
                pass

    def _reader_loop(self, proc: subprocess.Popen) -> None:
        stream = proc.stdout
        if stream is None:
            self._fail_all(McpProcessError("MCP server 没有 stdout"))
            return
        limit = self._max_message_bytes
        try:
            while True:
                try:
                    line = stream.readline(limit + 1)
                except (OSError, ValueError) as exc:
                    self._fail_all(McpProcessError(
                        f"MCP server stdout 读取失败：{type(exc).__name__}"))
                    return
                if not line:
                    self._fail_all(McpProcessError(
                        f"MCP server 已退出（stdout 关闭，exit={proc.poll()}）"))
                    return
                if len(line) > limit or (len(line) == limit + 1 and not line.endswith(b"\n")):
                    _kill_tree(proc)
                    self._fail_all(McpProtocolError(
                        f"MCP server 单条消息超过上限 {limit} 字节；已终止进程"))
                    return
                if not line.strip():
                    continue
                try:
                    message = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    _kill_tree(proc)
                    self._fail_all(McpProtocolError(
                        "MCP server 输出了非 JSON-RPC 数据；已终止进程"))
                    return
                if not isinstance(message, Mapping):
                    _kill_tree(proc)
                    self._fail_all(McpProtocolError("JSON-RPC 消息不是对象；已终止进程"))
                    return
                if "method" in message:
                    if "id" in message:
                        # 采样/roots/elicitation 等 server→client 请求默认不启用。
                        try:
                            self._send_message(jsonrpc_error(
                                message.get("id"), -32601,
                                "TLH 默认不启用 MCP 回调（sampling/roots/elicitation）"))
                        except Exception:  # noqa: BLE001 - 写失败由对端断开/超时处理
                            pass
                    continue
                if message.get("id") is None and isinstance(message.get("error"), Mapping):
                    error = message["error"]
                    self._fail_all(McpRequestError(
                        "MCP server 报告协议错误",
                        rpc_code=error.get("code"),
                        rpc_message=redact_text(str(error.get("message") or "")[:500],
                                                self.secret_values)))
                    return
                with self._pending_lock:
                    waiter = self._pending.get(message.get("id"))
                if waiter is not None:
                    try:
                        waiter.put_nowait(dict(message))
                    except queue.Full:
                        pass
        except Exception as exc:  # noqa: BLE001 - 读线程不能把异常抛到主流程外
            self._fail_all(McpProcessError(f"MCP stdout 读取线程异常：{type(exc).__name__}"))

    def _stderr_loop(self, proc: subprocess.Popen) -> None:
        stream = proc.stderr
        if stream is None:
            return
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        pending = ""
        read = getattr(stream, "read1", stream.read)
        try:
            while True:
                chunk = read(4096)
                if not chunk:
                    break
                pending += decoder.decode(chunk)
                while "\n" in pending:
                    line, pending = pending.split("\n", 1)
                    self._append_stderr(line + "\n")
                if len(pending) > 65536:
                    self._append_stderr(pending)
                    pending = ""
            pending += decoder.decode(b"", final=True)
            if pending:
                self._append_stderr(pending)
        except (OSError, ValueError):
            if pending:
                self._append_stderr(pending)

    def _append_stderr(self, line: str) -> None:
        redacted = redact_text(line, self.secret_values)
        with self._stderr_lock:
            if self._stderr_len >= self._max_stderr_chars:
                self._stderr_truncated = True
                return
            room = self._max_stderr_chars - self._stderr_len
            piece = redacted[:room]
            self._stderr_parts.append(piece)
            self._stderr_len += len(piece)
            if len(redacted) > room:
                self._stderr_truncated = True
        callback = self._on_stderr
        if callback is not None:
            try:
                callback(piece)
            except Exception:  # noqa: BLE001 - 日志回调失败不影响通信
                pass

    # ---- 清理 -----------------------------------------------------------
    def _terminate_locked(self) -> None:
        self._cancel_idle_timer_locked()
        proc = self._proc
        self._proc = None
        with self._pending_lock:
            self._initialized = False
            self._init_result = None
        self._fail_all(McpProcessError("MCP client 已关闭"))
        if proc is None:
            with self._pending_lock:
                self._reader_error = None
            return
        # 先杀进程树再关 stdin：server 可能因 stdin EOF 先退出，届时 taskkill /T
        # 找不到父进程，孙进程会继续持有 stdout/stderr 管道并让线程/流关闭卡住。
        _kill_tree(proc)
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        threads = (self._reader_thread, self._stderr_thread)
        for thread in threads:
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=2)
        for stream, thread in ((proc.stdout, threads[0]), (proc.stderr, threads[1])):
            # 仍有读线程阻塞时不要 close：Windows 管道关闭会等待对端，可能卡住
            # 整个面板；线程是 daemon，剩余句柄随进程树退出后自然回收。
            if stream is not None and (thread is None or not thread.is_alive()):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
        release = getattr(proc, "release", None)
        if callable(release):
            try:
                release()
            except Exception:  # noqa: BLE001 - 资源回收失败不影响关闭流程
                pass
        self._proc = None
        self._reader_thread = None
        self._stderr_thread = None
        with self._pending_lock:
            self._reader_error = None
