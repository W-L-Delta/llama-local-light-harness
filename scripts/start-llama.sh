#!/usr/bin/env bash
# ============================================================
#  TL Harness · Linux 启动脚本
#
#  用法：
#     ./scripts/start-llama.sh                 启动（已在跑则不动）
#     ./scripts/start-llama.sh --stop          停止
#     ./scripts/start-llama.sh --restart       重启（停止后重新拉起）
#     ./scripts/start-llama.sh --status        查看状态
#     ./scripts/start-llama.sh --ensure        只在没跑时拉起（装了 systemd 个人单元就交给 systemctl start）
#     ./scripts/start-llama.sh --ensure --force  排障用：跳过 systemd 状态判断，强制拉起
#     ./scripts/start-llama.sh --foreground    前台运行（给 systemd Type=simple 用）
#     ./scripts/start-llama.sh --print-server  只打印实际使用的 llama-server 后退出
#     ./scripts/start-llama.sh --base          切到 base 槽位并重启
#     ./scripts/start-llama.sh --<槽位名>      切到任意模型卡（含自建）

#
#  兼容 Windows 侧的调用风格（-Stop / -EnsureRunning / -Status / -Base …），
#  面板在不同平台下不用改参数名。
# ============================================================
set -uo pipefail

if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/$(id -u)" ]; then
  export XDG_RUNTIME_DIR="/run/user/$(id -u)"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${LLAMA_CPP_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"
CONF="${LLAMA_PANEL_CONF:-$ROOT/scripts/llama.conf.ini}"
LOGS="$ROOT/logs"
PID_FILE="$LOGS/llama-server.pid"
OUT_LOG="$LOGS/llama-server.log"
ERR_LOG="$LOGS/llama-server.err.log"
GUARD_LOG="$LOGS/guard.log"
LOCK_FILE="$LOGS/.start.lock"
# 个人级单元目录基准：与 setup-linux.sh、panel/core/systemd.py 用同一规则
# （XDG_CONFIG_HOME 优先，没设才用 ~/.config），否则装了单元也认不出来。
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
UNIT_NAME="tlh-server"
UNIT_STAMP="$LOGS/.unit-activating"     # 首次观测到 activating / active 但未就绪的时间
UNIT_START_TIMEOUT=90                   # 秒；activating 超过即异常，不再静默跳过
UNIT_HEALTH_TIMEOUT=240                 # 秒；active 但 /health 持续不通，超时后重启单元
# /health 轮询上限（秒）。默认 240 与旧版一致；测试/排障可用 LLAMA_WAIT_READY_TIMEOUT 缩短
WAIT_READY_TIMEOUT="${LLAMA_WAIT_READY_TIMEOUT:-240}"
case "$WAIT_READY_TIMEOUT" in ''|*[!0-9]*) WAIT_READY_TIMEOUT=240 ;; esac

mkdir -p "$LOGS"

say()  { printf '%s\n' "$*"; }
ok()   { printf '  OK  %s\n' "$*"; }
warn() { printf '  !!  %s\n' "$*"; }
die()  { printf '  XX  %s\n' "$*" >&2; exit 1; }
guard(){ printf '%s  %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$GUARD_LOG"; }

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

# ------------------------------------------------------------ 参数拼装
build_args() {
  local role section model alias
  # 多模型由「常驻」实现（每张卡一个实例、各自端口），不用 llama-server 的 router 模式
  role="${INSTANCE_ROLE:-$(gv models active base)}"
  if [ "$role" = "base" ]; then
    section="gpu"
    model="$(gv model model '')"
    alias="$(gv server alias '')"
  else
    # 内置的 qwen36/deepseek 与自建卡都按「同名段 + [model] 同名键」取
    section="$role"
    model="$(gv model "$role" '')"
    alias="$(gv server "alias_${role}" '')"
  fi

  [ -n "$model" ] || die "配置里 [model] 没写模型文件（当前角色 $role）"
  [ -n "$alias" ] || alias="llama"
  local raw_model="$model"
  model="$(resolve_model "$raw_model")" || {
    warn "找不到模型文件：$raw_model"
    warn "试过：$ROOT/$raw_model 等（原样 / 正斜杠 / ~/WinD 挂载点 / 盘符映射 / 按文件名）"
    warn "把 gguf 放进 models/ 并让配置写相对路径（models/x.gguf），或改 [model] 指向真实路径"
    die "模型文件不存在（当前角色 $role）"
  }

  local host port threads threads_batch batch_size ubatch_size cont_batching parallel ngl ctx ctk ctv fa reason mmproj
  host="$(gv server host 127.0.0.1)"
  port="$(gv server port 8080)"
  if [ -n "$INSTANCE_PORT" ]; then port="$INSTANCE_PORT"; fi
  threads="$(gvr "$section" server threads 8)"
  threads_batch="$(gvr "$section" server threads_batch '')"
  batch_size="$(gvr "$section" server batch_size '')"
  ubatch_size="$(gvr "$section" server ubatch_size '')"
  cont_batching="$(gvr "$section" server cont_batching 'true')"
  parallel="$(gvr "$section" server parallel 1)"
  ngl="$(gvr "$section" gpu n_gpu_layers 99)"
  ctx="$(gvr "$section" gpu ctx_size 8192)"
  # 思考长度上限（W2-11）：0 = 不限（-1）；非数字按 0 处理。
  # B-01：只有 base 卡兼容旧式 [model] think_max_tok（[gpu] 卡段优先）；自建卡只读自己的段。
  think_max="$(gv "$section" think_max_tok '')"
  if [ -z "$think_max" ] && [ "$role" = "base" ]; then think_max="$(gv model think_max_tok '')"; fi
  case "$think_max" in ''|*[!0-9]*) think_max=0 ;; esac
  CTX_SIZE="$ctx"
  ctk="$(gvr "$section" gpu cache_type_k 'q8_0')"
  ctv="$(gvr "$section" gpu cache_type_v 'q8_0')"
  fa="$(gvr "$section" gpu flash_attn on)"
  # 与 Windows 启动器一致：这两个值统一小写，避免同一份 conf 产出不同 argv
  ctk="${ctk,,}"; ctv="${ctv,,}"; fa="${fa,,}"
  # B-02：reasoning_format / extra_args / mtp / mtp_model 只读各自卡段（base 段是 [gpu]）；
  # 自建卡不再回落 [gpu]，与 Windows 启动器、面板 modelcards_build 保持一致。
  reason="$(gv "$section" reasoning_format '')"

  # KV cache 量化必须配 flash-attn：在拼参数之前就把 fa 改好，
  # 避免先加一个 -fa off、后面又补一个 -fa on 的重复参数。
  if [ "$fa" = "off" ] && { [ "$ctk" != "f16" ] || [ "$ctv" != "f16" ]; }; then
    warn "KV cache 用了 $ctk/$ctv，必须开 flash-attn，已自动改为 on"
    fa="on"
  fi

  # 角色段自己的 extra_args 与全局 [extra] args：先读出来，用于「手写参数优先」判断（W3-06/W7-10）
  local role_extra extra
  role_extra="$(gv "$section" extra_args '')"
  extra="$(gv extra args '')"
  # 卡片上的 think_max_tok 优先：extra 里旧的 --reasoning-budget 会覆盖卡片设置，先剔掉
  if [ "$think_max" -gt 0 ]; then
    role_extra="$(printf '%s' "$role_extra" | sed -E 's/--reasoning-budget(=[0-9]+| [0-9]+)?//g')"
    extra="$(printf '%s' "$extra" | sed -E 's/--reasoning-budget(=[0-9]+| [0-9]+)?//g')"
  fi
  local extra_all=" $extra $role_extra "

  # 参数顺序与 scripts/start-llama.ps1 逐项一致：同一份 conf 必须产出同一串 argv
  # （两端漂移过：ctx 默认 8192 vs 32768、cache-type 默认 q8_0 vs 不传、extra 顺序相反）
  ARGS=(--model "$model" --alias "$alias" --host "$host" --port "$port"
        --ctx-size "$ctx" --n-gpu-layers "$ngl" --threads "$threads" --parallel "$parallel")
  # 批处理线程（-tb）：留空 = 不传，llama.cpp 自动跟随 --threads
  [ -n "$threads_batch" ] && ARGS+=(--threads-batch "$threads_batch")
  # 批大小（-b / -ub）：留空 = 不传，用 llama.cpp 默认 2048 / 512
  [ -n "$batch_size" ] && ARGS+=(--batch-size "$batch_size")
  [ -n "$ubatch_size" ] && ARGS+=(--ubatch-size "$ubatch_size")
  # 连续批处理：默认开，只有显式 false 才关
  case "${cont_batching,,}" in false|0|no|off) ARGS+=(--no-cont-batching) ;; esac
  # ---- 卸载 / 内存（W7-07）与 Engram（W3-06）：extra_args 里手写的同名 flag 优先 ----
  handled_nokv=0; handled_noop=0; handled_mlock=0; handled_mmap=0
  handled_moe=0; handled_moecache=0; handled_moecache_share=0
  handled_load=0; handled_lazy=0; handled_ot=0; handled_ple=0
  if extra_has "$extra_all" '(^|[[:space:]])--no-kv-offload([[:space:]]|=|$)'; then
    handled_nokv=1; warn "extra_args 里已手写 --no-kv-offload：字段不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])--no-op-offload([[:space:]]|=|$)'; then
    handled_noop=1; warn "extra_args 里已手写 --no-op-offload：字段不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])--mlock([[:space:]]|=|$)'; then
    handled_mlock=1; warn "extra_args 里已手写 --mlock：字段不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])--(no-)?mmap([[:space:]]|=|$)'; then
    handled_mmap=1; warn "extra_args 里已手写 mmap 参数：字段不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])--(n-cpu-moe|cpu-moe)([[:space:]]|=|$)'; then
    handled_moe=1; warn "extra_args 里已手写 MoE 卸载参数：字段不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])--moe-cache-mib([[:space:]]|=|$)'; then
    handled_moecache=1; warn "extra_args 里已手写 --moe-cache-mib：字段不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])--moe-cache-cpu-share([[:space:]]|=|$)'; then
    handled_moecache_share=1; warn "extra_args 里已手写 --moe-cache-cpu-share：字段不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])--load-mode([[:space:]]|=|$)'; then
    handled_load=1; warn "extra_args 里已手写 --load-mode：字段不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])--lazy-mode([[:space:]]|=|$)'; then
    handled_lazy=1; warn "extra_args 里已手写 --lazy-mode：字段不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])(--override-tensor|-ot)([[:space:]]|=|$)'; then
    handled_ot=1; warn "extra_args 里已手写 -ot/--override-tensor：Engram 目标不再重复生成"; fi
  if extra_has "$extra_all" '(^|[[:space:]])--ple([[:space:]]|=|$)'; then
    handled_ple=1; warn "extra_args 里已手写 --ple：外置表参数不再重复生成"; fi
  # 布尔项：卡段优先、回落 [server]
  if [ "$handled_nokv" = 0 ] && conf_bool "$section" no_kv_offload; then ARGS+=(--no-kv-offload); fi
  if [ "$handled_noop" = 0 ] && conf_bool "$section" no_op_offload; then ARGS+=(--no-op-offload); fi
  if [ "$handled_mlock" = 0 ] && conf_bool "$section" mlock; then ARGS+=(--mlock); fi
  if [ "$handled_mmap" = 0 ] && conf_bool "$section" no_mmap; then ARGS+=(--no-mmap); fi
  if [ "$handled_moe" = 0 ]; then
    n_cpu_moe="$(gvr "$section" server n_cpu_moe 0)"
    case "$n_cpu_moe" in ''|*[!0-9]*) n_cpu_moe=0 ;; esac
    [ "$n_cpu_moe" -gt 256 ] && n_cpu_moe=256
    if [ "$n_cpu_moe" -gt 0 ]; then ARGS+=(--n-cpu-moe "$n_cpu_moe")
    elif conf_bool "$section" cpu_moe; then ARGS+=(--cpu-moe); fi
  fi
  # MoE 专家 GPU 缓存（CEN-01）：卡段优先、回落 [server]；0/空 = 不传
  if [ "$handled_moecache" = 0 ]; then
    moe_cache_mib="$(gvr "$section" server moe_cache_mib 0)"
    case "$moe_cache_mib" in ''|*[!0-9]*) moe_cache_mib=0 ;; esac
    [ "$moe_cache_mib" -gt 1048576 ] && moe_cache_mib=1048576
    if [ "$moe_cache_mib" -gt 0 ]; then ARGS+=(--moe-cache-mib "$moe_cache_mib"); fi
  fi
  if [ "$handled_moecache_share" = 0 ]; then
    moe_cache_share="$(gvr "$section" server moe_cache_cpu_share '')"
    if [ -n "$moe_cache_share" ]; then ARGS+=(--moe-cache-cpu-share "$moe_cache_share"); fi
  fi
  # Engram：ssd=mmap+lazy on，ram=mmap+lazy off，vram 要关 lazy 才能把表真正放显存
  # （W3-10 真机：只给 -ot CUDA0、lazy 仍为默认 on 时，表会留在 CPU_Mapped，显存不涨）
  engram_mode="$(gv "$section" engram_mode '')"; engram_mode="${engram_mode,,}"
  engram_path="$(gv "$section" engram_path '')"
  case "$engram_mode" in
    ssd|ram)
      [ "$handled_load" = 0 ] && ARGS+=(--load-mode mmap)
      if [ "$handled_lazy" = 0 ]; then
        if [ "$engram_mode" = "ssd" ]; then ARGS+=(--lazy-mode on); else ARGS+=(--lazy-mode off); fi
      fi
      [ "$handled_ot" = 0 ] && ARGS+=(-ot per_layer_token_embd=CPU) ;;
    vram)
      [ "$handled_lazy" = 0 ] && ARGS+=(--lazy-mode off)
      [ "$handled_ot" = 0 ] && ARGS+=(-ot per_layer_token_embd=CUDA0) ;;
  esac
  # B-07：engram_mode 为空/未启用 = 禁用外置 Engram；即使 conf 里还留着 engram_path 也不发 --ple
  # （面板侧同口径：空 mode 不计预算、不生成 --ple；只有 ssd/ram/vram 才算启用）
  if [ -n "$engram_path" ] && [ "$handled_ple" = 0 ]; then
    case "$engram_mode" in
      ssd|ram|vram)
        if ple="$(resolve_model "$engram_path")"; then
          ARGS+=(--ple "$ple")
        else
          warn "外置 Engram 表不存在，已跳过 --ple：$engram_path"
        fi ;;
      *)
        warn "engram_mode 为空/未启用（$engram_path 已配置）：不生成 --ple" ;;
    esac
  fi
  # 只有设了上限才发（默认不限 = llama.cpp 默认，兼容老 bin）
  [ "$think_max" -gt 0 ] && ARGS+=(--reasoning-budget "$think_max")
  case "$fa" in on|off|auto) ARGS+=(-fa "$fa") ;; esac
  ARGS+=(--cache-type-k "$ctk" --cache-type-v "$ctv")
  [ -n "$reason" ] && ARGS+=(--reasoning-format "$reason")
  # 工具调用依赖 chat template：默认开启 --jinja（可在 [server] jinja = false 关掉）
  local jinja; jinja="$(gv server jinja true)"
  case "$jinja" in true|1|yes|on) ARGS+=(--jinja) ;; esac

  # 视觉投影：卡段 vision 优先，没写回落 [vision] enabled
  local vision_on; vision_on="$(gv "$section" vision '')"
  [ -z "$vision_on" ] && vision_on="$(gv vision enabled false)"
  case "$vision_on" in true|1|yes|on)
    # B-01：投影只给 base 卡兼容旧式 [model] mmproj；自建卡只认自己的段，
    # 否则 [vision] enabled=true 时会把 base 的投影塞给不匹配的自建卡（BE-01）。
    mmproj="$(gv "$section" mmproj '')"
    if [ -z "$mmproj" ] && [ "$role" = "base" ]; then mmproj="$(gv model mmproj '')"; fi
    if [ -n "$mmproj" ]; then
      if resolved="$(resolve_model "$mmproj")"; then
        ARGS+=(--mmproj "$resolved")
      else
        warn "视觉投影文件不存在：$mmproj（已尝试多种路径）"
      fi
    fi ;; esac

  # MTP 投机解码：草稿文件可选（Qwen4 用 mtp-*.gguf），文件不存在就跳过
  local mtp_on mtp_model mtp_path draft_threads draft_threads_batch draft_n_max draft_n_min
  mtp_on="$(gv "$section" mtp '')"
  case "$mtp_on" in true|1|yes|on)
    mtp_model="$(gv "$section" mtp_model '')"
    mtp_path=""
    if [ -n "$mtp_model" ]; then
      if mtp_path="$(resolve_model "$mtp_model")"; then
        :
      else
        mtp_path=""
        warn "MTP 草稿文件不存在，已跳过 MTP：$mtp_model（已尝试多种路径）"
      fi
    fi
    if [ -z "$mtp_model" ] || [ -n "$mtp_path" ]; then
      ARGS+=(--spec-type draft-mtp)
      [ -n "$mtp_path" ] && ARGS+=(--spec-draft-model "$mtp_path")
      # W7-06：草稿线程（空 = 跟随 threads）、草稿批处理（空 = 跟随草稿线程）
      draft_threads="$(gv "$section" draft_threads '')"
      draft_threads_batch="$(gv "$section" draft_threads_batch '')"
      draft_n_max="$(gv "$section" draft_n_max '2')"
      [ -n "$draft_n_max" ] || draft_n_max=2
      draft_n_min="$(gv "$section" draft_n_min '')"
      [ -n "$draft_threads" ] && ARGS+=(--threads-draft "$draft_threads")
      [ -n "$draft_threads_batch" ] && ARGS+=(--threads-batch-draft "$draft_threads_batch")
      ARGS+=(--spec-draft-n-max "$draft_n_max")
      [ -n "$draft_n_min" ] && ARGS+=(--spec-draft-n-min "$draft_n_min")
    fi ;; esac

  # 采样参数（角色段优先，其次 [sampling]）
  local k flag v
  while read -r k flag; do
    v="$(gvr "$section" sampling "$k" '')"
    [ -n "$v" ] && ARGS+=("$flag" "$v")
  done <<'EOF'
temp --temp
top_p --top-p
top_k --top-k
min_p --min-p
presence_penalty --presence-penalty
frequency_penalty --frequency-penalty
repeat_penalty --repeat-penalty
repeat_last_n --repeat-last-n
dry_multiplier --dry-multiplier
seed --seed
typical_p --typical
n_predict --n-predict
xtc_probability --xtc-probability
xtc_threshold --xtc-threshold
mirostat --mirostat
mirostat_tau --mirostat-tau
mirostat_eta --mirostat-eta
dry_base --dry-base
dry_allowed_length --dry-allowed-length
dry_penalty_last_n --dry-penalty-last-n
EOF

  # 顺序与 Windows 一致：先 [extra] args，再角色段 extra_args（后面的覆盖前面的）
  if [ -n "$extra" ];      then read -r -a _tmp <<< "$extra";      ARGS+=("${_tmp[@]}"); fi
  if [ -n "$role_extra" ]; then read -r -a _tmp <<< "$role_extra"; ARGS+=("${_tmp[@]}"); fi
  # shellcheck disable=SC2034
  ROLE_NAME="$role"
  MODEL_PATH="$model"
  PORT="$port"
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
  build_args
  say "启动：$ROLE_NAME → $(basename "$MODEL_PATH")  (ctx=$CTX_SIZE, 端口 $PORT)"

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
  return 1
}

do_foreground() {
  local server; server="$(find_server)" || die "找不到可用的 llama-server（默认探测失败请运行 scripts/setup-linux.sh；配置了 [llama] server_exe 请检查路径与可执行权限）"
  build_args
  say "前台运行：$ROLE_NAME → $(basename "$MODEL_PATH")  (端口 $PORT)"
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

# ------------------------------------------------------------ 入口
CTX_SIZE=""
INSTANCE_ROLE=""
INSTANCE_PORT=""
ACTION="start"
PRINT_ARGS=0
PRINT_SERVER=0
FORCE=0
EXPECT=""          # 上一个参数要消费下一个值（conf / role / port）；for 循环里 shift 不管用
for a in "$@"; do
  if [ -n "$EXPECT" ]; then
    case "$EXPECT" in
      conf) CONF="$a" ;;
      role) INSTANCE_ROLE="$a" ;;
      port) INSTANCE_PORT="$a" ;;
    esac
    EXPECT=""; continue
  fi
  case "$a" in
    -h|--help|help)                sed -n '2,20p' "$0"; exit 0 ;;
    --stop|-Stop|stop)             ACTION="stop" ;;
    --restart|-Restart|restart)    ACTION="restart" ;;
    --force|-Force)                FORCE=1 ;;
    --status|-Status|status)       ACTION="status" ;;
    --ensure|-EnsureRunning|ensure)ACTION="ensure" ;;
    --foreground|-Foreground)      ACTION="foreground" ;;
    --base|-Base)                  ACTION="switch"; ROLE_ARG="base" ;;
    --instance-role)               ACTION="instance"; EXPECT="role" ;;
    --instance-port)               ACTION="instance"; EXPECT="port" ;;
    --stop-instance)               ACTION="instance-stop"; EXPECT="port" ;;
    --conf)                        EXPECT="conf" ;;
    --print-args|-PrintArgs)       PRINT_ARGS=1; ACTION="printargs" ;;
    --print-server|-PrintServer)   PRINT_SERVER=1; ACTION="printserver" ;;
    --[a-z0-9_]*|-*)               # 自建模型卡：--<槽位名>
      _r="$(printf '%s' "$a" | sed -E 's/^-+//' | tr '[:upper:]' '[:lower:]')"
      if printf '%s' "$_r" | grep -qE '^[a-z0-9_]{2,24}$'; then
        ACTION="switch"; ROLE_ARG="$_r"
      else
        warn "忽略未知参数：$a"
      fi ;;
    *) warn "忽略未知参数：$a" ;;
  esac
done

# --print-args / --print-server 只把结果送到 stdout：先把人类可读输出整体改到 stderr
if [ "$PRINT_ARGS" = "1" ] || [ "$PRINT_SERVER" = "1" ]; then exec 3>&1 1>&2; fi

if [ -f "$CONF" ] || [ "$ACTION" = "status" ]; then :; else
  die "找不到配置 $CONF（先复制 scripts/llama.conf.example.ini）"
fi

# 多模型常驻：每个实例一套 pid/日志，避免互相覆盖
if [ -n "$INSTANCE_PORT" ]; then
  PID_FILE="$LOGS/llama-server-$INSTANCE_PORT.pid"
  OUT_LOG="$LOGS/llama-server-$INSTANCE_PORT.log"
  ERR_LOG="$LOGS/llama-server-$INSTANCE_PORT.err.log"
fi

case "$ACTION" in
  instance-stop)
    # 与 start/ensure/switch 串行：否则「stop 一个实例」和「起另一个实例」可能交叉，
    # 面板保活/切换时尤其容易撞上（旧版只给 start 类动作加锁，与注释承诺不符）。
    acquire_lock || die "另一个启动操作正在进行中（$LOCK_FILE），稍后重试"
    if pid="$(running_pid)"; then
      kill "$pid" 2>/dev/null || true
      for _ in 1 2 3 4 5 6 7 8 9 10; do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.3
      done
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
    ok "已停止实例 port=$INSTANCE_PORT"
    exit 0 ;;
  instance)
    acquire_lock || die "另一个启动操作正在进行中（$LOCK_FILE），稍后重试"
    ROLE_ARG="$INSTANCE_ROLE"
    do_start ;;
  printargs)
    build_args
    printf '%s\n' "${ARGS[@]}" >&3
    exit 0 ;;
  printserver)
    if server="$(find_server)"; then
      printf '%s\n' "$server" >&3
      exit 0
    fi
    die "找不到可用的 llama-server（配置了 [llama] server_exe 时检查路径与可执行权限）" ;;
  stop)
    acquire_lock || die "另一个启动操作正在进行中（$LOCK_FILE），稍后重试"
    rm -f "$UNIT_STAMP"
    do_stop ;;
  restart)
    acquire_lock || die "另一个启动操作正在进行中（$LOCK_FILE），稍后重试"
    rm -f "$UNIT_STAMP"
    if user_unit_running; then
      say "由 systemd 管理，改用 systemctl --user restart $UNIT_NAME"
      if ! systemctl --user restart "$UNIT_NAME" >/dev/null 2>&1; then
        die "systemctl --user restart $UNIT_NAME 失败；查：systemctl --user status $UNIT_NAME --no-pager"
      fi
      if wait_ready; then ok "已就绪"; exit 0; fi
      warn "restart 已发出，但 ${WAIT_READY_TIMEOUT} 秒内没就绪；看日志：$ERR_LOG"
      exit 1
    fi
    do_stop >/dev/null 2>&1 || true
    do_start ;;
  status)     do_status ;;
  foreground) do_foreground ;;
  switch)
    acquire_lock || die "另一个启动操作正在进行中（$LOCK_FILE），稍后重试"
    do_switch "$ROLE_ARG" ;;
  ensure)
    # --force：跳过「systemd 正在处理」的判断，强制手动拉起（排障用）
    if [ "$FORCE" = "1" ]; then
      warn "按 --force 跳过了 systemd 状态判断"
      acquire_lock || { say "另一个启动操作正在进行中，跳过本次 ensure"; exit 0; }
      if health_ok; then ok "服务正常"; else do_start; fi
      exit 0
    fi
    # 已经由 systemd 单元管理时不要抢：单元正在加载模型时 /health 还没通过，
    # 手动再拉一份会抢 8080，然后空等 240 秒。但「等」必须有时限——
    # 单元卡在 activating 时旧版会永远静默跳过，只看到「未运行」。
    if st="$(systemd_unit_state)"; then
      if health_ok; then
        rm -f "$UNIT_STAMP"
        ok "systemd 服务正常（$st）"
        exit 0
      fi
      case "$st" in
        activating|reloading|deactivating)
          now="$(date +%s)"
          since="$(cat "$UNIT_STAMP" 2>/dev/null || true)"
          if ! printf '%s' "$since" | grep -qE '^[0-9]+$'; then
            printf '%s\n' "$now" > "$UNIT_STAMP"
            say "systemd 管理（$st），刚开始启动；最多等 ${UNIT_START_TIMEOUT}s"
            exit 0
          fi
          waited=$((now - since))
          if [ "$waited" -lt "$UNIT_START_TIMEOUT" ]; then
            say "systemd 管理（$st），已等 ${waited}s（上限 ${UNIT_START_TIMEOUT}s），先不手动拉起"
            exit 0
          fi
          rm -f "$UNIT_STAMP"
          warn "单元卡在 $st 超过 ${UNIT_START_TIMEOUT}s，/health 也不通——不再静默等待。"
          warn "  查原因：systemctl --user status $UNIT_NAME --no-pager"
          warn "          journalctl --user -u $UNIT_NAME -n 50 --no-pager"
          warn "  要跳过判断强行拉起：$0 --ensure --force"
          exit 1 ;;
        active)
          # 保活 timer 的健康检查：单元 active 但 /health 持续不通（模型加载慢 / 卡死）
          # 时不能永久跳过；记录首次观测时间，超过宽限就重启单元。
          now="$(date +%s)"
          since="$(cat "$UNIT_STAMP" 2>/dev/null || true)"
          if ! printf '%s' "$since" | grep -qE '^[0-9]+$'; then
            printf '%s\n' "$now" > "$UNIT_STAMP"
            say "systemd 管理（active），/health 尚未通过；最多再等 ${UNIT_HEALTH_TIMEOUT}s"
            exit 0
          fi
          waited=$((now - since))
          if [ "$waited" -lt "$UNIT_HEALTH_TIMEOUT" ]; then
            say "systemd 管理（active），已等 ${waited}s（上限 ${UNIT_HEALTH_TIMEOUT}s），先不重启"
            exit 0
          fi
          rm -f "$UNIT_STAMP"
          warn "单元 active 超过 ${UNIT_HEALTH_TIMEOUT}s 但 /health 仍不通——重启 $UNIT_NAME"
          reset_failed_unit
          if ! systemctl --user restart "$UNIT_NAME" >/dev/null 2>&1; then
            warn "systemctl --user restart $UNIT_NAME 失败；查：systemctl --user status $UNIT_NAME --no-pager"
            warn "  journalctl --user -u $UNIT_NAME -n 50 --no-pager"
            exit 1
          fi
          if wait_ready; then
            ok "已由 systemd 重启：http://127.0.0.1:$(gv server port 8080)"
            exit 0
          fi
          warn "systemctl --user restart 已发出，但 ${WAIT_READY_TIMEOUT} 秒内 /health 仍不通；看日志：$ERR_LOG"
          warn "  journalctl --user -u $UNIT_NAME -n 50 --no-pager"
          exit 1 ;;
        *)
          rm -f "$UNIT_STAMP"
          say "systemd 管理（$st），跳过拉起"
          exit 0 ;;
      esac
    fi
    acquire_lock || { say "另一个启动操作正在进行中，跳过本次 ensure"; exit 0; }
    if health_ok; then ok "服务正常"; exit 0; fi
    # SYS-01：单元文件装着、没被 mask，只是 is-active=inactive/failed——最常见是安装后
    # 只 enable 没 start（setup-linux.sh），或操作者 systemctl --user stop 过。
    # 旧版把这种状态当「没人管」，手动 nohup 一份 llama-server：服务从此逃出 systemd
    # 托管，面板「停止」空转、restart 起第二个实例抢 8080、手动实例继续跑旧配置。
    # 这里交给 systemctl --user start 并等 /health；start 失败/超时直接报错，绝不偷偷拉第二份。
    if user_unit_installed; then
      say "systemd 单元已安装但未运行，改用 systemctl --user start $UNIT_NAME"
      reset_failed_unit
      if ! systemctl --user start "$UNIT_NAME" >/dev/null 2>&1; then
        warn "systemctl --user start $UNIT_NAME 失败；查：systemctl --user status $UNIT_NAME --no-pager"
        warn "  journalctl --user -u $UNIT_NAME -n 50 --no-pager"
        exit 1
      fi
      rm -f "$UNIT_STAMP"
      if wait_ready; then
        ok "已由 systemd 拉起：http://127.0.0.1:$(gv server port 8080)"
        exit 0
      fi
      warn "systemctl --user start 已发出，但 ${WAIT_READY_TIMEOUT} 秒内 /health 仍不通；看日志：$ERR_LOG"
      warn "  journalctl --user -u $UNIT_NAME -n 50 --no-pager"
      exit 1
    fi
    do_start ;;
  start)
    acquire_lock || die "另一个启动操作正在进行中（$LOCK_FILE），稍后重试"
    do_start ;;
esac
