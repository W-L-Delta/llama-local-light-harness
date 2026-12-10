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

_DIR = DATA_DIR / "todos"


class TodoError(ValueError):
    """清单内容不合法。"""


def _safe_id(conv: str) -> str:
    cid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(conv or ""))[:64]
    return cid or "default"


def path_of(conv: str) -> Path:
    return _DIR / (_safe_id(conv) + ".json")


def load(conv: str) -> list[dict]:
    p = path_of(conv)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("items") if isinstance(raw, dict) else None
    return items if isinstance(items, list) else []


def save(conv: str, items: list[dict]) -> None:
    p = path_of(conv)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"items": items, "updated": int(time.time())},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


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


def apply_action(conv: str, action: str, items=None) -> dict:
    act = str(action or "list").strip().lower()
    if act == "list":
        return {"ok": True, "output": render(load(conv)), "items": load(conv)}
    if act != "set":
        raise TodoError("action 只支持 set 或 list")
    clean = normalize(items)
    save(conv, clean)
    return {"ok": True, "output": "已更新：" + render(clean), "items": clean}
