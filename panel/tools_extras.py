# -*- coding: utf-8 -*-
"""watch / template / notify 三个扩展工具（TLH v0.3.1 / 工具集 v0.5 新工具批次，2026-12-23）。

由 tools.py 门面注册（HANDLERS: watch / template / notify）；本模块不直接改门面：
- ``_tool_watch``：有界等待 + 快照 diff（不常驻、不写文件；可传 should_stop 提前结束）。
- ``_tool_template``：本地内置项目模板 list/create（只写固定相对路径，不覆盖已有文件）。
- ``_tool_notify``：给操作者发提醒；队列/限频/系统通知在 core.notifications。

路径解析：watch 用 tools_fs._resolve（只读，full 可越界）；template 用
tools_fs._resolve_inside（只写工作区，即使 full 也不越界）。
"""
from __future__ import annotations

import fnmatch
import os
import stat
import time
from pathlib import Path, PurePosixPath

from core import notifications
from core.paths import inside
from core.sandbox.contract import SANDBOX_TMP_PREFIX
from tools_common import _err
from tools_fs import _resolve, _resolve_inside

WATCH_DEFAULT_TIMEOUT_MS = 5000
WATCH_MAX_TIMEOUT_MS = 30000
WATCH_DEFAULT_POLL_MS = 500
WATCH_MIN_POLL_MS = 50
WATCH_MAX_POLL_MS = 2000
WATCH_MAX_FILES = 5000
WATCH_MAX_REPORT = 200
WATCH_IGNORED_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", ".mypy_cache", ".pytest_cache",
})


# ===========================================================================
# watch：有界等待 + 快照对比
# ===========================================================================
def _clamp_int(value, default: int, lo: int, hi: int) -> int:
    """把模型给的参数夹进 [lo, hi]；空/非法值回退默认值。"""
    try:
        text = "" if value is None else str(value).strip()
        number = default if text == "" else int(float(text))
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(lo, min(hi, number))


def _stop_requested(should_stop) -> bool:
    """可选取消回调：没传/回调自身异常都按未取消处理。"""
    if not callable(should_stop):
        return False
    try:
        return bool(should_stop())
    except Exception:  # noqa: BLE001 - 取消探测失败不能拖垮工具
        return False


def _fmt_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    return f"{seconds * 1000:.0f} 毫秒" if seconds < 1.0 else f"{seconds:.2f} 秒"


def _watch_matches(rel: str, name: str, pattern: str) -> bool:
    if not pattern:
        return True
    return fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern)


def _watch_snapshot(target: Path, single_file: bool, pattern: str) -> tuple[dict, bool]:
    """扫描 target → {相对路径(posix): (mtime_ns, size)}；返回 (快照, 是否被文件数上限截断)。"""
    snap: dict[str, tuple[int, int]] = {}
    if single_file:
        if not _watch_matches(target.name, target.name, pattern):
            return snap, False
        try:
            st = os.stat(target)
        except OSError:
            return snap, False
        if stat.S_ISREG(st.st_mode):
            snap[target.name] = (st.st_mtime_ns, st.st_size)
        return snap, False
    truncated = False
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in WATCH_IGNORED_DIRS and not d.startswith(SANDBOX_TMP_PREFIX))
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            try:
                rel = os.path.relpath(full, target).replace(os.sep, "/")
            except ValueError:
                continue
            if not _watch_matches(rel, name, pattern):
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if len(snap) >= WATCH_MAX_FILES:
                truncated = True
                return snap, truncated
            snap[rel] = (st.st_mtime_ns, st.st_size)
    return snap, truncated


def _watch_diff(before: dict, after: dict) -> tuple[list[str], list[str], list[str]]:
    added = sorted(k for k in after if k not in before)
    removed = sorted(k for k in before if k not in after)
    modified = sorted(k for k in before if k in after and before[k] != after[k])
    return added, removed, modified


def _watch_limit_note(truncated: bool) -> str:
    return f"；文件数超过 {WATCH_MAX_FILES}，只观察前 {WATCH_MAX_FILES} 个" if truncated else ""


def _watch_no_change(elapsed: float, seen: int, truncated: bool, timeout_ms: int,
                     poll_ms: int, polls: int) -> str:
    note = _watch_limit_note(truncated)
    if timeout_ms <= 0:
        return f"无变化：timeout_ms=0，立即返回（观察 {seen} 个文件{note}）。"
    return (f"无变化：等待了 {_fmt_duration(elapsed)}（timeout_ms={timeout_ms}，"
            f"poll_ms={poll_ms}，观察 {seen} 个文件，{polls} 次快照{note}）。")


def _watch_changes_text(added: list[str], removed: list[str], modified: list[str],
                        before: dict, after: dict, elapsed: float, seen: int,
                        truncated: bool) -> str:
    total = len(added) + len(removed) + len(modified)
    entries: list[str] = []
    for rel in added:
        entries.append(f"[新增] {rel}  ({after[rel][1]} B)")
    for rel in modified:
        entries.append(f"[修改] {rel}  ({before[rel][1]} B → {after[rel][1]} B)")
    for rel in removed:
        entries.append(f"[删除] {rel}  (原 {before[rel][1]} B)")
    lines = [f"检测到 {total} 处变更（等待 {_fmt_duration(elapsed)}，观察 {seen} 个文件"
             f"{_watch_limit_note(truncated)}）："]
    lines.extend(entries[:WATCH_MAX_REPORT])
    if total > WATCH_MAX_REPORT:
        lines.append(f"…（还有 {total - WATCH_MAX_REPORT} 处未显示；缩小 path/pattern 再看）")
    return "\n".join(lines)


def _tool_watch(args: dict, workspace: str, level: str, web_ok: bool | None = None,
                should_stop=None):
    """有界等待文件变化：最多等 timeout_ms（夹 0..30000），有变化立即返回，不常驻、不写文件。"""
    raw_path = str(args.get("path") or ".").strip() or "."
    try:
        target = _resolve(workspace, raw_path, level)
    except PermissionError as exc:
        return _err("watch", str(exc), "watch 只读；工作区外路径需要 full 权限")
    except (OSError, ValueError) as exc:
        return _err("watch", f"路径无法解析：{exc}", "检查 path 是否是合法路径")
    try:
        if not target.exists():
            return _err("watch", f"路径不存在：{target}",
                        "watch 只观察已存在的文件或目录，不会等待路径本身被创建")
        single_file = target.is_file()
        if not single_file and not target.is_dir():
            return _err("watch", f"既不是普通文件也不是目录：{target}", "给出文件或目录路径，默认 .")
    except OSError as exc:
        return _err("watch", f"无法访问路径：{exc}", "检查路径权限后重试")
    pattern = str(args.get("pattern") or "").strip()
    timeout_ms = _clamp_int(args.get("timeout_ms"), WATCH_DEFAULT_TIMEOUT_MS, 0, WATCH_MAX_TIMEOUT_MS)
    poll_ms = _clamp_int(args.get("poll_ms"), WATCH_DEFAULT_POLL_MS, WATCH_MIN_POLL_MS, WATCH_MAX_POLL_MS)
    if _stop_requested(should_stop):
        return _err("watch", "已取消", "操作者已停止本轮，watch 未开始等待")
    started = time.monotonic()
    before, truncated = _watch_snapshot(target, single_file, pattern)
    if timeout_ms <= 0:
        return _watch_no_change(0.0, len(before), truncated, timeout_ms, poll_ms, 0)
    deadline = started + timeout_ms / 1000.0
    polls = 0
    while True:
        if _stop_requested(should_stop):
            return _err("watch", "已取消", "操作者已停止本轮，已结束等待")
        after, after_truncated = _watch_snapshot(target, single_file, pattern)
        polls += 1
        truncated = truncated or after_truncated
        added, removed, modified = _watch_diff(before, after)
        if added or removed or modified:
            elapsed = time.monotonic() - started
            seen = len(set(before) | set(after))
            return _watch_changes_text(added, removed, modified, before, after,
                                       elapsed, seen, truncated)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        wake_at = time.monotonic() + min(poll_ms / 1000.0, remaining)
        while True:
            if _stop_requested(should_stop):
                return _err("watch", "已取消", "操作者已停止本轮，已结束等待")
            left = wake_at - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(left, 0.05))
    elapsed = time.monotonic() - started
    return _watch_no_change(elapsed, len(before), truncated, timeout_ms, poll_ms, polls)


# ===========================================================================
# template：本地内置项目模板
# ===========================================================================
_TEMPLATES: dict[str, dict] = {
    "python-cli": {
        "desc": "Python 命令行小工具（argparse + unittest，仅标准库）",
        "files": {
            "main.py": '''#!/usr/bin/env python3
"""python-cli 模板：最小命令行入口（仅标准库）。

用法：python main.py --name 世界
"""
from __future__ import annotations

import argparse
import sys


def greet(name: str) -> str:
    """返回一句问候；tests/test_main.py 直接调用它。"""
    return f"你好，{name}！"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="python-cli 模板入口")
    parser.add_argument("--name", default="世界", help="要问候的名字")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    print(greet(args.name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
''',
            "tests/test_main.py": '''# -*- coding: utf-8 -*-
"""main.greet / main.main 的单元测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main  # noqa: E402


class GreetTest(unittest.TestCase):
    def test_greet(self):
        self.assertEqual(main.greet("世界"), "你好，世界！")

    def test_main_returns_zero(self):
        self.assertEqual(main.main(["--name", "测试"]), 0)


if __name__ == "__main__":
    unittest.main()
''',
            "README.md": '''# python-cli

最小 Python 命令行模板：只用标准库，入口是 `main.py`。

## 运行

```bash
python main.py --name 世界
```

## 测试

```bash
python -m unittest discover -s tests
```

改 `main.py` 里的 `greet()` / `build_parser()` 即可开始扩展。
''',
            "requirements.txt": '''# 仅使用 Python 标准库，无需安装第三方依赖。
''',
        },
    },
    "python-lib": {
        "desc": "Python 可导入库包（pkg/ + pyproject.toml + unittest，仅标准库）",
        "files": {
            "pyproject.toml": '''[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "pkg"
version = "0.1.0"
description = "python-lib 模板示例包"
requires-python = ">=3.10"

[tool.setuptools]
packages = ["pkg"]
''',
            "pkg/__init__.py": '''"""python-lib 模板示例包：仅标准库。"""
from __future__ import annotations

__version__ = "0.1.0"


def add(a: int, b: int) -> int:
    """返回两个数之和。"""
    return a + b
''',
            "tests/test_pkg.py": '''# -*- coding: utf-8 -*-
"""pkg 的单元测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pkg  # noqa: E402


class PkgTest(unittest.TestCase):
    def test_add(self):
        self.assertEqual(pkg.add(2, 3), 5)

    def test_version(self):
        self.assertEqual(pkg.__version__, "0.1.0")


if __name__ == "__main__":
    unittest.main()
''',
            "README.md": '''# python-lib

最小 Python 库模板：`pkg/__init__.py` 是包入口，`tests/` 放单元测试，`pyproject.toml` 描述打包元数据。

## 测试

```bash
python -m unittest discover -s tests
```

模板本身只用标准库，不联网、不安装任何依赖；需要发布时再按标准流程打包。
''',
        },
    },
    "static-web": {
        "desc": "纯静态网页（HTML/CSS/JS，无构建、无依赖）",
        "files": {
            "index.html": '''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>static-web 模板</title>
  <link rel="stylesheet" href="style.css">
</head>
<body>
  <main class="card">
    <h1>static-web 模板</h1>
    <p>纯静态页面：无需构建，直接用浏览器打开本文件。</p>
    <button id="count" type="button">点了 0 次</button>
  </main>
  <script src="app.js"></script>
</body>
</html>
''',
            "style.css": ''':root { color-scheme: light dark; }
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  display: grid;
  place-items: center;
  font-family: system-ui, "Segoe UI", "Microsoft YaHei", sans-serif;
  background: #f3f5f9;
  color: #1f2933;
}
.card {
  max-width: 32rem;
  padding: 2rem 2.5rem;
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 8px 30px rgba(0, 0, 0, .08);
}
button { padding: .5rem 1rem; font-size: 1rem; cursor: pointer; }
''',
            "app.js": '''// static-web 模板：给按钮加一个简单的点击计数。
(function () {
  "use strict";
  var button = document.getElementById("count");
  var hits = 0;
  if (!button) return;
  button.addEventListener("click", function () {
    hits += 1;
    button.textContent = "点了 " + hits + " 次";
  });
})();
''',
            "README.md": '''# static-web

纯静态网页模板：`index.html` + `style.css` + `app.js`，无构建、无依赖、不联网。

直接用浏览器打开 `index.html`；也可以在本目录运行 `python -m http.server` 后访问。
''',
        },
    },
}

TEMPLATE_NAMES = tuple(_TEMPLATES)


def _template_list_text() -> str:
    lines = [f"可用模板（{len(_TEMPLATES)} 个，均为本地内置、仅标准库/静态文件，不联网、不安装依赖）："]
    for name, tpl in _TEMPLATES.items():
        lines.append(f"- {name}：{tpl['desc']}")
        lines.append(f"  文件：{'、'.join(tpl['files'])}")
    lines.append("用法：action=create, name=<模板名>, dest=<工作区内的相对目录>；"
                 "目标非空或已有同名文件会拒绝，不覆盖已有文件。")
    return "\n".join(lines)


def _template_plan(name: str) -> list[tuple[str, bytes]]:
    """把模板展开成 [(固定相对路径, 字节)]；防御性校验路径（禁止绝对路径、..、盘符/冒号）。"""
    plan: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    for rel, text in _TEMPLATES[name]["files"].items():
        raw = str(rel).replace("\\", "/")
        norm = PurePosixPath(raw).as_posix()
        if (not raw or raw.startswith("/") or ":" in raw or norm in ("", ".")
                or ".." in PurePosixPath(norm).parts):
            raise ValueError(f"模板内部路径非法：{rel!r}")
        if norm.lower() in seen:
            raise ValueError(f"模板内部路径重复：{rel!r}")
        seen.add(norm.lower())
        plan.append((norm, str(text).encode("utf-8")))
    return plan


def _write_new_file(path: Path, data: bytes) -> None:
    """独占创建（"xb"）：即使预检后被并发抢建，也绝不覆盖已有文件。"""
    with open(path, "xb") as fh:
        fh.write(data)


def _ensure_parents(directory: Path, created: list[Path]) -> None:
    """逐级创建缺失目录并记录（回滚时只删本次新建的空目录）。"""
    if directory.exists():
        return
    _ensure_parents(directory.parent, created)
    directory.mkdir()
    created.append(directory)


def _rollback_files(created: list[Path], created_dirs: list[Path]) -> None:
    for path in reversed(created):
        try:
            path.unlink()
        except OSError:
            pass
    for directory in reversed(created_dirs):
        try:
            directory.rmdir()
        except OSError:
            pass


def _tool_template(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """本地内置模板：list 看清单；create 在空目标目录逐文件写入（不覆盖已有文件、不越界）。"""
    action = str(args.get("action") or "list").strip().lower()
    if action == "list":
        return _template_list_text()
    if action != "create":
        return _err("template", f"未知 action：{args.get('action')!r}",
                    "action 只能是 list（看模板）或 create（生成项目）")
    name = str(args.get("name") or "").strip()
    if not name:
        return _err("template", "缺少 name", "先用 action=list 看模板；例如 name=python-cli")
    if name not in _TEMPLATES:
        return _err("template", f"未知模板：{name}", "可用模板：" + " / ".join(_TEMPLATES))
    dest_raw = str(args.get("dest") or "").strip()
    if not dest_raw:
        return _err("template", "缺少 dest", "给出目标目录（工作区内的相对路径），例如 dest=my-app")
    try:
        plan = _template_plan(name)
    except ValueError as exc:
        return _err("template", str(exc), "模板定义有误，请联系维护者")
    try:
        target = _resolve_inside(workspace, dest_raw)
        root = Path(workspace or ".").expanduser().resolve()
        if not inside(root, target):
            return _err("template", f"目标越界：{target} 不在工作区 {root} 内",
                        "把 dest 换成工作区内的相对路径")
    except PermissionError as exc:
        return _err("template", str(exc), "template 只写工作区：把 dest 换成工作区内的相对路径")
    except (OSError, ValueError) as exc:
        return _err("template", f"目标路径无法解析：{exc}", "检查 dest 是否是合法路径")
    try:
        if target.exists() and not target.is_dir():
            return _err("template", f"目标已存在且不是目录：{target}",
                        "换一个不存在的目标目录；template 不会覆盖已有文件")
        if target.is_dir() and any(target.iterdir()):
            return _err("template", f"目标目录非空，拒绝写入：{target}",
                        "换一个不存在的目录或空目录；template 不会覆盖已有文件")
    except OSError as exc:
        return _err("template", f"无法读取目标目录：{exc}", "检查权限后重试")
    conflicts: list[str] = []
    for rel, _data in plan:
        path = target / rel
        if path.exists() or path.is_symlink():
            conflicts.append(rel)
            continue
        parent = path.parent
        while parent != target and parent != parent.parent:
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                conflicts.append(rel)
                break
            parent = parent.parent
    if conflicts:
        return _err("template", "目标中已有同名文件/路径冲突，拒绝写入（一个文件也没写）："
                    + "、".join(conflicts[:10]),
                    "换一个空目录；template 先检查全部文件再写，不覆盖已有内容")
    created: list[Path] = []
    created_dirs: list[Path] = []
    try:
        for rel, data in plan:
            path = target / rel
            _ensure_parents(path.parent, created_dirs)
            _write_new_file(path, data)
            created.append(path)
    except FileExistsError as exc:
        _rollback_files(created, created_dirs)
        return _err("template", f"目标文件在写入时已存在，已回滚本次生成的文件：{exc}",
                    "换一个空目录后重试；template 不覆盖已有文件")
    except OSError as exc:
        _rollback_files(created, created_dirs)
        return _err("template", f"写入失败，已回滚本次生成的文件：{type(exc).__name__}: {exc}",
                    "检查目标目录的写权限与磁盘空间后重试")
    manifest = "\n".join(f"- {rel}  ({len(data)} B)" for rel, data in plan)
    return (f"已按模板 {name} 生成 {len(plan)} 个文件 → {target}\n{manifest}\n"
            "模板只写本地文件、不联网、不安装依赖；已有文件一概不覆盖。")


# ===========================================================================
# notify：应用内队列 + best-effort 系统通知（逻辑在 core.notifications）
# ===========================================================================
def _tool_notify(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """发一条提醒：写入应用内待展示队列，并在 daemon 线程里 best-effort 弹系统通知。"""
    conv = str(args.get("_conv") or "").strip()
    try:
        result = notifications.notify(conv, args.get("message"), args.get("title"))
    except notifications.NotifyError as exc:
        return _err("notify", str(exc), str(getattr(exc, "hint", "") or ""))
    item = result["item"]
    return (f"已发送通知：{item['title']} — {item['message']}\n"
            f"已加入应用内通知队列（conv={item['conv']}，id={item['id']}，at={item['at']}，"
            "等待界面轮询展示）。\n"
            "系统通知已在后台 best-effort 尝试；失败不影响应用内队列。")


__all__ = ["_tool_watch", "_tool_template", "_tool_notify"]
