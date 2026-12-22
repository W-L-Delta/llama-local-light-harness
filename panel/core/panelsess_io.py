# -*- coding: utf-8 -*-
"""会话存储的低层 JSON 读取与损坏留档（从 panelsess 拆出，保持单文件体量）。

只碰单个文件、不参与索引/锁决策：`panelsess` 负责在加载/保存流程里判断
「缺失」「瞬时读失败」「JSON 损坏」并决定是重建、拒绝写入还是留档。
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from core.panelpaths import log

READ_ATTEMPTS = 5
READ_RETRY_DELAY = 0.02


class CorruptJSON(ValueError):
    """文件读到了，但内容不是合法 JSON（与暂时读不到要区分开）。"""


class SessionConflict(ValueError):
    """客户端基于旧版本会话快照写入：拒绝整包覆盖，避免另一个窗口的新会话被归档。"""


class SessionCorrupt(SessionConflict):
    """会话消息文件损坏：已备份，写路径拒绝拿空/半截数据覆盖原文件。"""


def read_json(path: Path):
    """读 JSON 文件。

    文件不存在 → None；内容不是合法 JSON → 抛 `CorruptJSON`；OSError（Windows 上
    并发替换时目标被读着的瞬时 PermissionError 等）短重试，仍失败就抛出，绝不能
    当成「空会话」返回——那会让下一次写入把整段历史覆盖掉。
    """
    text = None
    for attempt in range(READ_ATTEMPTS):
        try:
            text = path.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            return None
        except OSError:
            if attempt == READ_ATTEMPTS - 1:
                raise
            time.sleep(READ_RETRY_DELAY * (attempt + 1))
    try:
        return json.loads(text)
    except ValueError as exc:
        raise CorruptJSON(str(exc)) from exc


def conv_body_ok(body) -> bool:
    """会话消息体形状：必须是 dict，且 messages 缺省或为 list。"""
    if not isinstance(body, dict):
        return False
    messages = body.get("messages")
    return messages is None or isinstance(messages, list)


def guard_overwrite(path: Path, cid: str = "") -> None:
    """保存前校验已有目标文件：损坏时先留档再抛 SessionCorrupt，拒绝覆盖。

    正常文件/不存在直接返回；读到损坏（JSON 解析失败或形状不对）才拒绝。
    读文件的瞬时 OSError 由 `read_json` 重试后抛出，同样不会发生覆盖。
    """
    if not path.exists():
        return
    name = cid or path.stem
    try:
        body = read_json(path)
    except CorruptJSON as exc:
        backup = backup_corrupt(path)
        log(f"会话 {name} 的消息文件损坏"
            + (f"，已备份为 {backup.name}" if backup else "") + "，已拒绝覆盖")
        raise SessionCorrupt(
            "会话消息文件损坏" + (f"（已备份为 {backup.name}）" if backup else "")
            + "，已拒绝覆盖原文件") from exc
    if body is not None and not conv_body_ok(body):
        backup = backup_corrupt(path)
        log(f"会话 {name} 的消息文件形状异常"
            + (f"，已备份为 {backup.name}" if backup else "") + "，已拒绝覆盖")
        raise SessionCorrupt(
            "会话消息文件损坏" + (f"（已备份为 {backup.name}）" if backup else "")
            + "，已拒绝覆盖原文件")


def backup_corrupt(path: Path) -> Path | None:
    """把损坏文件原样另存为 `<stem>.corrupt-<时间>.json`，返回备份路径。

    同一份坏内容已经备份过就不重复复制（避免每次加载都多一份）。备份失败只记日志，
    写路径仍会拒绝覆盖原文件。
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        log(f"备份损坏文件失败（读不到 {path.name}）：{exc}")
        return None
    stem = path.stem
    try:
        for candidate in sorted(path.parent.glob(f"{stem}.corrupt-*.json")):
            try:
                if candidate.read_bytes() == data:
                    return candidate
            except OSError:
                continue
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = path.parent / f"{stem}.corrupt-{stamp}.json"
        n = 1
        while target.exists():
            target = path.parent / f"{stem}.corrupt-{stamp}-{n}.json"
            n += 1
        shutil.copy2(path, target)
        return target
    except OSError as exc:
        log(f"备份损坏文件失败：{exc}")
        return None
