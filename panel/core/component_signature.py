# -*- coding: utf-8 -*-
"""组件上游签名：可选的索引声明验签（纯标准库，可扩展算法钩子）。

索引变体可以声明::

    "signature": {
      "algorithm": "rsa-sha256",
      "publicKey": "-----BEGIN PUBLIC KEY-----...-----END PUBLIC KEY-----",
      "signature": "<base64>",
      "keyId": "可选标签"
    }

签名对象是组件归档/二进制的原始字节；``rsa-sha256`` 指 RSASSA-PKCS1-v1_5 + SHA-256
（RFC 8017 §8.2）。验证时使用已校验的 SHA-256 摘要，不重复读取大文件。
没有声明的变体保持原有行为，状态明确为 ``unverified``（未验签）；声明了但算法
不支持/公钥不合法/签名不匹配一律 fail-closed，抛 SignatureError 子类。

扩展算法：``register_verifier(name, fn)``，``fn(public_key_pem, signature_bytes,
artifact_sha256_hex)`` 返回 True 或抛 SignatureError。
"""
from __future__ import annotations

import base64
import binascii
import hmac
import re
from typing import Any, Callable, Mapping

from .component_errors import (
    ComponentSpecError, SignatureError, SignatureMismatch, SignatureUnsupported,
)

ALGORITHM_RSA_SHA256 = "rsa-sha256"
STATUS_UNVERIFIED = "unverified"
STATUS_VERIFIED = "verified"
_DIGEST_INFO_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")
_RSA_ENCRYPTION_OID = bytes.fromhex("2a864886f70d010101")
_MIN_RSA_BITS = 2048

Verifier = Callable[[str, bytes, str], bool]
_VERIFIERS: dict[str, Verifier] = {}


def register_verifier(algorithm: str, verifier: Verifier) -> None:
    name = str(algorithm or "").strip().lower()
    if not name:
        raise ValueError("算法名不能为空")
    if not callable(verifier):
        raise ValueError("校验器必须可调用")
    _VERIFIERS[name] = verifier


def supported_algorithms() -> list[str]:
    return sorted(_VERIFIERS)


# ---- DER / RSA 公钥解析（只接受标准 PEM）----
def _der_item(data: bytes, pos: int) -> tuple[int, bytes, int]:
    if pos < 0 or pos + 2 > len(data):
        raise SignatureError("公钥 DER 不完整")
    tag = data[pos]
    first = data[pos + 1]
    pos += 2
    if first < 0x80:
        length = first
    else:
        count = first & 0x7F
        if count == 0 or count > 4 or pos + count > len(data):
            raise SignatureError("公钥 DER 长度字段不合法")
        length = int.from_bytes(data[pos:pos + count], "big")
        pos += count
    if length < 0 or pos + length > len(data):
        raise SignatureError("公钥 DER 越界")
    return tag, data[pos:pos + length], pos + length


def _rsa_numbers_from_der(der: bytes) -> tuple[int, int]:
    tag, body, end = _der_item(der, 0)
    if tag != 0x30 or end != len(der):
        raise SignatureError("RSA 公钥必须是 DER 序列")
    tag, modulus, pos = _der_item(body, 0)
    if tag != 0x02:
        raise SignatureError("RSA 公钥缺少模数")
    tag, exponent, pos2 = _der_item(body, pos)
    if tag != 0x02 or pos2 != len(body):
        raise SignatureError("RSA 公钥必须只含模数与指数")
    return int.from_bytes(modulus, "big"), int.from_bytes(exponent, "big")


def _rsa_public_numbers(public_key_pem: str) -> tuple[int, int]:
    text = str(public_key_pem or "").strip()
    match = re.match(
        r"^-----BEGIN (RSA PUBLIC KEY|PUBLIC KEY)-----\s*(.*?)\s*-----END \1-----$",
        text, re.S)
    if not match:
        raise SignatureError("上游公钥必须是 PEM 格式（RSA PUBLIC KEY 或 PUBLIC KEY）")
    try:
        der = base64.b64decode("".join(match.group(2).split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SignatureError(f"上游公钥 base64 不合法：{exc}") from exc
    if match.group(1) == "RSA PUBLIC KEY":
        return _rsa_numbers_from_der(der)
    tag, spki, end = _der_item(der, 0)
    if tag != 0x30 or end != len(der):
        raise SignatureError("公钥必须是 SubjectPublicKeyInfo 序列")
    tag, algorithm, pos = _der_item(spki, 0)
    if tag != 0x30:
        raise SignatureError("公钥缺少算法标识")
    oid_tag, oid, oid_end = _der_item(algorithm, 0)
    if oid_tag != 0x06 or oid != _RSA_ENCRYPTION_OID:
        raise SignatureError("公钥不是 RSA（OID 不匹配）")
    rest = algorithm[oid_end:]
    if rest:
        ptag, pbody, pend = _der_item(rest, 0)
        if ptag != 0x05 or pbody or pend != len(rest):
            raise SignatureError("RSA 算法参数必须是 NULL")
    bit_tag, bits, pos2 = _der_item(spki, pos)
    if bit_tag != 0x03 or pos2 != len(spki) or not bits or bits[0] != 0:
        raise SignatureError("公钥缺少 BIT STRING")
    return _rsa_numbers_from_der(bits[1:])


def _verify_rsa_pkcs1_sha256(public_key_pem: str, signature: bytes,
                             artifact_sha256: str) -> bool:
    try:
        digest = bytes.fromhex(artifact_sha256)
    except ValueError as exc:
        raise SignatureError("摘要必须是十六进制 SHA-256") from exc
    if len(digest) != 32:
        raise SignatureError("摘要长度不是 SHA-256")
    modulus, exponent = _rsa_public_numbers(public_key_pem)
    if modulus.bit_length() < _MIN_RSA_BITS:
        raise SignatureUnsupported(
            f"RSA 公钥位数 {modulus.bit_length()} 小于安全下限 {_MIN_RSA_BITS}")
    if exponent < 3 or exponent % 2 == 0 or exponent.bit_length() > 64:
        raise SignatureError("RSA 公钥指数不合法")
    size = (modulus.bit_length() + 7) // 8
    if len(signature) != size:
        raise SignatureMismatch("签名长度与 RSA 模数不一致")
    value = int.from_bytes(signature, "big")
    if value <= 0 or value >= modulus:
        raise SignatureMismatch("签名数值超出 RSA 模数范围")
    encoded = pow(value, exponent, modulus).to_bytes(size, "big")
    padding = size - len(_DIGEST_INFO_SHA256) - len(digest) - 3
    if padding < 8:
        raise SignatureError("RSA 模数太小，无法容纳 PKCS#1 填充")
    expected = (b"\x00\x01" + b"\xff" * padding + b"\x00"
                + _DIGEST_INFO_SHA256 + digest)
    if not hmac.compare_digest(encoded, expected):
        raise SignatureMismatch("签名与组件内容不匹配")
    return True


register_verifier(ALGORITHM_RSA_SHA256, _verify_rsa_pkcs1_sha256)


# ---- 索引声明解析与验签入口 ----
def parse_signature(raw: Any, where: str = "signature") -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ComponentSpecError(f"{where} 必须是对象")
    algorithm = str(raw.get("algorithm") or "").strip().lower()
    public_key = raw.get("publicKey") or raw.get("public_key") or ""
    value = raw.get("signature") or raw.get("value") or ""
    if not algorithm:
        raise ComponentSpecError(f"{where}.algorithm 不能为空")
    if not isinstance(public_key, str) or not public_key.strip():
        raise ComponentSpecError(f"{where}.publicKey 不能为空")
    if not isinstance(value, str) or not value.strip():
        raise ComponentSpecError(f"{where}.signature 不能为空")
    try:
        signature = base64.b64decode("".join(value.split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ComponentSpecError(f"{where}.signature 不是合法 base64：{exc}") from exc
    if not signature:
        raise ComponentSpecError(f"{where}.signature 为空")
    return {
        "algorithm": algorithm,
        "publicKey": public_key.strip(),
        "signature": base64.b64encode(signature).decode("ascii"),
        "keyId": str(raw.get("keyId") or raw.get("key_id") or ""),
    }


def describe_signature(decl: Any) -> dict:
    """未执行验签时的状态描述；没有声明=未验签，声明了也只标 declared。"""
    mapping = decl if isinstance(decl, Mapping) else {}
    return {
        "declared": bool(mapping),
        "status": STATUS_UNVERIFIED,
        "algorithm": str(mapping.get("algorithm") or ""),
        "keyId": str(mapping.get("keyId") or ""),
    }


def verify_signature(decl: Any, *, artifact_sha256: str) -> dict:
    if not isinstance(decl, Mapping) or not decl:
        return describe_signature({})
    algorithm = str(decl.get("algorithm") or "").strip().lower()
    verifier = _VERIFIERS.get(algorithm)
    if verifier is None:
        raise SignatureUnsupported(
            f"不支持的上游签名算法：{algorithm or '（空）'}；"
            f"已支持：{', '.join(supported_algorithms()) or '无'}")
    try:
        signature = base64.b64decode(
            "".join(str(decl.get("signature") or "").split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SignatureError(f"上游签名不是合法 base64：{exc}") from exc
    try:
        ok = verifier(str(decl.get("publicKey") or ""), signature,
                      str(artifact_sha256 or "").lower())
    except SignatureError:
        raise
    except Exception as exc:  # noqa: BLE001 - 扩展校验器异常统一 fail-closed
        raise SignatureError(f"上游验签失败：{type(exc).__name__}: {exc}") from exc
    if not ok:
        raise SignatureMismatch("上游签名与组件内容不匹配")
    return {
        "declared": True,
        "status": STATUS_VERIFIED,
        "algorithm": algorithm,
        "keyId": str(decl.get("keyId") or ""),
    }


__all__ = [
    "ALGORITHM_RSA_SHA256", "STATUS_UNVERIFIED", "STATUS_VERIFIED",
    "describe_signature", "parse_signature", "register_verifier",
    "supported_algorithms", "verify_signature",
]
