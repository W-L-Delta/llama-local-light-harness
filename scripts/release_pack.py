#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打发布包（审计 §4.3）：把「临时脚本手工打包」固化成仓库里的工具。

    python scripts/release_pack.py v0.3 v0.3-linux

产物：dist/llama-local-chat-<tag>.zip（Windows）与 -linux.zip。
规则：
* 用 `git archive` 打 tag 里的内容（不是工作区，防脏改动混进包）；
* 删掉 `docs/img/`、`__pycache__/`、`.pyc`、`.pytest_cache/`、外壳运行产物；
* 两个 README 逐字节对齐该 tag（主页 = 包内，v0.2.5 起的硬规则）；
* 包里不能有图片引用 `![`、不能有旧仓库名；
* 打印大小与 sha256（发版记录直接用）。
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "llama-local/"
BAD_PARTS = ("docs/img/", "__pycache__/", ".pytest_cache/")
BAD_SUFFIX = (".pyc", ".pyo")
BAD_NAMES = ("shell.lock", ".job-output.log", "step-report.txt")
# 拼接构造：本文件也在打包扫描范围内，写整串会把自己判成「含旧仓库名」
OLD_REPOS = ("an_ui_" + "of_llama", "A_light_" + "harness_of_llama")
READMES = ("README.md", "README.en.md")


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
    if name.endswith(BAD_SUFFIX):
        return True
    return any(name.endswith(bad) for bad in BAD_NAMES)


def sanitize(zip_path: Path, ref: str) -> list[str]:
    """删除不该进包的文件，并把两个 README 换回该 tag 的字节。返回被删名单。"""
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
            if rel in blobs:
                dst.writestr(info.filename, blobs[rel])
            else:
                dst.writestr(info, src.read(info))
    zip_path.unlink()
    tmp.replace(zip_path)
    return removed


def verify(zip_path: Path, ref: str) -> list[str]:
    """返回问题列表；空列表表示通过。"""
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
            if zf.read(entry) != _git("show", f"{ref}:{readme}").encode("utf-8"):
                problems.append(f"{readme} 与 {ref} 的字节不一致")
            text = zf.read(entry).decode("utf-8", "replace")
            if "![" in text:
                problems.append(f"{readme} 里还有图片引用")
        for name in names:
            if not name.endswith((".md", ".py", ".js", ".sh", ".ps1", ".cs", ".html",
                                  ".css", ".json", ".yml", ".txt", ".ini")):
                continue
            text = zf.read(name).decode("utf-8", "replace")
            for old in OLD_REPOS:
                if old in text:
                    problems.append(f"{name} 里还有旧仓库名 {old}")
    return problems


def pack(ref: str, out_dir: Path | None = None, name: str | None = None) -> dict:
    out_dir = Path(out_dir or (ROOT / "dist"))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / (name or f"llama-local-chat-{ref}.zip")
    if out.exists():
        out.unlink()
    _git("archive", "--format=zip", f"--prefix={PREFIX}", "-o", str(out), ref)
    removed = sanitize(out, ref)
    problems = verify(out, ref)
    if problems:
        raise SystemExit("打包校验失败：\n  " + "\n  ".join(problems))
    return {"path": out, "bytes": out.stat().st_size, "sha256": _sha256(out),
            "removed": removed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="打 TLH 发布包")
    ap.add_argument("refs", nargs="+", help="1 个（Windows）或 2 个（再打一个 -linux）tag")
    ap.add_argument("--out-dir", default="", help="输出目录（默认 dist/）")
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir) if args.out_dir else None
    for index, ref in enumerate(args.refs):
        name = None
        if index == 1:
            name = f"llama-local-chat-{ref}.zip"
        info = pack(ref, out_dir=out_dir, name=name)
        print(f"{info['path'].name}  {info['bytes']} B  sha256 {info['sha256']}")
        if info["removed"]:
            print(f"  已剔除 {len(info['removed'])} 个冗余文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
