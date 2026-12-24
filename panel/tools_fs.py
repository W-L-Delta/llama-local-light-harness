"""工作区文件类工具：列举 / 读取 / 搜索 / 写入 / 补丁 / 编辑 / 删除 / 移动 / 看图。

路径解析统一经 core.paths（resolve_path / inside）：普通文件工具按档位允许 full 越界，
delete_file / move_file 连 full 也只允许工作区内。handler 返回 str（成功输出，由
tools.run() 统一裁剪）或 dict（_err 错误）；成功/失败的字段文案保持拆分前逐字不变。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from core import grep_scan
from core.panelhwinfo import decode_bytes
from core.paths import inside, resolve_path
from core.sandbox.contract import SANDBOX_TMP_PREFIX
from tools_catalog import (
    CREATE_NO_WINDOW,
    LEVELS,
    MAX_GREP_HITS,
    MAX_READ_BYTES,
    level_of,
)

from tools_common import _err

# grep 的正则在宿主进程里跑在独立子进程中；超过这个秒数就 kill，防止灾难性回溯
# 持 GIL 把整个面板卡死。子进程脚本与环境标记见 core/grep_scan.py。
GREP_TIMEOUT = 5
_GREP_SCAN = Path(__file__).resolve().parent / "core" / "grep_scan.py"
_WORKER_PATH = Path(__file__).resolve().parent / "core" / "sandbox" / "worker.py"


def _resolve(workspace: str, rel: str, level: str) -> Path:
    return resolve_path(workspace, rel, allow_outside=level_of(level) >= LEVELS["full"])


def _resolve_inside(workspace: str, rel: str) -> Path:
    """永远只允许工作区内：move_file / delete_file 连 full 也不越界。"""
    return resolve_path(workspace, rel, allow_outside=False)


def _is_sandbox_tmp(path: Path, root: Path) -> bool:
    """路径是否落在沙箱内部临时目录里（任意层级）；这类目录不属于工作区。"""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return False
    return any(part.startswith(SANDBOX_TMP_PREFIX) for part in parts)


def _tool_list_dir(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or ".", level)
    if not target.is_dir():
        return _err("list_dir", f"不是目录：{target}", "先用 list_dir 看上一级，或去掉路径里最后的文件名再试")
    entries = sorted((e for e in target.iterdir() if not e.name.startswith(SANDBOX_TMP_PREFIX)),
                     key=lambda x: (x.is_file(), x.name.lower()))
    lines = []
    for entry in entries[:400]:
        # 坏软链/无权限条目会让 stat() 抛 OSError：跳过它，不要让整次列举失败
        try:
            if entry.is_dir():
                lines.append(f"[dir]  {entry.name}/")
            else:
                lines.append(f"[file] {entry.name}  ({entry.stat().st_size} B)")
        except OSError:
            lines.append(f"[file] {entry.name}  (?)")
    if len(entries) > 400:
        lines.insert(0, f"共 {len(entries)} 项（只显示前 400）")
    return "\n".join(lines) or "（空目录）"


def _tool_read_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if not target.is_file():
        return _err("read_file", f"文件不存在：{target}", "先用 glob 找文件名，或 list_dir 看看目录里有什么")
    if target.stat().st_size > MAX_READ_BYTES:
        return _err("read_file", f"文件太大（{target.stat().st_size} B），请用 grep 或分段读",
                    "用 grep 定位行号，再用 read_file 的 offset/limit 分段读")
    # 文件内容同样可能是中文 Windows 的 GBK/ANSI：统一 decode_bytes，
    # 避免读出来的汉字全变 U+FFFD（edit 仍然严格拒绝非 UTF-8，不会把文件写坏）。
    text = decode_bytes(target.read_bytes())
    offset = max(1, int(args.get("offset") or 1))
    limit = max(1, int(args.get("limit") or 400))
    rows = text.splitlines()
    chunk = rows[offset - 1: offset - 1 + limit]
    head = f"{target.name}（第 {offset}-{offset + len(chunk) - 1} 行，共 {len(rows)} 行）\n"
    tail_at = offset - 1 + len(chunk)
    if tail_at < len(rows):
        head += f"（还有 {len(rows) - tail_at} 行：用 offset={tail_at + 1} 继续）\n"
    return head + "\n".join(f"{offset + i:>5}| {ln}" for i, ln in enumerate(chunk))


def _tool_glob(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    root = _resolve(workspace, args.get("path") or ".", level)
    pattern = args.get("pattern") or "*"
    hits = sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob(pattern)
                  if p.is_file() and not _is_sandbox_tmp(p, root))
    if not hits:
        return "（没有匹配）"
    if len(hits) <= 400:
        return f"共 {len(hits)} 个文件\n" + "\n".join(hits)
    return f"共 {len(hits)} 个文件（只显示前 400）\n" + "\n".join(hits[:400])


def _in_sandbox_worker() -> bool:
    """当前进程是否是沙箱 worker（是则 grep 进程内扫描，不再递归起子进程）。

    Linux worker 由 adapter 显式设置 TLH_SANDBOX_PLUGIN；Windows adapter 的
    _worker_env 没有这个变量，所以再按 __main__ 的脚本路径认 core/sandbox/worker.py。
    """
    if os.environ.get("TLH_SANDBOX_PLUGIN"):
        return True
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    if not main_file:
        return False
    try:
        return Path(main_file).resolve() == _WORKER_PATH
    except (OSError, RuntimeError):
        return False


def _grep_request(root: Path, pattern, include) -> bytes:
    """把扫描参数序列化给 grep_scan 子进程（ASCII JSON，孤立代理字符也能安全传）。"""
    return json.dumps({
        "root": str(root),
        "pattern": pattern,
        "include": include,
        "max_read_bytes": MAX_READ_BYTES,
        "max_hits": MAX_GREP_HITS,
        "max_files": grep_scan.MAX_FILES,
        "sandbox_prefix": SANDBOX_TMP_PREFIX,
    }, ensure_ascii=True).encode("utf-8")


def _grep_in_subprocess(root: Path, pattern, include):
    """宿主进程里用独立子进程扫描并设硬超时；成功返回 {"ok": True, ...}，失败返回 _err。"""
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(_GREP_SCAN)],
            input=_grep_request(root, pattern, include),
            capture_output=True, timeout=GREP_TIMEOUT, creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        # subprocess.run 超时会 kill 子进程并等它退出；正则回溯卡在子进程里，面板线程不受影响。
        return _err("grep", f"正则匹配超时（可能是灾难性回溯），已中止：{GREP_TIMEOUT} 秒内没跑完",
                    "简化 pattern：避免嵌套量词（如 (a+)+），先用普通关键字或更短的模式")
    except OSError as exc:
        return _err("grep", f"grep 子进程启动失败：{type(exc).__name__}: {exc}",
                    "重试一次；仍失败请重启面板，或先用 read_file 查看文件")
    stderr = (done.stderr or b"").decode("utf-8", "replace").strip()
    if done.returncode != 0:
        return _err("grep", f"grep 子进程异常退出（exit={done.returncode}）："
                            f"{stderr[-300:] or '（无错误输出）'}",
                    "重试一次；仍失败请缩小 path/include，或先用 read_file 查看文件")
    try:
        payload = json.loads((done.stdout or b"").decode("utf-8", "replace"))
    except ValueError:
        return _err("grep", "grep 子进程返回了无法解析的结果", "重试一次；仍失败请重启面板")
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        detail = payload.get("error") if isinstance(payload, dict) else ""
        return _err("grep", f"grep 扫描失败：{detail or '未知错误'}",
                    "先搜普通关键字；括号、点、加号这类字符记得转义")
    hits, scanned, full = payload.get("hits"), payload.get("scanned"), payload.get("full")
    if (not isinstance(hits, list) or not all(isinstance(h, str) for h in hits)
            or not isinstance(scanned, int) or not isinstance(full, bool)):
        return _err("grep", "grep 子进程返回的结果格式不对", "重试一次；仍失败请重启面板")
    return {"ok": True, "hits": hits, "scanned": scanned, "full": full}


def _tool_grep(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    root = _resolve(workspace, args.get("path") or ".", level)
    pattern = args.get("pattern") or ""
    include = args.get("include") or "*"
    try:
        re.compile(pattern)
    except re.error as exc:
        return _err("grep", f"正则写错了：{exc}", "先搜普通关键字；括号、点、加号这类字符记得转义")
    if _in_sandbox_worker():
        # 沙箱 worker 本身已有 120 秒硬超时；在 worker 内直接扫，不再递归 spawn 子进程。
        result = {"ok": True, **grep_scan.scan(
            root, pattern, include=include, max_read_bytes=MAX_READ_BYTES,
            max_hits=MAX_GREP_HITS, max_files=grep_scan.MAX_FILES,
            sandbox_prefix=SANDBOX_TMP_PREFIX)}
    else:
        result = _grep_in_subprocess(root, pattern, include)
    if result.get("ok") is not True:
        return result
    hits, scanned, full = result["hits"], result["scanned"], result["full"]
    if not hits:
        return f"（没有命中；扫描了 {scanned} 个文件）"
    extra = "（已达上限，缩小 pattern 或 include 再看）" if full else ""
    return f"命中 {len(hits)} 处，扫描 {scanned} 个文件{extra}\n" + "\n".join(hits)


def _tool_write_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if target.is_dir():
        return _err("write_file", f"这是一个目录，需要给出带文件名的路径：{target}",
                    "整篇覆盖用 write_file，追加用 append=true")
    target.parent.mkdir(parents=True, exist_ok=True)
    content = args.get("content") or ""
    append = bool(args.get("append"))
    if append:
        last = b""
        if target.exists() and target.stat().st_size > 0:
            with target.open("rb") as fh:
                fh.seek(-1, 2)
                last = fh.read(1)
        with target.open("a", encoding="utf-8") as fh:
            # 一律按原始字节判断是否以换行结尾：只读最后 1 字节再 decode("utf-8")
            # 时，中文/emoji 等多字节字符的末字节会被 ignore 成空串，导致漏补换行
            # （原文件末尾是「。」时，追加内容就粘在最后一行末尾）。
            if last and last not in (b"\n", b"\r") and not content.startswith("\n"):
                fh.write("\n")
            fh.write(content)
        data = content.encode("utf-8")
        return f"已追加 {target}（{len(content.splitlines())} 行，{len(data)} 字节）"
    target.write_text(content, encoding="utf-8")
    data = content.encode("utf-8")
    return f"已写入 {target}（{len(content.splitlines())} 行，{len(data)} 字节）"


def _tool_apply_patch(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    from core.patch import PatchError, apply_unified, is_create_patch
    target = _resolve(workspace, args.get("path") or "", level)
    creating = not target.is_file()
    if creating and not is_create_patch(args.get("patch") or ""):
        return _err("apply_patch", f"文件不存在：{target}",
                    "新建空文件用 write_file；apply_patch 只在纯新增补丁（@@ -0,0 且只有 + 行）时建文件")
    if not creating and target.stat().st_size > MAX_READ_BYTES:
        return _err("apply_patch", "文件太大，apply_patch 只适合改文本", "用 write_file 或分段 edit_file")
    raw = target.read_bytes() if not creating else b""
    bom = (not creating) and raw.startswith(b"\xef\xbb\xbf")
    try:
        old = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _err("apply_patch", "文件不是 UTF-8，apply_patch 不转码以免写坏",
                    "这类文件请先转成 UTF-8，或用 run_command 处理")
    try:
        new = apply_unified(old, args.get("patch") or "")
    except PatchError as exc:
        return _err("apply_patch", f"补丁未应用：{exc}",
                    "检查 hunk 行号与上下文是否与当前文件一致（不要凭记忆写行号）")
    if new == old:
        return f"补丁未改变文件：{target}"
    # 按字节写：write_text 会把 \n 翻成 \r\n，而补丁结果可能已是 CRLF，
    # 翻译一次就会变成 \r\r\n（真实踩过，表现为每行后面多一个空行）。
    data = new.encode("utf-8")
    if creating and data and not data.endswith(b"\n"):
        data += b"\n"
    if bom:
        data = b"\xef\xbb\xbf" + data
    target.write_bytes(data)
    return f"已应用补丁：{target}（{len(new.splitlines())} 行）"


def _tool_edit_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if not target.is_file():
        return _err("edit_file", f"文件不存在：{target}", "先用 glob 找文件名，或 list_dir 看看目录")
    old = args.get("old") or ""
    new = args.get("new") or ""
    # DATA-01：按字节编辑，绝不用 UTF-8 + errors="replace" 把整份文件重编码。
    # 只接受 UTF-8（可带 BOM）；非 UTF-8（GBK/ANSI 等）直接拒绝且原文件不动，
    # 否则汉字会全变成 EF BF BD、CRLF 也会被统一成 LF。替换只动目标那一处，
    # 其余字节（BOM、CRLF、正文）原样保留：BOM 在 UTF-8 里就是 U+FEFF，
    # 不剥掉它 —— read 工具会把 BOM 显示在首行，模型复制原文时能自然匹配，
    # 而 write 回编码时它仍是同一个 BOM，不会丢也不会多。
    raw = target.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return _err(
            "edit_file",
            f"文件不是 UTF-8 编码（第 {exc.start} 字节：{exc.reason}），"
            "edit_file 已拒绝修改：整份按 UTF-8 重写会把内容变成乱码",
            "先让操作者把文件转成 UTF-8（如 iconv / 编辑器另存为 UTF-8），"
            "确认编码后再改；不要用 write_file 整篇覆盖非 UTF-8 文件",
        )
    # read 工具会把 CRLF 显示成 LF；模型复制的 old 通常是 LF。匹配时统一成 LF，
    # 写回时再恢复 CRLF——既让多行 old 能命中，又不把文件行尾改成 LF。
    crlf = "\r\n" in text
    match_text = text.replace("\r\n", "\n") if crlf else text
    match_old = old.replace("\r\n", "\n")
    match_new = new.replace("\r\n", "\n")
    hits = match_text.count(match_old) if match_old else 0
    if not match_old or hits != 1:
        return _err("edit_file", f"原文本需要唯一匹配，实际命中 {hits} 次",
                    "先用 read_file 读出精确原文（含缩进和标点）；命中多次就多带几行上下文")
    out_text = match_text.replace(match_old, match_new, 1)
    if crlf:
        out_text = out_text.replace("\n", "\r\n")
    target.write_bytes(out_text.encode("utf-8"))
    return f"已修改 {target}"


def _tool_delete_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve_inside(workspace, args.get("path") or "")
    if target.resolve() == Path(workspace).resolve():
        return _err("delete_file", "不能删除工作区根目录", "请给出工作区内要删除的文件或空目录")
    if target.is_dir():
        try:
            next(target.iterdir())
        except StopIteration:
            pass
        else:
            return _err("delete_file", f"目录不是空的，拒绝递归删除：{target}",
                        "先逐个删除里面的文件，或请操作者手动处理")
        target.rmdir()
        return f"已删除空目录 {target}"
    if not target.is_file():
        return _err("delete_file", f"文件不存在：{target}", "先用 list_dir 看看目录里有什么")
    target.unlink()
    return f"已删除 {target}"


def _tool_move_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    src = _resolve_inside(workspace, args.get("path") or "")
    dst = _resolve_inside(workspace, args.get("destination") or "")
    if not src.exists():
        return _err("move_file", f"源路径不存在：{src}", "先用 list_dir 看看目录里有什么")
    if src.resolve() == Path(workspace).resolve():
        return _err("move_file", "不能移动工作区根目录", "请给出工作区内的源文件或子目录")
    if dst.exists():
        return _err("move_file", f"目标已存在：{dst}", "换一个不存在的目标路径，move_file 不覆盖已有内容")
    try:
        if src.is_dir() and dst.resolve().is_relative_to(src.resolve()):
            return _err("move_file", "不能把目录移动到它自己的子目录里", "换一个目标路径")
    except ValueError:
        pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return f"已移动 {src} → {dst}"


def _tool_view_image(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    raw = str(args.get("path") or "").strip()
    if not raw:
        return _err("view_image", "缺少 path", "给出工作区内的图片路径，例如 screenshots/plot.png")
    target = _resolve(workspace, raw, level)
    if not target.is_file():
        return _err("view_image", f"文件不存在：{target}", "先用 list_dir / glob 找图片路径")
    try:
        from agent import attachments

        if target.stat().st_size > attachments.MAX_BYTES:
            return _err("view_image", f"图片太大（上限 {attachments.MAX_BYTES // (1 << 20)} MB）",
                        "先用外部工具压缩/缩小图片，再调用 view_image")
        attachments.cleanup()   # 过期附件回收不只依赖浏览器上传路径；view_image 也可能单独使用
        stored = attachments.save_bytes(target.name, target.read_bytes())
    except Exception as exc:  # noqa: BLE001 - AttachmentError / 读盘失败统一回工具错误
        return _err("view_image", str(exc), "只支持真实 PNG / JPEG / GIF / WebP 图片")
    return {"ok": True, "tool": "view_image", "images": [stored.id],
            "output": (f"已读取图片 {stored.name}（{stored.mime}，{stored.bytes} 字节，"
                       f"{target}）。图片会作为本轮工具结果的视觉输入交给当前模型；"
                       "请直接根据看到的图像内容回答后续问题。")}
