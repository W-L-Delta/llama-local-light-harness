# -*- coding: utf-8 -*-
"""本地凭据存储：Windows DPAPI 加密；POSIX 使用权限受限的 0600 文件。

设计 §15.4：MCP/扩展凭据只存引用，不进模型上下文、日志、git 或导出。
本模块只管理本机数据目录里的 secret 文件，不读取或改写 llama 配置。
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_MAX_VALUE = 64 * 1024
_REF_PREFIX = "secret://"
_DATA_BLOB = None
_crypt32 = None
_kernel32 = None


class SecretError(ValueError):
    """凭据名/值/存储格式不合法。错误消息中绝不回显凭据值。"""


def _valid_name(name: Any) -> str:
    text = str(name or "")
    if not _NAME_RE.match(text):
        raise SecretError("凭据名必须是 1–64 位字母、数字、点、下划线或连字符")
    return text


def _dpapi_available() -> bool:
    return sys.platform == "win32" and os.name == "nt"


if _dpapi_available():
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _dpapi_encrypt(raw: bytes) -> bytes:
    if not _dpapi_available():
        raise SecretError("当前平台没有 Windows DPAPI")
    buf = ctypes.create_string_buffer(raw, len(raw))
    src = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    out = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(src), "TLH secrets", None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise SecretError("DPAPI 加密失败（错误码 %d）" % ctypes.get_last_error())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _kernel32.LocalFree(out.pbData)


def _dpapi_decrypt(raw: bytes) -> bytes:
    if not _dpapi_available():
        raise SecretError("当前平台没有 Windows DPAPI")
    buf = ctypes.create_string_buffer(raw, len(raw))
    src = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    out = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise SecretError("DPAPI 解密失败（错误码 %d）" % ctypes.get_last_error())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _kernel32.LocalFree(out.pbData)


class SecretStore:
    """一个受限权限的 secret 文件；默认在数据目录下。

    Windows 每项值为 DPAPI（当前 OS 账户范围）密文；POSIX 为 0600 权限的本地文件。
    文件里只保存密文/编码值；API 只在显式 `get` 时解密。
    """

    def __init__(self, path: str | os.PathLike[str], *, allow_plain_file: bool = False) -> None:
        self.path = Path(path)
        self._allow_plain_file = bool(allow_plain_file)
        self._cache: dict[str, str] | None = None
        self._cache_mtime = -1.0
        self._backend = "dpapi" if _dpapi_available() else "file-0600"
        if os.name != "nt" and not allow_plain_file:
            # POSIX 上权限受限文件是设计允许的存储；不要求额外开关，保留参数给旧调用方。
            pass

    # -- 文件读写 ------------------------------------------------------
    def _empty(self) -> dict[str, Any]:
        return {"v": 1, "backend": self._backend, "items": {}}

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return self._empty()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SecretError("凭据文件无法读取或格式损坏") from exc
        if not isinstance(data, dict) or data.get("v") != 1:
            raise SecretError("凭据文件版本不受支持")
        if not isinstance(data.get("items"), dict):
            raise SecretError("凭据文件 items 字段损坏")
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2)
        tmp = self.path.with_name(self.path.name + ".tmp-%d" % os.getpid())
        try:
            tmp.write_text(text, encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        self._cache = None
        self._cache_mtime = -1.0

    def _encode(self, value: str) -> dict[str, Any]:
        raw = value.encode("utf-8")
        if self._backend == "dpapi":
            return {"enc": "dpapi", "data": base64.b64encode(_dpapi_encrypt(raw)).decode("ascii")}
        if not self._allow_plain_file and os.name == "nt":
            raise SecretError("当前平台无法安全加密凭据")
        return {"enc": "file-0600", "data": base64.b64encode(raw).decode("ascii")}

    def _decode(self, item: Any) -> str:
        if not isinstance(item, dict):
            raise SecretError("凭据条目损坏")
        enc = str(item.get("enc") or "")
        try:
            blob = base64.b64decode(str(item.get("data") or ""), validate=True)
        except (ValueError, TypeError) as exc:
            raise SecretError("凭据密文损坏") from exc
        if enc == "dpapi":
            raw = _dpapi_decrypt(blob)
        elif enc == "file-0600":
            raw = blob
        else:
            raise SecretError("未知凭据加密格式")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SecretError("凭据内容不是 UTF-8") from exc

    # -- 公开 API ------------------------------------------------------
    def set(self, name: str, value: str) -> None:
        key = _valid_name(name)
        if not isinstance(value, str):
            raise SecretError("凭据值必须是字符串")
        if len(value.encode("utf-8")) > _MAX_VALUE:
            raise SecretError("凭据值过大")
        data = self._load()
        item = dict(self._encode(value))
        item["updated"] = int(time.time())
        data["items"][key] = item
        self._save(data)

    def get(self, name: str, default: str | None = None) -> str | None:
        key = _valid_name(name)
        data = self._load()
        item = data["items"].get(key)
        if item is None:
            return default
        return self._decode(item)

    def has(self, name: str) -> bool:
        return _valid_name(name) in self._load()["items"]

    def delete(self, name: str) -> bool:
        key = _valid_name(name)
        data = self._load()
        if key not in data["items"]:
            return False
        del data["items"][key]
        self._save(data)
        return True

    def list_names(self) -> list[str]:
        return sorted(self._load()["items"])

    def describe(self) -> dict[str, Any]:
        """只返回名称/后端/更新时间，不返回任何密文或明文。"""
        data = self._load()
        return {
            "backend": data.get("backend", self._backend),
            "names": sorted(data["items"]),
            "items": {k: {"updated": v.get("updated") if isinstance(v, dict) else None}
                      for k, v in sorted(data["items"].items())},
        }

    def resolve_ref(self, value: str) -> str:
        """把 `secret://name` 解成明文；普通值原样返回。"""
        text = str(value or "")
        if text.startswith(_REF_PREFIX):
            name = text[len(_REF_PREFIX):]
            secret = self.get(name)
            if secret is None:
                raise SecretError("找不到凭据引用：%s" % name)
            return secret
        return text

    def redact(self, text: str) -> str:
        """把已知明文凭据从一段文本中替换掉；空值不参与替换。"""
        out = str(text or "")
        if not out:
            return out
        for name in self.list_names():
            value = self.get(name)
            if value:
                out = out.replace(value, "[redacted:%s]" % name)
        return out
