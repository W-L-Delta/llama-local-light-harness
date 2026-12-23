#!/usr/bin/env bash
# 打开对话界面：确保控制台面板在跑，然后交给浏览器
#   --no-open  只把面板/推理服务拉起来，不打开浏览器（桌面入口先起面板用）
set -uo pipefail

NO_OPEN=0
for a in "$@"; do
  case "$a" in
    --no-open) NO_OPEN=1 ;;
    -h|--help) sed -n '2,4p' "$0"; exit 0 ;;
    *) printf '未知参数：%s\n' "$a" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${LLAMA_CPP_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"
PORT="${LLAMA_PANEL_PORT:-8090}"
URL="http://127.0.0.1:$PORT/chat"

up() { curl -fsS --max-time 2 "http://127.0.0.1:$PORT/api/ping" >/dev/null 2>&1; }

launch_panel() {
  mkdir -p "$ROOT/logs"
  nohup python3 "$ROOT/panel/app.py" --port "$PORT" \
    >>"$ROOT/logs/panel.log" 2>&1 &
  echo "$!" > "$ROOT/logs/panel.pid"
}

if ! up; then
  # 桌面图标 / open-tlh.sh / 手动可能同时进来：加锁避免 TOCTOU 起两个面板抢 8090
  # （审计 P3-12）。没有 flock 的环境退化为原行为。
  LOCK="${XDG_RUNTIME_DIR:-/tmp}/tlh-panel-${PORT}.lock"
  if command -v flock >/dev/null 2>&1; then
    (
      flock -n 9 || exit 0
      up || launch_panel
    ) 9>"$LOCK"
  else
    launch_panel
  fi
  for _ in $(seq 1 30); do up && break; sleep 0.4; done
fi

# 顺便确保推理服务在跑（面板起来后再拉起，避免抢锁）
bash "$ROOT/scripts/start-llama.sh" --ensure >/dev/null 2>&1 || true

if [ "$NO_OPEN" = 1 ]; then
  if up; then
    echo "面板已启动：$URL"
    exit 0
  fi
  echo "面板启动失败，日志：$ROOT/logs/panel.log" >&2
  exit 1
fi

# 自动登录：设了 [panel] token（L1 自动生成或显式）时，由面板 authguard 生成
# /?token=...&next=/chat；无 token 时就是原 /chat 地址。token 不打印到终端/日志。
LOGIN_URL="$(PYTHONPATH="$ROOT/panel" LLAMA_CPP_ROOT="$ROOT" python3 - "$PORT" <<'PY' 2>/dev/null || true
import sys
from core import authguard
port = sys.argv[1]
print(authguard.login_url("http://127.0.0.1:%s" % port, "/chat"))
PY
)"
[ -n "$LOGIN_URL" ] || LOGIN_URL="$URL"

opener=""
for c in xdg-open gio sensible-browser x-www-browser; do
  command -v "$c" >/dev/null 2>&1 && { opener="$c"; break; }
done

if [ -n "$opener" ]; then
  case "$opener" in
    xdg-open) xdg-open "$LOGIN_URL" >/dev/null 2>&1 & ;;
    gio)      gio open "$LOGIN_URL" >/dev/null 2>&1 & ;;
    *)        "$opener" "$LOGIN_URL" >/dev/null 2>&1 & ;;
  esac
else
  echo "控制台已启动：$URL （没找到浏览器；从桌面入口或重新运行 open-panel.sh 会自动登录）"
fi
