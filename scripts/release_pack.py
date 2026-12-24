#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打发布包（审计 §4.3）：把「临时脚本手工打包」固化成仓库里的工具。

    python scripts/release_pack.py v0.3.1 v0.3.1-linux

产物：dist/TLH-<tag>.zip（源码包；v0.3.0 起资产统一用 TLH- 前缀）。
Windows 与 Linux 的源码发布包由 scripts/release_build.py 统一构建：
TLH-<tag>-win.zip / TLH-<tag>-linux.zip（见 docs/RELEASING.md）。
规则：
* 用 `git archive` 打 tag 里的内容（不是工作区，防脏改动混进包）；
* 删掉 `docs/img/`、`__pycache__/`、`.pyc`、`.pytest_cache/`、外壳运行产物；
* **发布包永远不带示例图片**：仓库/README 可以放截图，但打包时剥掉 Markdown/HTML 的
  图片嵌入、删除 docs / screenshots / examples 下的图片文件；README 与 tag 的「去图版本」
  逐字节一致。运行期图标（web/、chat-app/assets/ 下）不受影响；
* 包里不能有图片引用 `![`/`<img>`、不能有旧仓库名；
* 打印大小与 sha256（发版记录直接用）。
"""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "llama-local-light-harness/"
BAD_PARTS = ("docs/img/", "__pycache__/", ".pytest_cache/")
BAD_SUFFIX = (".pyc", ".pyo")
BAD_NAMES = ("shell.lock", ".job-output.log", "step-report.txt")
# 示例截图可以放在仓库这些目录；发布时全部剔除（运行期图标 web/、chat-app/assets/ 不在其列）。
EXAMPLE_IMAGE_DIRS = ("docs/", "screenshots/", "examples/")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".svg", ".avif")
# 拼接构造：本文件也在打包扫描范围内，写整串会把自己判成「含旧仓库名」
OLD_REPOS = ("an_ui_" + "of_llama", "A_light_" + "harness_of_llama")
READMES = ("README.md", "README.en.md")

_MD_IMAGE = re.compile(r"!\[([^\]\n]*)\]\([^)\n]*\)")
_MD_REF_IMAGE = re.compile(r"!\[([^\]\n]*)\]\[[^\]\n]*\]")
_MD_LINK_IMAGE = re.compile(
    r"\[([^\]\n]+)\]\([^)\n]*\.(?:png|jpe?g|gif|webp|bmp|svg|avif)(?:[?#][^)\n]*)?\)", re.I)
_HTML_IMG = re.compile(r"<img\b[^>]*>", re.I)


def strip_markdown_images(text: str) -> str:
    """去掉 Markdown/HTML 的图片嵌入；保留替代文字作为普通文字。"""
    value = _MD_IMAGE.sub(lambda m: m.group(1), text)
    value = _MD_REF_IMAGE.sub(lambda m: m.group(1), value)
    value = _HTML_IMG.sub("", value)
    value = _MD_LINK_IMAGE.sub(lambda m: m.group(1), value)
    # 图片定义链接（[ref]: path/to.png）也删掉，否则仍指向已剔除的图片。
    lines = []
    for line in value.splitlines(keepends=True):
        if re.match(r"^\s*\[[^\]]+\]:\s*\S+\.(?:png|jpe?g|gif|webp|bmp|svg|avif)(?:[?#]\S*)?\s*$",
                    line, re.I):
            continue
        lines.append(line)
    return "".join(lines)


def _is_example_image(name: str) -> bool:
    rel = name[len(PREFIX):] if name.startswith(PREFIX) else name
    return rel.startswith(EXAMPLE_IMAGE_DIRS) and rel.lower().endswith(IMAGE_SUFFIXES)


def _has_image_embed(text: str) -> bool:
    return "![" in text or bool(_HTML_IMG.search(text))


def _git(*args: str) -> str:
    # Windows 下 text=True 会按 locale(GBK) 解码 UTF-8 的 git 输出而炸掉，统一手动解码
    done = subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True)
    if done.returncode:
        raise SystemExit("git %s 失败：%s" % (" ".join(args),
                                             done.stderr.decode("utf-8", "replace").strip()))
    return done.stdout.decode("utf-8", "replace")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _bad_name(name: str) -> bool:
    if any(part in name for part in BAD_PARTS):
        return True
    if _is_example_image(name):
        return True
    if name.endswith(BAD_SUFFIX):
        return True
    return any(name.endswith(bad) for bad in BAD_NAMES)


def sanitize(zip_path: Path, ref: str) -> list[str]:
    """删除不该进包的文件/示例图，并剥掉 Markdown 的图片嵌入。返回被删名单。

    README 先取 tag 里的 blob（避免 Windows autocrlf 改换行），再和所有 .md 一样过
    `strip_markdown_images()`；无图片时结果与 tag 字节一致，有图片时包内是去图版本。
    """
    tmp = zip_path.with_name(zip_path.name + ".tmp")
    removed: list[str] = []
    blobs = {name: _git("show", f"{ref}:{name}").encode("utf-8") for name in READMES}
    with zipfile.ZipFile(zip_path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            name = info.filename
            if info.is_dir() or _bad_name(name):
                if not info.is_dir():
                    removed.append(name)
                continue
            rel = name[len(PREFIX):] if name.startswith(PREFIX) else name
            data = blobs.get(rel)
            if data is None:
                data = src.read(info)
            if rel.lower().endswith(".md"):
                data = strip_markdown_images(data.decode("utf-8", "replace")).encode("utf-8")
            dst.writestr(info, data)
    zip_path.unlink()
    tmp.replace(zip_path)
    return removed


def verify(zip_path: Path, ref: str) -> list[str]:
    """返回问题列表；空列表表示通过。发布包只允许与 tag 的去图版本一致。"""
    problems: list[str] = []
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        for name in names:
            if _bad_name(name):
                problems.append(f"不该出现的文件：{name}")
        for readme in READMES:
            entry = PREFIX + readme
            if entry not in names:
                problems.append(f"缺少 {readme}")
                continue
            expected = strip_markdown_images(
                _git("show", f"{ref}:{readme}")).encode("utf-8")
            if zf.read(entry) != expected:
                problems.append(f"{readme} 与 {ref} 的去图版本不一致")
        for name in names:
            if not name.endswith((".md", ".py", ".js", ".sh", ".ps1", ".cs", ".html",
                                  ".css", ".json", ".yml", ".txt", ".ini")):
                continue
            text = zf.read(name).decode("utf-8", "replace")
            if name.lower().endswith(".md") and _has_image_embed(text):
                problems.append(f"{name} 里还有图片引用")
            for old in OLD_REPOS:
                if old in text:
                    problems.append(f"{name} 里还有旧仓库名 {old}")
    return problems


def _append_extra_files(zip_path: Path, extra_files: dict[str, Path | bytes]) -> list[str]:
    """把本地构建产物（不跟踪的 exe/DLL）追加进源码包；绝不允许覆盖 tag 中已有文件。"""
    if not extra_files:
        return []
    with zipfile.ZipFile(zip_path) as zf:
        existing = set(zf.namelist())
    added: list[str] = []
    with zipfile.ZipFile(zip_path, "a", zipfile.ZIP_DEFLATED) as zf:
        for rel, source in extra_files.items():
            rel = str(rel).replace("\\", "/").lstrip("/")
            entry = rel if rel.startswith(PREFIX) else PREFIX + rel
            if entry in existing:
                raise SystemExit(f"附加文件会覆盖 tag 里已有的文件：{entry}")
            data = Path(source).read_bytes() if isinstance(source, (str, Path)) else bytes(source)
            zf.writestr(entry, data)
            added.append(entry)
    return added


def pack(ref: str, out_dir: Path | None = None, name: str | None = None,
         extra_files: dict[str, Path | bytes] | None = None) -> dict:
    out_dir = Path(out_dir or (ROOT / "dist"))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / (name or f"TLH-{ref}.zip")
    if out.exists():
        out.unlink()
    _git("archive", "--format=zip", f"--prefix={PREFIX}", "-o", str(out), ref)
    removed = sanitize(out, ref)
    extra = _append_extra_files(out, extra_files or {})
    problems = verify(out, ref)
    if problems:
        raise SystemExit("打包校验失败：\n  " + "\n  ".join(problems))
    return {"path": out, "bytes": out.stat().st_size, "sha256": _sha256(out),
            "removed": removed, "extra": extra}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="打 TLH 源码包（双平台发布构建见 release_build.py）")
    ap.add_argument("refs", nargs="+", help="tag，如 v0.3.1（main）/ v0.3.1-linux（linux）")
    ap.add_argument("--out-dir", default="", help="输出目录（默认 dist/）")
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir) if args.out_dir else None
    for ref in args.refs:
        info = pack(ref, out_dir=out_dir)
        print(f"{info['path'].name}  {info['bytes']} B  sha256 {info['sha256']}")
        if info["removed"]:
            print(f"  已剔除 {len(info['removed'])} 个冗余文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
