# -*- coding: utf-8 -*-
"""组件来源获取：默认下载器 + 注入点。

只支持 http(s) 与本地 file（用于离线包/测试）；其它协议显式报 SourceError。
默认下载器把字节流写入调用方给的 ``.part`` 路径，边写边检查大小上限与取消标记；
管理器也可以注入 ``fetch(url, dest, *, max_bytes, cancel)`` 或复用 ``opener``。
"""
from __future__ import annotations

from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from .component_errors import DownloadError, DownloadTooLarge, SourceError
from .component_model import raise_if_cancelled

ALLOWED_SCHEMES = ("http", "https", "file")
DEFAULT_CHUNK = 64 * 1024


def validate_source_url(url: object) -> str:
    text = "" if url is None else str(url).strip()
    if not text:
        raise SourceError("缺少下载来源 URL")
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SourceError(
            f"未知下载来源协议：{scheme or '（空）'}（只支持 http / https / file）",
            details={"url": text})
    if scheme in ("http", "https") and not parts.netloc:
        raise SourceError(f"下载来源缺少主机：{text}", details={"url": text})
    if scheme == "file" and not parts.path:
        raise SourceError(f"本地来源缺少路径：{text}", details={"url": text})
    return text


def default_download(url: str, dest, *, max_bytes: int, cancel=None, opener=None,
                     timeout: float = 60.0, chunk_size: int = DEFAULT_CHUNK) -> int:
    """把来源写入 ``dest``；返回写入字节数。失败抛 ComponentError 子类。"""
    url = validate_source_url(url)
    dest = str(dest)
    raise_if_cancelled(cancel)
    request = Request(url)
    open_fn = opener.open if opener is not None else build_opener().open
    try:
        response = open_fn(request, timeout=timeout)
    except (HTTPError, URLError, OSError, ValueError) as exc:
        raise DownloadError(f"下载失败：{url}：{exc}", details={"url": url}) from exc
    written = 0
    try:
        headers = getattr(response, "headers", None)
        declared = None
        if headers is not None:
            try:
                declared = headers.get("Content-Length")
                if declared is None:
                    declared = headers.get("content-length")
            except Exception:  # noqa: BLE001 - 头读取失败不影响流式下载
                declared = None
        if declared is not None:
            try:
                declared_int = int(declared)
            except (TypeError, ValueError):
                declared_int = None
            if declared_int is not None and declared_int > max_bytes:
                raise DownloadTooLarge(
                    f"来源声明的大小 {declared_int} 超过上限 {max_bytes}", details={"url": url})
        raise_if_cancelled(cancel)
        try:
            handle = open(dest, "wb")
        except OSError as exc:
            raise DownloadError(f"无法创建下载临时文件：{exc}") from exc
        with handle:
            while True:
                raise_if_cancelled(cancel)
                try:
                    chunk = response.read(chunk_size)
                except (OSError, ValueError) as exc:
                    raise DownloadError(f"下载中断：{url}：{exc}", details={"url": url}) from exc
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise DownloadTooLarge(
                        f"下载内容超过上限 {max_bytes} 字节", details={"url": url})
                try:
                    handle.write(chunk)
                except OSError as exc:
                    raise DownloadError(f"写入下载临时文件失败：{exc}") from exc
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - 关闭失败不覆盖主错误
                pass
    return written


__all__ = ["ALLOWED_SCHEMES", "default_download", "validate_source_url"]
