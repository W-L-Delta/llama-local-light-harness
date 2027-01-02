# -*- coding: utf-8 -*-
"""MCP server 注册表：JSON 持久化、严格校验、缓存与清单变化检测。

数据目录可注入（测试/多实例用临时目录）；默认写入项目数据目录的
``mcp-servers.json``。同一 ID 只允许一条配置；配置只保存引用，不保存凭据值。
工具缓存由 ``set_tools`` 写入，重新上升 profile 或任何连接定义变化都会清空
缓存，避免旧的最低权限记录继续放行。
"""
from __future__ import annotations

import copy
import json
import math
import re
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Mapping

from core import atomicfile, panelpaths
from core.mcp_errors import McpConfigError, McpNotFound
from core.mcp_profile import PROFILE_LEVELS, TRANSPORTS, is_remote_transport
from core.mcp_protocol import (DEFAULT_IDLE_TIMEOUT_S, DEFAULT_TIMEOUT, MAX_IDLE_TIMEOUT_S,
                               MAX_TIMEOUT, MIN_IDLE_TIMEOUT_S, MIN_TIMEOUT, TOOL_NAME_RE,
                               make_model_name, manifest_diff, manifest_version,
                               normalize_tools)
from core.mcp_refs import parse_reference, valid_env_name
from core.tool_relations import normalize_exclusive_group, normalize_overlaps
from core.workspaceroots import norm_path, root_problem

SCHEMA_VERSION = 1
FILE_NAME = "mcp-servers.json"
MAX_SERVERS = 200
MAX_ARGS = 128
MAX_ARG_LEN = 4096
MAX_ENV = 64
MAX_HEADERS = 32
MAX_ROOTS = 32
MAX_NAME_LEN = 200
MAX_URL_LEN = 2048
MAX_COMMAND_LEN = 2048
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
HEADER_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_FORBIDDEN_HEADERS = frozenset({
    "host", "content-length", "transfer-encoding", "connection", "upgrade",
    "accept", "content-type", "mcp-session-id", "mcp-protocol-version",
})
_SENSITIVE_QUERY = ("token", "key", "secret", "password", "passwd", "auth", "sig",
                    "signature", "session", "credential", "code")
_CACHE_PRESERVING = frozenset({"name", "enabled", "timeout", "idle_timeout_s"})
_ALLOWED = frozenset({
    "id", "name", "transport", "command", "args", "env", "url", "headers",
    "profile", "enabled", "workspace_roots", "pinned_version", "timeout",
    "idle_timeout_s", "tool_overrides", "tools", "tools_version", "tools_updated_at",
})


def valid_server_id(raw: Any) -> bool:
    return bool(ID_RE.match(str(raw or "")))


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _clean_text(value: Any, *, field: str, max_len: int, allow_empty: bool = False) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise McpConfigError(f"{field} 必须是字符串")
    if not text and not allow_empty:
        raise McpConfigError(f"{field} 不能为空")
    if len(text) > max_len:
        raise McpConfigError(f"{field} 超过长度上限 {max_len}")
    if _has_control(text):
        raise McpConfigError(f"{field} 不能包含控制字符/换行")
    return text


def _string_list(raw: Any, *, field: str, max_items: int, max_len: int) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise McpConfigError(f"{field} 必须是字符串数组")
    if len(raw) > max_items:
        raise McpConfigError(f"{field} 条目超过上限 {max_items}")
    return [_clean_text(item, field=f"{field}[{index}]", max_len=max_len)
            for index, item in enumerate(raw)]


def _reference_map(raw: Any, *, field: str, kind: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise McpConfigError(f"{field} 必须是对象")
    limit = MAX_ENV if kind == "env" else MAX_HEADERS
    if len(raw) > limit:
        raise McpConfigError(f"{field} 条目超过上限 {limit}")
    out: dict[str, str] = {}
    for key, ref in raw.items():
        name = str(key or "").strip()
        if kind == "env":
            if not valid_env_name(name):
                raise McpConfigError(f"{field} 的变量名非法：{name or '空'}")
        else:
            if not HEADER_RE.match(name):
                raise McpConfigError(f"{field} 的请求头名非法：{name or '空'}")
            if name.lower() in _FORBIDDEN_HEADERS:
                raise McpConfigError(f"{field} 不允许覆盖协议头：{name}")
        if not isinstance(ref, str):
            raise McpConfigError(f"{field}.{name} 必须是引用字符串")
        parse_reference(ref, where=f"{field}.{name}")
        out[name] = ref.strip()
    return out


def _validate_url(raw: Any) -> str:
    text = _clean_text(raw, field="url", max_len=MAX_URL_LEN)
    if any(ch.isspace() for ch in text):
        raise McpConfigError("url 不能包含空白")
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in ("http", "https"):
        raise McpConfigError("url 只允许 http/https")
    if "@" in parsed.netloc:
        raise McpConfigError("url 不能包含账号信息或凭据；认证请使用 headers 引用")
    if not parsed.hostname:
        raise McpConfigError("url 缺少主机名")
    try:
        _port = parsed.port
    except ValueError as exc:
        raise McpConfigError("url 端口非法") from exc
    if parsed.fragment:
        raise McpConfigError("url 不能包含片段（#）")
    for key, _value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        low = str(key).lower()
        if any(word in low for word in _SENSITIVE_QUERY):
            raise McpConfigError("url 的 query 不能携带凭据；认证请使用 headers 引用")
    return text


def _validate_timeout(raw: Any) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise McpConfigError("timeout 必须是数字（秒）")
    value = float(raw)
    if not math.isfinite(value) or value < MIN_TIMEOUT or value > MAX_TIMEOUT:
        raise McpConfigError(f"timeout 需要在 {MIN_TIMEOUT:g}..{MAX_TIMEOUT:g} 秒之间")
    return value


def _validate_idle_timeout(raw: Any) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise McpConfigError("idle_timeout_s 必须是数字（秒）；0 表示禁用")
    value = float(raw)
    if not math.isfinite(value) or value < 0 or value > MAX_IDLE_TIMEOUT_S:
        raise McpConfigError(
            f"idle_timeout_s 需要为 0（禁用）或 {MIN_IDLE_TIMEOUT_S:g}..{MAX_IDLE_TIMEOUT_S:g} 秒")
    if 0 < value < MIN_IDLE_TIMEOUT_S:
        raise McpConfigError(
            f"idle_timeout_s 不能小于 {MIN_IDLE_TIMEOUT_S:g} 秒；可设为 0 禁用空闲退出")
    return value


def _validate_roots(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise McpConfigError("workspace_roots 必须是字符串数组")
    if len(raw) > MAX_ROOTS:
        raise McpConfigError(f"workspace_roots 条目超过上限 {MAX_ROOTS}")
    out: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        text = _clean_text(item, field=f"workspace_roots[{index}]", max_len=4096)
        problem = root_problem(text)
        if problem:
            raise McpConfigError(f"workspace_roots[{index}] 非法：{problem}")
        key = norm_path(text)
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


def _validate_overrides(raw: Any, *, server_id: str = "") -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise McpConfigError("tool_overrides 必须是对象")
    if len(raw) > 500:
        raise McpConfigError("tool_overrides 条目超过上限 500")
    out: dict[str, Any] = {}
    for key, value in raw.items():
        name = str(key or "").strip()
        if not name or not TOOL_NAME_RE.match(name):
            raise McpConfigError(f"tool_overrides 的工具名非法：{name or '空'}")
        if isinstance(value, str):
            level = value.strip().lower()
            if level not in PROFILE_LEVELS:
                raise McpConfigError(f"tool_overrides.{name} 只能是 read/write/full")
            out[name] = level
            continue
        if not isinstance(value, Mapping) or not value:
            raise McpConfigError(
                f"tool_overrides.{name} 必须是权限字符串或非空对象"
                "（level/required_level/exclusive_group/overlaps）")
        allowed = {"level", "required_level", "exclusive_group", "overlaps"}
        unknown = sorted(str(field) for field in value if str(field) not in allowed)
        if unknown:
            raise McpConfigError(
                f"tool_overrides.{name} 不支持字段 {'/'.join(unknown)}"
                "（只接受 level/required_level/exclusive_group/overlaps）")
        item: dict[str, Any] = {}
        levels: dict[str, str] = {}
        for field in ("level", "required_level"):
            if field not in value:
                continue
            level = value.get(field)
            if not isinstance(level, str) or level.strip().lower() not in PROFILE_LEVELS:
                raise McpConfigError(f"tool_overrides.{name}.{field} 只能是 read/write/full")
            levels[field] = level.strip().lower()
        if len(set(levels.values())) > 1:
            raise McpConfigError(f"tool_overrides.{name} 的 level 与 required_level 不一致")
        for field, level in levels.items():
            item[field] = level
        if "exclusive_group" in value:
            group, group_errors = normalize_exclusive_group(value.get("exclusive_group"))
            if group_errors:
                raise McpConfigError(f"tool_overrides.{name}.exclusive_group：{group_errors[0]}")
            item["exclusive_group"] = group
        if "overlaps" in value:
            self_name = make_model_name(server_id, name) if server_id else name
            overlaps, overlap_errors = normalize_overlaps(
                value.get("overlaps"), self_name=self_name)
            if overlap_errors:
                raise McpConfigError(f"tool_overrides.{name}.overlaps：{overlap_errors[0]}")
            item["overlaps"] = overlaps
        out[name] = item
    return out


def _cache_tools(raw_tools: Any, config: Mapping[str, Any]) -> list[dict]:
    if not isinstance(raw_tools, (list, tuple)):
        raise McpConfigError("tools 缓存必须是数组")
    try:
        records, _rejected = normalize_tools(
            raw_tools, server=str(config["id"]), transport=str(config["transport"]),
            profile=str(config["profile"]), overrides=config.get("tool_overrides"))
    except Exception as exc:  # noqa: BLE001 - 缓存不是安全权威，损坏时宁可清空
        raise McpConfigError(f"tools 缓存无法归一化：{exc}") from exc
    return records


def normalize_server_config(raw: Any, *, existing_id: str | None = None,
                            strict_cache: bool = True) -> dict:
    """严格校验并补默认值，返回只含已知字段的配置副本。"""
    if not isinstance(raw, Mapping):
        raise McpConfigError("MCP server 配置必须是对象")
    unknown = sorted(set(map(str, raw.keys())) - _ALLOWED)
    if unknown:
        raise McpConfigError("未知配置字段：" + "、".join(unknown))
    server_id = str(raw.get("id") or "").strip()
    if existing_id is not None and server_id != existing_id:
        raise McpConfigError("更新时不能修改 server id")
    if not valid_server_id(server_id):
        raise McpConfigError("server id 需匹配 ^[a-z][a-z0-9_-]{0,63}$")
    transport = str(raw.get("transport") or "stdio").strip().lower()
    if transport not in TRANSPORTS:
        raise McpConfigError("transport 只能是 stdio/http/sse")
    remote = is_remote_transport(transport)
    name = _clean_text(raw.get("name") or server_id, field="name", max_len=MAX_NAME_LEN)
    profile_raw = str(raw.get("profile") or "").strip().lower()
    if remote:
        if profile_raw and profile_raw != "full":
            raise McpConfigError("远端 MCP 固定 full 档案，不能配置为 read/write")
        profile = "full"
    else:
        profile = profile_raw or "read"
        if profile not in PROFILE_LEVELS:
            raise McpConfigError("profile 只能是 read/write/full")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise McpConfigError("enabled 必须是布尔值")
    timeout = _validate_timeout(raw.get("timeout", DEFAULT_TIMEOUT))
    idle_timeout = _validate_idle_timeout(
        raw.get("idle_timeout_s", DEFAULT_IDLE_TIMEOUT_S))
    pinned = _clean_text(raw.get("pinned_version") or "", field="pinned_version",
                         max_len=128, allow_empty=True)
    roots = _validate_roots(raw.get("workspace_roots"))
    overrides = _validate_overrides(raw.get("tool_overrides"), server_id=server_id)
    command = _clean_text(raw.get("command") or "", field="command",
                          max_len=MAX_COMMAND_LEN, allow_empty=True)
    args = _string_list(raw.get("args"), field="args", max_items=MAX_ARGS,
                        max_len=MAX_ARG_LEN)
    env = _reference_map(raw.get("env"), field="env", kind="env")
    headers = _reference_map(raw.get("headers"), field="headers", kind="headers")
    url = ""
    if remote:
        url = _validate_url(raw.get("url"))
        if command or args or env:
            raise McpConfigError("http/sse server 不能同时配置 command/args/env")
    else:
        if not command:
            raise McpConfigError("stdio server 必须配置 command")
        url_raw = raw.get("url")
        if url_raw not in (None, "") and (not isinstance(url_raw, str) or url_raw.strip()):
            raise McpConfigError("stdio server 不能配置 url/headers")
        if headers:
            raise McpConfigError("stdio server 不能配置 url/headers")
    config = {
        "id": server_id,
        "name": name,
        "transport": transport,
        "command": command,
        "args": args,
        "env": env,
        "url": url,
        "headers": headers,
        "profile": profile,
        "enabled": enabled,
        "workspace_roots": roots,
        "pinned_version": pinned,
        "timeout": timeout,
        "idle_timeout_s": idle_timeout,
        "tool_overrides": overrides,
        "tools": [],
        "tools_version": "",
        "tools_updated_at": 0.0,
    }
    if "tools" in raw:
        try:
            config["tools"] = _cache_tools(raw.get("tools"), config)
        except McpConfigError:
            if strict_cache:
                raise
            config["tools"] = []
    updated = raw.get("tools_updated_at", 0.0)
    if isinstance(updated, bool) or not isinstance(updated, (int, float)) \
            or not math.isfinite(float(updated)) or float(updated) < 0:
        raise McpConfigError("tools_updated_at 必须是非负数字")
    config["tools_updated_at"] = float(updated)
    config["tools_version"] = manifest_version(config["tools"])
    return config


class McpRegistry:
    """JSON 文件支撑的 server 注册表；所有读写经同一把锁。"""

    def __init__(self, data_dir: str | Path | None = None, filename: str = FILE_NAME):
        self.data_dir = Path(data_dir) if data_dir is not None else Path(panelpaths.DATA_DIR)
        self.path = self.data_dir / filename
        self._lock = threading.RLock()
        self._servers: dict[str, dict] | None = None

    # ---- 读 -------------------------------------------------------------
    def _load_locked(self) -> dict[str, dict]:
        if self._servers is not None:
            return self._servers
        if not self.path.exists():
            self._servers = {}
            return self._servers
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except OSError as exc:
            raise McpConfigError(f"MCP 配置文件无法读取：{self.path}（{exc}）") from exc
        except ValueError as exc:
            raise McpConfigError(f"MCP 配置文件损坏，拒绝当作空表覆盖：{self.path}") from exc
        if not isinstance(raw, Mapping) or raw.get("schemaVersion") != SCHEMA_VERSION \
                or not isinstance(raw.get("servers"), Mapping):
            raise McpConfigError(f"MCP 配置文件格式非法：{self.path}")
        servers_raw = raw["servers"]
        if len(servers_raw) > MAX_SERVERS:
            raise McpConfigError(f"server 数量超过上限 {MAX_SERVERS}")
        servers: dict[str, dict] = {}
        for key, item in servers_raw.items():
            server_id = str(key)
            if not valid_server_id(server_id):
                raise McpConfigError(f"MCP 配置文件含非法 id：{server_id or '空'}")
            if isinstance(item, Mapping) and str(item.get("id") or "") != server_id:
                raise McpConfigError(f"MCP 配置文件键与 id 不一致：{server_id}")
            try:
                servers[server_id] = normalize_server_config(
                    item, existing_id=server_id, strict_cache=False)
            except McpConfigError as exc:
                raise McpConfigError(f"MCP server {server_id} 配置非法：{exc}") from exc
        self._servers = servers
        return self._servers

    def _commit_locked(self, servers: dict[str, dict]) -> None:
        payload = {"schemaVersion": SCHEMA_VERSION, "servers": servers}
        try:
            atomicfile.write_json(self.path, payload)
        except Exception as exc:  # noqa: BLE001 - 写入失败必须显式，内存不先行提交
            raise McpConfigError(f"MCP 配置保存失败：{self.path}（{type(exc).__name__}）") from exc
        self._servers = servers

    def reload(self) -> None:
        with self._lock:
            self._servers = None
            self._load_locked()

    def list_servers(self) -> list[dict]:
        with self._lock:
            servers = self._load_locked()
            return [copy.deepcopy(servers[key]) for key in sorted(servers)]

    def get(self, server_id: str) -> dict | None:
        with self._lock:
            item = self._load_locked().get(str(server_id))
            return copy.deepcopy(item) if item is not None else None

    def require(self, server_id: str) -> dict:
        item = self.get(server_id)
        if item is None:
            raise McpNotFound(f"MCP server 未配置：{server_id}")
        return item

    # ---- 写 -------------------------------------------------------------
    def add(self, raw: Mapping[str, Any]) -> dict:
        config = normalize_server_config(raw)
        with self._lock:
            servers = dict(self._load_locked())
            if config["id"] in servers:
                raise McpConfigError(f"已存在同 ID 的 MCP server：{config['id']}")
            if len(servers) >= MAX_SERVERS:
                raise McpConfigError(f"server 数量超过上限 {MAX_SERVERS}")
            servers[config["id"]] = config
            self._commit_locked(servers)
            return copy.deepcopy(config)

    def update(self, server_id: str, patch: Mapping[str, Any]) -> dict:
        if not isinstance(patch, Mapping):
            raise McpConfigError("更新补丁必须是对象")
        forbidden = sorted(set(map(str, patch.keys()))
                           & {"tools", "tools_version", "tools_updated_at"})
        if forbidden:
            raise McpConfigError("工具缓存只能通过 set_tools 写入：" + "、".join(forbidden))
        with self._lock:
            servers = dict(self._load_locked())
            old = servers.get(str(server_id))
            if old is None:
                raise McpNotFound(f"MCP server 未配置：{server_id}")
            if "id" in patch and str(patch.get("id") or "") != old["id"]:
                raise McpConfigError("更新时不能修改 server id")
            merged = copy.deepcopy(old)
            merged.update(copy.deepcopy(dict(patch)))
            merged["id"] = old["id"]
            config = normalize_server_config(merged, existing_id=old["id"])
            changed = {
                key for key in set(old) | set(config)
                if key not in {"tools", "tools_version", "tools_updated_at"}
                and old.get(key) != config.get(key)
            }
            if not changed <= _CACHE_PRESERVING:
                config["tools"] = []
                config["tools_version"] = ""
                config["tools_updated_at"] = 0.0
            servers[old["id"]] = config
            self._commit_locked(servers)
            return copy.deepcopy(config)

    def remove(self, server_id: str) -> dict:
        with self._lock:
            servers = dict(self._load_locked())
            item = servers.pop(str(server_id), None)
            if item is None:
                raise McpNotFound(f"MCP server 未配置：{server_id}")
            self._commit_locked(servers)
            return copy.deepcopy(item)

    def set_enabled(self, server_id: str, enabled: bool) -> dict:
        if not isinstance(enabled, bool):
            raise McpConfigError("enabled 必须是布尔值")
        return self.update(server_id, {"enabled": enabled})

    def set_tools(self, server_id: str, tools: Any) -> dict:
        """写入归一化后的工具缓存并返回 added/removed/modified 变化摘要。"""
        with self._lock:
            servers = dict(self._load_locked())
            old = servers.get(str(server_id))
            if old is None:
                raise McpNotFound(f"MCP server 未配置：{server_id}")
            config = copy.deepcopy(old)
            records = _cache_tools(tools, config)
            change = manifest_diff(old.get("tools") or [], records)
            config["tools"] = records
            config["tools_version"] = manifest_version(records)
            config["tools_updated_at"] = time.time()
            servers[old["id"]] = config
            self._commit_locked(servers)
            return change

    def clear_tools(self, server_id: str) -> None:
        with self._lock:
            servers = dict(self._load_locked())
            old = servers.get(str(server_id))
            if old is None:
                raise McpNotFound(f"MCP server 未配置：{server_id}")
            config = copy.deepcopy(old)
            config["tools"] = []
            config["tools_version"] = ""
            config["tools_updated_at"] = 0.0
            servers[old["id"]] = config
            self._commit_locked(servers)
