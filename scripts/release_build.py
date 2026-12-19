#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建 v0.3.0 及后续同类版本的双平台源码发布资产（docs/RELEASING.md）。

同一个 Release tag（如 v0.3.0，main）下：
  Windows 源码包 TLH-<tag>-win.zip + Linux 安装源码包（linux 分支 tag v0.3.0-linux）TLH-<tag>-linux.zip

两个包都是 git archive 的源码（顶层目录 llama-local-light-harness/），不带预编译外壳。
Windows 预编译由后续 win-guided 分支版本单独处理，不混入本流程。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_pack  # noqa: E402

DEFAULT_RELEASE_TAG = "v0.3.0"
DEFAULT_LINUX_TAG = "v0.3.0-linux"


def asset_names(release_tag: str, linux_tag: str) -> tuple[str, str]:
    """返回 (Windows 源码包, Linux 安装源码包) 文件名。

    同一个 Release tag（v0.3.0，main）挂两个资产；linux 分支另有
    v0.3.0-linux tag 作为源码出处。两个包都只有 git archive 源码，不含预编译外壳。
    """
    if not release_tag or release_tag.endswith(("-win", "-linux")) or linux_tag != release_tag + "-linux":
        raise ValueError("需要 release_tag（如 v0.3.0）与同版本 linux_tag（v0.3.0-linux）")
    return f"TLH-{release_tag}-win.zip", f"TLH-{release_tag}-linux.zip"


def build_assets(out_dir: Path | None = None, *, release_tag: str = DEFAULT_RELEASE_TAG,
                 linux_tag: str = DEFAULT_LINUX_TAG) -> list[dict]:
    out_dir = Path(out_dir or (ROOT / "dist"))
    win_pkg, linux_pkg = asset_names(release_tag, linux_tag)
    results = [
        release_pack.pack(release_tag, out_dir=out_dir, name=win_pkg),
        release_pack.pack(linux_tag, out_dir=out_dir, name=linux_pkg),
    ]
    manifest = {
        "release_tag": release_tag, "linux_tag": linux_tag,
        "assets": [{"name": r["path"].name, "bytes": r["bytes"], "sha256": r["sha256"]}
                   for r in results],
    }
    (out_dir / f"TLH-{release_tag}-release-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="构建 TLH 双平台源码发布包（Windows + Linux）")
    ap.add_argument("--release-tag", default=DEFAULT_RELEASE_TAG,
                    help="main 上的 Release tag（默认 v0.3.0）；同 Release 挂两个源码资产")
    ap.add_argument("--linux-tag", default=DEFAULT_LINUX_TAG)
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir) if args.out_dir else None
    results = build_assets(out_dir, release_tag=args.release_tag, linux_tag=args.linux_tag)
    for r in results:
        print(f"{r['path'].name}  {r['bytes']} B  sha256 {r['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
