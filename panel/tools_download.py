# -*- coding: utf-8 -*-
"""download_file：受控公网下载（GET、SSRF 防护、流式写盘、大小上限、原子替换）。

设计（2026-12-23 既定设计）：
- 权限 write：目标必须在工作区内；只有 full 才允许越界（越界由审批每次确认）。
- 风险 kind=write（中危）；默认最多 50MB，硬上限读控制台 [tools] download_max_mb（默认 512）。
- 只 GET http/https 公网地址；直连钉已校验 IP；重定向逐跳复核（最多 5 跳）；
  不带自定义 header / Cookie / 登录；流式写 .part，成功后 os.replace，失败清理。
- 不把正文读进上下文，只返回路径/字节/SHA256/内容类型/最终 URL。
"""
from __future__ import annotations

import hashlib
import http.client
import os
import re
import socket
import ssl
import time
import urllib.parse
import uuid
from pathlib import Path

from config import cfg_get, parse_conf
from core import net
from tools_common import _err

DEFAULT_MB = 50
DEFAULT_MAX_MB = 512
SETTING_MAX_MB = 4096
TOTAL_TIMEOUT = 600.0
CONNECT_TIMEOUT = 20.0
MAX_REDIRECTS = 5
_CHUNK = 64 * 1024
DOWNLOAD_RAM_BYTES = 1024 ** 2
_REDIRECT_CODES = (301, 302, 303, 307, 308)


class DownloadTooBig(ValueError):
    """响应超过本次/控制台允许的大小。"""


class DownloadHTTPError(ValueError):
    """非 2xx 的 HTTP 错误（不重试其它 IP）。"""


def configured_max_mb() -> int:
    """控制台 [tools] download_max_mb；缺省 512，夹到 1..4096。"""
    try:
        raw = cfg_get(parse_conf(), "tools", "download_max_mb", str(DEFAULT_MAX_MB))
        value = int(str(raw).strip())
    except (TypeError, ValueError, OSError):
        value = DEFAULT_MAX_MB
    return max(1, min(SETTING_MAX_MB, value))


def _limit_mb(requested, hard_max: int) -> int:
    try:
        value = int(requested)
    except (TypeError, ValueError):
        value = DEFAULT_MB
    return max(1, min(int(hard_max), value))


def _target_bytes(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    return target


def _stream_once(ip: str, scheme: str, host: str, port: int, target: str,
                 fh, max_bytes: int, deadline: float) -> dict:
    """对某个已校验 IP 发一次 GET 并把成功响应流式写入 fh；重定向返回 location。"""
    conn = timer = None
    try:
        sock_timeout = max(0.01, min(CONNECT_TIMEOUT, max(0.01, deadline - time.monotonic())))
        if scheme == "https":
            conn = net._PinnedHTTPSConnection(
                host, port, ip, timeout=sock_timeout,
                context=ssl.create_default_context())
        else:
            conn = net._PinnedHTTPConnection(host, port, ip, timeout=sock_timeout)
        headers = {
            "User-Agent": net.UA,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "Connection": "close",
        }
        conn.request("GET", target, headers=headers)
        timer = net._arm_deadline(conn, deadline)
        resp = conn.getresponse()
        status = int(resp.status)
        reason = str(resp.reason or "")
        if status in _REDIRECT_CODES:
            loc = resp.getheader("Location") or ""
            if not loc:
                raise DownloadHTTPError(f"HTTP {status} 但缺少 Location")
            return {"kind": "redirect", "location": loc}
        if not (200 <= status < 300):
            try:
                body = resp.read(2048).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            body = re.sub(r"\s+", " ", body).strip()[:300]
            raise DownloadHTTPError(f"HTTP {status} {reason}：{body or '（无错误正文）'}")
        ctype = resp.getheader("Content-Type") or ""
        cl = resp.getheader("Content-Length")
        if cl:
            try:
                declared = int(cl)
            except ValueError:
                declared = 0
            if declared > max_bytes:
                raise DownloadTooBig(f"Content-Length={declared} 超过本次上限 {max_bytes} 字节")
        total = 0
        sha = hashlib.sha256()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise net.HTTPTimeout(f"下载超时（总时限 {TOTAL_TIMEOUT:g} 秒）")
            try:
                if conn.sock is not None:
                    conn.sock.settimeout(max(0.001, remaining))
            except (AttributeError, OSError):
                pass
            try:
                chunk = resp.read(_CHUNK)
            except (TimeoutError, socket.timeout) as exc:
                raise net.HTTPTimeout(f"读取超时（总时限 {TOTAL_TIMEOUT:g} 秒）") from exc
            except (OSError, http.client.HTTPException) as exc:
                if time.monotonic() >= deadline:
                    raise net.HTTPTimeout(f"下载超时（总时限 {TOTAL_TIMEOUT:g} 秒）") from exc
                raise
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise DownloadTooBig(f"响应超过本次上限 {max_bytes} 字节")
            fh.write(chunk)
            sha.update(chunk)
        return {"kind": "ok", "status": status, "content_type": ctype,
                "bytes": total, "sha256": sha.hexdigest()}
    finally:
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # noqa: BLE001
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def download_to_file(url: str, part_path: Path, *, max_bytes: int,
                     deadline: float | None = None) -> dict:
    """下载到 part_path（调用方负责最终 os.replace 与清理）。返回元信息。"""
    if deadline is None:
        deadline = time.monotonic() + TOTAL_TIMEOUT
    cur, host, port, addrs = net._split_checked_url(url, force_block_private=True)
    if not addrs:
        raise net.SSRFBlocked("目标没有可用的公网地址")
    with open(part_path, "wb") as fh:
        for _hop in range(MAX_REDIRECTS + 1):
            parsed = urllib.parse.urlsplit(cur)
            scheme = parsed.scheme
            target = _target_bytes(cur)
            host_ascii = net._host_ascii(host)
            last_exc: Exception | None = None
            result = None
            for ip in addrs:
                if time.monotonic() >= deadline:
                    raise net.HTTPTimeout(f"下载超时（总时限 {TOTAL_TIMEOUT:g} 秒）")
                fh.seek(0)
                fh.truncate(0)
                try:
                    result = _stream_once(ip, scheme, host_ascii, port, target,
                                          fh, max_bytes, deadline)
                    break
                except net.HTTPTimeout:
                    raise
                except DownloadTooBig:
                    raise
                except DownloadHTTPError:
                    raise
                except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
                    if time.monotonic() >= deadline:
                        raise net.HTTPTimeout(f"下载超时（总时限 {TOTAL_TIMEOUT:g} 秒）") from exc
                    last_exc = exc
            if result is None:
                if last_exc is not None:
                    raise last_exc
                raise OSError(f"连接失败：{cur}")
            if result["kind"] == "redirect":
                nxt = urllib.parse.urljoin(cur, result["location"])
                cur, host, port, addrs = net._split_checked_url(nxt, force_block_private=True)
                if not addrs:
                    raise net.SSRFBlocked("重定向目标没有可用的公网地址")
                continue
            result["url"] = cur
            result["host"] = host
            return result
    raise ValueError(f"重定向次数过多（最多 {MAX_REDIRECTS} 跳）")


def _tool_download_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    from tools_fs import _resolve

    url = str(args.get("url") or "").strip()
    dest = str(args.get("dest_path") or "").strip()
    if not url:
        return _err("download_file", "url 不能为空", "给出一个公网 http/https URL")
    if not re.match(r"^https?://", url, re.I):
        return _err("download_file", "只允许 http/https URL", "不要下载 file:/ftp:/data: 等本地或其它协议")
    if not dest:
        return _err("download_file", "dest_path 不能为空", "给出工作区内的保存路径，例如 downloads/report.pdf")
    hard_max = configured_max_mb()
    limit_mb = _limit_mb(args.get("max_size_mb", DEFAULT_MB), hard_max)
    limit_bytes = limit_mb * 1024 * 1024
    overwrite = args.get("overwrite") is True
    try:
        target = _resolve(workspace, dest, level)
    except PermissionError as exc:
        return _err("download_file", str(exc), "write 权限只能写工作区内；需要越界请用 full 并按提示确认")
    except ValueError as exc:
        return _err("download_file", f"目标路径不合法：{exc}", "给工作区内的相对路径")
    if target.exists():
        if target.is_dir():
            return _err("download_file", f"目标是目录：{target}", "dest_path 要写到具体文件名")
        if not overwrite:
            return _err("download_file", f"目标已存在：{target}",
                        "换一个 dest_path，或传 overwrite=true 允许原子覆盖")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _err("download_file", f"无法创建目标目录：{exc}", "检查工作区路径权限")
    part = target.with_name(target.name + ".part-" + uuid.uuid4().hex[:10])
    from core import resource_runtime
    from core.resource_governor import ResourceGovernorError

    lease = None
    try:
        try:
            lease = resource_runtime.acquire_operation(
                "download_file", owner="download", ram_bytes=DOWNLOAD_RAM_BYTES,
                disk_bytes=limit_bytes, timeout_ms=resource_runtime.OPERATION_TIMEOUT_MS)
        except ResourceGovernorError as exc:
            return _err("download_file", f"资源准入未通过，未开始下载：{exc}",
                        "稍后重试或等待其它下载/安装结束；可在 /api/state 的 resources 查看排队")
        meta = download_to_file(url, part, max_bytes=limit_bytes)
        if not overwrite and target.exists():
            raise FileExistsError(f"下载期间目标已出现：{target}")
        try:
            with open(part, "r+b") as fh:
                os.fsync(fh.fileno())
        except OSError:
            pass
        os.replace(part, target)
        size = int(meta.get("bytes") or 0)
        return (
            f"已下载：{target}\n"
            f"大小：{size} 字节（{size / 1048576:.2f} MB）\n"
            f"SHA256：{meta.get('sha256') or ''}\n"
            f"Content-Type：{meta.get('content_type') or '(none)'}\n"
            f"最终 URL：{meta.get('url') or url}\n"
            f"本次上限：{limit_mb} MB（控制台硬上限 {hard_max} MB）"
        )
    except net.SSRFBlocked as exc:
        return _err("download_file", str(exc),
                    "只允许公网 http/https 地址；本机、内网、云元数据与重定向到这些地址都被禁止")
    except net.HTTPTimeout as exc:
        return _err("download_file", str(exc), "文件太大/网络太慢；可调小范围或稍后重试")
    except DownloadTooBig as exc:
        return _err("download_file", str(exc),
                    "用 max_size_mb 调大本次上限（不能超过控制台硬上限），或换更小的资源")
    except DownloadHTTPError as exc:
        return _err("download_file", str(exc), "检查 URL 是否正确/是否需要登录（本工具不支持认证）")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return _err("download_file", f"下载失败：{type(exc).__name__}: {exc}",
                    "检查网络/URL/磁盘空间；失败不会留下半截目标文件")
    except Exception as exc:  # noqa: BLE001
        return _err("download_file", f"下载失败：{type(exc).__name__}: {exc}", "可重试；失败会清理 .part")
    finally:
        if lease is not None:
            lease.release()
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
