#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建 v0.3.0 及后续同类版本的混合发布资产（docs/RELEASING.md）。

同一个 Release tag（如 v0.3.0，main）下：
  预编译外壳包 TLH-<tag>-win.zip + 源码包 TLH-<tag>-win-src.zip +
  Linux 安装源码包（linux 分支 tag v0.3.0-linux）TLH-<tag>-linux.zip

预编译外壳包 = tag 里的完整源码 + 构建输出（不入库）：
  chat-app/tlh.exe、chat-app/*WebView2*.dll、chat-app/WebView2Loader.dll、
  chat-app/lib 的三件套、bin/windowless-runner.exe
仍然要求 Python 3.10+、WebView2 Runtime，并由 setup.ps1 下载/使用 llama.cpp。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_pack  # noqa: E402

DEFAULT_RELEASE_TAG = "v0.3.0"
DEFAULT_LINUX_TAG = "v0.3.0-linux"
WIN_EXTRA = (
    "chat-app/tlh.exe",
    "chat-app/Microsoft.Web.WebView2.Core.dll",
    "chat-app/Microsoft.Web.WebView2.WinForms.dll",
    "chat-app/WebView2Loader.dll",
    "chat-app/lib/Microsoft.Web.WebView2.Core.dll",
    "chat-app/lib/Microsoft.Web.WebView2.WinForms.dll",
    "chat-app/lib/WebView2Loader.dll",
    "bin/windowless-runner.exe",
)
WEBVIEW_DLLS = (
    "Microsoft.Web.WebView2.Core.dll",
    "Microsoft.Web.WebView2.WinForms.dll",
    "WebView2Loader.dll",
)


def asset_names(release_tag: str, linux_tag: str) -> tuple[str, str, str]:
    """返回 (Windows 预编译, Windows 源码, Linux 安装包) 文件名。

    同一个 Release tag（v0.3.0，main）挂全部三个资产；linux 分支另有
    v0.3.0-linux tag 作为源码出处（沿用 v0.2.5 / v0.2.5-linux 的约定）。
    """
    if not release_tag or release_tag.endswith(("-win", "-linux")) or linux_tag != release_tag + "-linux":
        raise ValueError("需要 release_tag（如 v0.3.0）与同版本 linux_tag（v0.3.0-linux）")
    return (f"TLH-{release_tag}-win.zip", f"TLH-{release_tag}-win-src.zip",
            f"TLH-{release_tag}-linux.zip")


def _run(cmd: list[str], *, cwd: Path | None = None) -> None:
    done = subprocess.run(cmd, cwd=str(cwd or ROOT))
    if done.returncode != 0:
        raise SystemExit(f"命令失败（exit {done.returncode}）：{' '.join(cmd)}")


def _ensure_win_build() -> None:
    """编译 tlh.exe / windowless-runner.exe；WebView2 三件套必须已由 setup 放好。"""
    lib = ROOT / "chat-app" / "lib"
    missing = [n for n in WEBVIEW_DLLS if not (lib / n).is_file()]
    if missing:
        raise SystemExit("缺少 chat-app/lib WebView2 三件套：" + ", ".join(missing)
                         + "；先跑一次 setup.ps1（或从已安装目录复制）后重试。")
    _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
          "-File", str(ROOT / "chat-app" / "build.ps1")])
    runner = ROOT / "bin" / "windowless-runner.exe"
    if not runner.is_file():
        csc = Path(os.environ.get("WINDIR", r"C:\Windows")) / (
            "Microsoft.NET/Framework64/v4.0.30319/csc.exe")
        if not csc.is_file():
            raise SystemExit("找不到 csc.exe，无法编译 bin/windowless-runner.exe")
        runner.parent.mkdir(parents=True, exist_ok=True)
        _run([str(csc), "/nologo", "/target:winexe", f"/out:{runner}",
              str(ROOT / "scripts" / "windowless-runner.cs")])


def build_assets(out_dir: Path | None = None, *, release_tag: str = DEFAULT_RELEASE_TAG,
                 linux_tag: str = DEFAULT_LINUX_TAG, build_win_shell: bool = False,
                 include_win_prebuilt: bool = True) -> list[dict]:
    out_dir = Path(out_dir or (ROOT / "dist"))
    prebuilt, win_src, linux_pkg = asset_names(release_tag, linux_tag)
    if include_win_prebuilt and build_win_shell:
        _ensure_win_build()
    results: list[dict] = []
    # 1. Windows 源码包：供仍然想自己编译/走 git 安装流程的用户（main / release tag）
    results.append(release_pack.pack(release_tag, out_dir=out_dir, name=win_src))
    # 2. Windows 预编译外壳包：同一 tag + 不跟踪的构建产物
    if include_win_prebuilt:
        extra_dir = ROOT if build_win_shell else out_dir / "win-build"
        extra = {rel: extra_dir / rel for rel in WIN_EXTRA}
        missing = [rel for rel, path in extra.items() if not path.is_file()]
        if missing:
            raise SystemExit("Windows 预编译包缺少构建产物：" + ", ".join(missing)
                             + "；先在 Windows 上编好（或加 --build-win-shell）再试。")
        results.append(release_pack.pack(release_tag, out_dir=out_dir, name=prebuilt,
                                         extra_files=extra))
    # 3. Linux 安装源码包（linux 分支 tag；作为同一 Release 的第三个资产）
    results.append(release_pack.pack(linux_tag, out_dir=out_dir, name=linux_pkg))
    manifest = {
        "release_tag": release_tag, "linux_tag": linux_tag,
        "assets": [{"name": r["path"].name, "bytes": r["bytes"], "sha256": r["sha256"]}
                   for r in results],
    }
    (out_dir / f"TLH-{release_tag}-release-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="构建 TLH 混合发布包（Windows 预编译 + 各平台源码）")
    ap.add_argument("--release-tag", default=DEFAULT_RELEASE_TAG,
                    help="main 上的 Release tag（默认 v0.3.0）；同 Release 挂三个资产")
    ap.add_argument("--linux-tag", default=DEFAULT_LINUX_TAG)
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--build-win-shell", action="store_true",
                    help="先编译 Windows 外壳（需要 Windows、csc、chat-app/lib WebView2 DLL）")
    ap.add_argument("--no-win-prebuilt", action="store_true",
                    help="只打源码包（Linux/无 Windows 构建环境时用）")
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir) if args.out_dir else None
    results = build_assets(out_dir, release_tag=args.release_tag, linux_tag=args.linux_tag,
                           build_win_shell=args.build_win_shell,
                           include_win_prebuilt=not args.no_win_prebuilt)
    for r in results:
        print(f"{r['path'].name}  {r['bytes']} B  sha256 {r['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
