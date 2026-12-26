# -*- coding: utf-8 -*-
"""上游流式传输：SSE 解析 + HTTP。对应迁移前 `web/assets/chat/tools.js` 里 `streamRound()` 的那段流式循环（该文件已在阶段 4 删除）。

分两层，**纯解析层不做 IO**（可对着录制的字节流做分块测试）：

1. `SseParser`（纯函数）
   - 按行切、增量解码（`codecs` 的 UTF-8 incremental decoder）——与 JS 的
     `TextDecoder(...).decode(value, {stream:true})` 等价，多字节字符跨 chunk 不会乱码；
   - `parse_line()` 只认 `data:`，跳过 `[DONE]` 与坏 JSON（静默，不报错——上游偶尔会发
     心跳/注释行）；旧浏览器控制面 `pure.js` 的 `parseSseLine()` 已随 DC-01 删除；
   - `merge_tool_calls()` 按 `index` 归并，`id` 覆盖，`name`/`arguments` 字符串累加
     （对应已删除的旧 `pure.js` `mergeToolCalls()`）。

2. `HttpTransport`（IO）
   - `stream(payload, signal)` 向 `<base>/v1/chat/completions` 发流式请求，
     **边收边产出**：先产 `MessageDelta`（content / reasoning），最后产一个 `StreamEnd`
     （`finish_reason` + 累计的 `tool_calls` + `usage`）。
   - `StreamEnd` 不是协议事件：工具调用只有等增量拼完才知道完整形状，所以它作为
     "流结束标记"单独存在，由 `loop.py` 翻译成 `tool.call` / `usage` / `turn.finished`。
     **这是对设计文档 §4.1「transport.stream → Iterator[Event]」的一处澄清。**
   - 取消：`signal.aborted` 在每个 chunk 边界检查一次；点停止 → 抛 `StreamAborted`，
     已产出的增量保留（上层按"中断"落库，与前端 `tools.js:120-125` 一致）。
   - 断流：有内容时抛 `StreamInterrupted`（上层同样按中断处理并记 `failure`）；
     一个字都没收到时抛 `TransportError`（走上层"失败"路径）。
   - **不自动重试**：流式请求一旦发出，重试会造成"半截回答 + 重复内容"，
     比失败更糟。重试策略留在 CLI/API 层的整轮重试（阶段 2 再定）。
"""

from __future__ import annotations

import codecs
import http.client
import json
import math
import socket
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterator, Mapping

from agent.cancel import CancelSignal
from agent.events import Event, MessageDelta, PromptProgress
from agent.thinktags import LeadThinkSplitter

CHAT_PATH = "/v1/chat/completions"
READ_SIZE = 4096
DEFAULT_TIMEOUT = 300.0  # 整条流的读超时（单次 read 的阻塞上限）


# ---------------------------------------------------------------- 异常


class TransportError(RuntimeError):
    """请求失败（连不上 / 非 2xx / 一个字都没收到就断了）。`status` 为 HTTP 状态码或 0。"""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class StreamAborted(TransportError):
    """取消：已产出的增量要保留。"""


class StreamInterrupted(TransportError):
    """上游/网络中途断掉，但已经收到过内容：按"中断"处理，与前端语义一致。"""


# ---------------------------------------------------------------- 纯解析


@dataclass
class StreamEnd:
    """流的末尾状态（不是协议事件，由 loop 翻译）。"""

    finish_reason: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] | None = None
    # llama.cpp 最后一块给的权威计时（predicted_per_second / prompt_ms）。
    # 速度用它算：不受客户端写回压影响，也不含工具执行时间。
    timings: dict[str, Any] | None = None
    interrupted: bool = False
    failure: str = ""


def parse_line(raw: str | bytes) -> dict[str, Any] | None:
    """解析一行 SSE；非 `data:`、`[DONE]`、坏 JSON 都返回 None（旧 `pure.js` `parseSseLine` 的服务端版本）。"""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    line = raw.strip()
    if not line.startswith("data:"):
        return None
    data = line[5:].strip()
    if not data or data == "[DONE]":
        return None
    try:
        payload = json.loads(data)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    choices = payload.get("choices") or []
    choice = choices[0] if isinstance(choices, list) and choices else {}
    if not isinstance(choice, dict):
        choice = {}
    delta = choice.get("delta")
    timings = payload.get("timings")
    return {
        "usage": payload.get("usage") or None,
        "finish": choice.get("finish_reason") or None,
        "delta": delta if isinstance(delta, dict) else {},
        # llama.cpp `return_progress:true`：在无正文的 chunk 上附带 prompt_progress
        "progress": _progress_of(payload),
        # llama.cpp 在最后一个 chunk 里和 usage 一起给 timings；不能在这里丢掉，
        # 否则 StreamEnd.timings / _Timing.upstream 永远收不到，速度只能退回墙钟。
        "timings": timings if isinstance(timings, Mapping) else None,
    }


def merge_tool_calls(calls: list[dict[str, Any]], deltas: Any) -> list[dict[str, Any]]:
    """把流式 `tool_calls` 增量按 index 拼起来（旧 `pure.js` `mergeToolCalls` 的服务端版本）。

    - `index` 是数字就用它（可跳号，列表留空位，最后统一 filter 掉）；
      缺省时等价于"新开一个"（JS 用 `calls.length`）；
    - `id` 覆盖；`name` / `arguments` 字符串累加（上游会把一个 JSON 拆成很多片）。
    """
    if not isinstance(deltas, list):
        return calls
    for item in deltas:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        if isinstance(index, int) and not isinstance(index, bool):
            slot = index
        else:
            slot = len(calls)
        while len(calls) <= slot:
            calls.append(None)  # type: ignore[arg-type]
        current = calls[slot]
        if not isinstance(current, dict):
            current = {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
            calls[slot] = current
        if item.get("id"):
            current["id"] = item["id"]
        function = item.get("function")
        if isinstance(function, dict):
            if function.get("name"):
                current["function"]["name"] += function["name"]
            if function.get("arguments"):
                current["function"]["arguments"] += function["arguments"]
    return calls


class SseParser:
    """增量 SSE 解析器：喂字节，吐若干 `{usage, finish, delta, timings}`。

    等价于 `tools.js:129-152` 里那段 `buf += decode(...); lines = buf.split("\n")`。
    """

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._buf = ""

    def feed(self, chunk: bytes) -> list[dict[str, Any]]:
        if isinstance(chunk, str):
            text = chunk
        else:
            text = self._decoder.decode(chunk, False)
        self._buf += text
        lines = self._buf.split("\n")
        self._buf = lines.pop()          # 末尾可能是半行，留到下一次
        out: list[dict[str, Any]] = []
        for raw in lines:
            parsed = parse_line(raw)
            if parsed is not None:
                out.append(parsed)
        return out

    def close(self) -> list[dict[str, Any]]:
        """流结束时把残留的半行也解析掉（上游最后一行常常没有换行）。"""
        tail = self._buf + self._decoder.decode(b"", True)
        self._buf = ""
        parsed = parse_line(tail) if tail.strip() else None
        return [parsed] if parsed is not None else []


# ---------------------------------------------------------------- 传输


class HttpTransport:
    """`/v1/chat/completions` 的流式客户端。只负责"搬"，不负责组装 prompt / 执行工具。"""

    def __init__(self, base_url: str, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.base = str(base_url or "").rstrip("/")
        self.timeout = timeout

    def complete(self, payload: Mapping[str, Any],
                 signal: CancelSignal | None = None) -> str:
        """非流式请求，返回第一条 choice 的正文（历史摘要用）。

        单独一个方法而不是复用 `stream`：压缩请求是 `stream:false` 的普通 JSON，
        走流式解析器没有意义，还会把"流没起来"当成失败。
        """
        if signal is not None and signal.aborted:
            raise StreamAborted("取消", 0)
        body = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.base + CHAT_PATH,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = _error_detail(exc)
            raise TransportError(detail, exc.code) from exc
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError,
                http.client.HTTPException) as exc:
            raise TransportError(f"连接上游失败：{_reason(exc)}", 0) from exc
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except (TypeError, ValueError) as exc:
            raise TransportError("上游返回的不是 JSON", 0) from exc
        choices = data.get("choices") if isinstance(data, dict) else None
        first = choices[0] if isinstance(choices, list) and choices else {}
        message = first.get("message") if isinstance(first, dict) else None
        content = (message or {}).get("content") if isinstance(message, dict) else ""
        return str(content or "").strip()

    def stream(
        self,
        payload: Mapping[str, Any],
        signal: CancelSignal | None = None,
    ) -> Iterator[Event | StreamEnd]:
        """发请求并逐块产出 `MessageDelta`，最后产出 `StreamEnd`。

        异常：`StreamAborted`（取消）、`StreamInterrupted`（中途断流但已有内容）、
        `TransportError`（压根没起来 / 没有内容就断了）。
        """
        if signal is not None and signal.aborted:
            raise StreamAborted("取消", 0)

        body = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.base + CHAT_PATH,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            response = urllib.request.urlopen(request, timeout=self.timeout)  # noqa: S310 - 本机回环
        except urllib.error.HTTPError as exc:  # 4xx/5xx：先把错误体读出来给人看
            detail = _error_detail(exc)
            raise TransportError(detail, exc.code) from exc
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError,
                http.client.HTTPException) as exc:
            raise TransportError(f"连接上游失败：{_reason(exc)}", 0) from exc

        parser = SseParser()
        think = LeadThinkSplitter()
        calls: list[dict[str, Any]] = []
        usage: dict[str, Any] | None = None
        finish: str | None = None
        timings: dict[str, Any] | None = None

        done = threading.Event()
        # 阻塞读时 signal 只在 chunk 之间检查；关掉响应体才能把 read 从 socket 上叫醒。
        if signal is not None:
            def _watch_cancel() -> None:
                while not done.wait(0.25):
                    if signal.aborted:
                        try:
                            response.close()
                        except Exception:  # noqa: BLE001
                            pass
                        return

            threading.Thread(target=_watch_cancel, daemon=True, name="transport-cancel").start()

        try:
            with response:
                while True:
                    if signal is not None and signal.aborted:
                        raise StreamAborted("操作者取消", 0)
                    try:
                        chunk = _read_chunk(response, READ_SIZE)
                    except (socket.timeout, TimeoutError) as exc:
                        if signal is not None and signal.aborted:
                            raise StreamAborted("操作者取消", 0) from exc
                        raise StreamInterrupted("上游读超时", 0) from exc
                    except (ConnectionError, OSError, ValueError,
                            http.client.HTTPException) as exc:
                        # IncompleteRead 属于 HTTPException 而非 OSError（审计 2026-12-19 #3）：
                        # 上游声明了长度却少发字节时也要按断流契约收尾，不能穿透成内部错误。
                        if signal is not None and signal.aborted:
                            raise StreamAborted("操作者取消", 0) from exc
                        raise StreamInterrupted(f"上游断流：{_reason(exc)}", 0) from exc
                    if not chunk:
                        if signal is not None and signal.aborted:
                            raise StreamAborted("操作者取消", 0)
                        # HTTPResponse.read1 在 Content-Length 未读满就 EOF 时会返回 b"" 而不是
                        # 抛 IncompleteRead；这里显式检查剩余长度，避免把截断流当成正常完成。
                        remaining = getattr(response, "length", None)
                        if isinstance(remaining, int) and remaining > 0:
                            raise StreamInterrupted(
                                f"上游断流：响应体未读完（还差 {remaining} 字节）", 0)
                        break
                    for parsed in parser.feed(chunk):
                        usage, finish = _absorb(parsed, calls, usage, finish)
                        timings = _timings_of(parsed) or timings
                        for item in _deltas(parsed):
                            yield from think.feed(item)
                for parsed in parser.close():
                    usage, finish = _absorb(parsed, calls, usage, finish)
                    timings = _timings_of(parsed) or timings
                    for item in _deltas(parsed):
                        yield from think.feed(item)
                yield from think.flush()
        finally:
            done.set()

        yield StreamEnd(
            finish_reason=finish,
            tool_calls=[c for c in calls if isinstance(c, dict)],
            usage=usage,
            timings=timings,
            interrupted=False,
        )


def _progress_of(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """规范化 llama.cpp 的 `prompt_progress`：4 个数值、total>0 才有效。"""
    raw = payload.get("prompt_progress")
    if not isinstance(raw, Mapping):
        return None

    def num(key: str) -> float | None:
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        value = float(value)
        return value if math.isfinite(value) else None

    total = num("total")
    if total is None or total <= 0:
        return None
    total_i = int(total)
    if total_i < 1:
        # total 落在 (0, 1) 的小数：整数化后是 0，不能生成非法 PromptProgress(total=0)。
        return None
    cache = num("cache")
    processed = num("processed")
    time_ms = num("time_ms")
    cache_i = max(0, min(total_i, int(cache))) if cache is not None else 0
    processed_i = max(0, min(total_i, int(processed))) if processed is not None else 0
    if processed_i < cache_i:
        processed_i = cache_i
    return {"total": total_i, "cache": cache_i, "processed": processed_i,
            "time_ms": max(0.0, float(time_ms)) if time_ms is not None else 0.0}


def _timings_of(parsed: Mapping[str, Any]) -> dict[str, Any] | None:
    """上游最后一块里的 `timings`（llama.cpp 专有；没有就 None）。"""
    raw = parsed.get("timings")
    if not isinstance(raw, Mapping):
        return None
    out: dict[str, Any] = {}
    for key in ("prompt_ms", "predicted_ms", "predicted_per_second",
                "prompt_per_second", "predicted_n", "prompt_n"):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = float(value)
    return out or None


def _read_chunk(response: Any, size: int) -> bytes:
    """读一块响应体，**不**等凑满 size 字节（否则流式会退化成"一大块一大块"）。

    两个坑：

    * HTTP/1.0、无 Content-Length（读到 EOF 为止）：`HTTPResponse.read(n)` 走
      `BufferedReader.read(n)`，会一直阻塞到凑够 n 字节或 EOF；
    * **chunked 响应也一样**：`HTTPResponse.read(n)` 在 chunked 路径会循环读多个 HTTP
      chunk 直到凑够 n 字节（或 EOF）。llama.cpp 的 SSE 正是 `Transfer-Encoding: chunked`，
      每 token 一个两三百字节的 chunk，按 4096 字节一读就要等十几条增量才排出一次 ——
      前端再怎么增量追加，看到的仍是「一块一块」。

    `HTTPResponse.read1(n)` 只做一次底层读（chunked 时解出一个/若干已到的 HTTP chunk 后
    立即返回），有就返回、不凑数。没有 read1 的旧实现才回退到原逻辑。
    """
    read1 = getattr(response, "read1", None)
    if read1 is not None:
        return read1(size)
    if getattr(response, "chunked", False):
        return response.read(size)
    fp = getattr(response, "fp", None)
    fp_read1 = getattr(fp, "read1", None)
    if fp_read1 is not None:
        return fp_read1(size)
    return response.read(size)


def _absorb(
    parsed: Mapping[str, Any],
    calls: list[dict[str, Any]],
    usage: dict[str, Any] | None,
    finish: str | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """把一条解析结果并进"流末尾状态"：tool_calls 增量合并、usage/finish 最后一次非空覆盖。"""
    delta = parsed.get("delta") or {}
    if delta.get("tool_calls"):
        merge_tool_calls(calls, delta["tool_calls"])
    if parsed.get("usage"):
        usage = parsed["usage"]
    if parsed.get("finish"):
        finish = parsed["finish"]
    return usage, finish


def _deltas(parsed: Mapping[str, Any]) -> Iterator[Event]:
    """一条解析结果里的进度/正文/思考增量 → 协议事件。"""
    progress = parsed.get("progress")
    if isinstance(progress, Mapping):
        yield PromptProgress(total=int(progress.get("total") or 0),
                             cache=int(progress.get("cache") or 0),
                             processed=int(progress.get("processed") or 0),
                             time_ms=float(progress.get("time_ms") or 0.0))
    delta = parsed.get("delta") or {}
    reasoning = delta.get("reasoning_content")
    if reasoning:
        yield MessageDelta(channel="reasoning", text=str(reasoning))
    content = delta.get("content")
    if content:
        yield MessageDelta(channel="content", text=str(content))


def _reason(exc: BaseException) -> str:
    text = str(exc or "")
    return text.strip() or exc.__class__.__name__


def _error_detail(exc: urllib.error.HTTPError) -> str:
    """把错误体里的 message 提出来（前端 `tools.js:66-73` 的等价逻辑）。"""
    fallback = f"HTTP {exc.code}"
    try:
        raw = exc.read()
    except Exception:  # noqa: BLE001
        return fallback
    finally:
        try:
            exc.close()
        except Exception:  # noqa: BLE001 - 关不掉也不影响错误文本
            pass
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except (TypeError, ValueError):
        text = raw.decode("utf-8", "replace").strip()
        return text if 0 < len(text) < 400 else fallback
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str) and error:
            return error
    return fallback
