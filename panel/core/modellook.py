"""模型外观：每个模型卡自己的主题色与聊天背景。

**为什么单独一个 sidecar**：这些是「显示层偏好」，和模型参数（卡段 conf）无关；
写进 conf 会污染 `[<role>]` 段，也不便于面板/聊天页只读消费。

存储：`panel/data/model-themes.json`，形状 `{"<role>": {"accent": "#rrggbb", "background": "data:..."}}`
- 主题色只接受 `#rrggbb`，空串表示「用默认主题色」
- 背景和头像一样存 data URL（沿用本项目既有的 model-avatars 习惯），
  限制 1.5 MB，避免 sidecar 无限膨胀

写入一律走「同目录临时文件 + os.replace」并加锁，和 config / avatars 的约定一致。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
import threading

from core.panelpaths import DATA_DIR

LOOK_FILE = DATA_DIR / "model-themes.json"
_LOCK = threading.RLock()

MAX_BACKGROUND_CHARS = 1_500_000          # data URL 字符数上限（约 1.1 MB 原图）
# 全局默认聊天背景（设置里的兜底图）。沿用同一个已校验的 data URL/rev 存储；
# 此保留键不进入 /api/model-look 的模型卡 entries，避免被误当成某个模型卡的覆盖。
DEFAULT_BACKGROUND_ROLE = "__default__"
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_ROLE_OK = re.compile(r"^[a-z0-9_.-]{1,48}$")
_DATA_URL = re.compile(r"^data:image/(png|jpeg|jpg|webp|gif);base64,([A-Za-z0-9+/=\s]+)$")


def _norm_role(role: str) -> str:
    key = str(role or "").strip().lower()
    if not _ROLE_OK.match(key):
        raise ValueError(f"模型卡标识不合法：{role!r}")
    return key


def _read() -> dict:
    # 与 _write 共用 _LOCK：同进程读写不再撞 Windows 的 os.replace 读锁窗口。
    with _LOCK:
        try:
            raw = json.loads(LOOK_FILE.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}


def _write(data: dict) -> None:
    from core import atomicfile

    with _LOCK:
        LOOK_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(LOOK_FILE.parent), prefix=".model-themes-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            # Windows 并发读时 os.replace 会 WinError 5：复用 sidecar 的退避重试
            # （本进程的读者由 _LOCK 串行化，跨进程读者靠重试兜底）。
            atomicfile.replace_with_retry(tmp, LOOK_FILE)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


def _update(mutate) -> dict:
    with _LOCK:
        data = _read()
        mutate(data)
        _write(data)
        return data


def look_for(role: str) -> dict:
    entry = _read().get(str(role or "").strip().lower()) or {}
    return {"theme": entry.get("theme", ""), "accent": entry.get("accent", ""),
            "background": entry.get("background", "")}


def normalize_accent(accent) -> str:
    text = str(accent or "").strip()
    if not text:
        return ""
    if text.lower() in ("default", "auto", "reset"):
        return ""
    if not _HEX.match(text):
        raise ValueError(f"主题色必须是 #rrggbb：{accent!r}")
    return text.lower()


def _read_migrated() -> dict:
    """读一次并把旧数据里的 accent 迁成 theme（语义从「强调色」改成「主题色」）。

    迁移前那一个颜色被当成整套配色的种子，也就是现在的 theme；搬过去最接近意图。
    """
    data = _read()
    changed = False
    for entry in data.values():
        if not isinstance(entry, dict):
            continue
        if entry.get("accent") and not entry.get("theme") and not entry.get("migrated"):
            entry["theme"] = entry.pop("accent")
            entry["migrated"] = 1
            changed = True
    if changed:
        _write(data)
    return data


def save_color(role: str, *, theme=None, accent=None) -> dict:
    """theme / accent 各自独立；传空串表示清除该项。None 表示这次不动它。"""
    key = _norm_role(role)
    theme_v = normalize_accent(theme) if theme is not None else None
    accent_v = normalize_accent(accent) if accent is not None else None

    def mutate(data: dict) -> None:
        entry = data.setdefault(key, {})
        if theme_v is not None:
            if theme_v:
                entry["theme"] = theme_v
            else:
                entry.pop("theme", None)
        if accent_v is not None:
            if accent_v:
                entry["accent"] = accent_v
            else:
                entry.pop("accent", None)
        if not {k: v for k, v in entry.items() if k != "migrated"}:
            data.pop(key, None)
        elif entry:
            entry["migrated"] = 1

    return _update(mutate)


def save_accent(role: str, accent) -> dict:      # 兼容旧调用
    return save_color(role, accent=accent)


def save_background(role: str, data_url: str) -> dict:
    key = _norm_role(role)
    raw = str(data_url or "").strip()
    if not raw:
        return clear_background(key)
    if len(raw) > MAX_BACKGROUND_CHARS:
        raise ValueError(f"背景图太大（上限约 {MAX_BACKGROUND_CHARS // 1024} KB 的 base64）")
    m = _DATA_URL.match(raw)
    if not m:
        raise ValueError("背景图必须是 data:image/(png|jpeg|webp|gif);base64,... 形式")
    try:
        payload = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=False)
    except Exception:  # noqa: BLE001
        raise ValueError("背景图 base64 解码失败") from None
    if not payload:
        raise ValueError("背景图内容为空")

    def mutate(data: dict) -> None:
        data.setdefault(key, {})["background"] = raw

    return _update(mutate)


def clear_background(role: str) -> dict:
    key = _norm_role(role)

    def mutate(data: dict) -> None:
        entry = data.get(key)
        if not entry:
            return
        entry.pop("background", None)
        if not entry:
            data.pop(key, None)

    return _update(mutate)


def background_rev(data_url: str) -> str:
    """背景图的版本号（内容哈希前 12 位）。

    背景图是 data URL，直接塞进 /api/state / /api/model-look 会让轮询变成
    几百 KB~几 MB 一次（实测 200KB 图 → 521KB 响应；聊天页每 5 秒拉一次）。
    所以对外只暴露这个短 rev，图片本身走 /api/model-background?role=&rev= ，
    URL 里带内容哈希 → 浏览器可以长期缓存，内容变了才重新下载。
    """
    raw = str(data_url or "")
    if not raw:
        return ""
    # 只做主题缓存的文件指纹，不用于安全摘要；显式声明非安全用途以满足 B324。
    return hashlib.sha1(raw.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]


def public_entry(role: str) -> dict:
    """单个模型卡对外的外观描述（不含 data URL）。"""
    key = str(role or "").strip().lower()
    entry = _read_migrated().get(key)
    if not isinstance(entry, dict):
        return {}
    clean = {}
    if entry.get("theme"):
        clean["theme"] = entry["theme"]
    if entry.get("accent"):
        clean["accent"] = entry["accent"]
    if entry.get("background"):
        clean["bg"] = background_rev(entry["background"])
    return clean


def background_bytes(role: str) -> tuple[bytes, str] | None:
    """取背景图原始字节 + MIME（给 /api/model-background 用）。"""
    key = str(role or "").strip().lower()
    entry = _read_migrated().get(key) or {}
    data_url = str(entry.get("background") or "")
    m = _DATA_URL.match(data_url)
    if not m:
        return None
    mime = "image/png" if m.group(1) in ("png",) else f"image/{m.group(1)}"
    if mime == "image/jpg":
        mime = "image/jpeg"
    try:
        payload = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=False)
    except Exception:  # noqa: BLE001
        return None
    return (payload, mime) if payload else None


def state_look() -> dict:
    """给 /api/state 用：只回有内容的条目（背景只给 rev），键是模型卡标识。"""
    out = {}
    for role in _read_migrated():
        if str(role).startswith("__"):
            continue   # 设置里的全局默认背景（DEFAULT_BACKGROUND_ROLE）不是模型卡覆盖
        clean = public_entry(role)
        if clean:
            out[role] = clean
    return out
