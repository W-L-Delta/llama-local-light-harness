#!/usr/bin/env bash
# start-llama-common.sh —— Linux 启动脚本的通用函数（由 scripts/start-llama.sh 在设好
# SCRIPT_DIR/ROOT/CONF/LOGS/PID_FILE/... 与 UNIT_* 变量之后 source）。
# 拆出来只为让 start-llama.sh 保持 <=600 行（tests/test_module_sizes.py）；不单独执行。
# 依赖调用方已定义：ROOT/CONF/LOGS/PID_FILE/OUT_LOG/ERR_LOG/GUARD_LOG/LOCK_FILE/CONFIG_HOME/
# UNIT_NAME/UNIT_STAMP/UNIT_START_TIMEOUT/UNIT_HEALTH_TIMEOUT/WAIT_READY_TIMEOUT。

say()  { printf '%s\n' "$*"; }
ok()   { printf '  OK  %s\n' "$*"; }
warn() { printf '  !!  %s\n' "$*"; }
die()  { printf '  XX  %s\n' "$*" >&2; exit 1; }
guard(){ printf '%s  %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$GUARD_LOG"; }

# ------------------------------------------------------------ 模型加载共享租约
# 保活/手动/面板启动都会走到这里；拉起 llama-server 前在共享账本登记一次模型加载
# 租约，就绪或失败后立即释放（记录另有 TTL 兜底）。找不到 Python/助手或准入失败时
# 拒绝启动并留出明确告警，而不是绕过资源治理。
model_lease_python() {
  local candidate
  for candidate in "${PYTHON:-}" python3 python; do
    [ -n "$candidate" ] || continue
    command -v "$candidate" >/dev/null 2>&1 && { printf '%s' "$candidate"; return 0; }
  done
  return 1
}

invoke_model_lease() {  # action role lease_id format
  local action="$1" role="${2-}" lease_id="${3-}" format="${4-json}"
  local py helper
  py="$(model_lease_python)" || return 2
  helper="${TLH_MODEL_LEASE_HELPER:-$ROOT/panel/resource_lease_cli.py}"
  [ -f "$helper" ] || return 2
  local -a args=("$helper" "$action" "--conf" "$CONF" "--origin" "launcher" "--format" "$format")
  [ -n "$role" ] && args+=("--role" "$role")
  [ -n "$lease_id" ] && args+=("--lease-id" "$lease_id")
  "$py" "${args[@]}"
}

acquire_model_load_lease() {  # role -> lease_id
  local role="$1" lease_id
  if ! lease_id="$(invoke_model_lease acquire "$role" "" id)"; then
    warn "模型加载资源准入未通过，未启动 llama-server"
    guard "model-lease denied role=$role"
    return 1
  fi
  if [ -z "$lease_id" ]; then
    warn "模型加载租约助手没有返回 lease_id，未启动 llama-server"
    guard "model-lease denied role=$role reason=no-lease-id"
    return 1
  fi
  printf '%s' "$lease_id"
}

release_model_load_lease() {  # lease_id
  local lease_id="${1:-}"
  [ -n "$lease_id" ] || return 0
  invoke_model_lease release "" "$lease_id" json >/dev/null 2>&1 || true
}

# ------------------------------------------------------------ 启动互斥
# start / switch / ensure / restart 以及 stop / instance-* 可能同时被面板保活、
# open-panel.sh、手动命令触发，全部走同一把文件锁串行化，避免两只手各拉一份
# llama-server 抢同一个端口，或「停实例」和「起实例」交叉把 PID/端口写乱。
# 前提：flock 可用（Linux 默认都有）；没有 flock 时退回无锁，行为与旧版一致。
# 短等待：flock -w 30 等不到才失败（不会无限阻塞）。
_LOCK_HELD=0
acquire_lock() {
  [ "$_LOCK_HELD" = "1" ] && return 0
  command -v flock >/dev/null 2>&1 || return 0
  # 先探测锁文件可写（避免 exec 重定向失败时非交互 shell 直接退出）
  if ! : >"$LOCK_FILE" 2>/dev/null; then
    warn "锁文件不可写：$LOCK_FILE，不加锁继续"
    return 0
  fi
  exec 9>>"$LOCK_FILE"
  local rc=0
  flock -w 30 9 2>/dev/null || rc=$?
  if [ "$rc" -eq 0 ]; then
    _LOCK_HELD=1
    return 0
  fi
  if [ "$rc" -eq 1 ]; then
    warn "另一个启动操作正在进行中（锁 $LOCK_FILE），本次跳过"
    return 1
  fi
  warn "flock 不可用（rc=$rc），不加锁继续"
  return 0
}

# ------------------------------------------------------------ 配置读取
# gv <section> <key> <default>
gv() {
  local section="$1" key="$2" def="${3:-}"
  [ -f "$CONF" ] || { printf '%s' "$def"; return; }
  local v
  v="$(awk -v sect="$section" -v k="$key" '
    { sub(/^\357\273\277/, "") }        # 容忍 UTF-8 BOM：Windows 编辑器带 BOM 保存时 [section] 会匹配不上
    /^[[:space:]]*[#;]/ { next }
    /^[[:space:]]*\[/ {
      gsub(/^[[:space:]]*\[|\][[:space:]]*$/, "", $0)
      cur = tolower($0); next
    }
    {
      line = $0
      sub(/[[:space:]]+[#;].*$/, "", line)          # 行内注释只认「空白 + #/;」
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

# 先看角色自己的段，没有再回落到全局段
gvr() {  # gvr <role-section> <fallback-section> <key> <default>
  local role="$1" fb="$2" key="$3" def="${4:-}"
  local v=""
  [ "$role" != "$fb" ] && v="$(gv "$role" "$key" "")"
  [ -n "$v" ] && { printf '%s' "$v"; return; }
  gv "$fb" "$key" "$def"
}

# conf 布尔（W7-07）：卡段优先、回落 [server]；写成 true/1/yes/on 才算开
conf_bool() {  # conf_bool <role-section> <key>
  local v; v="$(gvr "$1" server "$2" 'false')"
  case "${v,,}" in true|1|yes|on) return 0 ;; *) return 1 ;; esac
}

# extra_args 里是否已经手写了某个 flag（W3-06 / W7-10：手写优先，不再重复生成）
extra_has() {  # extra_has <combined-extra> <extended-regex>
  printf '%s' "$1" | grep -Eq "$2"
}

# ------------------------------------------------------------ LoRA 启动参数
# 已启用 LoRA（卡段 lora_enabled 非空）时，调用 panel/lora_cli.py 生成 --lora-scaled；
# 与 Windows 启动器（start-llama-common.ps1 的 Get-LoraArgs）同一助手、同一 argv。
# 无启用项直接返回（不要求 Python/helper/可执行文件，保持旧行为）；任何失败都 die，
# 绝不静默省略已启用 LoRA。Python/helper/文件/构建不支持的明确错误由助手输出。
_TLH_LORA_APPLIED=0
append_lora_args() {
  [ "${_TLH_LORA_APPLIED:-0}" = "1" ] && return 0
  local role="${ROLE_NAME:-${INSTANCE_ROLE:-$(gv models active base)}}"
  local section
  if [ "$role" = "base" ]; then section="gpu"; else section="$role"; fi
  local enabled
  enabled="$(gv "$section" lora_enabled '')"
  if [ -z "$enabled" ]; then
    _TLH_LORA_APPLIED=1
    return 0
  fi
  local helper="${TLH_LORA_HELPER:-$ROOT/panel/lora_cli.py}"
  [ -f "$helper" ] || die "已启用 LoRA，但找不到 LoRA 参数助手：$helper（已拒绝启动）"
  local py
  py="$(model_lease_python)" || die "已启用 LoRA，但找不到 Python，无法生成/校验 LoRA 启动参数（已拒绝启动）"
  local server
  server="$(find_server)" || die "已启用 LoRA，但找不到 llama-server，无法探测 LoRA 支持（已拒绝启动）"
  local out rc
  out="$("$py" "$helper" args --conf "$CONF" --role "$role" --exe "$server" --format lines)" || {
    rc=$?
    die "已启用 LoRA，但 LoRA 参数校验/生成失败（exit ${rc:-1}）（已拒绝启动）"
  }
  local line
  while IFS= read -r line; do
    [ -n "$line" ] && ARGS+=("$line")
  done <<< "$out"
  _TLH_LORA_APPLIED=1
  return 0
}

# build_args 定义在 Linux-only 的 start-llama.sh（共享文件不改它）：用 RETURN trap 在其返回后
# 追加 LoRA 参数，让 --print-args / do_start / do_foreground（含保活、常驻实例、systemd 前台）
# 全部走同一套参数。set -T 让 RETURN trap 被函数继承；trap 只在 build_args 返回时动作。
if [ -n "${BASH_VERSION:-}" ]; then
  set -T
  _tlh_lora_after_build() {
    if [ "${FUNCNAME[1]:-}" = "build_args" ]; then
      append_lora_args || die "LoRA 启动参数注入失败（已拒绝启动）"
    fi
  }
  trap '_tlh_lora_after_build' RETURN
fi

# ------------------------------------------------------------ 运行态判断
health_ok() {
  local port; port="${INSTANCE_PORT:-$(gv server port 8080)}"
  curl -fsS --max-time 3 "http://127.0.0.1:$port/health" >/dev/null 2>&1
}

# 是否由 systemd 单元管理（先看系统级、再看个人级）。
# activating / reloading / deactivating 也算「正在处理」：此时健康检查还没通过，
# 绝不能再用 --ensure 手动拉一份去抢端口，否则会空等 240 秒并和 systemd 打架。
systemd_unit_state() {
  command -v systemctl >/dev/null 2>&1 || return 1
  local st
  # 先个人级：安装脚本装的就是个人级单元。早期排障脚本可能留下同名系统级单元，
  # 那个放在后面兜底——否则一个外来的 enabled 单元能把「该不该手动拉起」判死。
  st="$(systemctl --user is-active "$UNIT_NAME" 2>/dev/null || true)"
  case "$st" in active|activating|reloading|deactivating) printf '%s' "$st"; return 0 ;; esac
  st="$(systemctl is-active "$UNIT_NAME" 2>/dev/null || true)"
  case "$st" in active|activating|reloading|deactivating) printf '%s' "$st"; return 0 ;; esac
  return 1
}

# 个人级单元是否「装着且由 systemd 管着」：只有这种时候启停才该走 systemctl。
# 先看单元文件（安装脚本装的是 $XDG_CONFIG_HOME/systemd/user 或 ~/.config/systemd/user），
# 再看状态——没装 / 被 mask / 连不上 user bus 时返回 1，回退到脚本自己的 PID 路径。
user_unit_running() {
  local unit_file="$CONFIG_HOME/systemd/user/$UNIT_NAME.service"
  [ -f "$unit_file" ] || return 1
  command -v systemctl >/dev/null 2>&1 || return 1
  local st fstate
  st="$(systemctl --user is-active "$UNIT_NAME" 2>/dev/null || true)"
  case "$st" in active|activating|reloading|deactivating) : ;; *) return 1 ;; esac
  # 被 mask 的单元 systemd 会拒绝 restart：此时必须回退 PID 路径。否则「mask 后
  # 面板仍能切换模型」的 P0 验收会挂——单元还是 active，但 stop/restart 直接报错。
  fstate="$(systemctl --user show -p UnitFileState --value "$UNIT_NAME" 2>/dev/null || true)"
  case "$fstate" in masked|masked-runtime) return 1 ;; esac
  return 0
}

# 个人级单元「装好了、可以交给 systemd 管」：单元文件在、没被 mask、user bus 可用。
# 与 user_unit_running 的区别是**不看 is-active**——inactive / failed 正是要接手的状态
# （安装脚本只 enable 不 start、或操作者 systemctl --user stop 过），不交给 systemd 就会
# 手动拉起第二份、让服务逃出托管。没装单元 / 被 mask / 连不上 user bus 时返回 1。
user_unit_installed() {
  local unit_file="$CONFIG_HOME/systemd/user/$UNIT_NAME.service"
  [ -f "$unit_file" ] || return 1
  command -v systemctl >/dev/null 2>&1 || return 1
  local fstate
  fstate="$(systemctl --user show -p UnitFileState --value "$UNIT_NAME" 2>/dev/null || true)"
  # 空输出 = systemd 不认识这个单元（或连不上 user bus）：别赌，回退脚本自己的路径
  [ -n "$fstate" ] || return 1
  case "$fstate" in masked|masked-runtime) return 1 ;; esac
  return 0
}

reset_failed_unit() {
  command -v systemctl >/dev/null 2>&1 || return 0
  systemctl --user reset-failed "$UNIT_NAME.service" >/dev/null 2>&1 || true
}

running_pid() {
  [ -f "$PID_FILE" ] || return 1
  local pid; pid="$(cat "$PID_FILE" 2>/dev/null)"
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  # 身份校验：PID 会被复用，只有确实是 llama-server 才算
  if [ -r "/proc/$pid/comm" ]; then
    case "$(cat "/proc/$pid/comm" 2>/dev/null)" in
      llama-server*) : ;;
      *) return 1 ;;
    esac
  fi
  printf '%s' "$pid"
}

find_server() {
  local c pref configured p
  # [llama] server_exe：非空时严格使用该文件；找不到/不可执行直接失败，不回退。
  configured="$(gv llama server_exe '')"
  configured="${configured%\"}"; configured="${configured#\"}"
  configured="${configured%\'}"; configured="${configured#\'}"
  if [ -n "$configured" ]; then
    p="$configured"
    case "$configured" in
      "~") p="$HOME" ;;
      "~/"*) p="$HOME/${configured#\~/}" ;;
      *) [ "${configured#/}" = "$configured" ] && p="$ROOT/$configured" ;;
    esac
    # S-03：必须是常规文件 + 可执行位。目录在 POSIX 上也有 x 位，旧写法 [ -x "$p" ]
    # 会把目录当 llama-server 打印出来（--print-server 返回 0），实际启动才失败。
    if [ -f "$p" ] && [ -x "$p" ]; then
      printf '%s' "$p"; return 0
    fi
    warn "配置的 [llama] server_exe 不可用（需要常规文件且有可执行权限）：$configured（解析为 $p）" >&2
    return 1
  fi
  # 优先安装时选的后端（setup-linux.sh 写进 [gpu] backend）
  pref="$(gv gpu backend '')"
  if [ -n "$pref" ] && [ -f "$ROOT/bin/$pref/llama-server" ] && [ -x "$ROOT/bin/$pref/llama-server" ]; then
    printf '%s' "$ROOT/bin/$pref/llama-server"; return 0
  fi
  for c in "$ROOT"/bin/*/llama-server "$ROOT/bin/llama-server" "$ROOT/bin/build/bin/llama-server"; do
    [ -f "$c" ] && [ -x "$c" ] && { printf '%s' "$c"; return 0; }
  done
  c="$(command -v llama-server 2>/dev/null || true)"
  if [ -n "$c" ] && [ -f "$c" ] && [ -x "$c" ]; then
    printf '%s' "$c"; return 0
  fi
  return 1
}

# ------------------------------------------------------------ 模型路径容错
# 配置里可能留着 Windows 相对路径（models\xxx.gguf）、Windows 绝对路径
# （D:\llama.cpp\models\xxx.gguf）或过期路径。依次尝试：原样 / 反斜杠转正斜杠 /
# ROOT 相对 / Windows 盘挂载点（默认 ~/WinD，可用 WIN_ROOT 覆盖）/ 盘符映射 /
# 按文件名兜底。
resolve_model() {
  local m="$1" n c rest
  n="${m//\\//}"
  for c in "$m" "$n" "$ROOT/$n"; do
    [ -f "$c" ] && { printf '%s' "$c"; return 0; }
  done
  # Windows 绝对路径：D:/llama.cpp/models/x.gguf → $WIN_ROOT/llama.cpp/models/x.gguf
  #（WinD 通常是 D: 盘的挂载点；盘符不同也按同一挂载点映射，找得到就算）
  local win_root="${WIN_ROOT:-$HOME/WinD}"
  if [[ "$n" =~ ^[A-Za-z]:/(.*)$ ]]; then
    rest="${BASH_REMATCH[1]}"
    for c in "$win_root/$rest" "$HOME/WinD/$rest" "$ROOT/$rest"; do
      [ -f "$c" ] && { printf '%s' "$c"; return 0; }
    done
  fi
  # 兜底：Windows 盘挂载点下的相对路径 / 按文件名在 models 里找
  for c in "$HOME/WinD/llama.cpp/$n" \
           "$HOME/WinD/llama.cpp/models/$(basename "$n")" "$ROOT/models/$(basename "$n")"; do
    [ -f "$c" ] && { printf '%s' "$c"; return 0; }
  done
  return 1
}


# ------------------------------------------------------------ 动作
# wait_ready [子进程 PID]
# 每轮除了 /health，还检查子进程是否已经退出：模型路径写错、参数不认识、缺 .so 时
# llama-server 会「秒退」，旧版照样空等满 LLAMA_WAIT_READY_TIMEOUT（默认 240s）才报错。
# 返回：0 = 就绪；1 = 等满超时；2 = 子进程已退出（调用方立即失败并 tail 日志）。
wait_ready() {
  local child_pid="${1:-}"
  local port; port="${PORT:-${INSTANCE_PORT:-$(gv server port 8080)}}"
  local tries=$(( WAIT_READY_TIMEOUT / 2 )) i
  # LLAMA_WAIT_READY_TIMEOUT 允许设到 1 秒（测试/排障），此时也至少查一轮
  [ "$tries" -ge 1 ] || tries=1
  for i in $(seq 1 "$tries"); do
    if curl -fsS --max-time 2 "http://127.0.0.1:$port/health" >/dev/null 2>&1; then
      return 0
    fi
    if [ -n "$child_pid" ] && ! kill -0 "$child_pid" 2>/dev/null; then
      return 2
    fi
    sleep 2
  done
  return 1
}

do_start() {
  if running_pid >/dev/null; then
    ok "已在运行（PID $(running_pid)）"
    return 0
  fi
  if health_ok; then
    ok "端口已在服务（外部启动的 llama-server）"
    return 0
  fi

  local server; server="$(find_server)" || die "找不到可用的 llama-server（默认探测失败请运行 scripts/setup-linux.sh；配置了 [llama] server_exe 请检查路径与可执行权限）"
  _TLH_LORA_APPLIED=0
  build_args
  say "启动：$ROLE_NAME → $(basename "$MODEL_PATH")  (ctx=$CTX_SIZE, 端口 $PORT)"
  local model_lease_id
  if ! model_lease_id="$(acquire_model_load_lease "$ROLE_NAME")"; then
    return 1
  fi

  # shellcheck disable=SC2086
  # 日志轮转：超过 8MB 先挪一份，避免每次重启都清空历史
  for f in "$OUT_LOG" "$ERR_LOG"; do
    if [ -f "$f" ] && [ "$(stat -c%s "$f" 2>/dev/null || echo 0)" -gt 8388608 ]; then
      mv -f "$f" "$f.1" 2>/dev/null || true
    fi
  done
  export LD_LIBRARY_PATH="$(dirname "$server"):${LD_LIBRARY_PATH:-}"
  # 9>&-：别把 flock 的锁 fd 继承给常驻的 llama-server，否则锁会一直被它握着，
  # 之后的 --ensure / --stop 全被挡住。
  nohup "$server" "${ARGS[@]}" >>"$OUT_LOG" 2>>"$ERR_LOG" 9>&- &
  local pid=$!
  printf '%s\n' "$pid" > "$PID_FILE"
  guard "start pid=$pid role=$ROLE_NAME"

  local rc=0
  wait_ready "$pid" || rc=$?
  if [ "$rc" -eq 0 ]; then
    ok "就绪：http://127.0.0.1:$PORT （PID $pid）"
    release_model_load_lease "$model_lease_id"
    return 0
  fi
  if [ "$rc" -eq 2 ]; then
    # 进程秒退：别等满超时；PID 文件也要清掉，否则 --status 会显示「运行中」
    warn "启动失败：llama-server 已退出（PID $pid），不再等满 ${WAIT_READY_TIMEOUT}s"
    rm -f "$PID_FILE"
    guard "start failed pid=$pid exit"
  else
    warn "等了 ${WAIT_READY_TIMEOUT} 秒仍没就绪，看日志：$ERR_LOG"
    guard "start failed timeout"
  fi
  if [ -s "$OUT_LOG" ]; then
    say "    --- $OUT_LOG 末尾 ---"
    tail -n 15 "$OUT_LOG" 2>/dev/null | sed 's/^/      /'
  fi
  if [ -s "$ERR_LOG" ]; then
    say "    --- $ERR_LOG 末尾 ---"
    tail -n 15 "$ERR_LOG" 2>/dev/null | sed 's/^/      /'
  fi
  release_model_load_lease "$model_lease_id"
  return 1
}

do_foreground() {
  local server; server="$(find_server)" || die "找不到可用的 llama-server（默认探测失败请运行 scripts/setup-linux.sh；配置了 [llama] server_exe 请检查路径与可执行权限）"
  _TLH_LORA_APPLIED=0
  build_args
  say "前台运行：$ROLE_NAME → $(basename "$MODEL_PATH")  (端口 $PORT)"
  local model_lease_id
  if ! model_lease_id="$(acquire_model_load_lease "$ROLE_NAME")"; then
    die "模型加载资源准入未通过，未启动 llama-server"
  fi
  export LD_LIBRARY_PATH="$(dirname "$server"):${LD_LIBRARY_PATH:-}"
  # systemd 下没人替我们记 PID，也没人重定向日志，而面板的 PID / uptime / 上次生成速度
  # 全都读这两样。exec 换成 llama-server 后 PID 不变，所以 $$ 就是它。
  printf '%s\n' "$$" > "$PID_FILE"
  exec >>"$OUT_LOG" 2>>"$ERR_LOG" "$server" "${ARGS[@]}"
}

do_stop() {
  local pid
  # 单元 active 时先 kill 进程会被 Restart=on-failure 在 3 秒后拉回来，切换模型时
  # 新旧实例还会抢同一个端口（L-06）。交给 systemd 停；失败就报错，不要偷偷去 kill。
  if user_unit_running; then
    if systemctl --user stop "$UNIT_NAME" >/dev/null 2>&1; then
      rm -f "$PID_FILE" "$UNIT_STAMP"
      guard "stop unit=$UNIT_NAME"
      ok "已停止（systemd 单元 $UNIT_NAME）"
      return 0
    fi
    warn "systemctl --user stop $UNIT_NAME 失败；查：systemctl --user status $UNIT_NAME --no-pager"
    return 1
  fi
  if pid="$(running_pid)"; then
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -9 "$pid" 2>/dev/null || true
    rm -f "$PID_FILE"
    guard "stop pid=$pid"
    ok "已停止"
    return 0
  fi
  # 不是本脚本起的，按端口找
  local port; port="$(gv server port 8080)"
  if command -v fuser >/dev/null 2>&1; then
    fuser -k "${port}/tcp" 2>/dev/null && { ok "已停止占用 $port 的进程"; return 0; }
  fi
  ok "本来就没在跑"
}

do_status() {
  local port; port="$(gv server port 8080)"
  if pid="$(running_pid)"; then
    say "运行中（PID $pid，端口 $port）"
  elif health_ok; then
    say "运行中（外部进程，端口 $port）"
  else
    say "未运行"
    return 1
  fi
  curl -fsS --max-time 3 "http://127.0.0.1:$port/v1/models" 2>/dev/null | head -c 300
  echo
}

do_switch() {
  local role="$1" raw_model
  [ -f "$CONF" ] || die "配置不存在：$CONF"
  if [ "$role" = "base" ]; then
    raw_model="$(gv model model '')"
  else
    raw_model="$(gv model "$role" '')"
  fi
  [ -n "$raw_model" ] || die "未知模型角色：$role（[model] 里没有对应键）"
  resolve_model "$raw_model" >/dev/null || die "模型文件不存在：$raw_model（active 未改动）"
  # 改 [models] active（B-13：必须 utf-8-sig 读——带 BOM 的 conf 里 \ufeff 会让
  # ^\s*\[models\] 匹配不到，旧实现会在文件头再插一个 [models]，写出重复段；
  # 写回时保留原来的 BOM 与换行风格，面板/ps1 读到的 active 才和 sh 一致）。
  python3 - "$CONF" "$role" <<'PY'
import re, sys, pathlib
conf, role = sys.argv[1], sys.argv[2]
p = pathlib.Path(conf)
raw = p.read_bytes()
bom = raw.startswith(b"\xef\xbb\xbf")
s = raw.decode("utf-8-sig")             # 剥掉 BOM 再按行匹配（无 BOM 时等价 utf-8）
if re.search(r'(?m)^[ \t]*\[models\]', s):
    # 只改 [models] 段里的 active；用 \r? 保留 Windows 换行，不把整行换成 LF
    s = re.sub(r'(?m)^(active[ \t]*=[ \t]*).*?(\r?)$',
               lambda m: m.group(1) + role + m.group(2), s, count=1)
    if not re.search(r'(?m)^\s*active\s*=', s):
        s = re.sub(r'(?m)^(\[[ \t]*models[ \t]*\][ \t]*\r?)$',
                   lambda m: m.group(1) + ('\r\n' if m.group(1).endswith('\r') else '\n')
                   + 'active = ' + role, s, count=1)
else:
    s = "[models]\nactive = " + role + "\n\n" + s
p.write_bytes((b"\xef\xbb\xbf" if bom else b"") + s.encode("utf-8"))
PY
  ok "已切换到 $role"
  # 单元在管：restart 会重新读配置里的 [models] active，比「先 stop 再手动拉起」稳（L-06）
  if user_unit_running; then
    say "由 systemd 管理，改用 systemctl --user restart $UNIT_NAME"
    if ! systemctl --user restart "$UNIT_NAME" >/dev/null 2>&1; then
      die "systemctl --user restart $UNIT_NAME 失败；查：systemctl --user status $UNIT_NAME --no-pager"
    fi
    rm -f "$UNIT_STAMP"
    PORT="$(gv server port 8080)"
    if wait_ready; then
      ok "已就绪：http://127.0.0.1:$PORT"
      return 0
    fi
    warn "restart 已发出，但 ${WAIT_READY_TIMEOUT} 秒内没就绪；看日志：$ERR_LOG"
    warn "  journalctl --user -u $UNIT_NAME -n 50 --no-pager"
    return 1
  fi
  do_stop >/dev/null 2>&1 || true
  do_start
}
