# -*- coding: utf-8 -*-
"""archive 工具后端：zip 创建 / 列出 / 解压（工作区内，full 可越界）。

安全边界：
- 条目名必须是相对路径；拒绝绝对路径、盘符、``..``、反斜杠、冒号与控制字符；
  Windows 下额外拒绝保留设备名与尾随点/空格。
- 拒绝符号链接条目与特殊文件条目；解压时不通过符号链接父目录写入，
  写入前再次确认真实路径在目标目录内（纵深防御 zip-slip）。
- 条目数、单条/总解压大小、压缩比有硬上限；声明大小与实际读取都计数。
- 默认不覆盖；解压先完整预检再写，失败回滚本次新建的文件/目录
  （已存在并被 overwrite=true 覆盖的文件不在回滚范围）。
"""
from __future__ import annotations

import os
import re
import stat
import uuid
import zipfile
from pathlib import Path

from core.paths import inside
from core.platform import IS_WIN
from core.sandbox.contract import SANDBOX_TMP_PREFIX
from tools_common import _err
from tools_extra2_util import notify_overwrite, require_level, resolve_tool_path

MAX_ENTRIES = 2000
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200
_CHUNK = 64 * 1024
_MAX_REPORT = 400
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_RESERVED = frozenset({"CON", "PRN", "AUX", "NUL"})


class ArchiveError(ValueError):
    """archive 的可预期失败（带下一步提示）。"""

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


def _raise(message: str, hint: str = ""):
    raise ArchiveError(message, hint)


def _path_key(rel: str) -> str:
    """Windows 文件系统大小写不敏感：冲突/重复检测按大小写归一键。"""
    return rel.casefold() if IS_WIN else rel


# ---------------------------------------------------------------------------
# 条目校验
# ---------------------------------------------------------------------------
def _win_reserved(part: str) -> bool:
    if not IS_WIN:
        return False
    if part != part.rstrip(" ."):
        return True
    base = part.split(".", 1)[0].upper()
    if base in _RESERVED:
        return True
    return len(base) == 4 and base[:3] in ("COM", "LPT") and base[3] in "123456789"


def _entry_parts(name: str) -> tuple[tuple[str, ...], bool]:
    """校验 zip 条目名，返回 (路径组件, 是否目录条目)；不合法抛 ArchiveError。"""
    if not isinstance(name, str) or not name:
        _raise("压缩包包含空条目名", "请重新打包")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        _raise(f"压缩包条目名包含控制字符：{name[:80]!r}", "请先清理压缩包条目名")
    if "\\" in name:
        _raise(f"压缩包条目名包含反斜杠，已拒绝：{name[:120]}",
               "反斜杠在不同平台会被当作目录分隔符，存在路径穿越风险")
    is_dir = name.endswith("/")
    body = name[:-1] if is_dir else name
    if not body:
        _raise(f"压缩包条目路径为空：{name!r}")
    if body.startswith("/") or _DRIVE_RE.match(body):
        _raise(f"压缩包条目使用绝对路径，已拒绝：{name[:120]}", "只允许压缩包内的相对路径")
    parts = body.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            _raise(f"压缩包条目路径包含非法片段：{name[:120]}",
                   "zip-slip 防护：不允许 . / .. / 空路径段")
        if ":" in part:
            _raise(f"压缩包条目路径包含冒号，已拒绝：{name[:120]}", "冒号可能指向盘符或备用数据流")
        if _win_reserved(part):
            _raise(f"压缩包条目名是 Windows 保留名称：{name[:120]}", "请先重命名条目")
    return tuple(parts), is_dir


def _check_member_type(info: zipfile.ZipInfo) -> None:
    if info.flag_bits & 0x1:
        _raise(f"压缩包条目已加密，不支持：{info.filename[:120]}", "先解密再解压")
    mode = (info.external_attr >> 16) & 0xFFFF
    if not mode:
        return
    if stat.S_ISLNK(mode):
        _raise(f"压缩包包含符号链接条目，已拒绝：{info.filename[:120]}",
               "符号链接可能把写入导向目标目录之外")
    fmt = stat.S_IFMT(mode)
    if fmt not in (0, stat.S_IFREG, stat.S_IFDIR):
        _raise(f"压缩包包含不支持的特殊文件条目：{info.filename[:120]}")


def _scan_zip(zf: zipfile.ZipFile):
    """校验全部条目并返回 ([(info, parts, is_dir)], 声明解压总字节)。"""
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        _raise(f"压缩包条目数 {len(infos)} 超过上限 {MAX_ENTRIES}",
               "拆分压缩包，或只打包需要的文件")
    records = []
    seen: dict[str, bool] = {}
    total = 0
    for info in infos:
        parts, is_dir = _entry_parts(info.filename)
        _check_member_type(info)
        rel = "/".join(parts)
        key = _path_key(rel)
        if key in seen:
            _raise(f"压缩包包含重复条目：{rel[:160]}", "重复条目可能覆盖先前的解压结果，已拒绝")
        seen[key] = is_dir
        if not is_dir:
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED,
                                          zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
                _raise(f"压缩包条目使用了不支持的压缩方式（{info.compress_type}）：{rel[:160]}",
                       "请用 store/deflate/bzip2/lzma 重新打包")
            if info.file_size > MAX_MEMBER_BYTES:
                _raise(f"条目 {rel[:120]} 解压后 {info.file_size} 字节，"
                       f"超过单条上限 {MAX_MEMBER_BYTES} 字节", "只解压需要的部分，或调整上限后重试")
            total += int(info.file_size)
            if total > MAX_TOTAL_BYTES:
                _raise(f"压缩包解压后总大小超过上限 {MAX_TOTAL_BYTES} 字节",
                       "只解压需要的部分，或让操作者换一个更小的压缩包")
            if info.file_size > 0:
                if info.compress_size <= 0:
                    _raise(f"条目 {rel[:120]} 压缩后大小异常（{info.compress_size}）",
                           "可能是畸形包或压缩炸弹")
                ratio = info.file_size / float(info.compress_size)
                if ratio > MAX_COMPRESSION_RATIO:
                    _raise(f"条目 {rel[:120]} 压缩比 {ratio:.1f} 超过上限 {MAX_COMPRESSION_RATIO}，"
                           "疑似压缩炸弹", "解压可疑压缩包前请先确认来源")
        records.append((info, parts, is_dir))
    return records, total


# ---------------------------------------------------------------------------
# 解压预检 / 回滚 / 目录创建
# ---------------------------------------------------------------------------
def _check_parents(dest: Path, target: Path) -> None:
    """确认 target 到 dest 之间的已存在上级都不是符号链接/文件（不跟随链接）。"""
    cur = target.parent
    while True:
        if cur == dest:
            return
        if cur.is_symlink():
            _raise(f"目标路径包含符号链接，拒绝写入：{cur}", "请换一个不含符号链接的解压目录")
        if cur.exists() and not cur.is_dir():
            _raise(f"目标的上级路径不是目录：{cur}")
        parent = cur.parent
        if parent == cur:
            return
        cur = parent


def _assert_inside(dest: Path, target: Path) -> None:
    """真实路径必须在目标目录内（zip-slip 纵深防御）。"""
    try:
        real_root = dest.resolve()
        real_target = target.resolve()
    except OSError as exc:
        _raise(f"目标路径无法解析：{exc}")
    if not inside(real_root, real_target):
        _raise(f"解压目标越出目标目录，已拒绝：{target}", "zip-slip 防护")


def _plan_extract(records, dest: Path, overwrite: bool) -> list[Path]:
    """预检条目之间/与现有文件的冲突；返回 overwrite=true 时要覆盖的已有文件。"""
    files: set[str] = set()
    dirs: set[str] = set()
    for _info, parts, is_dir in records:
        rel = "/".join(parts)
        key = _path_key(rel)
        for i in range(1, len(parts)):
            anc_key = _path_key("/".join(parts[:i]))
            if anc_key in files:
                _raise(f"压缩包条目路径冲突：{rel} 的上级路径同时是文件")
            dirs.add(anc_key)
        if is_dir:
            if key in files:
                _raise(f"压缩包条目路径冲突：{rel} 既是文件又是目录")
            dirs.add(key)
        else:
            if key in dirs:
                _raise(f"压缩包条目路径冲突：{rel} 既是文件又是目录")
            files.add(key)
    conflicts: list[str] = []
    existing: list[Path] = []
    for _info, parts, is_dir in records:
        target = dest.joinpath(*parts)
        _check_parents(dest, target)
        if target.is_symlink():
            _raise(f"目标已存在符号链接，拒绝解压覆盖：{target}", "删除该链接或换一个解压目录")
        try:
            present = target.exists()
        except OSError as exc:
            _raise(f"无法检查目标路径：{exc}")
        if not present:
            continue
        if is_dir:
            if not target.is_dir():
                _raise(f"目标已存在同名文件，无法创建目录：{target}")
            continue
        if target.is_dir():
            _raise(f"目标已存在同名目录，无法写入文件：{target}")
        if not target.is_file():
            _raise(f"目标已存在且不是普通文件：{target}")
        if overwrite:
            existing.append(target)
        else:
            conflicts.append("/".join(parts))
    if conflicts:
        shown = "、".join(conflicts[:10])
        more = f" 等共 {len(conflicts)} 个" if len(conflicts) > 10 else ""
        _raise(f"以下文件已存在，archive 默认不覆盖：{shown}{more}",
               "换一个 destination，或传 overwrite=true 允许覆盖已存在文件")
    return existing


def _rollback(files: list[Path], dirs: list[Path]) -> None:
    for path in reversed(files):
        try:
            path.unlink()
        except OSError:
            pass
    for path in reversed(dirs):
        try:
            path.rmdir()
        except OSError:
            pass


def _ensure_dir(dest: Path, target: Path, created: list[Path]) -> None:
    """逐级创建目录（不跟随符号链接），记录本次新建的目录以便回滚。"""
    try:
        rel = target.relative_to(dest)
    except ValueError:
        _raise(f"目标路径不在解压目录内：{target}")
    cur = dest
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            _raise(f"目标路径包含符号链接，拒绝写入：{cur}")
        if cur.exists():
            if not cur.is_dir():
                _raise(f"目标的上级路径不是目录：{cur}")
            continue
        try:
            cur.mkdir()
        except OSError as exc:
            _raise(f"无法创建目录 {cur}：{exc}", "检查磁盘空间与目标目录权限")
        created.append(cur)


# ---------------------------------------------------------------------------
# 路径 / 参数辅助
# ---------------------------------------------------------------------------
def _require_zip_path(args: dict, workspace: str, level: str) -> Path:
    raw = str(args.get("path") or args.get("archive") or "").strip()
    if not raw:
        _raise("缺少 path（zip 文件路径）", "例如 path=dist/bundle.zip")
    return resolve_tool_path(workspace, raw, level)


def _source_list(args: dict) -> list[str]:
    raw = args.get("sources")
    if raw is None:
        raw = args.get("source")
    if raw is None:
        raw = args.get("files")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        _raise("sources 必须是路径字符串或路径数组", '例如 sources=["docs", "README.md"]')
    sources = []
    for item in raw:
        if not isinstance(item, str):
            _raise("sources 只能包含路径字符串")
        if item.strip():
            sources.append(item.strip())
    if not sources:
        _raise("缺少 sources（要打包的文件或目录）", '例如 sources=["docs", "README.md"]')
    return sources


# ---------------------------------------------------------------------------
# create
# ---------------------------------------------------------------------------
def _archive_create(args: dict, workspace: str, level: str) -> str:
    target_raw = str(args.get("path") or args.get("destination") or args.get("archive") or "").strip()
    if not target_raw:
        _raise("缺少 path（要创建的 zip 路径）", "例如 path=dist/bundle.zip")
    target = resolve_tool_path(workspace, target_raw, level)
    if target.exists() and target.is_dir():
        _raise(f"目标路径是目录：{target}", "path 要给出具体的 .zip 文件名")
    overwrite = args.get("overwrite") is True
    sources = _source_list(args)
    state: dict = {"entries": [], "arcs": set(), "total": 0}
    try:
        workspace_real = Path(workspace or ".").expanduser().resolve()
    except OSError:
        workspace_real = None

    def add_dir(_path: Path, arc: str) -> None:
        if arc in state["arcs"]:
            _raise(f"打包条目重名：{arc}", "sources 里可能重复给了同一个目录")
        if len(state["entries"]) >= MAX_ENTRIES:
            _raise(f"打包条目数超过上限 {MAX_ENTRIES}", "减少文件数量或拆成多个压缩包")
        state["arcs"].add(arc)
        state["entries"].append((_path, arc, True))

    def add_file(path: Path, arc: str) -> None:
        if arc in state["arcs"]:
            _raise(f"打包条目重名：{arc}", "sources 里可能同时给了目录和它内部的文件")
        if len(state["entries"]) >= MAX_ENTRIES:
            _raise(f"打包条目数超过上限 {MAX_ENTRIES}", "减少文件数量或拆成多个压缩包")
        try:
            st = path.stat()
        except OSError as exc:
            _raise(f"无法读取源文件：{path}（{exc}）")
        if st.st_size > MAX_MEMBER_BYTES:
            _raise(f"文件 {path} 大小 {st.st_size} 字节超过单条上限 {MAX_MEMBER_BYTES} 字节",
                   "分卷或只打包需要的文件")
        state["total"] += st.st_size
        if state["total"] > MAX_TOTAL_BYTES:
            _raise(f"打包内容总大小超过上限 {MAX_TOTAL_BYTES} 字节",
                   "只打包需要的文件，或拆成多个压缩包")
        state["arcs"].add(arc)
        state["entries"].append((path, arc, False))

    out_key = os.path.normcase(os.path.abspath(str(target)))

    def walk(directory: Path, relparts: list[str]) -> None:
        try:
            with os.scandir(directory) as it:
                items = sorted(it, key=lambda e: e.name.lower())
        except OSError as exc:
            _raise(f"无法读取目录 {directory}：{exc}")
        for item in items:
            if item.name.startswith(SANDBOX_TMP_PREFIX):
                continue
            path = Path(item.path)
            if os.path.normcase(os.path.abspath(str(path))) == out_key:
                continue
            if item.is_symlink():
                _raise(f"源目录包含符号链接，拒绝打包：{path}",
                       "符号链接可能把工作区外内容带进压缩包，请先移除或改用具体文件")
            arcparts = relparts + [item.name]
            arc = "/".join(arcparts)
            if item.is_dir(follow_symlinks=False):
                add_dir(path, arc + "/")
                walk(path, arcparts)
            elif item.is_file(follow_symlinks=False):
                add_file(path, arc)
            else:
                _raise(f"源目录包含不支持的文件类型：{path}")

    for raw in sources:
        src = resolve_tool_path(workspace, raw, level)
        if not src.exists():
            _raise(f"打包源不存在：{src}", "检查 sources")
        if src.is_symlink():
            _raise(f"打包源是符号链接，拒绝：{src}", "请给出真实文件路径")
        if src.is_file():
            add_file(src, src.name)
        elif src.is_dir():
            try:
                is_root = workspace_real is not None and src.resolve() == workspace_real
            except OSError:
                is_root = False
            prefix = [] if is_root else [src.name]
            if prefix:
                add_dir(src, "/".join(prefix) + "/")
            walk(src, prefix)
        else:
            _raise(f"打包源既不是普通文件也不是目录：{src}")
    if not state["entries"]:
        _raise("没有可打包的文件", "sources 指向的目录是空的；至少需要一个普通文件")

    if target.exists() or target.is_symlink():
        if not overwrite:
            _raise(f"目标压缩包已存在：{target}", "换一个 path，或传 overwrite=true 允许覆盖")
        notify_overwrite("archive", workspace, [target], args)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _raise(f"无法创建目标目录：{exc}", "检查目标目录写权限与磁盘空间")
    part = target.with_name(f".{target.name}.{uuid.uuid4().hex[:10]}.part")
    try:
        with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for path, arc, is_dir in state["entries"]:
                if is_dir:
                    info = zipfile.ZipInfo(arc)
                    info.external_attr = (0o40755 << 16) | 0x10
                    zf.writestr(info, b"")
                else:
                    zf.write(str(path), arc)
        if not overwrite and (target.exists() or target.is_symlink()):
            raise FileExistsError(f"打包期间目标已出现：{target}")
        os.replace(part, target)
    finally:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
    size = target.stat().st_size if target.exists() else 0
    entries = state["entries"]
    file_count = sum(1 for _p, _a, is_dir in entries if not is_dir)
    dir_count = len(entries) - file_count
    return (f"已创建压缩包：{target}\n"
            f"条目：{len(entries)}（文件 {file_count}、目录 {dir_count}）\n"
            f"原始大小：{state['total']} 字节\n压缩后：{size} 字节")


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------
def _archive_list(args: dict, workspace: str, level: str) -> str:
    zip_path = _require_zip_path(args, workspace, level)
    if not zip_path.exists():
        _raise(f"压缩包不存在：{zip_path}", "检查 path；先用 list_dir 看看目录")
    if not zip_path.is_file():
        _raise(f"不是普通文件：{zip_path}", "path 要指向 .zip 文件")
    with zipfile.ZipFile(zip_path, "r") as zf:
        records, total = _scan_zip(zf)
    files = sum(1 for _i, _p, is_dir in records if not is_dir)
    dirs = len(records) - files
    lines = [f"压缩包：{zip_path}",
             f"条目：{len(records)}（文件 {files}、目录 {dirs}；解压后共 {total} 字节）"]
    if not records:
        lines.append("（空压缩包）")
    for info, parts, is_dir in records[:_MAX_REPORT]:
        rel = "/".join(parts) + ("/" if is_dir else "")
        if is_dir:
            lines.append(f"[dir]  {rel}")
        else:
            ratio = (info.file_size / info.compress_size) if info.compress_size else 0.0
            lines.append(f"[file] {rel}  (原 {info.file_size} B，压缩后 {info.compress_size} B，"
                         f"比率 {ratio:.1f})")
    if len(records) > _MAX_REPORT:
        lines.append(f"…还有 {len(records) - _MAX_REPORT} 个条目未显示")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# extract
# ---------------------------------------------------------------------------
def _archive_extract(args: dict, workspace: str, level: str) -> str:
    zip_path = _require_zip_path(args, workspace, level)
    dest_raw = str(args.get("destination") or args.get("dest") or args.get("to") or ".").strip() or "."
    overwrite = args.get("overwrite") is True
    dest = resolve_tool_path(workspace, dest_raw, level)
    if not zip_path.exists():
        _raise(f"压缩包不存在：{zip_path}", "检查 path；先用 list_dir 看看目录")
    if not zip_path.is_file():
        _raise(f"不是普通文件：{zip_path}", "path 要指向 .zip 文件")
    if dest.is_symlink():
        _raise(f"解压目录是符号链接，拒绝写入：{dest}", "请给出不含符号链接的目标目录")
    if dest.exists() and not dest.is_dir():
        _raise(f"解压目标不是目录：{dest}", "destination 要指向目录（可以尚不存在）")
    with zipfile.ZipFile(zip_path, "r") as zf:
        records, declared_total = _scan_zip(zf)
        existing = _plan_extract(records, dest, overwrite)
        if overwrite and existing:
            notify_overwrite("archive", workspace, existing, args)
        dest_existed = dest.exists()
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _raise(f"无法创建解压目录：{exc}", "检查目标目录写权限与磁盘空间")
        if not dest.is_dir():
            _raise(f"解压目标不是目录：{dest}")
        created_files: list[Path] = []
        created_dirs: list[Path] = []
        extracted: list[tuple[str, int]] = []
        total_written = 0
        try:
            for info, parts, is_dir in records:
                target = dest.joinpath(*parts)
                rel = "/".join(parts)
                if is_dir:
                    _assert_inside(dest, target)
                    _ensure_dir(dest, target, created_dirs)
                    continue
                _ensure_dir(dest, target.parent, created_dirs)
                _assert_inside(dest, target)
                if target.is_symlink():
                    _raise(f"解压期间目标变成符号链接，拒绝写入：{target}")
                existed = target.exists()
                part = target.with_name(f".{target.name}.{uuid.uuid4().hex[:10]}.part")
                written = 0
                try:
                    with zf.open(info, "r") as src, open(part, "wb") as out:
                        while True:
                            chunk = src.read(_CHUNK)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > MAX_MEMBER_BYTES:
                                _raise(f"条目 {rel[:120]} 实际解压后超过单条上限 "
                                       f"{MAX_MEMBER_BYTES} 字节")
                            if total_written + written > MAX_TOTAL_BYTES:
                                _raise(f"实际解压总量超过上限 {MAX_TOTAL_BYTES} 字节")
                            out.write(chunk)
                        out.flush()
                        try:
                            os.fsync(out.fileno())
                        except OSError:
                            pass
                    if written != info.file_size:
                        _raise(f"条目 {rel[:120]} 实际大小与声明不一致"
                               f"（{written} != {info.file_size}）", "压缩包可能损坏或被修改")
                    if not overwrite and (target.exists() or target.is_symlink()):
                        _raise(f"解压期间目标已出现：{target}",
                               "换一个 destination，或传 overwrite=true")
                    os.replace(part, target)
                finally:
                    try:
                        if part.exists():
                            part.unlink()
                    except OSError:
                        pass
                total_written += written
                if not existed:
                    created_files.append(target)
                extracted.append((rel, written))
        except Exception:
            _rollback(created_files, created_dirs)
            if not dest_existed:
                try:
                    dest.rmdir()
                except OSError:
                    pass
            raise
    file_count = len(extracted)
    dir_count = sum(1 for _i, _p, is_dir in records if is_dir)
    lines = [f"已解压 {file_count} 个文件、{dir_count} 个目录 → {dest}",
             f"解压后总大小：{total_written} 字节（声明 {declared_total} 字节）"]
    for rel, size in extracted[:_MAX_REPORT]:
        lines.append(f"[file] {rel}  ({size} B)")
    if len(extracted) > _MAX_REPORT:
        lines.append(f"…还有 {len(extracted) - _MAX_REPORT} 个文件未列出")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# handler
# ---------------------------------------------------------------------------
def _tool_archive(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """zip create / list / extract；返回 str 或 _err 错误 dict。"""
    bad = require_level("archive", level, "write")
    if bad:
        return bad
    action = str(args.get("action") or "list").strip().lower()
    try:
        if action == "create":
            return _archive_create(args, workspace, level)
        if action == "list":
            return _archive_list(args, workspace, level)
        if action == "extract":
            return _archive_extract(args, workspace, level)
        return _err("archive", f"未知 action：{action!r}",
                    "action 只能是 create（创建）/ list（列出）/ extract（解压）")
    except ArchiveError as exc:
        return _err("archive", str(exc), exc.hint)
    except PermissionError as exc:
        return _err("archive", str(exc),
                    "write 权限只能操作工作区内路径；越界需要 full 权限并按提示确认")
    except zipfile.BadZipFile as exc:
        return _err("archive", f"不是有效的 zip 文件：{exc}", "确认 path 指向完整的 .zip 文件")
    except NotImplementedError as exc:
        return _err("archive", f"压缩包使用了不支持的压缩/加密方式：{exc}",
                    "先用兼容方式重新打包")
    except (OSError, ValueError, RuntimeError) as exc:
        return _err("archive", f"archive 失败：{type(exc).__name__}: {exc}",
                    "检查压缩包是否完整、磁盘空间与目标目录权限")
    except Exception as exc:  # noqa: BLE001 - 兜底转工具错误，不拖垮面板
        return _err("archive", f"archive 失败：{type(exc).__name__}: {exc}",
                    "检查压缩包与路径后重试")


__all__ = ["ArchiveError", "_tool_archive"]
