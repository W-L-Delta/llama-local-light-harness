#!/usr/bin/env bash
# update-linux.sh —— 更新「已经装好」的 TLH（v0.2.5+），只换代码，不碰配置/数据/模型/二进制
#
#   bash scripts/update-linux.sh                 # 自动找安装目录（默认 ~/llama-ui）
#   bash scripts/update-linux.sh ~/tlh --dry-run # 只看会改什么
#   bash scripts/update-linux.sh ~/tlh --restart # 更新后重启面板服务
#
# 背景：Linux 上没有代理，GitHub 拉不动；代码从 D 盘（已挂载）拷过来即可，
# 不需要联网、不需要重跑 setup，也不会覆盖 scripts/llama.conf.ini 和 panel/data。
set -uo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${1:-$HOME/llama-ui}"
DRY=0
RESTART=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --restart) RESTART=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
  esac
done
case "$TARGET" in --*) TARGET="$HOME/llama-ui" ;; esac

[ -d "$TARGET/panel" ] || { echo "目标不像 TLH 安装目录（缺 panel）：$TARGET" >&2; exit 2; }
[ -d "$SRC/panel" ] || { echo "源不像仓库：$SRC" >&2; exit 2; }

EXCLUDES=(
  --exclude '.git' --exclude 'bin' --exclude 'models' --exclude 'logs'
  --exclude 'panel/data' --exclude 'panel/backups'
  --exclude '__pycache__' --exclude '.ruff_cache' --exclude '.pytest_cache'
  --exclude '*.log' --exclude 'llama.conf.ini' --exclude 'llama.conf.local.ini'
  --exclude 'chat-app/tlh.exe' --exclude 'chat-app/lib'
)
echo "源    : $SRC"
echo "目标  : $TARGET"
before="$(grep -c 'id="launchCard"' "$TARGET/panel/ui.html" 2>/dev/null || true)"

if command -v rsync >/dev/null 2>&1; then
  if [ "$DRY" = 1 ]; then
    rsync -a --dry-run --itemize-changes "${EXCLUDES[@]}" "$SRC/" "$TARGET/" | sed -n '1,40p'
  else
    rsync -a "${EXCLUDES[@]}" "$SRC/" "$TARGET/" || exit 1
  fi
else
  # 没有 rsync：逐文件复制（仍然不删目标里多出来的文件）
  if [ "$DRY" = 1 ]; then
    echo "（没有 rsync：只报告，不复制）"
    ( cd "$SRC" && find . -type f ) | sed -n '1,5p'
  else
    ( cd "$SRC" && tar -cf - \
        --exclude='.git' --exclude='bin' --exclude='models' --exclude='logs' \
        --exclude='panel/data' --exclude='panel/backups' \
        --exclude='__pycache__' --exclude='*.log' --exclude='llama.conf.ini' \
        --exclude='chat-app/tlh.exe' . ) | ( cd "$TARGET" && tar -xf - ) || exit 1
  fi
fi

if [ "$DRY" = 0 ]; then
  python3 -m compileall -q "$TARGET/panel" || { echo "面板语法检查失败" >&2; exit 1; }
  after="$(grep -c 'id="launchCard"' "$TARGET/panel/ui.html" 2>/dev/null || true)"
  echo "更新完成（launchCard: ${before:-0} -> ${after:-0}）"
  if [ "$RESTART" = 1 ]; then
    if systemctl --user list-unit-files 2>/dev/null | grep -q '^tlh-server.service'; then
      systemctl --user restart tlh-server.service && echo "已重启 tlh-server.service"
    else
      echo "没找到 tlh-server.service；手动重启面板：bash $TARGET/scripts/open-panel.sh"
    fi
  else
    echo "下一步：systemctl --user restart tlh-server.service（或 bash $TARGET/scripts/open-panel.sh）"
  fi
fi
