"""文件系统工具与路径护栏（供聊天页 /api/fs* 使用，从 app.py 抽出）。"""
from __future__ import annotations

import base64
import os
import re
import shutil
import stat
import urllib.parse
from pathlib import Path

from config import parse_conf, cfg_get, resolve_path
from core.panelpaths import IS_WIN, FS_LIMIT
from core.panelsess import load_index, tools_state
from core.paths import inside


ATTACH_MAX = 12 * 1024 * 1024   # 12 MB
CAPTURE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp"}


def fs_attach(path_value: str) -> dict:
    """把磁盘上的图片读成 data URL。

    浏览器出于安全不允许 JS 读 file://，而独立窗口里常直接粘贴一个本地路径，
    所以由面板代读（只允许图片，且限制在家目录/工作区内）。
    """
    raw = str(path_value or "").strip()
    if raw.startswith("file://"):
        raw = raw[len("file://"):]
        # file:///C:/x 去掉前缀后是 /C:/x —— Windows 上这不是绝对路径，得把开头的 / 去掉
        if re.match(r"^/[A-Za-z]:[\\/]", raw):
            raw = raw[1:]
    raw = urllib.parse.unquote(raw)
    try:
        p = Path(raw).expanduser()
    except RuntimeError:
        raise ValueError(f"无法展开用户目录：{raw}") from None
    if not p.is_absolute():
        raise ValueError("必须是绝对路径")
    # 权限判定必须在 is_file()/stat() 之前（审计 2026-12-19）：否则对任意越界路径
    # 反复调用就能从“不存在/不是文件/太大/格式不对”的差异推断存在性和大小。
    allowed = [Path.home().resolve()]
    try:
        ws = tools_state().get("workspace")
        if ws:
            allowed.append(Path(ws).resolve())
    except Exception:  # noqa: BLE001
        pass
    rp = p.resolve()
    if not any(inside(a, rp) for a in allowed):
        raise PermissionError(f"只允许读取家目录或工作区内的图片: {rp}")
    if not rp.is_file():
        raise FileNotFoundError(f"文件不存在: {rp}")
    if rp.stat().st_size > ATTACH_MAX:
        raise ValueError(f"图片太大（上限 {ATTACH_MAX // (1024 * 1024)} MB）")
    mime = CAPTURE_MIME.get(rp.suffix.lower(), "")
    if not mime:
        raise ValueError("不是支持的图片格式（png/jpg/webp/gif/bmp）")
    data = base64.b64encode(rp.read_bytes()).decode("ascii")
    return {"name": rp.name, "mime": mime, "size": rp.stat().st_size,
            "url": f"data:{mime};base64,{data}"}


_WIN_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _json_safe_text(text) -> str:
    """把 surrogateescape 出来的孤立代理项转成可 UTF-8 编码的文本。

    Linux 上文件名可能是非 UTF-8 字节，os.scandir 会用 surrogateescape 解码；
    直接 json.dumps(ensure_ascii=False).encode("utf-8") 会 UnicodeEncodeError，
    表现为 /api/fs 之类的接口 400/500。这里用反斜杠转义保留原始码位。
    """
    text = str(text)
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "backslashreplace").decode("utf-8", "replace")


def _sanitize_json(payload, depth: int = 0):
    """递归替换孤立代理项的兜底（只在正常编码失败时走）。"""
    if depth > 25:
        return _json_safe_text(payload) if isinstance(payload, str) else None
    if isinstance(payload, str):
        return _json_safe_text(payload)
    if isinstance(payload, dict):
        return {(_json_safe_text(k) if isinstance(k, str) else k): _sanitize_json(v, depth + 1)
                for k, v in payload.items()}
    if isinstance(payload, (list, tuple)):
        return [_sanitize_json(v, depth + 1) for v in payload]
    return payload


def fs_list(path_value: str) -> dict:
    """只读列目录：工作区选路径、把目录清单塞进上下文都走这里。"""
    if not path_value:
        roots = []
        if IS_WIN:
            try:
                roots = [d + "\\" for d in os.listdrives()]
            except AttributeError:
                roots = [f"{c}:\\" for c in "CDEFGH" if os.path.exists(f"{c}:\\")]
        else:
            roots = ["/"]
            try:
                for line in Path("/proc/mounts").read_text().splitlines():
                    parts = line.split()
                    if len(parts) < 3:
                        continue
                    mp = parts[1]
                    if parts[2] in ("ext4", "btrfs", "xfs", "ntfs3", "vfat", "zfs", "fuseblk") \
                       and mp not in roots and not mp.startswith(("/proc", "/sys", "/dev", "/run")):
                        roots.append(mp)
            except Exception:
                pass
            home = str(Path.home())
            if home not in roots:
                roots.append(home)
        return {"path": "", "parent": "", "roots": roots, "entries": []}

    raw = str(path_value or "").strip()
    try:
        p = Path(raw).expanduser() if raw else Path.home()
    except RuntimeError:
        raise ValueError(f"无法展开用户目录：{raw}") from None
    fell_back = False
    note = ""
    # Linux 上残留的 Windows 盘符路径（D:\...）：Path 会当成相对路径，
    # 以前这里直接 400，和「回落 home」的注释不一致。按注释回落并给出提示。
    winish = (not IS_WIN) and bool(_WIN_ABS_PATH_RE.match(raw))
    if winish:
        fell_back = True
        note = f"配置里是 Windows 路径（{raw}），当前系统不是 Windows，已回落到家目录"
        p = Path.home()
    elif not p.is_absolute():
        raise ValueError("必须是绝对路径")
    elif not p.exists() or not p.is_dir():
        # 常见情况：配置里还留着已被删除的路径；回到 home 让自己点进去选
        fell_back = True
        p = Path.home()

    entries = []
    try:
        with os.scandir(p) as it:
            for i, e in enumerate(it):
                if i >= FS_LIMIT:
                    break
                try:
                    is_dir = e.is_dir()
                except OSError:
                    is_dir = False
                try:
                    size = 0 if is_dir else e.stat().st_size
                except OSError:
                    size = 0
                entries.append({"name": _json_safe_text(e.name), "dir": is_dir, "size": size})
    except PermissionError as exc:
        raise PermissionError(f"没有权限读取: {p}") from exc

    entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    parent = _json_safe_text(str(p.parent)) if p.parent != p else ""
    result = {
        "path": _json_safe_text(str(p)),
        "parent": parent,
        "roots": [],
        "entries": entries,
        # 请求的路径不可用时回落到 home，前端可以据此提示操作者
        "fell_back": fell_back,
        "requested": _json_safe_text(raw),
    }
    if note:
        result["note"] = note
    return result


# 系统目录（禁止当工作区/新建目录）。Linux 只挡真正系统级的位置，
# /home、/mnt、/media、/opt 这些放数据的地方不挡。
_WIN_SYSTEM_ENV_NAMES = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
_WIN_SYSTEM_DIR_NAMES = ("Windows", "Program Files", "Program Files (x86)", "ProgramData")
_POSIX_SYSTEM_DIRS = ("/etc", "/usr", "/bin", "/sbin", "/boot", "/dev", "/proc", "/sys",
                      "/lib", "/lib64", "/run")


def _protected_path_reason(target: Path, home: Path | None = None) -> str:
    """返回 target 不允许当工作区/新建目录的原因；允许时返回空串。

    安全边界只挡明显危险的系统位置：
    * 文件系统根 / 盘符根；
    * 系统目录（Windows 的 Windows/Program Files/ProgramData，Linux 的 /etc /usr ...）；
    * 家目录本身及其上级目录。
    普通目录、家目录下的子目录都放行，
    D:\\llama-workspaces、/home/me/llama-workspaces 这类 UI 选根不受影响。
    """
    try:
        p = Path(target).expanduser()
    except RuntimeError:
        return f"无法展开用户目录：{target}"
    if not p.is_absolute():
        return f"需要绝对路径：{target}"
    try:
        p = p.resolve()
    except OSError:
        p = Path(os.path.abspath(str(p)))
    if p.parent == p:
        return f"不能使用文件系统根目录/盘符根：{p}"
    try:
        home_path = (Path(home) if home is not None else Path.home()).expanduser()
        home_path = home_path.resolve()
    except (RuntimeError, OSError):
        home_path = None
    if home_path is not None and (p == home_path or inside(p, home_path, resolve=False)):
        return f"不能使用用户家目录或其上级目录：{p}"
    bases: list[Path] = []
    if IS_WIN:
        for name in _WIN_SYSTEM_ENV_NAMES:
            raw = os.environ.get(name)
            if raw:
                bases.append(Path(raw))
        drives = {p.drive}
        system_drive = os.environ.get("SystemDrive", "")
        if system_drive:
            drives.add(system_drive)
        for drive in drives:
            if not drive:
                continue
            for name in _WIN_SYSTEM_DIR_NAMES:
                bases.append(Path(drive + os.sep) / name)
    else:
        bases = [Path(x) for x in _POSIX_SYSTEM_DIRS]
    for base in bases:
        if p == base or inside(base, p, resolve=False):
            return f"不能在系统目录下创建/使用目录：{p}（受保护目录 {base}）"
    return ""


def fs_mkdir(path_value: str) -> dict:
    """在选的位置建目录（UI 的「新建总工作区 / 工作区子目录」）。

    只允许普通目录；文件系统根、系统目录、家目录本身及其上级一律拒绝。
    """
    raw = str(path_value or "").strip()
    if not raw:
        raise ValueError("缺少路径")
    try:
        p = Path(raw).expanduser()
    except RuntimeError:
        raise ValueError(f"无法展开用户目录：{raw}") from None
    if not p.is_absolute():
        raise ValueError("需要绝对路径")
    reason = _protected_path_reason(p)
    if reason:
        raise ValueError(reason)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"创建目录失败：{p}（{exc}）") from exc
    return {"ok": True, "path": str(p.resolve())}


def _is_dir_link(path: Path) -> bool:
    """源目录是否是符号链接 / junction / 其它 Windows reparse point。"""
    try:
        if os.path.islink(path):
            return True
    except OSError:
        pass
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            pass
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    # Windows junction 的 os.path.islink() 可能是 False，但文件属性是 reparse point
    if IS_WIN and (getattr(st, "st_file_attributes", 0) & 0x400):
        return True
    return False


def move_roots() -> list[Path]:
    """允许 fs_move 的工作区根：sessions 里的总工作区/工作区目录 + conf 的 tools.workspace。"""
    roots: list[Path] = []
    data = load_index()
    if isinstance(data, dict):
        root = str((data.get("settings") or {}).get("rootWorkspace") or "").strip()
        if root:
            try:
                roots.append(Path(root).expanduser().resolve())
            except (RuntimeError, OSError):
                pass
        for item in data.get("workspaces") or []:
            folder = str((item or {}).get("folder") or "").strip()
            if folder:
                try:
                    roots.append(Path(folder).expanduser().resolve())
                except (RuntimeError, OSError):
                    pass
    try:
        values = parse_conf()
        workspace = cfg_get(values, "tools", "workspace", "")
        if workspace:
            roots.append(resolve_path(workspace).resolve())
    except Exception:  # noqa: BLE001
        pass
    return list(dict.fromkeys(roots))


def fs_move(src_value: str, dst_value: str) -> dict:
    src_raw = str(src_value or "").strip()
    dst_raw = str(dst_value or "").strip()
    if not src_raw or not dst_raw:
        raise ValueError("源和目标都必须是绝对路径")
    try:
        src = Path(src_raw).expanduser()
        dst = Path(dst_raw).expanduser()
    except RuntimeError:
        raise ValueError("路径里的 ~用户 无法解析") from None
    if not src.is_absolute() or not dst.is_absolute():
        raise ValueError("源和目标都必须是绝对路径")
    # 符号链接/junction 的 is_dir() 会跟着真实目录走，直接 move 会搬走真实目标、
    # 在原处留下悬空链接。必须在 resolve 之前拒绝。
    if _is_dir_link(src):
        raise ValueError("源目录是符号链接 / junction，拒绝移动："
                         "搬走真实目标会留下悬空链接，请直接移动真实目录")
    if not src.is_dir():
        raise ValueError(f"源目录不存在：{src}")
    if os.path.lexists(dst):
        raise ValueError(f"目标已存在：{dst}")
    rs, rd = src.resolve(), dst.resolve()
    if rs == rd or rs in rd.parents:
        raise ValueError("不能把目录移动到它自己或它的子目录里")
    roots = move_roots()
    if not roots:
        raise ValueError("没有可用工作区，拒绝移动")
    if not any(rs == root or inside(root, rs) for root in roots):
        raise ValueError("源目录不在工作区内，拒绝移动")
    if not any(inside(root, rd) for root in roots):
        raise ValueError("目标目录不在工作区内，拒绝移动")
    rd.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(rs), str(rd))
    return {"ok": True, "from": str(rs), "to": str(rd)}
