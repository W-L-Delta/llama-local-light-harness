# -*- coding: utf-8 -*-
"""MCP 配置里的引用解析与日志脱敏。

配置只保存引用，不保存凭据明文：

- ``env:NAME`` 或 ``${NAME}``：从启动时注入的环境映射读取 ``NAME``；
- ``secret:NAME``：从调用方注入的密钥存储读取（未注入时拒绝）。

解析失败只报引用名/变量名，不把原值写进异常文本。所有 stderr、错误文本和
工具输出在返回或记录前都走 ``redact_text``：先替换已知引用值，再按常见凭据
形态兜底脱敏。
"""
from __future__ import annotations

import os
import re
import urllib.parse
from typing import Any, Callable, Mapping

from core.mcp_errors import McpConfigError
from core.shellguard import redact_secrets

_ENV_REF = re.compile(r"^env:([A-Za-z_][A-Za-z0-9_]*)$")
_BRACE_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_SECRET_REF = re.compile(r"^secret:([A-Za-z0-9_.-]{1,128})$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SECRET_QUERY = ("token", "sig", "sign", "key", "auth", "password", "passwd",
                 "secret", "session", "code=", "credential")

# 传给宿主侧 MCP server 的基础环境变量白名单（其余宿主凭据不继承）。
# 需要额外变量时在 server 的 env 里显式写引用，解析后再覆盖。
BASE_ENV_KEYS = (
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
    "TMPDIR", "HOME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "OS",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "LANG", "LC_ALL",
    "TZ", "SHELL",
)


def parse_reference(raw: Any, *, where: str = "引用") -> tuple[str, str]:
    """把配置里的引用文本解析成 ``(kind, name)``；kind 为 env 或 secret。

    只接受引用语法。明文（包括看起来像 token 的字符串）一律拒绝，错误文本
    不回显原值，避免凭据进入异常/日志。
    """
    text = str(raw or "").strip()
    match = _ENV_REF.match(text) or _BRACE_REF.match(text)
    if match:
        return "env", match.group(1)
    match = _SECRET_REF.match(text)
    if match:
        return "secret", match.group(1)
    raise McpConfigError(
        f"{where} 必须是引用（env:NAME、${{NAME}} 或 secret:NAME），"
        "不能保存明文值"
    )


def is_reference(raw: Any) -> bool:
    try:
        parse_reference(raw)
    except McpConfigError:
        return False
    return True


def valid_env_name(name: Any) -> bool:
    return bool(_ENV_NAME.match(str(name or "")))


def resolve_mapping(
    refs: Mapping[str, Any] | None,
    *,
    environ: Mapping[str, str] | None = None,
    secret_lookup: Callable[[str], str | None] | None = None,
    where: str = "env",
) -> tuple[dict[str, str], tuple[str, ...]]:
    """解析一组引用，返回 ``(解析后的值, 需要脱敏的值列表)``。

    值只放在内存里交给通信层；返回给调用方的错误只包含引用名，不含值。
    """
    env_source = os.environ if environ is None else environ
    values: dict[str, str] = {}
    secrets: list[str] = []
    for key, ref in (refs or {}).items():
        label = f"{where}.{key}"
        kind, name = parse_reference(ref, where=label)
        if kind == "env":
            if name not in env_source or env_source.get(name) in (None, ""):
                raise McpConfigError(f"{label} 引用的环境变量未设置：{name}")
            value = str(env_source[name])
        else:
            if secret_lookup is None:
                raise McpConfigError(f"{label} 使用了 secret:{name}，但没有注入密钥存储")
            try:
                found = secret_lookup(name)
            except Exception:  # noqa: BLE001 - 具体异常可能带内部细节，统一成明确错误
                raise McpConfigError(f"{label} 的密钥引用读取失败：{name}") from None
            if found in (None, ""):
                raise McpConfigError(f"{label} 的密钥引用未找到：{name}")
            value = str(found)
        values[str(key)] = value
        if value and value not in secrets:
            secrets.append(value)
    return values, tuple(secrets)


def base_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """只保留白名单里的宿主环境变量，避免把无关凭据透给 server 进程。"""
    source = os.environ if environ is None else environ
    return {key: str(source[key]) for key in BASE_ENV_KEYS
            if key in source and source[key] not in (None, "")}


def redact_text(text: Any, secrets: tuple[str, ...] | list[str] = ()) -> str:
    """已知引用值精确替换 + 常见凭据形态兜底脱敏。"""
    out = str(text or "")
    for secret in sorted({str(s) for s in secrets if str(s)}, key=len, reverse=True):
        out = out.replace(secret, "***")
    try:
        out = redact_secrets(out)
    except Exception:  # noqa: BLE001 - 脱敏兜底失败时保持已精确替换的结果
        pass
    return out


def redact_url(url: Any) -> str:
    """日志里的 URL：去掉账号信息，敏感 query 整段丢弃。"""
    text = str(url or "")
    try:
        parts = urllib.parse.urlsplit(text)
        netloc = parts.netloc.split("@")[-1]
        query = ""
        if parts.query and not any(k in parts.query.lower() for k in _SECRET_QUERY):
            query = parts.query
        return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, query, ""))
    except Exception:  # noqa: BLE001
        return "***"
