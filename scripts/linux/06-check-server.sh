#!/usr/bin/env bash
# ============================================================
#  06-check-server.sh —— 服务状态诊断 + 补测
#
#  上一轮日志显示：model loaded / listening on 127.0.0.1:8080
#  说明 llama-server 本身起来了，是「健康检查那一步」没通过。
#  这个脚本查：进程还在不在、端口有没有在听、curl 有没有、有没有代理变量。
#
#  端口不写死：推理服务读 conf [server] port（默认 8080，可用 LLAMA_SERVER_PORT 覆盖）；
#  面板读 LLAMA_PANEL_PORT（默认 8090）。配置位置可用 LLAMA_PANEL_CONF 覆盖。
# ============================================================
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." 2>/dev/null && pwd || echo "$HOME/llama-local-light-harness")"
CONF="${LLAMA_PANEL_CONF:-$ROOT/scripts/llama.conf.ini}"
LOG="$ROOT/logs/llama-server.log"
ERR_LOG="$ROOT/logs/llama-server.err.log"
say() { printf "\n\033[36m== %s ==\033[0m\n" "$*"; }

# 读 conf 的 [section] key（与 start-llama.sh 的 gv 同口径：容忍 BOM、忽略注释、大小写不敏感）
conf_val() {
  local section="$1" key="$2" def="${3:-}" v
  [ -f "$CONF" ] || { printf '%s' "$def"; return; }
  v="$(awk -v sect="$section" -v k="$key" '
    { sub(/^\357\273\277/, "") }
    /^[[:space:]]*[#;]/ { next }
    /^[[:space:]]*\[/ {
      gsub(/^[[:space:]]*\[|\][[:space:]]*$/, "", $0)
      cur = tolower($0); next
    }
    {
      line = $0
      sub(/[[:space:]]+[#;].*$/, "", line)
      if (line ~ /^[[:space:]]*$/) next
      split(line, kv, "=")
      key = kv[1]; gsub(/^[[:space:]]+|[[:space:]]+$/, "", key)
      if (tolower(cur) == tolower(sect) && tolower(key) == tolower(k)) {
        val = substr(line, index(line, "=") + 1)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", val)
        print val; exit
      }
    }' "$CONF")"
  if [ -n "$v" ]; then printf '%s' "$v"; else printf '%s' "$def"; fi
}

PORT="${LLAMA_SERVER_PORT:-$(conf_val server port 8080)}"
PANEL_PORT="${LLAMA_PANEL_PORT:-8090}"
PANEL_TOKEN="$(conf_val panel token "")"

say "1. 进程"
if pgrep -af 'llama-server' >/dev/null 2>&1; then
  pgrep -af 'llama-server'
else
  echo "  没有 llama-server 进程（说明启动后又退出了）"
fi

say "2. 端口监听"
if command -v ss >/dev/null 2>&1; then
  ss -ltn 2>/dev/null | grep -E ":$PORT\b" || echo "  $PORT 没有在监听"
else
  echo "  没有 ss 命令"
fi

say "3. 工具与代理"
printf "  curl: "; command -v curl || echo "缺失！"
printf "  wget: "; command -v wget || echo "缺失"
echo "  代理相关环境变量："
env | grep -i -E 'proxy|PROXY' || echo "    无"

say "4. 健康检查（绕过代理）"
code="000"
if command -v curl >/dev/null 2>&1; then
  code=$(curl -s -o /dev/null -w '%{http_code}' --noproxy '*' --max-time 8 "http://127.0.0.1:$PORT/health")
  echo "  /health -> HTTP $code"
else
  echo "  没有 curl，用 bash 自带 /dev/tcp 试："
  (exec 3<>/dev/tcp/127.0.0.1/$PORT && printf 'GET /health HTTP/1.0\r\n\r\n' >&3 && head -1 <&3) 2>/dev/null || echo "  连接失败"
fi

say "5. 面板（控制台）"
# 面板设了 [panel] token（L1 自动生成或显式配置）时 /api/state 要带口令；
# 口令只进请求头，不打印到输出/日志；没有 token 时请求与以前完全一样。
panel_state() {
  if [ -n "$PANEL_TOKEN" ]; then
    curl -sf --noproxy '*' --max-time 5 -H "X-Panel-Token: $PANEL_TOKEN" "http://127.0.0.1:${PANEL_PORT}/api/state"
  else
    curl -sf --noproxy '*' --max-time 5 "http://127.0.0.1:${PANEL_PORT}/api/state"
  fi
}
panel_tmp="$(mktemp)"
if panel_state > "$panel_tmp" 2>/dev/null; then
  if command -v python3 >/dev/null 2>&1; then
    python3 - "$panel_tmp" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception as e:                    # noqa: BLE001
    print("   解析失败:", e)
    raise SystemExit
pool = d.get("pool") or {}
inst = pool.get("instances") or {}
running = ["%s:%s" % (k, v.get("port")) for k, v in inst.items() if v.get("running")]
job = d.get("job") or {}
print("   面板   : ok  platform=%s  running=%s  active=%s"
      % (d.get("platform"), d.get("running"), d.get("active")))
print("   常驻   : enabled=%s  models=%s  ports=%s"
      % (pool.get("enabled"), pool.get("models"), pool.get("ports")))
print("   实例   : %s" % (", ".join(running) or "（无）"))
print("   任务   : kind=%s running=%s" % (job.get("kind"), job.get("running")))
PY
  else
    echo "  （没有 python3，原始响应前 400 字节）"
    head -c 400 "$panel_tmp"; echo
  fi
else
  echo "   面板 ${PANEL_PORT} 没响应：面板不是 systemd 服务（由 scripts/open-panel.sh 拉起，日志 $ROOT/logs/panel.log）"
  echo "   llama-server 的服务单元是：systemctl --user status tlh-server"
fi
rm -f "$panel_tmp"

say "6. 如果健康检查通过，做一次对话"
if [ "$code" = "200" ]; then
  echo "  服务正常。下面这条回答能说明整条链路通了（思考模型的正文可能落在 reasoning_content）："
  # max_tokens 要 > --reasoning-budget（本机 conf 里是 512），否则思考块把额度吃光、
  # finish_reason 永远停在 length、正文一直是空的（60 和 256 都实测撞过）
  resp_tmp="$(mktemp)"
  curl -s --noproxy '*' -X POST "http://127.0.0.1:$PORT/v1/chat/completions" \
    -H 'Content-Type: application/json' \
    -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"max_tokens":700,"stream":false}' \
    > "$resp_tmp"
  if command -v python3 >/dev/null 2>&1; then
    python3 - "$resp_tmp" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:                          # noqa: BLE001
    print("  （解析失败，原始响应前 400 字节）")
    print(open(sys.argv[1], encoding="utf-8", errors="replace").read()[:400])
    raise SystemExit
ch = (d.get("choices") or [{}])[0]
msg = ch.get("message") or {}
content = (msg.get("content") or "").strip()
reason = (msg.get("reasoning_content") or msg.get("reasoning") or "").strip()
print("  finish_reason:", ch.get("finish_reason"))
if content:
    print("  回答:", content[:300])
elif reason:
    print("  回答:（正文为空，token 花在思考上；下面给思考块开头）")
    print("  思考:", reason[:300])
else:
    print("  回答:（空响应）")
use = d.get("usage") or {}
tim = d.get("timings") or {}
print("  tokens: prompt=%s completion=%s  %.1f tok/s"
      % (use.get("prompt_tokens"), use.get("completion_tokens"),
         tim.get("predicted_per_second") or 0.0))
PY
  else
    head -c 700 "$resp_tmp"; echo
  fi
  rm -f "$resp_tmp"
  echo
  echo "  显存："
  nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>/dev/null
  exit 0
fi

say "7. 没通过，看日志尾部"
tail -25 "$LOG" 2>/dev/null || tail -25 "$ERR_LOG" 2>/dev/null \
  || echo "  没有日志文件（找过 $LOG 和 $ERR_LOG）"

say "8. 处理建议"
cat <<EOT
  - 若「进程」显示还在、端口也在听，但 health 不是 200：
      可能是请求被代理拦了。试试： curl --noproxy '*' http://127.0.0.1:$PORT/health
      （端口取 conf [server] port，当前 $PORT）
  - 若没有进程：
      说明启动后退出，把日志尾部（第 7 节）发给我
  - 若没有 curl：
      sudo apt install -y curl
EOT
