# -*- coding: utf-8 -*-
"""附件存储：浏览器只上传「名字 + base64」，编码与落盘都在服务端。

设计文档 §8：

> 附件：新增上传端点，限制大小/类型、临时目录清理；图片编码在服务端完成，
> 不再由浏览器直塞请求体。

这条要解决的是三件事：

1. **体积**：以前图片以 data URL 直接进会话 JSON，一张图能把整包撑到几十 MB，
   并且每轮请求都要把它重新发一遍。现在只存文件、请求里引用 id。
2. **类型**：只收真实图片，靠**magic bytes** 判断而不是扩展名（扩展名是外部可控的）。
3. **清理**：上传目录按时间清理，不会无限长大。

安全边界：
- `id` 必须是 16 位十六进制（`secrets.token_hex(8)`），路径由它拼出来，
  所以不存在 `../` 穿越——不是"过滤"出来的，是结构上不可能；
- 单文件上限 8MB（解码后），解码前也有一层长度检查，避免先解出一个巨大的字符串。
"""

from __future__ import annotations

import base64
import binascii
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

MAX_BYTES = 8 << 20              # 解码后的上限
MAX_BASE64_CHARS = (MAX_BYTES // 3 + 1) * 4 + 64   # 解码前先挡一层
MAX_AGE_SECONDS = 24 * 3600      # 超过一天的传完了也没意义，清掉
MAX_NAME = 200

_ID_RE = re.compile(r"^[0-9a-f]{16}$")


class AttachmentError(ValueError):
    """上传被拒（太大 / 类型不认识 / id 非法）。调用方回 400，不要回 500。"""


@dataclass(frozen=True)
class Stored:
    id: str
    name: str
    mime: str
    ext: str
    bytes: int

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "mime": self.mime, "bytes": self.bytes}


def storage_dir() -> Path:
    """上传目录。放在 panel 数据目录下，跟着 LLAMA_PANEL_DATA 走（测试可注入）。"""
    from core.panelpaths import DATA_DIR

    return Path(DATA_DIR) / "attachments"


def sniff(data: bytes) -> tuple[str, str] | None:
    """按 magic bytes 判断图片类型，返回 (ext, mime)；不是已知图片返回 None。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "gif", "image/gif"
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def decode(raw: Any) -> bytes:
    """`data:image/png;base64,xxxx` 或纯 base64 → bytes。"""
    text = str(raw or "").strip()
    if not text:
        raise AttachmentError("附件内容为空")
    if text.startswith("data:"):
        head, _, body = text.partition(",")
        if "base64" not in head:
            raise AttachmentError("只支持 base64 编码的 data URL")
        text = body
    if len(text) > MAX_BASE64_CHARS:
        raise AttachmentError(f"附件太大（上限 {MAX_BYTES // (1 << 20)} MB）")
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AttachmentError("附件不是合法的 base64") from exc
    if not data:
        raise AttachmentError("附件内容为空")
    if len(data) > MAX_BYTES:
        raise AttachmentError(f"附件太大（上限 {MAX_BYTES // (1 << 20)} MB）")
    return data


def save(name: Any, raw: Any) -> Stored:
    """校验并落盘（浏览器上传的 base64/data URL），返回可回给前端的元信息。"""
    return save_bytes(name, decode(raw))


def save_bytes(name: Any, data: Any) -> Stored:
    """已解码字节 → 校验 magic/size 后落盘（view_image 从工作区读图时复用）。"""
    if not isinstance(data, (bytes, bytearray)):
        raise AttachmentError("图片数据必须是 bytes")
    data = bytes(data)
    if not data:
        raise AttachmentError("图片内容为空")
    if len(data) > MAX_BYTES:
        raise AttachmentError(f"图片太大（上限 {MAX_BYTES // (1 << 20)} MB）")
    kind = sniff(data)
    if kind is None:
        raise AttachmentError("只支持 PNG / JPEG / GIF / WebP 图片")
    ext, mime = kind
    label = str(name or "").strip()[:MAX_NAME] or f"image.{ext}"
    folder = storage_dir()
    folder.mkdir(parents=True, exist_ok=True)
    ident = secrets.token_hex(8)
    (folder / f"{ident}.{ext}").write_bytes(data)
    return Stored(id=ident, name=label, mime=mime, ext=ext, bytes=len(data))


def path_for(ident: Any) -> Path | None:
    """id → 文件路径；id 不合法或文件不在就返回 None（不做任何路径拼接兜底）。"""
    key = str(ident or "").strip().lower()
    if not _ID_RE.match(key):
        return None
    folder = storage_dir()
    for candidate in folder.glob(f"{key}.*"):
        if candidate.is_file():
            return candidate
    return None


def read(ident: Any) -> tuple[bytes, str] | None:
    try:
        target = path_for(ident)
        if target is None:
            return None
        data = target.read_bytes()
    except OSError:
        # path_for() 与 read_bytes() 之间并发 cleanup() 删掉文件（TOCTOU），
        # 或目录不可读：按「附件不存在」处理，让 API 回 404 而不是 500。
        return None
    kind = sniff(data)
    if kind is None:
        return None
    return data, kind[1]


def data_url(ident: Any) -> str | None:
    """id → data URL（给消息里的 `image_url` 用，编码发生在服务端）。"""
    got = read(ident)
    if got is None:
        return None
    data, mime = got
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def display_url(ident: Any) -> str:
    """id → 浏览器可直接 `<img src>` 的页面地址（文件不存在时返回空串）。"""
    key = str(ident or "").strip().lower()
    if not _ID_RE.match(key) or path_for(key) is None:
        return ""
    return "/api/agent/attachment?id=" + key


def as_message_refs(ids: Iterable[Any]) -> list[str]:
    """一批 id → 会话里保存的轻量页面 URL（不含 base64）。"""
    out: list[str] = []
    for ident in ids or ():
        url = display_url(ident)
        if url:
            out.append(url)
    return out


def cleanup(now: float | None = None, max_age: int = MAX_AGE_SECONDS) -> int:
    """删掉过期文件，返回删除数量。上游目录不存在时什么都不做。"""
    folder = storage_dir()
    if not folder.is_dir():
        return 0
    cutoff = (now if now is not None else time.time()) - max_age
    removed = 0
    for item in folder.iterdir():
        if not item.is_file():
            continue
        try:
            if item.stat().st_mtime < cutoff:
                item.unlink()
                removed += 1
        except OSError:
            continue
    return removed
