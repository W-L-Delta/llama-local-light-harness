# -*- coding: utf-8 -*-
"""L1 自动口令策略（面板侧）。

L1 保留网络：沙箱里的 shell 仍能访问 127.0.0.1 上的面板 API，所以 L1 请求生效，
或 L2/L3 降级后实际生效级别为 L1 时，面板必须启用 [panel] token。缺 token 时自动
生成并写入 [panel] token（已有显式口令原样保留）；浏览器由启动器打开自动登录
URL，一次 303 引导后改用 HttpOnly cookie。

- L1：要求 token；启动、切到 L1、确认降级到 L1 时自动生成。
- L2/L3：断网，不依赖 token；仅在降级到 L1（effective == L1）时要求。
- off：不探测、不要求，保持轻量。

威胁模型不变：口令只挡同机的其它账户/进程随手调面板 API。沙箱内读不到 token：
Landlock 不授权 scripts 配置目录，AppContainer 不对 scripts 授权；同一账户下未沙箱
的进程仍可读配置文件。这不是公网认证方案。
"""
from __future__ import annotations

from collections.abc import Mapping

from core import authguard, sandbox


class L1AuthError(authguard.TokenError):
    """L1 策略层无法准备访问口令（与 authguard.TokenError 同义，便于调用方区分）。"""


def normalize_requested(raw) -> str | None:
    """请求级别归一（空=OFF、未知=None）；默认档位策略不在这里。"""
    return sandbox.engine.normalize_requested(raw)


def requires_token(values=None) -> bool:
    """L1 请求或降级后 effective L1 时需要访问口令；off 不探测。"""
    requested = sandbox.engine.requested_from_values(values)
    if requested == "L1":
        return True
    if requested == "off":
        return False
    try:
        st = sandbox.engine.status(values=values)
    except Exception:  # noqa: BLE001 - 探测失败时只按请求级别判定
        return requested == "L1"
    return isinstance(st, Mapping) and st.get("effective") == "L1"


def ensure_for_level(raw_level) -> str:
    """按给定请求级别准备口令：仅归一为 L1 时自动生成；其它级别只读取现有口令。"""
    if normalize_requested(raw_level) == "L1":
        return authguard.ensure_token()
    return authguard.panel_token()


def ensure_for_current(values=None) -> str:
    """按当前配置/实际生效级别准备口令：L1 需要时自动生成，否则只读取现有口令。"""
    if requires_token(values):
        return authguard.ensure_token()
    return authguard.panel_token()
