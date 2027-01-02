# -*- coding: utf-8 -*-
"""更新检查的可选上游查询：GitHub Releases/tags 与 npm registry。

默认不联网；只有 UpdateAssistant.check(network=True)（API 的 network=true 或
环境变量 TLH_UPDATE_CHECK_NETWORK）才查询远端。查询只回答「远端最新版本是什么、
本地索引是否需要更新」，不把远端标签当成资产：可下载资产的 size/SHA-256 仍只取
本地索引，远端版本不会进入 candidates/latest，也不会跳过固定哈希校验。

安全与资源约束：
- 只接受 https、默认 443 端口、无凭据的公开主机名；拒绝 IP 字面量与本机/内网主机名；
- 通过 core.net.http_request 逐跳请求（强制挡内网、钉住已解析 IP、不自动跟随重定向），
  本模块再逐跳校验 Location 并限制主机白名单；
- 响应体不超过 max_bytes，逐次 socket 超时 timeout，另受 net 的整次请求总时限约束；
- 成功结果在进程内存按 TTL 缓存；失败、超时、限流不缓存，只把错误降级进报告，
  本地索引检查结果保持不变。
"""
from __future__ import annotations

import copy
import ipaddress
import json
import re
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import net
from .update_assistant_semver import compare_semver, parse_semver, semver_key

NETWORK_ENV = "TLH_UPDATE_CHECK_NETWORK"
DEFAULT_TIMEOUT = 8.0
DEFAULT_MAX_BYTES = 512 * 1024
DEFAULT_CACHE_TTL = 900.0
MAX_REDIRECTS = 3
MAX_REPORTED_VERSIONS = 20
MAX_KEPT_VERSIONS = 50
REDIRECT_CODES = (301, 302, 303, 307, 308)
GITHUB_API = "https://api.github.com"
DEFAULT_NPM_REGISTRY = "https://registry.npmjs.org"
_NPM_NAME_RE = re.compile(r"^(@[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*$")
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
_GITHUB_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

# 进程内缓存：key -> {"storedAt": monotonic, "result": 源级解析结果}。
_CACHE: dict[str, dict] = {}


class UpstreamError(Exception):
    """上游查询失败；code 用于报告降级原因。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = str(code)


@dataclass(frozen=True)
class RemoteSource:
    kind: str
    key: str
    label: str
    url: str
    headers: tuple = ()
    allowed_hosts: tuple = ()
    repo: str = ""
    package: str = ""
    registry: str = ""


def clear_cache() -> None:
    _CACHE.clear()


def _header(headers: Any, name: str) -> str:
    if not isinstance(headers, Mapping):
        return ""
    for key, value in headers.items():
        if str(key).lower() == name.lower():
            return str(value)
    return ""


def _public_hostname(host: str) -> bool:
    if not host or host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    return bool(_HOST_RE.match(host)) and ".." not in host


def _checked_url(url: Any, allowed_hosts: Sequence[str]) -> str:
    text = str(url or "").strip()
    if not text:
        raise UpstreamError("blocked", "上游地址为空")
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise UpstreamError("blocked", f"上游地址不合法：{exc}") from exc
    if parts.scheme != "https":
        raise UpstreamError("blocked", "上游地址必须使用 https")
    if "@" in parts.netloc:
        raise UpstreamError("blocked", "上游地址不允许携带凭据")
    host = (parts.hostname or "").lower()
    if not _public_hostname(host):
        raise UpstreamError("blocked", f"上游主机不被允许：{host or '（空）'}")
    allowed = {str(item).lower() for item in allowed_hosts}
    if host not in allowed:
        raise UpstreamError("blocked", f"上游主机不在白名单：{host}")
    try:
        port = parts.port
    except ValueError as exc:
        raise UpstreamError("blocked", f"上游端口不合法：{exc}") from exc
    if port not in (None, 443):
        raise UpstreamError("blocked", f"上游端口不被允许：{port}")
    if parts.fragment:
        parts = parts._replace(fragment="")
    return parts.geturl()


def _default_fetch(url: str, headers: Mapping[str, str], timeout: float,
                   max_bytes: int) -> dict:
    """默认传输：net.http_request 强制挡内网、钉住已校验 IP、禁止内部重定向。"""
    return net.http_request(url, method="GET", headers=dict(headers),
                            timeout=float(timeout), max_bytes=int(max_bytes))


def _parse_json(text: str) -> Any:
    try:
        return json.loads(str(text).lstrip("\ufeff"))
    except (TypeError, ValueError) as exc:
        raise UpstreamError("invalid_json", f"上游响应不是合法 JSON：{exc}") from exc


def _normalize_tag(tag: Any) -> str | None:
    if not isinstance(tag, str):
        return None
    text = tag.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    if not text or parse_semver(text) is None:
        return None
    return text


def _sort_versions(items: Sequence[Any]) -> list[str]:
    unique = {str(item): True for item in items
              if parse_semver(str(item)) is not None}
    return sorted(unique, key=semver_key, reverse=True)


def _latest_stable(versions: Sequence[str]) -> str | None:
    for version in versions:
        parsed = parse_semver(version)
        if parsed is not None and parsed[3] is None:
            return version
    return None


def _github_repo_from_url(url: Any) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() != "github.com":
        return ""
    if parts.port not in (None, 80, 443) or "@" in parts.netloc:
        return ""
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) < 2:
        return ""
    owner, repo = segments[0], segments[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if owner in (".", "..") or repo in (".", ".."):
        return ""
    if not _GITHUB_SEGMENT_RE.match(owner) or not _GITHUB_SEGMENT_RE.match(repo):
        return ""
    return f"{owner}/{repo}"


def _npm_registry_base(registry: Any) -> str | None:
    text = str(registry or "").strip()
    if not text:
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.scheme != "https" or "@" in parts.netloc or parts.query or parts.fragment:
        return None
    host = (parts.hostname or "").lower()
    if not _public_hostname(host):
        return None
    try:
        if parts.port not in (None, 443):
            return None
    except ValueError:
        return None
    return parts.geturl().rstrip("/")


def _iter_variants(spec: Any):
    for version in getattr(spec, "versions", {}).values():
        for variant in getattr(version, "variants", {}).values():
            yield variant


def sources_for(spec: Any) -> list[RemoteSource]:
    """从本地索引派生实时查询源；索引之外不接受调用方传入地址。"""
    sources: list[RemoteSource] = []
    seen: set[str] = set()

    def add(source: RemoteSource) -> None:
        if source.key in seen:
            return
        seen.add(source.key)
        sources.append(source)

    candidates = [getattr(spec, "homepage", "")]
    candidates.extend(getattr(variant, "homepage", "") for variant in _iter_variants(spec))
    repo = ""
    for candidate in candidates:
        repo = _github_repo_from_url(candidate)
        if repo:
            break
    if repo:
        add(RemoteSource(
            kind="github", key=f"github:{repo}", label="GitHub Releases",
            url=f"{GITHUB_API}/repos/{repo}/releases?per_page=30",
            headers=(("Accept", "application/vnd.github+json"),
                     ("X-GitHub-Api-Version", "2022-11-28")),
            allowed_hosts=("api.github.com", "github.com"), repo=repo))

    for variant in _iter_variants(spec):
        package = getattr(variant, "package", None)
        if not isinstance(package, Mapping) or str(package.get("manager") or "") != "npm":
            continue
        name = str(package.get("name") or "").strip()
        if not _NPM_NAME_RE.match(name):
            continue
        base = _npm_registry_base(package.get("registry") or DEFAULT_NPM_REGISTRY)
        if base is None:
            continue
        host = (urllib.parse.urlsplit(base).hostname or "").lower()
        url = base + "/" + urllib.parse.quote(name, safe="@")
        add(RemoteSource(
            kind="npm", key=f"npm:{host}:{name}", label="npm registry", url=url,
            headers=(("Accept", "application/vnd.npm.install-v1+json"),),
            allowed_hosts=(host,), package=name, registry=base))
    return sources


def _github_release_versions(items: Any) -> tuple[list[str], dict[str, str], list[str]]:
    versions: list[str] = []
    tags: dict[str, str] = {}
    ignored: list[str] = []
    if not isinstance(items, list):
        return versions, tags, ignored
    for item in items:
        if not isinstance(item, Mapping) or item.get("draft") is True:
            continue
        tag = item.get("tag_name")
        if not isinstance(tag, str):
            continue
        tag = tag.strip()
        version = _normalize_tag(tag)
        if version is None:
            if tag and tag not in ignored and len(ignored) < MAX_REPORTED_VERSIONS:
                ignored.append(tag)
            continue
        versions.append(version)
        tags.setdefault(version, tag)
    return versions, tags, ignored


def _github_tag_versions(items: Any) -> tuple[list[str], dict[str, str], list[str]]:
    versions: list[str] = []
    tags: dict[str, str] = {}
    ignored: list[str] = []
    if not isinstance(items, list):
        return versions, tags, ignored
    for item in items:
        if not isinstance(item, Mapping):
            continue
        name = item.get("name")
        if not isinstance(name, str):
            continue
        name = name.strip()
        version = _normalize_tag(name)
        if version is None:
            if name and name not in ignored and len(ignored) < MAX_REPORTED_VERSIONS:
                ignored.append(name)
            continue
        versions.append(version)
        tags.setdefault(version, name)
    return versions, tags, ignored


class UpstreamClient:
    """查询上游并给出可降级报告；默认传输走 net.http_request，测试可注入 fetch。"""

    def __init__(self, *, fetch: Callable | None = None, timeout: float = DEFAULT_TIMEOUT,
                 max_bytes: int = DEFAULT_MAX_BYTES, cache_ttl: float = DEFAULT_CACHE_TTL,
                 cache: dict | None = None, clock: Callable[[], float] = time.monotonic):
        self._transport = fetch if fetch is not None else _default_fetch
        if not callable(self._transport):
            raise ValueError("fetch 必须是可调用对象")
        self.timeout = float(timeout)
        self.max_bytes = int(max_bytes)
        self.cache_ttl = float(cache_ttl)
        if self.timeout <= 0 or self.max_bytes <= 0:
            raise ValueError("timeout 与 max_bytes 必须为正数")
        self._cache = cache if cache is not None else _CACHE
        self._clock = clock
        self._attempts = 0
        self._redirects = 0

    def _request(self, url: str, headers: Mapping[str, str],
                 allowed_hosts: Sequence[str]) -> str:
        current = _checked_url(url, allowed_hosts)
        for _ in range(MAX_REDIRECTS + 1):
            self._attempts += 1
            try:
                response = self._transport(current, dict(headers), float(self.timeout),
                                           int(self.max_bytes))
            except UpstreamError:
                raise
            except net.SSRFBlocked as exc:
                raise UpstreamError("blocked", str(exc)) from exc
            except net.HTTPTimeout as exc:
                raise UpstreamError("timeout", str(exc)) from exc
            except TimeoutError as exc:
                raise UpstreamError(
                    "timeout", f"上游请求超时：{type(exc).__name__}: {exc}") from exc
            except Exception as exc:  # noqa: BLE001 - 网络异常统一降级
                raise UpstreamError(
                    "network", f"{type(exc).__name__}: {exc}") from exc
            if not isinstance(response, Mapping):
                raise UpstreamError("bad_response", "上游响应结构不合法")
            try:
                status = int(response.get("status") or 0)
            except (TypeError, ValueError):
                status = 0
            if status in REDIRECT_CODES:
                location = _header(response.get("headers"), "Location")
                if not location:
                    raise UpstreamError("bad_redirect", f"HTTP {status} 缺少 Location")
                target = urllib.parse.urljoin(current, location)
                try:
                    current = _checked_url(target, allowed_hosts)
                except UpstreamError as exc:
                    raise UpstreamError("blocked", "重定向被拒绝：" + str(exc)) from exc
                self._redirects += 1
                continue
            if status != 200:
                raise UpstreamError("http_status", f"上游返回 HTTP {status}")
            if response.get("truncated"):
                raise UpstreamError(
                    "too_large", f"上游响应超过大小上限 {self.max_bytes} 字节")
            text = response.get("text")
            if not isinstance(text, str):
                raise UpstreamError("bad_response", "上游响应缺少文本内容")
            raw_bytes = response.get("raw_bytes")
            try:
                size = int(raw_bytes) if raw_bytes is not None else len(text.encode("utf-8"))
            except (TypeError, ValueError):
                size = len(text.encode("utf-8"))
            if size > self.max_bytes:
                raise UpstreamError(
                    "too_large", f"上游响应超过大小上限 {self.max_bytes} 字节")
            return text
        raise UpstreamError("too_many_redirects", f"上游重定向超过 {MAX_REDIRECTS} 次")

    def _failure(self, source: RemoteSource, code: str, message: str) -> dict:
        text = str(message or "")
        if len(text) > 300:
            text = text[:300]
        return {
            "kind": source.kind, "label": source.label, "url": source.url,
            "ok": False, "reachable": False, "cached": False,
            "requests": self._attempts, "redirects": self._redirects,
            "versions": [], "versionCount": 0, "latestVersion": None,
            "latestTag": "", "newestVersion": None, "distTags": {},
            "ignoredTags": [], "repo": source.repo, "package": source.package,
            "registry": source.registry, "code": code, "error": text,
        }

    def _query_github(self, source: RemoteSource) -> dict:
        headers = dict(source.headers)
        data = _parse_json(self._request(source.url, headers, source.allowed_hosts))
        if not isinstance(data, list):
            raise UpstreamError("bad_response", "GitHub Releases 响应不是列表")
        versions, tag_map, ignored = _github_release_versions(data)
        endpoint = "releases"
        if not versions:
            tags_url = f"{GITHUB_API}/repos/{source.repo}/tags?per_page=100"
            tags_data = _parse_json(self._request(tags_url, headers, source.allowed_hosts))
            if not isinstance(tags_data, list):
                raise UpstreamError("bad_response", "GitHub tags 响应不是列表")
            more, more_tags, more_ignored = _github_tag_versions(tags_data)
            versions = versions + more
            tag_map.update(more_tags)
            ignored = (ignored + more_ignored)[:MAX_REPORTED_VERSIONS]
            endpoint = "tags"
        versions = _sort_versions(versions)
        newest = versions[0] if versions else None
        latest = _latest_stable(versions) or newest
        return {
            "kind": source.kind, "label": source.label, "url": source.url,
            "endpoint": endpoint, "versions": versions[:MAX_KEPT_VERSIONS],
            "versionCount": len(versions), "latestVersion": latest,
            "latestTag": str(tag_map.get(latest) or latest or ""),
            "newestVersion": newest, "distTags": {}, "ignoredTags": ignored,
            "repo": source.repo, "package": "", "registry": "",
        }

    def _query_npm(self, source: RemoteSource) -> dict:
        data = _parse_json(self._request(source.url, dict(source.headers),
                                         source.allowed_hosts))
        if not isinstance(data, Mapping):
            raise UpstreamError("bad_response", "npm registry 响应不是对象")
        raw_tags = data.get("dist-tags")
        dist_tags: dict[str, str] = {}
        if isinstance(raw_tags, Mapping):
            for key, value in raw_tags.items():
                if isinstance(key, str) and isinstance(value, str) and key and value:
                    dist_tags[key] = value
        versions: list[str] = []
        ignored: list[str] = []
        raw_versions = data.get("versions")
        if isinstance(raw_versions, Mapping):
            for key in raw_versions:
                if not isinstance(key, str):
                    continue
                version = _normalize_tag(key)
                if version is None:
                    if key and key not in ignored and len(ignored) < MAX_REPORTED_VERSIONS:
                        ignored.append(key)
                    continue
                versions.append(version)
        versions = _sort_versions(versions)
        newest = versions[0] if versions else None
        latest = _normalize_tag(dist_tags.get("latest")) if dist_tags.get("latest") else None
        if latest is None:
            latest = _latest_stable(versions) or newest
        return {
            "kind": source.kind, "label": source.label, "url": source.url,
            "endpoint": "packument", "versions": versions[:MAX_KEPT_VERSIONS],
            "versionCount": len(versions), "latestVersion": latest,
            "latestTag": str(dist_tags.get("latest") or latest or ""),
            "newestVersion": newest, "distTags": dist_tags, "ignoredTags": ignored,
            "repo": "", "package": source.package, "registry": source.registry,
        }

    def query_source(self, source: RemoteSource) -> dict:
        self._attempts = 0
        self._redirects = 0
        now = self._clock()
        if self.cache_ttl > 0:
            entry = self._cache.get(source.key)
            if isinstance(entry, Mapping):
                try:
                    age = now - float(entry.get("storedAt") or 0)
                except (TypeError, ValueError):
                    age = self.cache_ttl + 1
                if 0 <= age < self.cache_ttl:
                    cached = copy.deepcopy(entry.get("result") or {})
                    cached.update({"cached": True, "requests": 0, "redirects": 0})
                    return cached
        try:
            if source.kind == "github":
                result = self._query_github(source)
            elif source.kind == "npm":
                result = self._query_npm(source)
            else:
                raise UpstreamError("bad_source", f"不支持的上游类型：{source.kind}")
        except UpstreamError as exc:
            return self._failure(source, exc.code, str(exc))
        except Exception as exc:  # noqa: BLE001 - 解析异常降级为上游错误
            return self._failure(source, "error", f"{type(exc).__name__}: {exc}")
        result.update({"ok": True, "reachable": True, "cached": False,
                       "requests": self._attempts, "redirects": self._redirects})
        if self.cache_ttl > 0:
            self._cache[source.key] = {"storedAt": now,
                                       "result": copy.deepcopy(result)}
        return result

    def query(self, sources: Sequence[RemoteSource]) -> dict:
        results = [self.query_source(source) for source in sources]
        ok_results = [item for item in results if item.get("ok")]
        all_versions: list[str] = []
        for item in ok_results:
            all_versions.extend(item.get("versions") or [])
        versions = _sort_versions(all_versions)
        latest: str | None = None
        latest_tag = ""
        for item in ok_results:
            candidate = item.get("latestVersion")
            if candidate and (latest is None or compare_semver(candidate, latest) > 0):
                latest = candidate
                latest_tag = str(item.get("latestTag") or candidate)
        newest = versions[0] if versions else None
        network_used = any(int(item.get("requests") or 0) > 0 for item in results)
        errors = [{
            "source": item.get("label") or item.get("kind") or "",
            "code": item.get("code") or "error",
            "error": item.get("error") or "",
        } for item in results if not item.get("ok")]
        if not sources:
            errors.append({
                "source": "", "code": "no_upstream",
                "error": "本地索引未提供可查询的 GitHub/npm 上游",
            })
        return {
            "requested": True, "configured": bool(sources),
            "networkUsed": network_used,
            "cached": bool(results) and not network_used and bool(ok_results),
            "reachable": bool(ok_results), "available": latest is not None,
            "latestVersion": latest, "latestTag": latest_tag,
            "newestVersion": newest,
            "versions": versions[:MAX_REPORTED_VERSIONS],
            "versionCount": len(versions),
            "sources": results, "errors": errors,
            "degraded": bool(errors), "checkedAt": time.time(),
        }


def _index_latest(spec: Any) -> str | None:
    versions = [name for name in getattr(spec, "versions", {})
                if parse_semver(name) is not None]
    return max(versions, key=semver_key) if versions else None


def attach_upstream(result: dict, spec: Any, component_id: str, current_version: Any, *,
                    network: bool = False, client: UpstreamClient | None = None) -> dict:
    """把可选上游报告附加到本地索引检查结果；不修改 candidates/latest。"""
    if not network:
        result["upstream"] = None
        result["networkUsed"] = False
        return result
    report = (client or UpstreamClient()).query(sources_for(spec))
    index_latest = _index_latest(spec)
    latest = report.get("latestVersion")
    report["component"] = component_id
    report["currentVersion"] = str(current_version)
    report["indexLatestVersion"] = index_latest
    report["inIndex"] = bool(
        latest and (latest in getattr(spec, "versions", {})
                    or report.get("latestTag") in getattr(spec, "versions", {})))
    report["needsIndexUpdate"] = bool(
        latest and (index_latest is None or compare_semver(latest, index_latest) > 0))
    report["updateAvailable"] = bool(
        latest and compare_semver(latest, str(current_version)) > 0)
    report["assetMetadataFromIndex"] = True
    result["upstream"] = report
    result["networkUsed"] = bool(report.get("networkUsed"))
    return result


__all__ = [
    "DEFAULT_CACHE_TTL", "DEFAULT_MAX_BYTES", "DEFAULT_TIMEOUT", "NETWORK_ENV",
    "RemoteSource", "UpstreamClient", "UpstreamError", "attach_upstream", "clear_cache",
    "sources_for",
]
