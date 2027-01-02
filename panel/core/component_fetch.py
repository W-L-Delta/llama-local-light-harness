# -*- coding: utf-8 -*-
"""组件来源获取：默认下载器（支持 HTTP Range 断点续传）+ 注入点。

只支持 http(s) 与本地 file（用于离线包/测试）；其它协议显式报 SourceError。
默认下载器把字节流写入调用方给的 ``.part`` 路径，边写边检查大小上限与取消标记；
若 ``.part`` 已存在且同目录侧车 ``<dest>.json`` 记录了强 ETag 或 Last-Modified，
则带 ``Range`` + ``If-Range`` 续传：206 必须校验 Content-Range 与已有前缀衔接，
200（服务器忽略 Range 或校验器已变化）从 0 截断重写，416 丢弃旧前缀后重试一次。
没有校验器的已有文件一律从头下载，绝不把不同版本的内容拼在一起。

清理口径：取消、协议/大小不一致会删除 ``.part`` 与侧车；流式超过上限保留不超过
上限的前缀（由组件管理器统一删除），声明的大小超限不创建文件。读取中断保留
``.part`` 与侧车，供后续同一来源/镜像续传；最终 SHA-256 与大小仍由管理器校验。

管理器也可以注入 ``fetch(url, dest, *, max_bytes, cancel)`` 或复用 ``opener``。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from .atomicfile import write_json
from .component_errors import (
    DownloadError, DownloadTooLarge, InstallCancelled, SizeMismatch, SourceError,
)
from .component_mirrors import source_urls
from .component_model import is_cancelled, raise_if_cancelled

ALLOWED_SCHEMES = ("http", "https", "file")
DEFAULT_CHUNK = 64 * 1024
META_SUFFIX = ".json"
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)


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


# ---- 侧车与响应头辅助 ----
def meta_path_for(dest) -> Path:
    return Path(str(dest) + META_SUFFIX)


def _load_meta(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_meta(path: Path, data: dict) -> None:
    try:
        write_json(path, data)
    except Exception:  # noqa: BLE001 - 侧车写失败只是失去续传能力
        pass


def _unlink_best_effort(path) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


def _discard(dest, meta: Path) -> None:
    _unlink_best_effort(dest)
    _unlink_best_effort(meta)


def _header(headers, name: str):
    if headers is None:
        return None
    for key in (name, name.lower(), name.title()):
        try:
            value = headers.get(key)
        except Exception:  # noqa: BLE001 - 头读取失败按缺失处理
            value = None
        if value is not None:
            text = str(value).strip()
            return text or None
    return None


def _status(response) -> int:
    raw = getattr(response, "status", None)
    if raw is None:
        getcode = getattr(response, "getcode", None)
        try:
            raw = getcode() if callable(getcode) else 200
        except Exception:  # noqa: BLE001
            raw = 200
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 200


def _if_range(meta: dict) -> str:
    """优先强 ETag，其次 Last-Modified；弱 ETag 不能用于 If-Range。"""
    etag = str(meta.get("etag") or "").strip()
    if etag and not etag.startswith("W/"):
        return etag
    return str(meta.get("lastModified") or "").strip()


def _resume_prefix(dest, meta: dict, max_bytes: int, expected_size) -> tuple[int, str]:
    path = Path(dest)
    try:
        if not path.is_file() or path.is_symlink():
            return 0, ""
        size = path.stat().st_size
    except OSError:
        return 0, ""
    validator = _if_range(meta)
    total = meta.get("total")
    if size <= 0 or not validator:
        return 0, ""
    if size > max_bytes or (expected_size and size > expected_size):
        _discard(dest, meta_path_for(dest))
        return 0, ""
    if expected_size and isinstance(total, int) and total not in (0, expected_size):
        _discard(dest, meta_path_for(dest))
        return 0, ""
    return size, validator


def _emit(progress, downloaded: int, total) -> None:
    if progress is None:
        return
    try:
        progress(int(downloaded), int(total or 0))
    except Exception:  # noqa: BLE001 - 进度回调失败不影响下载
        pass


def default_download(url: str, dest, *, max_bytes: int, cancel=None, opener=None,
                     timeout: float = 60.0, chunk_size: int = DEFAULT_CHUNK,
                     expected_size=None, progress=None) -> int:
    """把来源写入 ``dest``；返回 ``dest`` 的最终字节数（含续传前缀）。失败抛 ComponentError 子类。"""
    url = validate_source_url(url)
    dest = str(dest)
    meta_path = meta_path_for(dest)
    raise_if_cancelled(cancel)
    http_source = url.lower().startswith(("http://", "https://"))
    offset, validator = 0, ""
    if http_source:
        meta = _load_meta(meta_path)
        offset, validator = _resume_prefix(dest, meta, int(max_bytes), expected_size)
        if expected_size and offset == expected_size and validator:
            _emit(progress, offset, expected_size)
            return offset
    else:
        _unlink_best_effort(meta_path)
    if offset and expected_size and offset >= expected_size:
        _discard(dest, meta_path)
        offset, validator = 0, ""

    request = Request(url)
    if offset > 0 and validator:
        request.add_header("Range", f"bytes={offset}-")
        request.add_header("If-Range", validator)
    open_fn = opener.open if opener is not None else build_opener().open
    try:
        try:
            response = open_fn(request, timeout=timeout)
        except HTTPError as exc:
            if offset > 0 and exc.code == 416:
                _discard(dest, meta_path)
                offset, validator = 0, ""
                response = open_fn(Request(url), timeout=timeout)
            else:
                raise
    except (HTTPError, URLError, OSError, ValueError) as exc:
        raise DownloadError(f"下载失败：{url}：{exc}", details={"url": url}) from exc

    written = 0
    mode = "wb"
    base = 0
    total = expected_size or 0
    declared = None
    try:
        status = _status(response)
        headers = getattr(response, "headers", None)
        raw_length = _header(headers, "Content-Length")
        if raw_length is not None:
            try:
                declared = int(raw_length)
            except (TypeError, ValueError):
                declared = None
        content_range = _header(headers, "Content-Range")
        if status == 206 and offset > 0:
            match = _CONTENT_RANGE_RE.match(content_range or "")
            if not match or match.group(3) == "*":
                _discard(dest, meta_path)
                raise DownloadError(
                    f"服务器返回 206 但 Content-Range 缺失或不合法：{content_range!r}",
                    details={"url": url})
            start, end, total = int(match.group(1)), int(match.group(2)), int(match.group(3))
            if start != offset or end < start or end >= total:
                _discard(dest, meta_path)
                raise DownloadError(
                    f"Content-Range 与续传偏移不一致：{content_range!r}（已有 {offset} 字节）",
                    details={"url": url})
            if expected_size and total != expected_size:
                _discard(dest, meta_path)
                raise SizeMismatch(
                    f"服务器声明的总量 {total} 与索引大小 {expected_size} 不一致：{url}",
                    details={"url": url, "expected": expected_size, "actual": total})
            if declared is not None and declared != end - start + 1:
                _discard(dest, meta_path)
                raise DownloadError(
                    f"206 响应的 Content-Length 与 Content-Range 不一致：{url}",
                    details={"url": url})
            if offset + (end - start + 1) > max_bytes:
                _discard(dest, meta_path)
                raise DownloadTooLarge(
                    f"续传后大小超过上限 {max_bytes}：{url}", details={"url": url})
            mode, base, written = "ab", offset, 0
            total = total or expected_size or 0
        else:
            if status == 206:
                _discard(dest, meta_path)
                raise DownloadError(f"服务器返回了未请求的 206 分段响应：{url}",
                                    details={"url": url})
            if status not in (200, 206):
                raise DownloadError(f"下载响应状态异常：HTTP {status}：{url}",
                                    details={"url": url, "status": status})
            if declared is not None and declared > max_bytes:
                raise DownloadTooLarge(
                    f"来源声明的大小 {declared} 超过上限 {max_bytes}", details={"url": url})
            if expected_size and declared is not None and declared != expected_size:
                _discard(dest, meta_path)
                raise SizeMismatch(
                    f"来源声明的大小 {declared} 与索引 {expected_size} 不一致：{url}",
                    details={"url": url, "expected": expected_size, "actual": declared})
            total = expected_size or (declared or 0)
            if offset > 0:
                _unlink_best_effort(meta_path)
            mode, base, written = "wb", 0, 0
        if http_source:
            _save_meta(meta_path, {
                "url": url,
                "etag": _header(headers, "ETag") or "",
                "lastModified": _header(headers, "Last-Modified") or "",
                "total": int(total or 0),
                "expectedSize": int(expected_size or 0),
            })
        raise_if_cancelled(cancel)
        _emit(progress, base, total)
        try:
            handle = open(dest, mode)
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
                current = base + written
                if mode == "ab" and declared is not None and written > declared:
                    _discard(dest, meta_path)
                    raise DownloadError(f"206 响应发送了超出 Content-Range 的数据：{url}",
                                        details={"url": url})
                if current > max_bytes:
                    _unlink_best_effort(meta_path)
                    raise DownloadTooLarge(
                        f"下载内容超过上限 {max_bytes} 字节", details={"url": url})
                if expected_size and current > expected_size:
                    _discard(dest, meta_path)
                    raise SizeMismatch(
                        f"下载内容超过索引大小 {expected_size}：{url}",
                        details={"url": url, "expected": expected_size, "actual": current})
                try:
                    handle.write(chunk)
                except OSError as exc:
                    raise DownloadError(f"写入下载临时文件失败：{exc}") from exc
                _emit(progress, current, total)
        final_size = base + written
        if declared is not None and written != declared:
            raise DownloadError(
                f"下载响应提前结束：期望 {declared} 字节，实际 {written}：{url}",
                details={"url": url})
        if mode == "ab" and final_size != (total or final_size):
            raise DownloadError(
                f"续传后的内容不完整：期望 {total} 字节，实际 {final_size}：{url}",
                details={"url": url})
        if expected_size and final_size != expected_size:
            _discard(dest, meta_path)
            raise SizeMismatch(
                f"来源大小校验失败（期望 {expected_size}，实际 {final_size}）：{url}",
                details={"url": url, "expected": expected_size, "actual": final_size})
        return final_size
    except InstallCancelled:
        _discard(dest, meta_path)
        raise
    except DownloadTooLarge:
        _unlink_best_effort(meta_path)
        raise
    except SizeMismatch:
        _discard(dest, meta_path)
        raise
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - 关闭失败不覆盖主错误
                pass


__all__ = [
    "ALLOWED_SCHEMES", "default_download", "is_cancelled", "meta_path_for",
    "source_urls", "validate_source_url",
]
