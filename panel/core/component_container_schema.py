# -*- coding: utf-8 -*-
"""容器组件索引规格：固定摘要镜像、运行时候选、命令与签名策略。

只校验索引，不访问容器运行时。镜像引用必须带 ``@sha256:<64 hex>``；
``container.digest`` 必须与变体顶层 ``sha256`` 完全一致（缺失时由本模块补上）。
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from .component_errors import ComponentSpecError
from .component_model import normalize_sha256

RUNTIMES = ("docker", "podman")
SIGNATURE_POLICIES = ("digest", "required")
_IMAGE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:+-]*$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _text(value: Any, where: str, *, limit: int = 1024) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ComponentSpecError(f"{where} 必须是非空字符串")
    text = value.strip()
    if len(text) > limit or _CONTROL_RE.search(text):
        raise ComponentSpecError(f"{where} 过长或含控制字符")
    return text


def _positive(raw: Any, where: str, default: float) -> float:
    if raw is None:
        return float(default)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or float(raw) <= 0:
        raise ComponentSpecError(f"{where} 必须是正数")
    return float(raw)


def _parse_signature(raw: Any, where: str) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ComponentSpecError(f"{where} 必须是对象")
    policy = str(raw.get("policy") or "digest").strip().lower()
    if policy not in SIGNATURE_POLICIES:
        raise ComponentSpecError(
            f"{where}.policy 只支持 {' / '.join(SIGNATURE_POLICIES)}：{policy!r}")
    out: dict[str, Any] = {"policy": policy}
    for key in ("algorithm", "identity", "issuer"):
        if raw.get(key) not in (None, ""):
            out[key] = _text(raw.get(key), f"{where}.{key}", limit=512)
    if policy == "required" and not out.get("algorithm"):
        raise ComponentSpecError(f"{where}.algorithm 在 policy=required 时不能为空")
    return out


def parse_container(raw: Any, where: str, install_type: str) -> dict:
    """返回归一化的容器规格；非 container 变体显式写 container 会被拒绝。"""
    if install_type != "container":
        if raw not in (None, {}):
            raise ComponentSpecError(f"{where}.container 只允许用于 installType=container")
        return {}
    if not isinstance(raw, Mapping):
        raise ComponentSpecError(f"{where}.container 必须是对象")
    image = _text(raw.get("image"), f"{where}.container.image", limit=512)
    if image.count("@") != 1:
        raise ComponentSpecError(
            f"{where}.container.image 必须是 name@sha256:<64 hex> 固定摘要引用")
    name, digest_part = image.split("@", 1)
    if not name or not _IMAGE_NAME_RE.match(name) or ".." in name:
        raise ComponentSpecError(f"{where}.container.image 名称不合法：{name!r}")
    if not digest_part.lower().startswith("sha256:"):
        raise ComponentSpecError(f"{where}.container.image 摘要算法只支持 sha256")
    try:
        digest = normalize_sha256(digest_part.split(":", 1)[1], required=True)
    except ComponentSpecError as exc:
        raise ComponentSpecError(f"{where}.container.image 摘要不合法：{exc}") from exc
    declared = raw.get("digest")
    if declared not in (None, ""):
        text = str(declared).strip().lower()
        if text.startswith("sha256:"):
            text = text.split(":", 1)[1]
        try:
            normalized = normalize_sha256(text, required=True)
        except ComponentSpecError as exc:
            raise ComponentSpecError(f"{where}.container.digest 不合法：{exc}") from exc
        if normalized != digest:
            raise ComponentSpecError(
                f"{where}.container.digest 与镜像引用中的摘要不一致")
    runtimes_raw = raw.get("runtimes") or list(RUNTIMES)
    if isinstance(runtimes_raw, str):
        runtimes_raw = [runtimes_raw]
    if not isinstance(runtimes_raw, (list, tuple)) or not runtimes_raw:
        raise ComponentSpecError(f"{where}.container.runtimes 必须是非空列表")
    runtimes: list[str] = []
    for item in runtimes_raw:
        name_token = str(item or "").strip().lower()
        if name_token not in RUNTIMES:
            raise ComponentSpecError(
                f"{where}.container.runtimes 只支持 {' / '.join(RUNTIMES)}：{item!r}")
        if name_token not in runtimes:
            runtimes.append(name_token)
    command_raw = raw.get("command") or []
    if isinstance(command_raw, str):
        command_raw = [command_raw]
    if not isinstance(command_raw, (list, tuple)):
        raise ComponentSpecError(f"{where}.container.command 必须是字符串列表")
    command: list[str] = []
    for token in command_raw:
        text = _text(token, f"{where}.container.command", limit=512)
        command.append(text)
    return {
        "image": name + "@sha256:" + digest,
        "digest": digest,
        "runtimes": runtimes,
        "command": command,
        "pullTimeout": _positive(raw.get("pullTimeout"),
                                 f"{where}.container.pullTimeout", 300.0),
        "operationTimeout": _positive(raw.get("operationTimeout"),
                                      f"{where}.container.operationTimeout", 60.0),
        "signature": _parse_signature(raw.get("signature"),
                                      f"{where}.container.signature"),
    }


__all__ = ["RUNTIMES", "SIGNATURE_POLICIES", "parse_container"]
