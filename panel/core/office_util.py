# -*- coding: utf-8 -*-
"""Office/PDF 工具公共层：错误类型、体积上限、原子写、范围解析与快照桥接。

只使用标准库；不导入任何第三方文档库。所有写入走同目录临时文件 + os.replace。
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

MAX_DOC_BYTES = 20 * 1024 * 1024          # 单个输入文档上限
MAX_PACKAGE_BYTES = 96 * 1024 * 1024      # OOXML 解压后总字节上限（防 zip 炸弹）
MAX_ZIP_ENTRIES = 3000
MAX_PART_BYTES = 32 * 1024 * 1024         # 单个 OOXML 部件上限
MAX_IMAGE_BYTES = 8 * 1024 * 1024         # 单张嵌入图片上限
MAX_TEXT_CHARS = 2 * 1024 * 1024          # Markdown/HTML/CSV 文本输入上限
MAX_PDF_PAGES = 2000
MAX_RANGE_TOKENS = 200

# 需要替换钩子时：callable(tool, targets, workspace, level, conv) -> dict|None。
# 目标：lead 在 ctl 里注入 _conv 后，本模块默认桥接 core.checkpoints.snapshot_before。
SNAPSHOT_HOOK = None

SUFFIX_KIND = {
    ".docx": "docx", ".xlsx": "xlsx", ".pptx": "pptx", ".pdf": "pdf",
    ".doc": "doc", ".xls": "xls", ".ppt": "ppt",
    ".md": "markdown", ".markdown": "markdown", ".html": "html", ".htm": "html",
    ".csv": "csv", ".txt": "text",
}


class OfficeError(ValueError):
    """文档格式/内容/后端错误；带可选的可行动提示。handler 统一转成 _err。"""

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


def fail(message: str, hint: str = ""):
    raise OfficeError(message, hint)


def kind_of(path) -> str:
    """按扩展名判断文档类型；未知返回空串。"""
    return SUFFIX_KIND.get(Path(str(path)).suffix.lower(), "")


def _replace_with_retry(tmp: str, path: Path) -> None:
    """Windows 上目标被短暂读取时 os.replace 可能失败；复用项目里的重试实现。"""
    try:
        from core.atomicfile import replace_with_retry
    except Exception:  # noqa: BLE001 - 独立使用时退化为直接替换
        os.replace(tmp, path)
        return
    replace_with_retry(tmp, path)


def atomic_write_bytes(path, data: bytes) -> None:
    """原子写字节：同目录临时文件 → fsync → os.replace；失败清理临时文件。"""
    target = Path(path)
    if not isinstance(data, (bytes, bytearray)):
        raise OfficeError("内部错误：待写入内容不是字节")
    data = bytes(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp, target)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def atomic_write_text(path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def image_info(data: bytes) -> tuple[str, int, int, str]:
    """识别 PNG/JPEG/GIF：返回 (mime, 宽, 高, 扩展名)；不支持的格式抛 OfficeError。"""
    if not isinstance(data, (bytes, bytearray)):
        fail("图片内容不是字节")
    raw = bytes(data)
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) >= 24:
        w = int.from_bytes(raw[16:20], "big")
        h = int.from_bytes(raw[20:24], "big")
        return "image/png", w, h, "png"
    if raw.startswith(b"\xff\xd8"):
        i = 2
        while i + 9 < len(raw):
            if raw[i] != 0xFF:
                i += 1
                continue
            marker = raw[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7 or marker == 0x01:
                i += 2
                continue
            seg_len = int.from_bytes(raw[i + 2:i + 4], "big")
            if seg_len < 2:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h = int.from_bytes(raw[i + 5:i + 7], "big")
                w = int.from_bytes(raw[i + 7:i + 9], "big")
                if w > 0 and h > 0:
                    return "image/jpeg", w, h, "jpeg"
                break
            i += 2 + seg_len
        fail("JPEG 图片尺寸解析失败（文件可能损坏）")
    if raw[:6] in (b"GIF87a", b"GIF89a") and len(raw) >= 10:
        w = int.from_bytes(raw[6:8], "little")
        h = int.from_bytes(raw[8:10], "little")
        return "image/gif", w, h, "gif"
    fail("只支持 PNG / JPEG / GIF 图片", "把图片转成 PNG 或 JPEG 后再嵌入")


def parse_range(spec, total: int, *, label: str = "页码") -> list[int]:
    """解析 1 起始的范围，如 '1-3,5' / '-2' / '3-'；None/空/all 表示全部。"""
    total = int(total)
    if spec is None or (isinstance(spec, str) and spec.strip().lower() in ("", "all", "全部")):
        return list(range(1, total + 1))
    if isinstance(spec, bool):
        fail(f"{label}格式错误：不能是布尔值", f"用 1-3,5 这样的 1 起始范围")
    if isinstance(spec, int):
        tokens = [str(spec)]
    elif isinstance(spec, (list, tuple)):
        tokens = [str(item).strip() for item in spec if str(item).strip()]
    else:
        tokens = [t for t in re.split(r"[,，\s]+", str(spec).strip()) if t]
    if not tokens:
        return list(range(1, total + 1))
    if len(tokens) > MAX_RANGE_TOKENS:
        fail(f"{label}范围包含过多片段（上限 {MAX_RANGE_TOKENS}）")
    out: list[int] = []
    seen: set[int] = set()
    for token in tokens:
        m = re.fullmatch(r"(\d+)\s*-\s*(\d*)", token)
        m_open = re.fullmatch(r"-\s*(\d+)", token)
        m_single = re.fullmatch(r"(\d+)", token)
        if m:
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else total
        elif m_open:
            start, end = 1, int(m_open.group(1))
        elif m_single:
            start = end = int(m_single.group(1))
        else:
            fail(f"{label}格式错误：{token!r}", "示例：1-3,5（从 1 开始，支持 3- / -3）")
        if start < 1 or end < 1 or start > end:
            fail(f"{label}范围无效：{token!r}", f"{label}从 1 开始，写成 1-3 这样")
        if end > total:
            fail(f"{label}超出范围：{token!r}（共 {total}）",
                 f"可用范围是 1..{total}" if total else "该文档没有可读取的页/表")
        for number in range(start, end + 1):
            if number not in seen:
                seen.add(number)
                out.append(number)
    return out


def _snapshot_via_checkpoints(tool: str, rel: str, workspace: str, level: str, conv: str):
    """单个目标：优先用已登记的 tool 名，否则用 write_file 兼容入口（同一公开 API）。"""
    try:
        from core import checkpoints
    except Exception:  # noqa: BLE001
        return None
    fn = getattr(checkpoints, "snapshot_before", None)
    if not callable(fn):
        return None
    registered = getattr(checkpoints, "SNAPSHOT_TARGETS", {}) or {}
    try:
        if tool in registered:
            for key in ("path", "output", "destination", "dest_path", "source"):
                result = fn(tool, {key: rel}, workspace, level, conv)
                if isinstance(result, dict):
                    return result
        return fn("write_file", {"path": rel}, workspace, level, conv)
    except Exception:  # noqa: BLE001 - 快照失败不阻断原工具（与现有行为一致）
        return None


def snapshot_existing(tool: str, targets, workspace: str, level: str, conv: str = ""):
    """写已有目标前调用快照；返回 {"ok": True, "snapshots": [...]} 或 None。

    目标列表是本工具参数里的原始路径字符串（只应传会被写/覆盖的已有文件）。
    """
    rels = [str(t) for t in (targets or []) if isinstance(t, str) and t.strip()]
    if not rels:
        return None
    hook = SNAPSHOT_HOOK
    if callable(hook):
        try:
            result = hook(tool, rels, workspace, level, conv)
        except Exception:  # noqa: BLE001
            return None
        return result if isinstance(result, dict) else None
    conv_id = str(conv or "").strip()
    if not conv_id or not workspace:
        return None
    ok = []
    for rel in rels:
        result = _snapshot_via_checkpoints(tool, rel, workspace, level, conv_id)
        if isinstance(result, dict) and result.get("ok"):
            ok.append(result)
    if not ok:
        return None
    return {"ok": True, "snapshots": ok}


def snapshot_note(snapshot) -> str:
    """把快照结果压成一行给调用方看的说明（没有快照返回空串）。"""
    if not isinstance(snapshot, dict) or not snapshot.get("ok"):
        return ""
    items = snapshot.get("snapshots") or []
    ids = [str(item.get("id")) for item in items if isinstance(item, dict) and item.get("id")]
    if not ids:
        return ""
    return "覆盖前已快照：" + "、".join(ids)
