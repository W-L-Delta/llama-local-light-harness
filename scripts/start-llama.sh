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


# 通用函数（配置读取 / 运行态判断 / 模型路径容错 / 启动动作）在同目录 start-llama-common.sh；
# 拆分只为保持单文件 <=600 行（tests/test_module_sizes.py），行为不变。
if [ ! -f "$SCRIPT_DIR/start-llama-common.sh" ]; then
  printf '  XX  缺少 scripts/start-llama-common.sh（应与 start-llama.sh 同目录）\n' >&2
  exit 1
fi
# shellcheck source=scripts/start-llama-common.sh
. "$SCRIPT_DIR/start-llama-common.sh"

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
  # B-02：reasoning_format / extra_args / 草稿头（mtp / mtp_model / draft_type）只读各自卡段
  # （base 段是 [gpu]）；自建卡不再回落 [gpu]，与 Windows 启动器、面板 modelcards_build 保持一致。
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

  # 草稿头（投机解码）：MTP / DSpark / Eagle3 共用一套开关 + 共享草稿文件（旧键 mtp / mtp_model）。
  # MTP 可留空使用模型内置 MTP 头；DSpark / Eagle3 必须提供存在的 .gguf 草稿头文件。
  # draft_type = mtp（默认）/ dspark / eagle3；空 draft_n_max：MTP 2、Eagle3 3、DSpark 7。
  local mtp_on mtp_model mtp_path draft_type draft_threads draft_threads_batch draft_n_max draft_n_min
  mtp_on="$(gv "$section" mtp '')"
  draft_type="$(gv "$section" draft_type 'mtp')"
  draft_type="$(printf '%s' "$draft_type" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  case "$draft_type" in mtp|dspark|eagle3) ;; *) draft_type="mtp" ;; esac
  case "$mtp_on" in true|1|yes|on)
    mtp_model="$(gv "$section" mtp_model '')"
    mtp_path=""
    if [ -n "$mtp_model" ]; then
      if mtp_path="$(resolve_model "$mtp_model")"; then
        :
      else
        mtp_path=""
        warn "草稿头文件不存在，已跳过草稿头参数：$mtp_model（已尝试多种路径）"
      fi
    fi
    # 草稿头段是否发出：MTP 无文件合法（内置头）；DSpark 必须有已解析到的草稿文件。
    if [ -n "$mtp_model" ] && [ -z "$mtp_path" ]; then
      :   # 上面已警告，整段跳过
    elif [ "$draft_type" = "dspark" ] && [ -z "$mtp_path" ]; then
      warn "DSpark 草稿头需要草稿头文件，已跳过草稿头参数"
    elif [ "$draft_type" = "eagle3" ] && [ -z "$mtp_path" ]; then
      warn "Eagle3 草稿头需要草稿头文件，已跳过草稿头参数"
    else
      if [ "$draft_type" = "dspark" ]; then
        ARGS+=(--spec-type draft-dspark)
      elif [ "$draft_type" = "eagle3" ]; then
        ARGS+=(--spec-type draft-eagle3)
      else
        ARGS+=(--spec-type draft-mtp)
      fi
      [ -n "$mtp_path" ] && ARGS+=(--spec-draft-model "$mtp_path")
      # W7-06：草稿线程（空 = 跟随 threads）、草稿批处理（空 = 跟随草稿线程）
      draft_threads="$(gv "$section" draft_threads '')"
      draft_threads_batch="$(gv "$section" draft_threads_batch '')"
      draft_n_max="$(gv "$section" draft_n_max '')"
      if [ -z "$draft_n_max" ]; then
        if [ "$draft_type" = "dspark" ]; then draft_n_max=7
        elif [ "$draft_type" = "eagle3" ]; then draft_n_max=3
        else draft_n_max=2; fi
      fi
      # DSpark 的 n-max 应等于草稿头 block size（常见 7）；设成 2 只提示、不拒绝启动
      if [ "$draft_type" = "dspark" ] && [ "$draft_n_max" = "2" ]; then
        warn "提示: DSpark 草稿头的 draft_n_max=2 可能小于 block size，建议按草稿头 block size 设置（常见 7）"
      fi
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
