#!/usr/bin/env bash
# ============================================================
#  TL Harness · Linux 安装（在已 clone 的仓库里运行）
#
#  做四件事：
#    1. 检查依赖（python3 / curl）
#    2. 按显卡下载 llama.cpp 预编译包到 bin/<backend>/
#    3. 生成 scripts/llama.conf.ini（路径改成 Linux 风格）
#    4. 安装 systemd user 服务 + 保活 timer + 桌面入口
#
#  用法：
#     ./scripts/setup-linux.sh               自动判断显卡
#     ./scripts/setup-linux.sh --backend cuda
#     ./scripts/setup-linux.sh --backend vulkan|cpu|rocm
#     ./scripts/setup-linux.sh --no-service  只跳过 systemd 单元；桌面入口照装
#     ./scripts/setup-linux.sh --no-desktop  只跳过桌面入口；systemd 单元照装
#     ./scripts/setup-linux.sh --skip-download  已有二进制：跳过下载，只装配置/服务/入口
#     ./scripts/setup-linux.sh --dry-run     只打印计划
#     ./scripts/setup-linux.sh --mirror-first  GitHub 连不上时镜像优先（API 也走镜像）
#     也可用环境变量 LLAMA_MIRROR_FIRST=1 + LLAMA_MIRROR=https://gh-proxy.com/
#
#  退出码：
#     0  成功
#     1  参数 / 依赖 / 资产清单等错误
#     2  二进制没准备好（网络/下载失败等）：配置、systemd、桌面入口照装，末尾非零
#     3  完整性校验失败（SHA-256 与 API digest 或仓库白名单不匹配）：
#        **整脚本立即中止**，不写配置 / systemd 单元 / 桌面入口（R-12）
# ============================================================
set -euo pipefail

# SSH / 桌面入口里 XDG_RUNTIME_DIR 可能缺失；systemctl --user 需要它。
if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/$(id -u)" ]; then
  export XDG_RUNTIME_DIR="/run/user/$(id -u)"
fi

ALLOW_UNPINNED=0   # 默认 fail closed：没有 pin/digest 就拒绝安装（审计 P2-11）

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${LLAMA_CPP_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"
BACKEND="auto"
INSTALL_SERVICE=1
INSTALL_DESKTOP=1
DRY=0
SKIP_DOWNLOAD="${LLAMA_SKIP_DOWNLOAD:-0}"
MIRROR="${LLAMA_MIRROR:-https://gh-proxy.com/}"
# 国内直连 GitHub 不通时用：镜像优先（release 元数据 API 也走镜像）
MIRROR_FIRST="${LLAMA_MIRROR_FIRST:-0}"

while [ $# -gt 0 ]; do
  case "$1" in
    --backend) BACKEND="${2:-auto}"; shift 2 ;;
    --no-service) INSTALL_SERVICE=0; shift ;;
    --no-desktop) INSTALL_DESKTOP=0; shift ;;
    --skip-download) SKIP_DOWNLOAD=1; shift ;;
    --dry-run) DRY=1; shift ;;
    --allow-unpinned) ALLOW_UNPINNED=1; shift ;;
    --mirror) MIRROR="${2:-}"; shift 2 ;;
    --mirror-first) MIRROR_FIRST=1; shift ;;
    # 帮助 = 文件头的注释块（一直打到 set -euo pipefail 之前），这样加参数不用同步改行号
    -h|--help) awk 'NR > 1 && /^set -euo pipefail$/ {exit} NR > 1 {print}' "$0"; exit 0 ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

say()  { printf '%s\n' "$*"; }
step() { printf '\n[%s] %s\n' "$1" "$2"; }
ok()   { printf '    OK  %s\n' "$*"; }
warn() { printf '    !!  %s\n' "$*"; }
die()  { printf '    XX  %s\n' "$*" >&2; exit 1; }
# 完整性失败专用：exit 3 交给外层 `( ... ) || { ... }` 识别，整脚本立即中止（R-12）。
# 普通 die（exit 1）仍只结束下载子 shell，让配置/服务/入口照装（降级契约）。
die_integrity() { printf '    XX  %s\n' "$*" >&2; exit 3; }

# ------------------------------------------------------------ 模板渲染
# 把模板里的占位符换成真实路径。**必须用 python3 做字面替换**：
# sed 的替换串里 & = 整个匹配、# = 分隔符、\ = 转义，安装目录或 HOME 里只要
# 出现这几个字符（例如 "~/TL & Test"、"a#b"），旧写法就会把 unit/desktop 写坏，
# 或者 sed 直接报错让安装中断在这里。
#   render_template <模板> <目标> <占位符> <值> [<占位符> <值> ...]
render_template() {
  local src="$1" dst="$2"; shift 2
  python3 - "$src" "$dst" "$@" <<'PY'
import pathlib, re, sys
src, dst, pairs = sys.argv[1], sys.argv[2], sys.argv[3:]
if len(pairs) % 2:
    raise SystemExit("render_template: 占位符与值必须成对")
overrides = {pairs[i]: pairs[i + 1] for i in range(0, len(pairs), 2)}
text = pathlib.Path(src).read_text(encoding="utf-8")
if overrides:
    # 单遍替换：替换进去的值里即使含别的占位符，也不会被二次替换
    pattern = re.compile("|".join(re.escape(k) for k in sorted(overrides, key=len, reverse=True)))
    text = pattern.sub(lambda m: overrides[m.group(0)], text)
pathlib.Path(dst).write_text(text, encoding="utf-8")
PY
}

# ------------------------------------------------------------ 1. 依赖
step 1 "检查环境"
command -v python3 >/dev/null || die "需要 python3（面板是纯标准库的，装上就行）"
ok "python3 $(python3 -c 'import sys;print(".".join(map(str,sys.version_info[:3])))')"
command -v curl >/dev/null || die "需要 curl"
ok "curl"
command -v tar >/dev/null || die "需要 tar"
ok "tar"

HAS_NV=0; command -v nvidia-smi >/dev/null 2>&1 && HAS_NV=1
HAS_AMD=0; HAS_INTEL=0
if command -v lspci >/dev/null 2>&1; then
  lspci 2>/dev/null | grep -qiE 'vga.*(amd|ati)' && HAS_AMD=1
  lspci 2>/dev/null | grep -qiE 'vga.*intel' && HAS_INTEL=1
fi
GPU_HINT=""
[ "$HAS_AMD" = "1" ] && GPU_HINT="AMD"
[ "$HAS_INTEL" = "1" ] && GPU_HINT="${GPU_HINT:+$GPU_HINT/}Intel"

# Vulkan 运行时探测。旧版只认 Debian 的 /usr/lib/x86_64-linux-gnu，Fedora（/usr/lib64）
# 和 Arch（/usr/lib）装了 Vulkan 也探测不到，auto 会静默落 CPU。
# 先用 ldconfig -p（发行版无关），没有再扫常见 lib 目录。
HAS_VK=0
if command -v ldconfig >/dev/null 2>&1; then
  ldconfig -p 2>/dev/null | grep -q 'libvulkan\.so' && HAS_VK=1
fi
if [ "$HAS_VK" = "0" ]; then
  for f in /usr/lib/x86_64-linux-gnu/libvulkan.so* /usr/lib64/libvulkan.so* \
           /usr/lib/libvulkan.so* /usr/lib/*-linux-gnu*/libvulkan.so* \
           /usr/local/lib/libvulkan.so* /lib/x86_64-linux-gnu/libvulkan.so*; do
    [ -e "$f" ] && { HAS_VK=1; break; }
  done
fi
command -v vulkaninfo >/dev/null 2>&1 && HAS_VK=1

if [ "$BACKEND" = "auto" ]; then
  if [ "$HAS_NV" = "1" ]; then BACKEND="cuda"
  elif [ "$HAS_AMD" = "1" ] && [ -d /opt/rocm ]; then BACKEND="rocm"
  elif [ "$HAS_VK" = "1" ]; then BACKEND="vulkan"
  else BACKEND="cpu"; fi
fi
ok "计算后端：$BACKEND"
[ -n "$GPU_HINT" ] && say "    检测到 $GPU_HINT 显卡"
[ "$BACKEND" = "cuda" ] && [ "$HAS_NV" = "0" ] && warn "选了 cuda 但没找到 nvidia-smi"
if [ "$BACKEND" = "vulkan" ] && [ "$HAS_VK" = "0" ]; then
  warn "没检测到 Vulkan 运行时（可能要装 mesa-vulkan-drivers / vulkan-loader）"
  warn "  Debian/Ubuntu: sudo apt install mesa-vulkan-drivers"
  warn "  Fedora: sudo dnf install mesa-vulkan-drivers vulkan-loader"
  warn "  Arch: sudo pacman -S vulkan-icd-loader mesa，AMD 再加 vulkan-radeon，Intel 再加 vulkan-intel"
fi
# auto 落到 CPU、但机器上明明有 AMD/Intel 显卡：把「为什么没走 Vulkan」和装什么包说清楚，
# 否则只会看到一句「计算后端：cpu」。
if [ "$BACKEND" = "cpu" ] && [ -n "$GPU_HINT" ] && [ "$HAS_VK" = "0" ]; then
  warn "检测到 $GPU_HINT 显卡，但没有 Vulkan 运行时，已落 CPU 后端。"
  warn "  装好 Vulkan 后重跑：./scripts/setup-linux.sh --backend vulkan"
  warn "  Debian/Ubuntu: sudo apt install mesa-vulkan-drivers；Fedora: sudo dnf install mesa-vulkan-drivers vulkan-loader；"
  warn "  Arch: sudo pacman -S vulkan-icd-loader mesa + vulkan-radeon（AMD）/ vulkan-intel（Intel）"
fi

# ------------------------------------------------------------ 2. 下载 llama.cpp
step 2 "准备 llama.cpp"
BIN_DIR="$ROOT/bin/$BACKEND"
SERVER_BIN="$BIN_DIR/llama-server"

BIN_READY=1
if [ -x "$SERVER_BIN" ]; then
  ok "已存在：$SERVER_BIN"
elif [ "$SKIP_DOWNLOAD" = "1" ]; then
  warn "按 --skip-download 跳过下载：$SERVER_BIN 不存在（稍后可重跑或手动放二进制）"
  BIN_READY=0
else
  # 下载这一段放进子 shell：里面的 die 只会结束子 shell，后面的「配置 / 单元 / 桌面入口」
  # 照常执行。旧版直接 die，网络不通时操作者装完连桌面图标都没有（2026-12 实测）。
  # 唯一例外（R-12）：verify 发现 SHA-256 不匹配时用 die_integrity → exit 3，
  # 外层 `) || { ... }` 看到 3 就整脚本中止，不写配置/服务/入口。
  (
  command -v jq >/dev/null && HAVE_JQ=1 || HAVE_JQ=0
  say "    查询最新版本…"
  # 资产规则两端共用：scripts/llama-assets.json
  ASSETS="$ROOT/scripts/llama-assets.json"
  [ -f "$ASSETS" ] || die "缺少 scripts/llama-assets.json（两个安装器共用的资产规则）"
  # 注意 heredoc 的结束符必须顶格（bash 规则），下面几行故意不缩进
  read -r API PAT AUX AUX_PAT < <(python3 - "$ASSETS" "$BACKEND" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
backend = sys.argv[2]
spec = (data.get("backends", {}).get("linux", {}) or {}).get(backend)
if not spec or not spec.get("pattern"):
    raise SystemExit(f"资产清单里没有 linux/{backend} 的规则")
aux = spec.get("aux") or "-"
aux_pat = (data.get("aux", {}).get(aux) or {}).get("pattern", "-") if aux != "-" else "-"
print(data["api"], spec["pattern"], aux, aux_pat)
PY
  ) || die "读取 scripts/llama-assets.json 失败"
  # Windows 开发机用 Git Bash 跑测试时，原生 python3 的 stdout 是 CRLF，read 会把行尾
  # 的 CR 留在最后一个字段里（AUX_PAT / CU_DIGEST），正则和哈希都会对不上；Linux 上
  # 这里是空操作。CI 在 Windows 上跑本脚本测试时也需要它。
  AUX_PAT="${AUX_PAT%$'\r'}"
  # release 元数据也走镜像：只镜像资产 URL 的话，被墙时脚本会在查版本这一步静默中止
  API_URL="${LLAMA_API:-$API}"
  if [ -z "${LLAMA_API:-}" ] && [ "$MIRROR_FIRST" = "1" ] && [ -n "$MIRROR" ]; then
    API_URL="${MIRROR%/}/$API"
  fi
  JSON="$( [ "$DRY" = "1" ] && echo '' || curl -fsSL --max-time 40 -H 'User-Agent: TLH-setup' "$API_URL" )" \
    || die "查询版本失败：$API_URL（可用 LLAMA_API=... 指定镜像）"

  if [ "$DRY" = "1" ]; then
    say "    （dry-run：跳过下载）"
  else
    # PAT 已由上面的 llama-assets.json 读出（不再在这里硬编码）

    # 选版规则（R-13，Windows 的 setup.ps1 同口径）：按上游 release 顺序，选第一个
    # 「主包 + 同 CUDA 版本 cudart」都存在的成对版本；同一个 release 里主包/运行库
    # 可能各有多个 CUDA 版本（如 12.8 与 13.5），必须按资产名里的 CUDA 版本配对。
    # 没有任何成对版本时退化为第一个主包（只装主包）并明确告警；绝不拿别的 CUDA
    # 版本的 cudart 或别的 release 的 cudart 来凑数。
    read -r TAG URL DIGEST CU_URL CU_DIGEST PAIR_STATE MAIN_CUDA < <(python3 - "$JSON" "$PAT" "$AUX_PAT" <<'PY'
import json, re, sys
data = json.loads(sys.argv[1]); pat, aux_pat = sys.argv[2], sys.argv[3]
def digest_of(asset):
    return (asset.get("digest") or "").split(":", 1)[-1] or "-"
def cuda_ver(name):
    m = re.search(r"cuda-([0-9]+(?:\.[0-9]+)*)", name)
    return m.group(1) if m else ""
want_aux = bool(aux_pat and aux_pat != "-")
fallback = None
for rel in data:
    assets = rel.get("assets", [])
    mains = [a for a in assets if re.search(pat, a["name"])]
    if not mains:
        continue
    if fallback is None:
        fallback = (rel, mains[0])
    if not want_aux:
        print(rel["tag_name"], mains[0]["browser_download_url"], digest_of(mains[0]),
              "-", "-", "noaux", "-")
        raise SystemExit
    auxes = [a for a in assets if re.search(aux_pat, a["name"])]
    for main in mains:
        mv = cuda_ver(main["name"])
        match = next((a for a in auxes if mv and cuda_ver(a["name"]) == mv), None)
        if match:
            print(rel["tag_name"], main["browser_download_url"], digest_of(main),
                  match["browser_download_url"], digest_of(match), "paired", mv)
            raise SystemExit
if fallback is not None:
    rel, main = fallback
    print(rel["tag_name"], main["browser_download_url"], digest_of(main),
          "-", "-", "nopair", cuda_ver(main["name"]) or "-")
raise SystemExit(0)
PY
) || true
    # read 的最后一个字段带行尾 CR（Windows 开发机 Git Bash 跑测试时为 CRLF），去掉；
    # 前一字段 CU_DIGEST 不再处于行尾，不受影响。
    MAIN_CUDA="${MAIN_CUDA%$'\r'}"
    [ -n "${TAG:-}" ] || die "近 30 个版本里没有 Linux $BACKEND 包，试试 --backend vulkan 或 cpu"
    say "    版本 $TAG"

    mkdir -p "$BIN_DIR"
    TMP="$(mktemp -d)"
# 任何退出路径（校验失败、下载失败、解压失败）都要清掉那几百 MB 的临时目录
trap 'rm -rf "$TMP"' EXIT INT TERM
    fetch() {
      local url="$1" out="$2" p
      local order=("$MIRROR" "")
      [ "$MIRROR_FIRST" = "1" ] || order=("" "$MIRROR")
      for p in "${order[@]}"; do
        local u="$url"; [ -n "$p" ] && u="${p%/}/$url"
        say "    下载 $(basename "$out")（${p:-直连}）…"
        if curl -fL --max-time 1800 -o "$out" "$u"; then return 0; fi
      done
      return 1
    }
    # 校验下载到的包：GitHub API digest 与仓库 pin 表都是可信来源；
    # 同名 pin 与 digest 同时存在时两者都要匹配（交叉校验），都缺则 fail-closed。
    HASH_PIN="$SCRIPT_DIR/llama-bin-hashes.txt"
    verify() {
      local file="$1" name="$2" digest="${3:--}" expected actual pin
      actual="$(sha256sum "$file" | awk '{print $1}')"
      expected=""
      [ "$digest" != "-" ] && expected="$digest"
      # pin 表里同名的行（作为交叉校验/离线兜底）
      if [ -f "$HASH_PIN" ]; then
        pin="$(awk -v n="$name" '$1 == n { print $2; exit }' "$HASH_PIN")"
        [ -n "$pin" ] || pin=""
      else
        pin=""
      fi
      if [ -n "$expected" ] && [ "$actual" != "$expected" ]; then
        die_integrity "SHA-256 不匹配（API 声明 $expected，实际 $actual）：$name —— 下载可能被篡改，已中止"
      fi
      if [ -n "$pin" ] && [ "$actual" != "$pin" ]; then
        die_integrity "SHA-256 与仓库白名单不一致（白名单 $pin，实际 $actual）：$name"
      fi
      if [ -n "$expected" ] || [ -n "$pin" ]; then
        ok "SHA-256 校验通过（$name）"
      elif [ "$ALLOW_UNPINNED" = "1" ]; then
        warn "已按 --allow-unpinned 跳过完整性校验（$name，实际 sha256: $actual）"
      else
        # 与 Windows 的 setup.ps1 对齐：没有 pin 也没有 API digest 时 **fail closed**。
        # 以前只 warn 就继续解压执行，走镜像/离线兜底时等于不校验（审计 P2-11）。
        die "白名单与 API digest 均缺失，拒绝安装未校验的包：$name（确认可信后加 --allow-unpinned）"
      fi
    }

    fetch "$URL" "$TMP/llama.tar.gz" || die "下载失败"
    verify "$TMP/llama.tar.gz" "$(basename "$URL")" "${DIGEST:--}"
    say "    解压…"
    tar -xzf "$TMP/llama.tar.gz" -C "$BIN_DIR" --strip-components=1 2>/dev/null \
      || tar -xzf "$TMP/llama.tar.gz" -C "$BIN_DIR"

    # 需要额外运行库的后端（目前是 linux/cuda 的 cudart）：正则来自 llama-assets.json。
    # cudart 的 URL 与 digest 都来自上面同一次 release JSON；旧版把 digest 传成 "-"，
    # 而 pin 表只有旧版本 b12681，导致当前上游版本的 cudart 必然 fail-closed（审计 REL-04）。
    if [ "$AUX" != "-" ] && [ "$AUX_PAT" != "-" ]; then
      if [ "${CU_URL:--}" != "-" ]; then
        say "    CUDA 运行库：$(basename "$CU_URL")（与主包同 CUDA 版本 ${MAIN_CUDA:-?} 配对）"
        fetch "$CU_URL" "$TMP/cudart.tar.gz" || die "cudart 下载失败"
        verify "$TMP/cudart.tar.gz" "$(basename "$CU_URL")" "$CU_DIGEST"
        mkdir -p "$TMP/cudart"
        tar -xzf "$TMP/cudart.tar.gz" -C "$TMP/cudart"
        find "$TMP/cudart" -maxdepth 3 -name '*.so*' -exec cp -a {} "$BIN_DIR"/ \;
      else
        warn "没有找到与主包同 CUDA 版本的 $AUX 包（版本 $TAG，主包 CUDA ${MAIN_CUDA:-未知}）"
        warn "  只安装主包，$BACKEND 后端可能缺少运行库；可改用 --backend vulkan / cpu，或换一个同时发布主包与 $AUX 的版本"
      fi
    fi

    chmod +x "$BIN_DIR"/llama-* 2>/dev/null || true
    [ -x "$SERVER_BIN" ] || die "解压后没找到 llama-server，检查 bin/$BACKEND 内容"
    ok "$("$SERVER_BIN" --version 2>&1 | head -n1)"
  fi
  ) || {
    rc=$?
    if [ "$rc" = "3" ]; then
      # R-12：SHA-256 校验失败（主包或 cudart）是完整性错误，不走降级：
      # 立即中止整个脚本，后面的配置 / systemd 单元 / 桌面入口都不写。
      warn "SHA-256 完整性校验失败：已中止整个安装（不写配置 / systemd 单元 / 桌面入口）"
      warn "  请检查网络/镜像是否被篡改，或核对 scripts/llama-bin-hashes.txt 后重试"
      exit 3
    fi
    warn "llama.cpp 没准备好（原因见上面的报错）"
    warn "  配置、systemd 单元与桌面入口仍然会装好；恢复网络后重跑本脚本即可补齐二进制"
    BIN_READY=0
  }
fi

# ------------------------------------------------------------ 3. 配置
step 3 "生成配置"
CONF="$ROOT/scripts/llama.conf.ini"
if [ -f "$CONF" ]; then
  ok "已存在，保留不动：scripts/llama.conf.ini"
else
  SRC="$ROOT/scripts/llama.conf.example.ini"
  [ -f "$SRC" ] || die "缺少 scripts/llama.conf.example.ini"
  if [ "$DRY" = "1" ]; then
    say "    （dry-run：将生成 scripts/llama.conf.ini）"
  else
    # 同样不能用 sed 代值：HOME 里的 & # \ 会被 sed 当元字符。python 里按字面替换，
    # 行替换用 lambda 返回新值（避免反斜杠被当成转义/反向引用）。
    python3 - "$SRC" "$CONF" "$HOME" "$BACKEND" <<'PY'
import pathlib, re, sys
src, dst, home, backend = sys.argv[1:5]
text = pathlib.Path(src).read_text(encoding="utf-8")
# 示例配置里的 Windows 相对路径（models\）改成 Linux 风格；字面替换反斜杠不当转义
text = text.replace("models\\", "models/")
text = re.sub(r"^workspace\b.*$", lambda _m: "workspace  = " + home + "/llama-workspace",
              text, count=1, flags=re.MULTILINE)
text = re.sub(r"^backend\b.*$", lambda _m: "backend      = " + backend,
              text, count=1, flags=re.MULTILINE)
pathlib.Path(dst).write_text(text, encoding="utf-8")
PY
    mkdir -p "$HOME/llama-workspace"
    ok "已生成 scripts/llama.conf.ini（workspace = ~/llama-workspace）"
  fi
fi
mkdir -p "$ROOT/models"
GGUF_COUNT=$(find "$ROOT/models" -maxdepth 1 -name '*.gguf' 2>/dev/null | wc -l | tr -d ' ')
if [ "$GGUF_COUNT" = "0" ]; then
  warn "models/ 里还没有 .gguf，放一个模型进去（配置里 [model] 指向它）"
else
  ok "已发现 $GGUF_COUNT 个 gguf"
fi

# ------------------------------------------------------------ 4. 服务与入口
# --no-service 只跳过 systemd 单元，桌面入口照装；要连入口一起跳过用 --no-desktop。
# 旧版把两者绑在同一个开关上，`--no-service` 会把桌面图标也跳过，和帮助文案不符。
if [ "$DRY" = "0" ] && { [ "$INSTALL_SERVICE" = "1" ] || [ "$INSTALL_DESKTOP" = "1" ]; }; then
  step 4 "安装 systemd --user 服务与桌面入口"

  if [ "$INSTALL_SERVICE" = "1" ]; then
    # 个人级单元目录与 start-llama.sh、panel/core/systemd.py 用同一规则：XDG_CONFIG_HOME 优先
    UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    mkdir -p "$UNIT_DIR"
    # 旧名字迁移（2026-12 改名）：单元 llama-server → tlh-server。
    # 不迁移的话，旧单元会一直 enabled 并指向旧路径，和新单元抢 8080。
    if [ -f "$UNIT_DIR/llama-server.service" ]; then
      say "    迁移旧单元：llama-server → tlh-server"
      if command -v systemctl >/dev/null 2>&1; then
        systemctl --user stop llama-server 2>/dev/null || true
        systemctl --user disable llama-server 2>/dev/null || true
      fi
      rm -f "$UNIT_DIR/llama-server.service"
    fi
    render_template "$ROOT/scripts/tlh-server.service" "$UNIT_DIR/tlh-server.service" \
      "%h/llama-local-light-harness" "$ROOT" "%BACKEND%" "$BACKEND"
    render_template "$ROOT/scripts/tlh-keepalive.service" "$UNIT_DIR/tlh-keepalive.service" \
      "%h/llama-local-light-harness" "$ROOT"
    render_template "$ROOT/scripts/tlh-keepalive.timer" "$UNIT_DIR/tlh-keepalive.timer"
    ok "已写入 $UNIT_DIR/tlh-server.service、tlh-keepalive.service、tlh-keepalive.timer"

    if command -v systemctl >/dev/null 2>&1; then
      systemctl --user daemon-reload 2>/dev/null || warn "daemon-reload 失败（可能不是 systemd 会话）"
      systemctl --user reset-failed tlh-server.service 2>/dev/null || true
      say "    启用保活 timer（开机/登录后每 3 分钟检查）…"
      # 旧版把 tlh-server 本身 enable 成登录自启；现在自启与保活统一交给 timer，
      # 关掉 timer 后服务仍可手动运行，不再被 systemd 自己拉起。
      systemctl --user disable tlh-server 2>/dev/null || true
      rm -f "$UNIT_DIR/default.target.wants/tlh-server.service"
      systemctl --user enable --now tlh-keepalive.timer 2>/dev/null \
        && ok "已 enable 并启动保活 timer" || warn "保活 timer enable 失败"
      say "    提示：若想不登录也运行，执行  sudo loginctl enable-linger $USER"
    else
      warn "没有 systemctl，跳过服务安装"
    fi
  else
    say "    按 --no-service 跳过 systemd 单元（桌面入口照装）"
  fi

  if [ "$INSTALL_DESKTOP" = "1" ]; then
    DESK_DIR="$HOME/.local/share/applications"
    mkdir -p "$DESK_DIR"
    rm -f "$DESK_DIR/llama-local.desktop"   # 旧入口，留着菜单里会出现两条
    chmod +x "$ROOT/scripts/open-tlh.sh" 2>/dev/null || true
    render_template "$ROOT/scripts/tlh.desktop" "$DESK_DIR/tlh.desktop" "@ROOT@" "$ROOT"
    # desktop 规范里 Exec 的 % 是字段码（%f/%u…）：路径真带 % 时要转义成 \%。
    # 这是固定字符串替换、不掺具体路径，sed 在这里是安全的。
    sed -i 's/%/\\%/g' "$DESK_DIR/tlh.desktop"
    chmod +x "$DESK_DIR/tlh.desktop" 2>/dev/null || true
    ok "已写入 $DESK_DIR/tlh.desktop"

    # 桌面图标：GNOME 不把 applications 目录里的条目放到桌面，得单独拷一份。
    # 入口脚本自己判断原生壳能不能跑，跑不了会退回浏览器（见 scripts/open-tlh.sh）。
    DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
    [ -n "$DESKTOP_DIR" ] || DESKTOP_DIR="$HOME/Desktop"
    # 有些桌面默认没有 ~/Desktop；不创建的话图标会被静默跳过（实测反馈“没有图标”）
    if [ -n "$DESKTOP_DIR" ]; then
      mkdir -p "$DESKTOP_DIR"
      rm -f "$DESKTOP_DIR/llama-local.desktop"
      cp -f "$DESK_DIR/tlh.desktop" "$DESKTOP_DIR/tlh.desktop"
      chmod +x "$DESKTOP_DIR/tlh.desktop"
      # GNOME 需要 trusted 标记才能双击运行；失败不影响菜单入口
      gio set "$DESKTOP_DIR/tlh.desktop" metadata::trusted true 2>/dev/null || true
      ok "已放到桌面：$DESKTOP_DIR/tlh.desktop（首次双击若提示，选「允许启动」）"
    fi
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DESK_DIR" 2>/dev/null || true
  else
    say "    按 --no-desktop 跳过桌面入口（systemd 单元照装）"
  fi
fi

cat <<EOF

安装完成。

  放模型：    把 .gguf 放进 $ROOT/models，改 $CONF 的 [model]
  起服务：    $ROOT/scripts/start-llama.sh
              （或用 systemd：systemctl --user start tlh-server）
  开界面：    $ROOT/scripts/open-panel.sh
              （或从桌面 / 应用菜单点「TL Harness」：有原生壳就开壳，没有就用浏览器）
  看状态：    $ROOT/scripts/start-llama.sh --status
EOF

# 装了什么、跳过了什么写清楚：--no-service 不再顺带跳过桌面入口
if [ "$INSTALL_SERVICE" = "0" ] || [ "$INSTALL_DESKTOP" = "0" ]; then
  echo
  if [ "$INSTALL_SERVICE" = "0" ]; then
    warn "按 --no-service 没有安装 systemd 单元（桌面入口已安装）"
  fi
  if [ "$INSTALL_DESKTOP" = "0" ]; then
    warn "按 --no-desktop 没有安装桌面入口（systemd 单元已安装）"
  fi
fi

# 二进制没装好时仍然把服务与入口装完，最后用非零退出码提示「还差一步」。
# 注意：SHA-256 不匹配已在 step 2 里以 exit 3 整脚本中止，不会走到这里。
if [ "$BIN_READY" = "0" ]; then
  echo
  warn "还没装 llama.cpp 二进制：$SERVER_BIN 不存在"
  warn "  放好二进制后重跑本脚本（或 $0 --skip-download 只补服务与入口）"
  exit 2
fi
