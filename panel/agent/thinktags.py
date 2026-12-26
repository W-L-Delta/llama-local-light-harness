# -*- coding: utf-8 -*-
"""把混在 content 流里的开头 `<think>...</think>` 折成 reasoning 通道。

llama.cpp 对部分模型（实测 Nanbeige4.2-3B-Q8_0，b13721）不会把思考拆到
`delta.reasoning_content`：`/v1/chat/completions` 的 `delta.content` 直接是
`<think>\\n思考...\\n</think>\\n\\n正文`。前端只按事件 channel 折叠，于是一整段
思考进了正文气泡。这里在传输层按流状态拆分，**只认内容最开头的 think 块**：

- 正文中间出现的 `<think>` 原样保留，不误伤讨论标签的正文；
- 上游已经给了 reasoning_content（Qwen 等）时不再拦截 content；
- 标签可能被 SSE 拆成任意多片（`<thi` + `nk>`），按前缀暂存后再判定。
"""
from __future__ import annotations

from typing import Iterator

from agent.events import Event, MessageDelta

_OPEN = "<think>"
_CLOSE = "</think>"


def _partial_tail(buf: str, tag: str) -> int:
    """buf 末尾是 tag 前缀的最长长度（把可能被拆片的结束标签留到下一块）。"""
    limit = min(len(buf), len(tag) - 1)
    for n in range(limit, 0, -1):
        if buf[-n:].lower() == tag[:n]:
            return n
    return 0


class LeadThinkSplitter:
    """逐响应使用：feed() 事件 -> 事件，流结束时 flush()。

    状态：
      lead     内容开头，尚未确认是否以 <think> 开始（暂存前导空白/半个标签）
      thinking 已在开头 think 块内，找 </think>
      done     不是 think 块，或 think 块已结束：后续 content 原样通过
      upstream 上游已用 reasoning 通道：content 原样通过
    """

    def __init__(self) -> None:
        self._state = "lead"
        self._buf = ""

    def feed(self, ev: Event) -> Iterator[Event]:
        if not isinstance(ev, MessageDelta):
            yield ev
            return
        if ev.channel == "reasoning":
            if self._state == "lead":
                # 上游已经正确拆分：缓存里的内容不再是思考
                if self._buf:
                    yield MessageDelta(channel="content", text=self._buf)
                    self._buf = ""
                self._state = "upstream"
            yield ev
            return
        if ev.channel != "content" or self._state in ("done", "upstream"):
            yield ev
            return
        self._buf += ev.text
        yield from self._drain()

    def feed_text(self, text: str) -> Iterator[Event]:
        """便捷入口：只喂一段 content 文本。"""
        yield from self.feed(MessageDelta(channel="content", text=text))

    def flush(self) -> Iterator[MessageDelta]:
        """流结束：把暂存的半截标签/未闭合的思考按当前通道吐完。"""
        buf, self._buf = self._buf, ""
        state = self._state
        if buf:
            if state == "thinking":
                yield MessageDelta(channel="reasoning", text=buf)
            elif state == "lead":
                yield MessageDelta(channel="content", text=buf)
        if state in ("lead", "thinking"):
            self._state = "done"

    def _drain(self) -> Iterator[MessageDelta]:
        if self._state == "lead":
            stripped = self._buf.lstrip()
            if not stripped:
                return  # 只有空白：等下一块（后面可能出现 <think>）
            low = stripped.lower()
            if len(low) < len(_OPEN) and _OPEN.startswith(low):
                return  # 可能是半个 <think>，等下一块
            if low.startswith(_OPEN):
                self._state = "thinking"
                self._buf = stripped[len(_OPEN):]
                yield from self._drain()
                return
            self._state = "done"
            text, self._buf = self._buf, ""
            yield MessageDelta(channel="content", text=text)
            return
        if self._state == "thinking":
            low = self._buf.lower()
            at = low.find(_CLOSE)
            if at >= 0:
                thinking = self._buf[:at]
                rest = self._buf[at + len(_CLOSE):]
                self._buf = ""
                self._state = "done"
                if thinking:
                    yield MessageDelta(channel="reasoning", text=thinking)
                if rest:
                    yield MessageDelta(channel="content", text=rest)
                return
            keep = _partial_tail(self._buf, _CLOSE)
            cut = len(self._buf) - keep
            if cut > 0:
                text = self._buf[:cut]
                self._buf = self._buf[cut:]
                yield MessageDelta(channel="reasoning", text=text)
