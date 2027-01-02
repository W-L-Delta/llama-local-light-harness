"""ini 配置读写（独立模块，供 app / models / trust 共用）。

保留注释、缩进、行内注释、BOM 与换行风格。
"""
from __future__ import annotations

import os
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path

from core.paths import normalize_raw

ROOT = Path(os.environ.get("LLAMA_CPP_ROOT", str(Path(__file__).resolve().parent.parent)))
CONF = Path(os.environ.get("LLAMA_PANEL_CONF", str(ROOT / "scripts" / "llama.conf.ini")))
PANEL_DIR = Path(__file__).resolve().parent
# 备份目录可注入：测试要在临时目录里验证「备份真的发生」，又不能碰仓库里真实的
# panel/backups（审计 P0-2：以前的冒烟测试会删掉测试期间新增的真实备份）。
BACKUP_DIR = Path(os.environ.get("LLAMA_PANEL_BACKUPS", str(PANEL_DIR / "backups")))

HEADER_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
KV_RE = re.compile(r"^(\s*)([A-Za-z0-9_.\-]+)(\s*=\s*)(.*)$")
CONF_LOCK = threading.RLock()

# 自由文本键：值里合法包含「空白 + #/;」（典型是 `[web] custom_api_headers` 用分号分隔
# 多个请求头：`X-API-Key: abc ; Accept: application/json`）。这些键不做行内注释剥离，
# 写回时也不把旧值尾部拼到新值后面（审计 BE-06 / B-05）。
NO_INLINE_COMMENT_KEYS = frozenset({("web", "custom_api_headers")})


def _inline_comment_at(text: str):
    """行内注释起点：`空白 + #/;`；空值后紧跟 #/; 也算（`key = # 注释`）。"""
    marker = re.search(r"(?<=\s)[#;]", text)
    if marker is not None:
        return marker
    if text[:1] in ("#", ";"):
        return re.match(r"[#;]", text)
    return None


def _strip_inline_comment(raw: str, section: str, key: str) -> str:
    """按 section/key 规则剥掉行内注释；自由文本键保留原值。"""
    if (section, key) in NO_INLINE_COMMENT_KEYS:
        return raw.strip()
    marker = _inline_comment_at(raw)
    if marker is not None:
        raw = raw[:marker.start()]
    return raw.strip()


def _inline_comment_tail(rest: str, section: str, key: str, value: str) -> str:
    """写回时保留旧值后面的行内注释；自由文本键/新值自带注释样片段时不保留。"""
    if (section, key) in NO_INLINE_COMMENT_KEYS:
        return ""
    marker = _inline_comment_at(rest)
    if marker is None:
        return ""
    if _inline_comment_at(value) is not None:
        # 新值本身含「空白 + #/;」：再拼旧尾注释会把值截断或拼出重复尾串（BE-06）
        return ""
    head = rest[:marker.start()]
    if head.strip():
        # 保留值后面的原始空白 + 注释
        return rest[len(head.rstrip()):]
    # 空值 + 行内注释：把 "=" 后的空白补回去，否则会拼成
    # `token =    abc# 待填`，读侧认不出注释（审计 P1-12）
    return " " + rest[marker.start():].lstrip()


def write_conf_bytes(data: bytes) -> None:
    """原子替换配置文件：同目录临时文件 + 带重试的 os.replace，失败保留原文件。

    Windows 上目标正被 /api/state 之类的读者打开时 os.replace 会抛 WinError 5；
    这是瞬时冲突，和 sidecar 写入共用 `atomicfile.replace_with_retry` 的短暂重试。
    """
    from core import atomicfile

    with CONF_LOCK:
        CONF.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONF.with_name(f".{CONF.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_bytes(data)
            atomicfile.replace_with_retry(str(tmp), CONF)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def parse_conf(path: Path | None = None) -> dict:
    path = path or CONF
    values: dict[str, dict[str, str]] = {}
    if not path.exists():
        return values
    try:
        # 同一进程里的读与写共用 CONF_LOCK：Windows 上读者拿着句柄时 os.replace 会
        # WinError 5；先串行化本进程读写，跨进程冲突再靠 write_conf_bytes 的重试。
        with CONF_LOCK:
            raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        # 文件存在但读不了（权限/是目录/被锁）时返回空配置，
        # 由调用方区分「不存在」与「存在但损坏」，不要把接口打成 500
        return values
    section = "global"
    for line in raw.splitlines():
        text = line.strip()
        if not text or text[0] in "#;":
            continue
        header = HEADER_RE.match(text)
        if header:
            section = header.group(1).strip().lower()
            continue
        if "=" in text:
            key, val = text.split("=", 1)
            key = key.strip().lower()
            # 行内注释只认「空白 + #/;」：Windows 文件名合法包含 #，
            # `D:\m\qwen#4.gguf` 不能被截成 `D:\m\qwen`（审计 P2-19）。
            # 自由文本键（custom_api_headers）不剥离，否则多个请求头会被截断（BE-06）。
            values.setdefault(section, {})[key] = _strip_inline_comment(val, section, key)
    return values


def cfg_get(values: dict, section: str, key: str, default=""):
    section_values = values.get(section)
    if not isinstance(section_values, dict) or not section_values:
        return default
    value = section_values.get(key)
    return default if value in (None, "") else value


def backup_conf() -> str:
    """复制一份配置备份并返回备份文件路径；失败抛异常，调用方不应继续写入。"""
    with CONF_LOCK:
        if not CONF.exists():
            return ""
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = BACKUP_DIR / f"llama.conf.{stamp}.ini"
        shutil.copy2(CONF, target)
        for old in sorted(BACKUP_DIR.glob("llama.conf.*.ini"))[:-20]:
            try:
                old.unlink()
            except OSError:
                pass
        return str(target)


def model_section(role: str) -> str:
    """模型卡参数所在的配置段：内置 base 在 [gpu]，自建卡用自己的 [<role>]。

    唯一实现（W4-31 的教训：映射散落会写出幻影段）。之前 POST 直接把 role 当段名，
    base 的设置会写进新建的 [base] 段，parse_conf 永远读到旧值。
    """
    name = str(role or "").strip().lower()
    return "gpu" if name == "base" else name


def update_conf(updates: dict[str, dict[str, str]]) -> None:
    """按 section/key 就地改值，保留缩进、行内注释、BOM 与换行符。"""
    with CONF_LOCK:
        _update_conf_locked(updates)


def _update_conf_locked(updates: dict[str, dict[str, str]]) -> None:
    raw = CONF.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"

    for section, items in updates.items():
        for key, value in items.items():
            text_v = str(value)
            if any(ch in text_v for ch in ("\n", "\r")):
                raise ValueError(f"配置值不能包含换行：{section}.{key}")
    pending = {name: dict(items) for name, items in updates.items()}
    found: set[tuple[str, str]] = set()
    out: list[str] = []
    section = "global"
    last_pos: dict[str, int] = {}

    # 一遍扫完：同一个 section 出现多次时**每一处都改**。
    # 旧实现一碰到下一个 header 就 flush 并 del pending[section]，只改了第一处；
    # 后出现的旧值在 parse_conf 里覆盖新值 →「改了配置但不生效」（审计 P1-12）。
    for line in text.splitlines():
        header = HEADER_RE.match(line)
        if header:
            section = header.group(1).strip().lower()
            out.append(line)
            last_pos[section] = len(out) - 1
            continue
        replaced = None
        match = KV_RE.match(line)
        if match and section in pending:
            key = match.group(2).strip().lower()
            if key in pending[section]:
                value = pending[section][key]
                found.add((section, key))
                rest = match.group(4)
                # 行内注释只认「空白 + #/;」：Windows 文件名合法包含 #，
                # 旧规则会把 `D:\m\qwen#4.gguf` 截成 `D:\m\qwen`（审计 P2-19）。
                # 写侧同样不能把已经含注释样片段的新值再拼一遍旧尾注释（BE-06/B-05）。
                tail = _inline_comment_tail(rest, section, key, value)
                replaced = f"{match.group(1)}{match.group(2)}{match.group(3)}{value}{tail}"
        out.append(replaced if replaced is not None else line)
        last_pos[section] = len(out) - 1

    # 文件里没找到的键：追加到该 section **最后一次**出现之后；连 section 都没有才新建一段。
    # 这样两个分支都不会自己制造「重复 key / 重复 section」。
    inserts: list[tuple[int, list[str]]] = []
    for name, items in pending.items():
        missing = {key: value for key, value in items.items() if (name, key) not in found}
        if not missing:
            continue
        new_lines = [f"{key} = {value}" for key, value in missing.items()]
        if name in last_pos:
            inserts.append((last_pos[name] + 1, new_lines))
        else:
            inserts.append((len(out), ["", f"[{name}]"] + new_lines))
    for pos, new_lines in sorted(inserts, key=lambda item: item[0], reverse=True):
        out[pos:pos] = new_lines

    body = newline.join(out)
    if text.endswith(("\n", "\r\n")):
        body += newline
    encoded = body.encode("utf-8")
    write_conf_bytes((b"\xef\xbb\xbf" + encoded) if bom else encoded)


def resolve_path(value: str) -> Path:
    path = Path(normalize_raw(value) or ".")
    return path if path.is_absolute() else ROOT / path
