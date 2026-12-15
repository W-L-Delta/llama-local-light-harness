#!/usr/bin/env bash
# ============================================================
#  run.sh —— 固定入口：跑一个步骤脚本
#
#      bash scripts/linux/run.sh 06-check-server.sh
#
#  受支持的步骤（scripts/linux/ 下，不带参数运行会动态列出）：
#      06-check-server.sh   服务自检（只读）
#
#  旧的 UI 同步步骤已删除；开发同步用 scripts/sync-install.ps1（Windows）
#  或 scripts/sync-linux-from-win.sh（Linux）。
#
#  审计 P3-10 之后的行为：
#    * 不再「每次运行都原地 sed + mv 覆盖所有 .sh」——只在目标脚本确实带 CRLF
#      且可写时修它，否则用临时副本跑，仓库/安装目录保持干净；
#    * 报告写到用户状态目录（$XDG_STATE_HOME/tlh），不再往共享盘根目录丢文件。
# ============================================================
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}"
OUT_DIR="$STATE/tlh"

# 修 CRLF：能就地写就就地修；写不了就产出临时副本（不碰原文件）。
prepare_script() {
  local f="$1"
  [ -f "$f" ] || { printf '%s' "$f"; return 0; }
  if ! grep -q $'\r' "$f" 2>/dev/null; then
    printf '%s' "$f"; return 0
  fi
  local tmp
  tmp="$(mktemp "${TMPDIR:-/tmp}/tlh-step-XXXXXX.sh")"
  if sed 's/\r$//' "$f" > "$tmp" 2>/dev/null; then
    chmod +x "$tmp" 2>/dev/null || true
    if [ -w "$f" ]; then
      # 可写时顺手修掉原文件（下一次就不用再转），失败也不影响本次执行
      cp -f "$tmp" "$f" 2>/dev/null && echo "  （已修正 CRLF：$(basename "$f")）" >&2
    else
      echo "  （原脚本只读且含 CRLF，改用临时副本执行）" >&2
    fi
    printf '%s' "$tmp"
  else
    rm -f "$tmp"
    printf '%s' "$f"
  fi
}

echo "脚本目录: $HERE"
echo "报告目录: $OUT_DIR"
echo

STEP="${1:-}"
if [ -z "$STEP" ]; then
  printf "用法: bash run.sh <步骤脚本名>\n"
  printf "\n可用步骤：\n"
  ls "$HERE"/*.sh 2>/dev/null | sed "s#.*/##" | grep -v "^run.sh$" | sed "s/^/  /"
  exit 2
fi

SCRIPT="$HERE/$STEP"
if [ ! -f "$SCRIPT" ]; then
  echo "找不到步骤脚本：$STEP" >&2
  echo "不带参数运行 run.sh 可以列出可用步骤" >&2
  exit 2
fi

RUN_SCRIPT="$(prepare_script "$SCRIPT")"
mkdir -p "$OUT_DIR" || {
  echo "无法创建报告目录：$OUT_DIR" >&2
  exit 1
}
OUT="$OUT_DIR/step-report.txt"

echo ">>> 执行: $STEP"
bash "$RUN_SCRIPT" 2>&1 | tee "$OUT"
rc=${PIPESTATUS[0]}

# 再按步骤名存一份：以后跑别的步骤不会把这次的结果覆盖掉
cp -f "$OUT" "$OUT_DIR/step-report-${STEP%.sh}.txt" 2>/dev/null \
  && echo "  另存: $OUT_DIR/step-report-${STEP%.sh}.txt"

# 临时副本用完即删（原脚本没被改动过）
case "$RUN_SCRIPT" in
  "${TMPDIR:-/tmp}"/tlh-step-*) rm -f "$RUN_SCRIPT" 2>/dev/null || true ;;
esac

echo
echo "报告已写入: $OUT"
exit "$rc"
