# -*- coding: utf-8 -*-
"""上下文估算与历史摘要（设计文档 §5.7：只有 Python 一份实现）。

对应浏览器的三处逻辑：

- `pure.js:135` `estimateTokens()`      → `estimate_tokens()`
- `pure.js:114` `splitIndex()`          → `split_index()`
- `summarize.js` `maybeSummarize()` / `summarizeHistory()` → `plan()` / `build_body()` / `apply()`

**纯函数**：不读文件、不发请求。真正调模型压缩那一步由调用方（API/CLI）用 transport 做，
这里只决定"该不该压、压哪一段、请求长什么样"。

迁移时最容易搞错的三处，逐条对齐旧实现：

1. 落点选在**一条 user 消息上**（不是它后一位），这样保留区总是从完整的一轮开始；
2. 增量摘要：`from > 0` 时要把**已有摘要**一起喂进去，并要求"其中的事实与结论必须保留"，
   否则每压一次就丢一次早期信息；
3. 只取 `user` / `assistant` 两类消息，`tool` 消息**丢弃**——工具输出是过程，不是结论。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

COMPRESSOR = ("你是一个对话压缩器。把下面的对话压缩成要点，要求：保留事实、数字、结论、"
              "用户的偏好和明确要求；保留未完成的任务；删掉寒暄和重复。用中文，条目式，不超过 200 字。")

MAX_LINE = 1200          # 每条消息只取前 1200 字（summarize.js:18）
MAX_TOKENS = 900         # 压缩请求的输出上限（思考模式会先吃掉几百 token）
TEMPERATURE = 0.3
PREV_PREFIX = "已有摘要（其中的事实与结论必须保留）：\n"
NEW_HEADER = "新增对话：\n"
ROLE_PREFIX = {"user": "用户：", "assistant": "助手："}

DEFAULT_THRESHOLD = 0.75
DEFAULT_KEEP = 4
IMAGE_CHARS = 800        # 一张图按 800 字符计（pure.js:141）
TOOL_CALL_OVERHEAD = 40  # 每个 tool_call 额外算 40 字符
CHARS_PER_TOKEN = 1.6


def estimate_tokens(messages: Sequence[Mapping[str, Any]], start: int = 0) -> int:
    """粗算 token：`Σ字符 / 1.6`，图片与工具调用参数按固定权重折算。

    与 `estimateTokens()` 等价：`Math.round(chars / 1.6)` 是"四舍五入到最近整数"，
    Python 的 `round()` 是银行家舍入，所以这里用 `int(x + 0.5)` 对齐。
    """
    total = len(messages)
    begin = max(0, min(int(start or 0), total))
    chars = 0
    for message in messages[begin:]:
        if not isinstance(message, Mapping):
            continue
        content = message.get("content")
        chars += len(content) if isinstance(content, str) else 0
        chars += IMAGE_CHARS * len(message.get("images") or ())
        for call in message.get("tool_calls") or ():
            function = call.get("function") if isinstance(call, Mapping) else None
            arguments = (function or {}).get("arguments") if isinstance(function, Mapping) else ""
            chars += len(arguments or "") + TOOL_CALL_OVERHEAD
    return int(chars / CHARS_PER_TOKEN + 0.5)


def split_index(messages: Sequence[Mapping[str, Any]], keep: int) -> int:
    """要保留的起点下标：从末尾数第 `keep` 条 user 消息的下标；找不到返回 0。"""
    count = max(1, int(keep or 1))
    seen = 0
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, Mapping) and message.get("role") == "user":
            seen += 1
            if seen >= count:
                return index
    return 0


def ratio(used: int, limit: int) -> float:
    """占用比例；`limit` 为 0（不知道上下文大小）时恒为 0 —— 永不自动摘要。"""
    limit = int(limit or 0)
    if limit <= 0:
        return 0.0
    return max(0, int(used or 0)) / limit


def plan(messages: Sequence[Mapping[str, Any]], *, summary_up_to: int = 0, used: int = 0,
         limit: int = 0, threshold: float = DEFAULT_THRESHOLD, keep: int = DEFAULT_KEEP,
         enabled: bool = True) -> dict[str, Any]:
    """决定这一轮要不要摘要；返回 {should, from, upto, used, limit, ratio}。

    触发条件与 `maybeSummarize()` 一致：开关开着、占用比 ≥ 阈值、并且确实有**新的**
    可压内容（`upto > from`）——否则模型会被反复叫去压一段已经压过的历史。
    """
    total = len(messages)
    current = max(0, min(int(summary_up_to or 0), total))
    result = {
        "should": False,
        "from": current,
        "upto": current,
        "used": int(used or 0),
        "limit": int(limit or 0),
        "ratio": ratio(used, limit),
    }
    if not enabled:
        return result
    need = float(threshold or DEFAULT_THRESHOLD)
    if result["ratio"] < need:
        return result
    upto = split_index(messages, keep)
    if upto <= current:
        return result
    result.update({"should": True, "upto": upto})
    return result


def build_body(messages: Sequence[Mapping[str, Any]], *, start: int, upto: int,
               prev_summary: str = "") -> str:
    """压缩请求的 user 内容。没有任何 user/assistant 消息时返回空串（调用方跳过）。"""
    lines: list[str] = []
    for message in messages[max(0, start):max(0, upto)]:
        if not isinstance(message, Mapping):
            continue
        prefix = ROLE_PREFIX.get(str(message.get("role") or ""))
        if prefix is None:
            continue                      # tool / system 不进摘要
        content = message.get("content")
        text = content if isinstance(content, str) else ""
        lines.append(prefix + text[:MAX_LINE])
    if not lines:
        return ""
    prev = str(prev_summary or "").strip() if start > 0 else ""
    head = (PREV_PREFIX + prev + "\n\n" + NEW_HEADER) if prev else ""
    return head + "\n\n".join(lines)


def request_payload(model: str, body: str) -> dict[str, Any]:
    """压缩请求体：与 `summarize.js:22-31` 一致（非流式、固定温度、max_tokens 900）。"""
    return {
        "model": str(model or ""),
        "messages": [
            {"role": "system", "content": COMPRESSOR},
            {"role": "user", "content": body},
        ],
        "max_tokens": MAX_TOKENS,
        "temperature": TEMPERATURE,
        "stream": False,
    }


def apply(messages: Sequence[Mapping[str, Any]], summary: str, upto: int) -> dict[str, Any]:
    """摘要落地：新的 summary / summaryUpTo / ctxUsed。

    `ctxUsed` 置 0 让占用环按裁剪后的历史重算，而不是停在上一轮的旧数字上
    （`summarize.js:53` `applySummary()`）。
    """
    total = len(messages)
    text = str(summary or "").strip()
    return {
        "summary": text,
        "summary_up_to": max(0, min(int(upto or 0), total)),
        "ctx_used": 0,
    }
