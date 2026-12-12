# -*- coding: utf-8 -*-
"""会话待办清单（todo 工具）：每个会话一个 JSON，按 conv 隔离。

为什么放在面板数据目录而不是工作区：清单是"给模型自己看的进度锚点"，
不该污染用户仓库；也不该跨会话串味。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from core.panelpaths import DATA_DIR

MAX_ITEMS = 60
MAX_TEXT = 300
KEEP_DAYS = 90      # 超过这个天数没更新的清单会被回收

_DIR = DATA_DIR / "todos"


class TodoError(ValueError):
    """清单内容不合法。"""


def _safe_id(conv: str) -> str:
    cid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(conv or ""))[:64]
    return cid or "default"


def path_of(conv: str) -> Path:
    return _DIR / (_safe_id(conv) + ".json")


def _read(conv: str) -> tuple[list[dict], int]:
    p = path_of(conv)
    if not p.exists():
        return [], 0
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # 不静默当空：先留一份 .bad 再报错，避免下次 set 直接覆盖掉用户清单
        bad = p.with_suffix(".json.bad-%d" % int(time.time()))
        try:
            p.replace(bad)
        except OSError:
            pass
        raise TodoError("清单文件损坏（%s），已另存为 %s" % (exc, bad.name)) from exc
    items = raw.get("items") if isinstance(raw, dict) else None
    version = int(raw.get("version") or 0) if isinstance(raw, dict) else 0
    return (items if isinstance(items, list) else []), version


def load(conv: str) -> list[dict]:
    return _read(conv)[0]


def _gc() -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    try:
        for f in _DIR.glob("*.json"):
            if f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
    except OSError:
        pass


def save(conv: str, items: list[dict], version: int = 0) -> int:
    p = path_of(conv)
    p.parent.mkdir(parents=True, exist_ok=True)
    new_version = int(version) + 1
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"items": items, "version": new_version,
                               "updated": int(time.time())},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    _gc()
    return new_version


def normalize(items) -> list[dict]:
    if not isinstance(items, list):
        raise TodoError("items 必须是数组，形如 [{text, done}]")
    if len(items) > MAX_ITEMS:
        raise TodoError("条目太多（最多 %d 条）" % MAX_ITEMS)
    out = []
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise TodoError("第 %d 条不是对象" % i)
        text = str(item.get("text") or "").strip()
        if not text:
            raise TodoError("第 %d 条缺少 text" % i)
        if len(text) > MAX_TEXT:
            raise TodoError("第 %d 条太长（最多 %d 字）" % (i, MAX_TEXT))
        out.append({"text": text, "done": bool(item.get("done"))})
    return out


def render(items: list[dict]) -> str:
    if not items:
        return "（清单为空）"
    done = sum(1 for it in items if it["done"])
    lines = ["- [%s] %s" % ("x" if it["done"] else " ", it["text"]) for it in items]
    return "%d/%d 完成\n%s" % (done, len(items), "\n".join(lines))


def apply_action(conv: str, action: str, items=None, base_version=None) -> dict:
    act = str(action or "list").strip().lower()
    if act not in ("set", "list"):
        raise TodoError("action 只支持 set 或 list")
    if not str(conv or "").strip():
        raise TodoError("缺少会话 id：todo 只在对话里可用")
    current, version = _read(conv)
    if act == "list":
        return {"ok": True, "output": render(current), "items": current,
                "version": version}
    if base_version not in (None, "") and int(base_version) != version:
        raise TodoError("清单已被更新（当前版本 %d），请先 list 再 set" % version)
    clean = normalize(items)
    if clean == current:
        # 内容没变就别再刷版本、也别回"已更新"：弱模型会以为还没写进去，
        # 于是反复 set 同一份清单，白白吃掉工具步数（实测一个回合调了 3 次）。
        done = sum(1 for it in clean if it["done"])
        return {"ok": True,
                "output": "清单未变化（%d 项，%d 已完成），不用重复设置；继续执行当前这一步。\n%s"
                          % (len(clean), done, render(clean)),
                "items": clean, "version": version}
    new_version = save(conv, clean, version)
    return {"ok": True, "output": "已更新：" + render(clean),
            "items": clean, "version": new_version}
