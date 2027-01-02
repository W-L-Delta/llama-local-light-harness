# -*- coding: utf-8 -*-
"""组件下载 mixin：确定性 ``.part``、换源、进度上报、验签与临时文件清理。

作为 ``ComponentManager`` 的 mixin 使用；只依赖 self.store / self._fetch / self._opener /
self._download_timeout / self._max_download_bytes / self._resource_lease。
"""
from __future__ import annotations

import os
from pathlib import Path

from .component_errors import (
    ChecksumMismatch, ComponentError, DownloadError, DownloadTooLarge, InstallCancelled,
    SignatureError, SizeMismatch, SourceError,
)
from .component_fetch import default_download, source_urls, validate_source_url
from .component_model import is_cancelled, raise_if_cancelled
from .component_signature import verify_signature


def report_progress(progress, stage: str, downloaded: int = 0, total: int = 0, **extra) -> None:
    """进度回调统一为 dict 事件；回调自身失败不影响安装。"""
    if progress is None:
        return
    event = {"stage": stage, "downloaded": int(downloaded or 0), "total": int(total or 0)}
    event.update(extra)
    try:
        progress(event)
    except Exception:  # noqa: BLE001 - 进度回调异常不影响下载/安装
        pass


def _part_size(part: Path) -> int:
    try:
        return part.stat().st_size if part.is_file() else 0
    except OSError:
        return 0


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


class ComponentDownloadMixin:
    def _fetch_to_part(self, spec, part: Path, url: str, cancel, progress=None) -> None:
        limit = self._max_download_bytes
        if spec.size > limit:
            raise DownloadTooLarge(
                f"索引声明的来源大小 {spec.size} 超过下载上限 {limit}；拒绝下载",
                details={"url": url, "size": spec.size, "limit": limit})
        if spec.size and spec.size < limit:
            limit = spec.size
        raise_if_cancelled(cancel)
        if self._fetch is not None:
            # 注入下载器没有 Range 协议：先清掉旧前缀，避免新旧内容拼接。
            _remove(part)
            _remove(Path(str(part) + ".json"))
            report_progress(progress, "download", 0, spec.size, url=url, source="injected")
            try:
                self._fetch(url, part, max_bytes=limit, cancel=cancel)
            except ComponentError:
                _remove(part)
                _remove(Path(str(part) + ".json"))
                raise
            except Exception as exc:  # noqa: BLE001 - 注入下载器异常转下载错误
                _remove(part)
                _remove(Path(str(part) + ".json"))
                if is_cancelled(cancel):
                    raise InstallCancelled("安装已取消") from exc
                raise DownloadError(
                    f"下载失败：{url}：{type(exc).__name__}: {exc}",
                    details={"url": url}) from exc
            report_progress(progress, "download", _part_size(part), spec.size, url=url,
                            source="injected")
        else:
            report_progress(progress, "download", _part_size(part), spec.size, url=url)
            try:
                default_download(
                    url, part, max_bytes=limit, cancel=cancel, opener=self._opener,
                    timeout=self._download_timeout, expected_size=spec.size or None,
                    progress=lambda done, total: report_progress(
                        progress, "download", done, spec.size or total, url=url))
            except InstallCancelled:
                raise
            except (DownloadTooLarge, SizeMismatch, ComponentError):
                raise
            report_progress(progress, "download", spec.size or _part_size(part), spec.size,
                            url=url)
        raise_if_cancelled(cancel)
        if not part.is_file():
            raise DownloadError(f"下载没有生成临时文件：{url}", details={"url": url})
        try:
            size = part.stat().st_size
        except OSError as exc:
            raise DownloadError(f"无法读取下载临时文件：{exc}", details={"url": url}) from exc
        if size > limit:
            raise DownloadTooLarge(
                f"下载内容 {size} 字节超过上限 {limit}", details={"url": url})
        if spec.size and size != spec.size:
            raise SizeMismatch(
                f"来源大小校验失败（期望 {spec.size}，实际 {size}）：{url}",
                details={"url": url, "expected": spec.size, "actual": size})

    def _ensure_blob(self, spec, cancel, component_id: str = "",
                     progress=None) -> tuple[str, Path, bool, str]:
        """返回 (sha, blob 路径, 本次是否新建 blob, 实际使用的来源 URL)。"""
        blob = self.store.blob_path(spec.sha256)
        if blob.is_file() and not blob.is_symlink():
            try:
                same_size = blob.stat().st_size == spec.size
                if same_size and self.store.sha256_file(blob, cancel=cancel) == spec.sha256:
                    report_progress(progress, "verify", spec.size, spec.size, cached=True)
                    return spec.sha256, blob, False, ""
            except InstallCancelled:
                raise
            except OSError:
                pass
        urls = source_urls(spec.url, spec.mirrors)
        lease = self._resource_lease(spec, "download", component_id)
        part = self.store.part_path(component_id, spec.sha256)
        meta = Path(str(part) + ".json")
        errors: list[dict] = []
        preserve_part = False
        try:
            for url in urls:
                raise_if_cancelled(cancel)
                try:
                    validate_source_url(url)
                    self._fetch_to_part(spec, part, url, cancel, progress=progress)
                    report_progress(progress, "verify", spec.size or _part_size(part),
                                    spec.size, url=url)
                    actual = self.store.sha256_file(part, cancel=cancel)
                    if actual != spec.sha256:
                        raise ChecksumMismatch(
                            f"来源 SHA-256 校验失败（期望 {spec.sha256}，实际 {actual}）：{url}",
                            details={"url": url, "expected": spec.sha256, "actual": actual})
                    if part.stat().st_size != spec.size:
                        raise SizeMismatch(f"来源大小校验失败：{url}", details={"url": url})
                    signature = getattr(spec, "signature", None)
                    verified_signature = {}
                    if signature:
                        verified_signature = verify_signature(signature, artifact_sha256=actual)
                    if verified_signature:
                        report_progress(progress, "verify", spec.size, spec.size, url=url,
                                        signature=verified_signature.get("status", ""))
                except InstallCancelled:
                    _remove(part)
                    _remove(meta)
                    raise
                except SignatureError as exc:
                    _remove(part)
                    _remove(meta)
                    errors.append({"url": url, "code": exc.code, "error": str(exc)})
                    raise
                except (ChecksumMismatch, SizeMismatch, DownloadTooLarge) as exc:
                    _remove(part)
                    _remove(meta)
                    errors.append({"url": url, "code": exc.code, "error": str(exc)})
                    if url == urls[-1]:
                        raise
                    continue
                except (SourceError, DownloadError) as exc:
                    if self._fetch is not None:
                        _remove(part)
                        _remove(meta)
                    errors.append({"url": url, "code": exc.code, "error": str(exc)})
                    continue
                try:
                    blob.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(part, blob)
                except OSError as exc:
                    raise DownloadError(f"无法写入缓存 blob：{exc}", details={"url": url}) from exc
                _remove(meta)
                return spec.sha256, blob, True, url
            if errors and all(item["code"] == SourceError.code for item in errors):
                preview = "；".join(f"{e['url']}: {e['error']}" for e in errors)
                preserve_part = self._fetch is None and part.is_file() and meta.is_file()
                raise SourceError("所有下载来源都不可用：" + preview,
                                  details={"attempts": errors})
            preview = "；".join(f"{e['url']}: {e['error']}" for e in errors)
            preserve_part = self._fetch is None and part.is_file() and meta.is_file()
            raise DownloadError("所有下载来源都失败：" + preview, details={"attempts": errors})
        finally:
            lease.release()
            if not preserve_part:
                _remove(part)
                _remove(meta)


__all__ = ["ComponentDownloadMixin", "report_progress"]
