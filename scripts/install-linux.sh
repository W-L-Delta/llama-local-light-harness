#!/usr/bin/env bash
# ============================================================
#  TL Harness · Linux 一键安装（clone + setup）
#
#  一条命令：
#     curl -fsSL --proto '=https' --tlsv1.2 https://raw.githubusercontent.com/W-L-Delta/llama-local-light-harness/linux/scripts/install-linux.sh | bash
#
#  参数会透传给 setup-linux.sh，例如：
#     ... | bash -s -- --backend vulkan
#
#  环境变量（TLH_* 优先；旧的 LLAMA_* 名称仍兼容）：
#     TLH_DIR / LLAMA_DIR       装到哪（默认 ~/llama-local-light-harness；
#                               旧默认 ~/llama-local 会自动迁到新目录）
#     TLH_REPO / LLAMA_REPO     仓库地址
#     TLH_BRANCH / LLAMA_BRANCH 分支（默认 linux）
#     TLH_REF / LLAMA_REF       固定到本仓库的某个 tag/commit（例如 v0.3.0，或分支名），
#                               默认等于分支名。注意：b12681 之类是 llama.cpp 的
#                               构建号，不是本仓库的 git ref，不要填在这里
#                               （llama.cpp 版本由 setup-linux.sh 按显卡自动选择）。
#
#  安全提示：这条命令会执行远端脚本。想更稳就先下载、看一眼，再 bash 它：
#     curl -fsSL --proto '=https' -o install.sh <上面的 URL> && less install.sh && bash install.sh
# ============================================================
set -euo pipefail

REPO="${TLH_REPO:-${LLAMA_REPO:-https://github.com/W-L-Delta/llama-local-light-harness.git}}"
BRANCH="${TLH_BRANCH:-${LLAMA_BRANCH:-linux}}"
REF="${TLH_REF:-${LLAMA_REF:-$BRANCH}}"     # 可用 TLH_REF（兼容旧 LLAMA_REF）固定到 tag/commit

say()  { printf '%s\n' "$*"; }
die()  { printf '  XX  %s\n' "$*" >&2; exit 1; }

command -v git   >/dev/null || die "需要 git（apt install git）"
command -v curl  >/dev/null || die "需要 curl"

if [ -n "${TLH_DIR:-}" ] || [ -n "${LLAMA_DIR:-}" ]; then
  DIR="${TLH_DIR:-$LLAMA_DIR}"
else
  DIR="$HOME/llama-local-light-harness"
  OLD_DIR="$HOME/llama-local"
  if [ ! -e "$DIR" ] && [ -d "$OLD_DIR/panel" ] && [ -f "$OLD_DIR/scripts/setup-linux.sh" ]; then
    say "  迁移旧安装目录：$OLD_DIR -> $DIR"
    mv "$OLD_DIR" "$DIR" || die "迁移旧安装目录失败：$OLD_DIR -> $DIR"
  fi
fi
# 常见误用：把 llama.cpp 的构建号（b12681）当成仓库 ref。这里提前说清楚，
# 免得 git fetch 报一个看不懂的 "couldn't find remote ref"。
if printf '%s' "$REF" | grep -Eq '^b[0-9]+$'; then
  printf '  !! TLH_REF=%s 看起来是 llama.cpp 的构建号，不是本仓库的 git ref\n' "$REF" >&2
  printf '     本仓库请用 v0.3.x tag 或分支名（默认 %s）；llama.cpp 版本由 setup-linux.sh 自动选\n' "$BRANCH" >&2
  exit 2
fi
if [ -d "$DIR/.git" ]; then
  say "  已有仓库，更新到 $REF：$DIR"
  git -C "$DIR" fetch origin "$REF" --depth 1 || die "拉取失败：$REF（网络或 ref 不存在）"
  if [ "$REF" = "$BRANCH" ]; then
    # 正常分支：落回本地分支。直接 checkout FETCH_HEAD 会变成 detached HEAD，
    # 之后 git pull / git status 全是「not on any branch」（L-12）。
    git -C "$DIR" checkout -q -B "$BRANCH" FETCH_HEAD || die "切换到 $REF 失败"
  else
    # TLH_REF（兼容旧 LLAMA_REF）指定的是 tag/其它 ref：**不要改写本地 $BRANCH**（审计 P3-11）。
    # 以前 checkout -B "$BRANCH" 会把本地分支强指到这个 tag，之后 git pull 分叉且不提示。
    git -C "$DIR" checkout -q --detach FETCH_HEAD || die "切换到 $REF 失败"
    say "  已按 TLH_REF 检出 $REF（detached HEAD）；要回分支：git -C \"$DIR\" checkout $BRANCH"
  fi
else
  say "  克隆到 $DIR（ref $REF）"
  git clone --depth 1 --branch "$REF" "$REPO" "$DIR" || die "克隆失败：$REPO ($REF)"
fi

exec bash "$DIR/scripts/setup-linux.sh" "$@"
