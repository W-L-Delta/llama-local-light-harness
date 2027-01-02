# -*- coding: utf-8 -*-
"""只读开发辅助工具：环境探测 / diff 预览 / 代码库词法搜索。

- env_info：固定白名单工具链探测（shutil.which + ``<tool> --version``），并追加浏览器、
  Office/PDF 可选依赖、截图/剪贴板后端与各工具就绪状态（见 core.tool_deps）；60 秒内存
  缓存；单个工具缺失/超时/失败只影响自己那一行，不让整次调用失败。
- diff_view：path+patch 时用 core.patch.apply_unified 在内存应用（不写盘），再输出
  unified diff；path+other（或 a/b）直接比较两个文件；文件缺失且是纯新增补丁时可按
  空旧文本预览新建结果。
- search_codebase：grep 的词法增强版，不建索引、不用 embedding、不联网。普通模式按
  空白拆词要求同一行全部命中；支持正则、include、上下文、忽略目录、二进制跳过，
  按相关度（文件名/精确短语/命中次数/首个命中位置）稳定排序，输出有上限。

handler 返回 str（成功，tools.run 统一裁剪）或 _err(...) dict；路径统一经
tools_fs._resolve（read 只允许工作区内，full 才可越界）。
"""
from __future__ import annotations

import difflib
import fnmatch
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from core.patch import PatchError, apply_unified, is_create_patch
from core.paths import inside
from core.sandbox.contract import SANDBOX_TMP_PREFIX
from core import tool_deps
from tools_catalog import CREATE_NO_WINDOW, MAX_READ_BYTES
from tools_common import _err
from tools_fs import _resolve

__all__ = ["_tool_env_info", "_tool_diff_view", "_tool_search_codebase"]


# ---------------------------------------------------------------------------
# 公共小工具：宽松解析参数
# ---------------------------------------------------------------------------

def _int_arg(value, default: int, lo: int, hi: int) -> int:
    """宽松解析整数参数并夹到 [lo, hi]；非法值退回默认值。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(lo, min(hi, number))


def _bool_arg(value) -> bool:
    """宽松解析布尔参数：字符串 "false"/"0"/"no" 不当作 True。"""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


# ---------------------------------------------------------------------------
# env_info：固定白名单工具链探测
# ---------------------------------------------------------------------------
ENV_INFO_TTL = 60.0
ENV_PROBE_TIMEOUT = 3
# {workspace_key: (monotonic_ts, text)}；测试可直接 _CACHE.clear()。
_CACHE: dict[str, tuple[float, str]] = {}
ENV_PROBES = (
    ("python", ("python", "python3")),
    ("node", ("node",)),
    ("npm", ("npm",)),
    ("git", ("git",)),
    ("pwsh", ("pwsh",)),
    ("powershell", ("powershell", "powershell.exe")),
    ("uv", ("uv",)),
    ("pip", ("pip", "pip3")),
    ("docker", ("docker",)),
    ("cargo", ("cargo",)),
    ("go", ("go",)),
    ("make", ("make", "mingw32-make")),
)


def _text_of(data) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        # 与 core.panelhwinfo.decode_bytes 同口径：utf-8 → gbk → replace，
        # 中文 Windows 上 powershell/cargo 的报错是 GBK，直接 utf-8 replace 会变乱码。
        for encoding in ("utf-8", "gbk"):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", "replace")
    return str(data)


def _version_line(stdout, stderr) -> str:
    """取标准输出/错误里第一条非空行做版本摘要（不同工具的输出位置不一样）。"""
    for chunk in (_text_of(stdout), _text_of(stderr)):
        for line in chunk.splitlines():
            line = line.strip()
            if line:
                return line[:160]
    return ""


def _which_first(candidates: tuple[str, ...]) -> str | None:
    for name in candidates:
        try:
            found = shutil.which(name)
        except OSError:
            found = None
        if found:
            return found
    return None


def _probe_tool(label: str, candidates: tuple[str, ...]) -> dict:
    """探测单个工具：只跑 ``[exe, "--version"]``，任何异常都转成该工具的说明文本。"""
    exe = _which_first(candidates)
    if not exe:
        return {"label": label, "found": False, "path": "", "version": ""}
    try:
        done = subprocess.run(
            [exe, "--version"],
            timeout=ENV_PROBE_TIMEOUT,
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return {"label": label, "found": True, "path": exe,
                "version": f"（探测超时 {ENV_PROBE_TIMEOUT}s）"}
    except Exception as exc:  # noqa: BLE001 - 单个工具探测失败不能拖垮整次 env_info
        return {"label": label, "found": True, "path": exe,
                "version": f"（探测失败：{type(exc).__name__}: {exc}）"}
    rc = getattr(done, "returncode", 0)
    line = _version_line(getattr(done, "stdout", b""), getattr(done, "stderr", b""))
    if not line:
        line = f"（退出码 {rc}，没有版本输出）"
    elif rc not in (0, None):
        line = f"{line}（退出码 {rc}）"
    return {"label": label, "found": True, "path": exe, "version": line}


def _collect_env_info(workspace: str) -> str:
    ws = Path(workspace or ".").expanduser()
    lines = [
        f"OS: {platform.system()} {platform.release()}",
        f"架构: {platform.machine()}",
        f"Python: {platform.python_version()}（当前解释器：{sys.executable or '未知'}）",
        f"工作区: {ws}",
        "",
        "工具链（固定白名单，仅探测 `<tool> --version`，不走 shell）：",
    ]
    missing = []
    for label, candidates in ENV_PROBES:
        info = _probe_tool(label, candidates)
        if not info["found"]:
            missing.append(label)
            continue
        lines.append(f"- {label}: {info['version']}  [{info['path']}]")
    if missing:
        lines.append("未找到: " + ", ".join(missing))
    lines.append(f"（探测结果缓存 {int(ENV_INFO_TTL)} 秒）")
    lines.append(tool_deps.render_sections(tool_deps.collect_report()))
    return "\n".join(lines)


def _tool_env_info(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    key = str(Path(workspace or ".").expanduser())
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached and now - cached[0] < ENV_INFO_TTL:
        return cached[1]
    text = _collect_env_info(workspace)
    _CACHE[key] = (now, text)
    return text


# ---------------------------------------------------------------------------
# diff_view：只读 unified diff 预览（补丁只在内存应用，绝不写盘）
# ---------------------------------------------------------------------------
MAX_DIFF_LINES = 400
MAX_DIFF_CHARS = 11_000


def _read_utf8(path: Path) -> tuple[str | None, str | None]:
    """读取 UTF-8 文本；返回 (text, error)。必须存在、≤400KB、可 UTF-8 解码。"""
    if path.is_dir():
        return None, f"这是一个目录，不是文件：{path}"
    if not path.is_file():
        return None, f"文件不存在：{path}"
    try:
        size = path.stat().st_size
    except OSError as exc:
        return None, f"无法读取 {path}：{type(exc).__name__}: {exc}"
    if size > MAX_READ_BYTES:
        return None, f"文件太大（{size} B，上限 {MAX_READ_BYTES} B）：{path}"
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, f"无法读取 {path}：{type(exc).__name__}: {exc}"
    try:
        # utf-8-sig 与 apply_patch 读文件的解码口径一致（BOM 文件也能预览）。
        return raw.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        return None, f"文件不是合法 UTF-8 文本，无法预览 diff：{path}"


def _unified_diff(old: str, new: str, fromfile: str, tofile: str, context: int) -> str:
    return "\n".join(difflib.unified_diff(
        old.splitlines(), new.splitlines(),
        fromfile=fromfile, tofile=tofile, n=context, lineterm="",
    ))


def _cap_diff(text: str) -> str:
    """diff 输出上限：最多约 400 行 / 11000 字符，超出加说明。"""
    lines = text.splitlines()
    clipped = False
    if len(lines) > MAX_DIFF_LINES:
        lines = lines[:MAX_DIFF_LINES]
        clipped = True
    out = "\n".join(lines)
    if len(out) > MAX_DIFF_CHARS:
        out = out[:MAX_DIFF_CHARS]
        cut = out.rfind("\n")
        if cut > MAX_DIFF_CHARS // 2:
            out = out[:cut]
        clipped = True
    if clipped:
        out += (f"\n…（diff 过长，已截断：最多显示 {MAX_DIFF_LINES} 行 / "
                f"{MAX_DIFF_CHARS} 字符；可用 context 调小上下文再看）")
    return out


def _tool_diff_view(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    args = args or {}
    rel = args.get("path") or args.get("a") or ""
    other = args.get("other") or args.get("b") or ""
    context = _int_arg(args.get("context"), 3, 0, 10)
    read_hint = "确认文件存在、是 UTF-8 文本且不超过 400KB；路径相对工作区（或用 full 档位）"

    if "patch" in args and args.get("patch") is not None:
        if not rel:
            return _err("diff_view", "缺少 path：补丁预览需要 path + patch",
                        "例如 {\"path\": \"a.py\", \"patch\": \"@@ -1 +1 @@\\n-old\\n+new\"}")
        patch = str(args.get("patch") or "")
        target = _resolve(workspace, rel, level)
        if target.is_dir():
            return _err("diff_view", f"这是一个目录，不是文件：{target}",
                        "path 要指向具体文件；列目录请用 list_dir")
        creating = not target.is_file()
        if creating and not is_create_patch(patch):
            return _err("diff_view", f"文件不存在：{target}",
                        "文件不存在时仅支持纯新增补丁（@@ -0,0 且只有 + 行）做新建预览；"
                        "先确认路径，或改用 write_file / apply_patch")
        old = ""
        if not creating:
            old, read_err = _read_utf8(target)
            if read_err:
                return _err("diff_view", read_err, read_hint)
        try:
            new = apply_unified(old, patch)
        except PatchError as exc:
            return _err("diff_view", f"补丁无法应用：{exc}",
                        "补丁上下文必须和文件当前内容逐字匹配；先用 read_file 核对行号、空行和缩进，"
                        "再修改 patch 里的 @@ 头或上下文行")
        diff = _unified_diff(old, new, "/dev/null" if creating else f"a/{rel}",
                             f"b/{rel}", context)
        if not diff:
            return f"预览：{rel} 打补丁后内容没有变化（仅内存计算，未写盘）"
        if creating:
            head = f"预览（仅内存，未写盘）：{rel} 将按纯新增补丁新建\n"
        else:
            head = f"预览（仅内存应用，未写盘）：{rel} 打补丁后\n"
        return head + _cap_diff(diff)

    if rel and other:
        old, read_err = _read_utf8(_resolve(workspace, rel, level))
        if read_err:
            return _err("diff_view", read_err, read_hint)
        new, read_err = _read_utf8(_resolve(workspace, other, level))
        if read_err:
            return _err("diff_view", read_err, read_hint)
        diff = _unified_diff(old, new, rel, other, context)
        if not diff:
            return f"（没有差异：{rel} 与 {other} 内容相同）"
        return f"预览（只读，未写盘）：{rel} → {other}\n" + _cap_diff(diff)

    return _err("diff_view", "参数不足：需要 path + patch，或 path + other（也接受 a / b 别名）",
                "打补丁预览：{\"path\": \"a.py\", \"patch\": \"@@ -1 +1 @@\\n-old\\n+new\"}；"
                "比较两个文件：{\"path\": \"旧.py\", \"other\": \"新.py\"}")


# ---------------------------------------------------------------------------
# search_codebase：grep 之上的词法增强（不走 shell、不建索引、无网络）
# ---------------------------------------------------------------------------
SEARCH_IGNORED_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", ".mypy_cache", ".pytest_cache",
})
SEARCH_MAX_BYTES = 512 * 1024
SEARCH_MAX_FILES = 5000
SEARCH_LINE_LIMIT = 500
SEARCH_OUTPUT_LIMIT = 9000
SEARCH_BODY_BUDGET = SEARCH_OUTPUT_LIMIT - 700   # 给首行说明与尾部统计留余量


def _make_matcher(query: str, regex: bool, case_sensitive: bool):
    """返回 (行匹配函数, 用于文件名评分的词列表)；正则非法时抛 re.error。"""
    if regex:
        flags = 0 if case_sensitive else re.IGNORECASE
        compiled = re.compile(query, flags)

        def match_regex(line: str) -> bool:
            return compiled.search(line) is not None

        return match_regex, [query]

    terms = query.split()
    if case_sensitive:
        def match_exact(line: str) -> bool:
            return all(term in line for term in terms)
    else:
        lowered = [term.lower() for term in terms]

        def match_exact(line: str) -> bool:
            return all(term in line.lower() for term in lowered)
    return match_exact, terms


def _clip_search_line(line: str) -> str:
    if len(line) <= SEARCH_LINE_LIMIT:
        return line
    return line[:SEARCH_LINE_LIMIT] + "…"


def _include_match(rel: str, name: str, include: str) -> bool:
    """include 同时匹配 basename 和相对搜索根的路径（支持 ``src/*.py`` 这种写法）。"""
    return fnmatch.fnmatch(name, include) or fnmatch.fnmatch(rel, include)


def _inside_root(root: Path, path: Path) -> bool:
    try:
        return inside(root, path)
    except (OSError, RuntimeError, ValueError):
        return False


def _iter_candidate_files(root: Path) -> tuple[list[Path], bool]:
    """按稳定顺序列出候选文件（剪掉忽略目录与沙箱临时目录）；超过上限截断并标记。"""
    if root.is_file():
        return [root], False
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SEARCH_IGNORED_DIRS and not d.startswith(SANDBOX_TMP_PREFIX)
        )
        base = Path(dirpath)
        for name in sorted(filenames):
            if len(files) >= SEARCH_MAX_FILES:
                return files, True
            files.append(base / name)
    return files, False


def _read_search_text(path: Path) -> str | None:
    """读文本文件；太大、含 NUL（二进制）、非 UTF-8 或读失败都返回 None（跳过）。"""
    try:
        if not path.is_file():
            return None
        if path.stat().st_size > SEARCH_MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _score_file(rel: str, text: str, hit_nos: list[int], query: str,
                terms: list[str], regex: bool, case_sensitive: bool) -> int:
    """文件相关度分数（稳定、可解释）：

    - 文件名（不含扩展名）命中查询词：每个 +50；相对路径命中：每个 +5；
    - 非正则模式下整个查询短语连续出现（精确短语）：+100；
    - 每条命中行 +10；首个命中行越靠前越优先（-min(首行号, 1000)）。
    """
    low_rel = rel.lower()
    name = low_rel.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    low_terms = [t.lower() for t in terms if t.strip()] or [low_rel]
    name_hits = sum(1 for t in low_terms if t in stem)
    path_hits = sum(1 for t in low_terms if t in low_rel)
    exact = False
    if not regex:
        exact = (query in text) if case_sensitive else (query.lower() in text.lower())
    first = hit_nos[0] if hit_nos else 10 ** 6
    return (name_hits * 50 + path_hits * 5 + (100 if exact else 0)
            + len(hit_nos) * 10 - min(first, 1000))


def _scan_codebase(root: Path, query: str, regex: bool, case_sensitive: bool, include: str):
    """扫描并返回 (results, scanned, capped)。results 已按相关度排序。"""
    matcher, terms = _make_matcher(query, regex, case_sensitive)
    files, capped = _iter_candidate_files(root)
    is_dir = root.is_dir()
    results: list[dict] = []
    scanned = 0
    for path in files:
        rel = path.relative_to(root).as_posix() if is_dir else path.name
        if include and not _include_match(rel, path.name, include):
            continue
        if is_dir and not _inside_root(root, path):
            continue                       # 符号链接逃出搜索根：跳过
        text = _read_search_text(path)
        if text is None:
            continue
        scanned += 1
        lines = text.splitlines()
        hit_nos = [no for no, line in enumerate(lines, 1) if matcher(line)]
        if not hit_nos:
            continue
        results.append({
            "rel": rel,
            "lines": lines,
            "hit_nos": hit_nos,
            "first": hit_nos[0],
            "score": _score_file(rel, text, hit_nos, query, terms, regex, case_sensitive),
        })
    results.sort(key=lambda item: (-item["score"], item["first"], item["rel"]))
    return results, scanned, capped


def _format_search(root_label: str, results: list[dict], scanned: int, capped: bool,
                   context: int, max_results: int, regex: bool,
                   case_sensitive: bool) -> str:
    total_hits = sum(len(r["hit_nos"]) for r in results)
    total_files = len(results)
    if not results:
        return (f"（没有命中；扫描了 {scanned} 个文本文件，范围 {root_label}）\n"
                "提示：试试更短的关键词、去掉 include 限制，或关闭 regex / case_sensitive；"
                "也可以改用 grep 搜更宽的范围")

    sections: list[str] = []
    body_len = 0
    shown_hits = 0
    shown_files = 0
    exhausted = False
    for item in results:
        if exhausted or shown_hits >= max_results:
            break
        lines = item["lines"]
        hit_nos = item["hit_nos"]
        hit_set = set(hit_nos)
        # 把重叠/相邻的上下文窗口合并，避免同一行重复展示。
        ranges: list[tuple[int, int]] = []
        for no in hit_nos:
            start = max(1, no - context)
            end = min(len(lines), no + context)
            if ranges and start <= ranges[-1][1] + 1:
                ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end))
            else:
                ranges.append((start, end))
        file_rows = [f"{item['rel']}（{len(hit_nos)} 处命中）"]
        file_len = len(file_rows[0]) + 1
        file_hits = 0
        for start, end in ranges:
            for no in range(start, end + 1):
                if shown_hits + file_hits >= max_results:
                    exhausted = True
                    break
                is_hit = no in hit_set
                row = f"{'>' if is_hit else ' '} {no:>4} | {_clip_search_line(lines[no - 1])}"
                sep_len = 2 if sections else 0
                if body_len + sep_len + file_len + len(row) + 1 > SEARCH_BODY_BUDGET:
                    exhausted = True
                    break
                file_rows.append(row)
                file_len += len(row) + 1
                if is_hit:
                    file_hits += 1
            if exhausted:
                break
        if file_hits == 0:
            break                               # 连第一条命中行都放不下
        sections.append("\n".join(file_rows))
        shown_hits += file_hits
        shown_files += 1
        body_len += (2 if len(sections) > 1 else 0) + file_len

    body = "\n\n".join(sections)
    mode = "正则" if regex else "关键词"
    cs = "区分大小写" if case_sensitive else "不区分大小写"
    head = (f"搜索 {root_label}（{mode}，{cs}）：扫描 {scanned} 个文本文件，"
            f"命中 {total_hits} 处 / {total_files} 个文件")
    if capped:
        head += f"（候选文件超过 {SEARCH_MAX_FILES}，只扫描了前 {SEARCH_MAX_FILES} 个）"
    if shown_hits < total_hits:
        tail = (f"输出已截断：共 {total_hits} 处命中 / {total_files} 个文件，只展示前 "
                f"{shown_hits} 处 / {shown_files} 个文件（max_results={max_results}，"
                f"输出上限约 {SEARCH_OUTPUT_LIMIT} 字符）。缩小 path/include 可看到更多。")
    else:
        tail = f"共 {total_hits} 处命中，来自 {total_files} 个文件。"
    out = f"{head}\n{body}\n{tail}"
    if len(out) > SEARCH_OUTPUT_LIMIT:
        out = out[:SEARCH_OUTPUT_LIMIT]
    return out


def _tool_search_codebase(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    args = args or {}
    raw_query = args.get("query")
    if not isinstance(raw_query, str) or not raw_query.strip():
        return _err("search_codebase", "query 不能为空",
                    "给出要搜索的关键词（普通模式按空白拆词、同一行都要命中）或正则；"
                    "正则请传 regex=true")
    query = raw_query.strip()
    regex = _bool_arg(args.get("regex"))
    case_sensitive = _bool_arg(args.get("case_sensitive"))
    context = _int_arg(args.get("context"), 1, 0, 3)
    max_results = _int_arg(args.get("max_results"), 30, 1, 80)
    raw_include = args.get("include")
    include = str(raw_include).strip() if raw_include else ""

    path_arg = args.get("path") or "."
    # _resolve 在越界时抛 PermissionError，由 tools.run 统一转成 _err（与其它工具一致）。
    root = _resolve(workspace, path_arg, level)
    if not root.exists():
        return _err("search_codebase", f"路径不存在：{root}",
                    "先用 list_dir 或 glob 确认路径；path 默认是工作区根目录 .")
    if not root.is_dir() and not root.is_file():
        return _err("search_codebase", f"既不是文件也不是目录：{root}",
                    "path 指向工作区内的普通文件或目录")
    try:
        results, scanned, capped = _scan_codebase(
            root, query, regex, case_sensitive, include)
    except re.error as exc:
        return _err("search_codebase", f"正则写错了：{exc}",
                    "检查括号、方括号和反斜杠转义；或关闭 regex=true 改用普通关键词搜索")

    label = str(path_arg)
    if len(label) > 120:
        label = "…" + label[-119:]
    return _format_search(label, results, scanned, capped, context,
                          max_results, regex, case_sensitive)
