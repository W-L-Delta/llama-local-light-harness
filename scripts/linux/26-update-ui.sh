#!/usr/bin/env bash
# ============================================================
#  26-update-ui.sh —— 把 Windows 仓库里的最新代码同步到 Linux 安装目录
#
#  做什么：
#    1. 备份 ~/llama-ui 里将被覆盖的文件（含 llama.conf.ini）
#    2. 从 <Windows 仓库>/llama-local 复制 panel/ web/ shell/ scripts/
#    3. 清理已不再被引用的旧前端产物（chat-1.js / chat-2.js / ui-1.js 之类）
#    4. 给 llama.conf.ini 补 [server] jinja = true（若缺；改前先备份）
#    5. 重启面板，并让 llama-server 重启一次以加载 --jinja
#    6. 自检：面板 200 / 服务 200 / argv 里有 --jinja / 引擎池状态
#
#  不做什么：不动 panel/data（会话）、不动 llama.conf.ini 的其它值
#
#  用法：
#    bash scripts/linux/26-update-ui.sh
#    或 bash scripts/linux/run.sh 26-update-ui.sh
#
#  可覆盖的变量：SRC_REPO（源仓库）、DEST（安装目录）、
#                PANEL_PORT（默认 8090）、SERVER_PORT（默认 8080）
# ============================================================
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SHARE="$(cd "$HERE/../../.." && pwd)"
SRC_REPO="${SRC_REPO:-$(cd "$HERE/../.." && pwd)}"   # 默认就是本仓库；可用 SRC_REPO=... 覆盖
DEST="${DEST:-$SRC_REPO}"                     # 默认原地安装（仓库即安装目录）；可用 DEST=... 覆盖
PANEL_PORT="${PANEL_PORT:-8090}"
SERVER_PORT="${SERVER_PORT:-8080}"
TS="$(date +%Y%m%d-%H%M%S)"
BAK="$DEST/.backup-$TS"

say()  { printf "\n\033[36m== %s ==\033[0m\n" "$*"; }
ok()   { printf '   OK  %s\n' "$*"; }
warn() { printf '   !!  %s\n' "$*"; }
die()  { printf '   XX  %s\n' "$*" >&2; exit 1; }

# ---- 同步清单：按目录生成（供备份/复制共用；--list 可单独打印） ----
# 要同步的代码文件：按目录生成（以前是手写清单，拆模块后必然漏文件，导致目标机
# import 失败）。用户数据/备份/缓存不碰；第三方 vendor 由安装器负责。
list_files() {
  (
    cd "$SRC_REPO" || exit 1
    find panel web -type f \
      \( -name '*.py' -o -name '*.js' -o -name '*.css' -o -name '*.html' \
         -o -name '*.json' -o -name '*.png' -o -name '*.svg' -o -name '*.ico' \
         -o -name '*.woff2' -o -name '*.ini' \) \
      ! -path 'panel/data/*' ! -path 'panel/backups/*' \
      ! -path '*/__pycache__/*' ! -path 'web/vendor/*' \
      -print
    printf '%s\n' scripts/start-llama.sh scripts/llama.conf.example.ini scripts/llama-bin-hashes.txt
  ) | sort -u
}

# --list：只打印要同步的文件（给测试/自查用），不碰任何文件
if [ "${1:-}" = "--list" ]; then
  [ -d "$SRC_REPO/panel" ] || die "找不到 $SRC_REPO/panel"
  FILES="$(list_files)"
  [ -n "$FILES" ] || die "源里没找到可同步的文件（$SRC_REPO）"
  printf '%s\n' "$FILES"
  exit 0
fi
say "0. 检查源目录"
[ -d "$SRC_REPO/panel" ] || die "找不到 $SRC_REPO/panel
   这条脚本默认从 <仓库上层>/llama-local 读代码（$SHARE/llama-local）。
   如果你把仓库放别处，用 SRC_REPO=/path/to/llama-local 覆盖。"
ok "源：$SRC_REPO"
FILES="$(list_files)"
[ -n "$FILES" ] || die "源里没找到可同步的文件（$SRC_REPO）"
if [ "$SRC_REPO" = "$DEST" ]; then
  ok "原地安装：仓库目录就是安装目录（$DEST），没有需要同步的第二份副本"
  ok "改了代码直接生效；要重启面板用 scripts/open-panel.sh 或重新打开页面"
  exit 0
fi
[ -d "$DEST" ] || die "找不到安装目录 $DEST（先跑过 setup-linux.sh，或用 DEST=... 指定）"
ok "目标：$DEST"

ok "待同步 $(printf '%s\n' "$FILES" | wc -l | tr -d ' ') 个文件"

say "1. 备份将被覆盖的文件"
mkdir -p "$BAK" || die "创建备份目录失败：$BAK"
while IFS= read -r rel; do
  if [ -f "$DEST/$rel" ]; then
    mkdir -p "$BAK/$(dirname "$rel")"
    cp -a "$DEST/$rel" "$BAK/$rel" || die "备份失败：$DEST/$rel → $BAK/$rel（未继续覆盖）"
  fi
done <<EOF
$FILES
EOF

ok "备份到 $BAK"

say "2. 复制最新文件"
copy_one() {
  local rel="$1"
  if [ ! -f "$SRC_REPO/$rel" ]; then warn "源里没有 $rel（跳过）"; return 0; fi
  mkdir -p "$DEST/$(dirname "$rel")"
  cp -f "$SRC_REPO/$rel" "$DEST/$rel" || die "复制失败：$rel"
  ok "$rel"
}
while IFS= read -r rel; do
  copy_one "$rel"
done <<EOF
$FILES
EOF
chmod +x "$DEST/shell/tlh_shell.py" "$DEST/scripts/start-llama.sh" 2>/dev/null || true

say "3. 清理已不再引用的旧前端产物"
# 历史版本在部署目录里留下过 chat-1.js / chat-2.js / ui-1.js 之类的
# 「模块名+编号」文件；新版已经不再生成它们。删之前先确认 web/ 和 panel/
# 里没有任何地方再引用该文件名，避免把还挂着的页面删坏。
cleanup_old_assets() {
  local dir="$1" pat="$2" f base grep_rc
  [ -d "$dir" ] || return 0
  for f in "$dir"/$pat; do
    [ -f "$f" ] || continue
    base="$(basename "$f")"
    grep -rqF --exclude="$base" "$base" "$DEST/web" "$DEST/panel" 2>/dev/null
    grep_rc=$?
    if [ "$grep_rc" -eq 0 ]; then
      warn "仍被引用，保留：$f"
    elif [ "$grep_rc" -eq 1 ]; then
      rm -f "$f" && ok "已删除无引用的旧文件：$f"
    else
      # grep 本身出错（例如不支持 --exclude）时宁可不删
      warn "无法确认引用关系（grep rc=$grep_rc），保留：$f"
    fi
  done
}
cleanup_old_assets "$DEST/web/assets/chat" 'chat-[0-9]*.js'
cleanup_old_assets "$DEST/panel/assets/ui" 'ui-[0-9]*.js'

say "4. 给配置补 [server] jinja = true"
CONF="$DEST/scripts/llama.conf.ini"
if [ -f "$CONF" ]; then
  # 改配置前先单独备份一份；以后回滚能看到原文件
  mkdir -p "$BAK/scripts"
  cp -a "$CONF" "$BAK/scripts/llama.conf.ini" || die "备份配置失败：$CONF"
  python3 - "$CONF" <<'PY' || die "修改配置失败（原文件已备份到 $BAK/scripts/llama.conf.ini）"
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text(encoding="utf-8-sig")
if re.search(r"(?m)^\s*jinja\s*=", s):
    print("   已有 jinja 配置，保持不动")
else:
    if re.search(r"(?m)^\s*parallel\s*=", s):
        s = re.sub(r"(?m)^(\s*parallel\s*=.*)$", r"\1\njinja      = true", s, count=1)
        p.write_text(s, encoding="utf-8")
        print("   已插入 jinja = true")
    else:
        print("   没有 [server] parallel 行，跳过（可手动加 jinja = true）")
PY
else
  warn "没有 $CONF（还没生成配置？）"
fi

say "5. 重启外壳与面板"
pkill -f "$DEST/shell/tlh_shell.py" 2>/dev/null && ok "已关闭旧的 GTK 窗口" || true
rm -f "$DEST/shell/shell.lock" 2>/dev/null || true

panel_restarted=0
# 旧版 09-systemd.sh（现在在 legacy/）装的是系统级单元 /etc/systemd/system/llama-panel.service，
# 所以先看系统单元；--user 只适用于手工装成用户单元的机器。
if systemctl list-unit-files llama-panel.service 2>/dev/null | grep -q '^llama-panel\.service'; then
  if sudo -n systemctl restart llama-panel 2>/dev/null; then
    ok "已重启系统级 llama-panel"
    panel_restarted=1
  elif [ -t 0 ]; then
    # 没有免密 sudo：在交互终端里直接提示输入密码
    if sudo systemctl restart llama-panel; then
      ok "已重启系统级 llama-panel（sudo）"
      panel_restarted=1
    else
      warn "sudo systemctl restart llama-panel 失败"
    fi
  else
    warn "需要 sudo 才能重启系统级 llama-panel，请手动执行： sudo systemctl restart llama-panel"
  fi
elif systemctl --user list-unit-files llama-panel.service 2>/dev/null | grep -q '^llama-panel\.service'; then
  if systemctl --user restart llama-panel 2>/dev/null; then
    ok "已重启用户级 llama-panel"
    panel_restarted=1
  else
    warn "用户级 llama-panel 重启失败，请手动： systemctl --user restart llama-panel"
  fi
elif pgrep -f "$DEST/panel/app\.py" >/dev/null 2>&1; then
  # 没有 systemd 单元：裸进程部署，杀掉重起
  pkill -f "$DEST/panel/app\.py" 2>/dev/null || true
  sleep 1
  ( cd "$DEST" && nohup /usr/bin/python3 panel/app.py --port "$PANEL_PORT" >>"$DEST/panel/panel.log" 2>&1 & )
  ok "没有 systemd 单元，已用裸进程重启面板"
  panel_restarted=1
else
  warn "没找到 llama-panel 服务和面板进程，请手动启动： cd $DEST && python3 panel/app.py --port $PANEL_PORT &"
fi
for i in $(seq 1 20); do
  sleep 1
  if curl -sf --max-time 2 "http://127.0.0.1:$PANEL_PORT/api/state" >/dev/null 2>&1; then ok "面板已就绪（${i}s）"; break; fi
  [ "$i" = 20 ] && warn "面板 20 秒还没起来，看 journalctl -u llama-panel -n 30"
done

say "6. 重启 llama-server（让 --jinja 生效）"
if curl -sf --max-time 3 -X POST -H 'Content-Type: application/json' -d '{}' \
     "http://127.0.0.1:$PANEL_PORT/api/restart" >/dev/null 2>&1; then
  ok "已请求重启"
  for i in $(seq 1 40); do
    sleep 3
    if curl -sf --max-time 3 "http://127.0.0.1:$SERVER_PORT/health" >/dev/null 2>&1; then
      ok "服务已就绪（$((i*3))s）"; break
    fi
    [ "$i" = 40 ] && warn "120 秒未就绪，看 $DEST/logs/llama-server.err.log"
  done
else
  warn "调不动 /api/restart（可能面板还没起来），稍后手动重启服务"
fi

say "7. 自检"
PANEL_PORT="$PANEL_PORT" SERVER_PORT="$SERVER_PORT" DEST_DIR="$DEST" python3 - <<'PY'
import json, os, urllib.request
panel_port = os.environ.get("PANEL_PORT") or "8090"
server_port = os.environ.get("SERVER_PORT") or "8080"
dest = os.environ.get("DEST_DIR") or os.path.expanduser("~/llama-ui")
def get(url, timeout=10):
    return json.loads(urllib.request.urlopen(url, timeout=timeout).read().decode())
try:
    st = get(f"http://127.0.0.1:{panel_port}/api/state")
    print(f"   面板  : ok  槽位={list((st.get('models') or {}).keys())}")
    print(f"   active: {st.get('active')}  running={st.get('running')}")
    w = st.get("web") or {}
    print(f"   联网  : enabled={w.get('enabled')} jina={w.get('jina')} proxy={w.get('use_system_proxy')}")
    print(f"   引擎  : {json.dumps(w.get('engines'), ensure_ascii=False)}")
    m = next(iter((st.get("models") or {}).values()), {})
    if "trust" in m:
        print(f"   代码  : ok  新面板已生效（trust={m.get('trust')}, ask={m.get('trust_ask')}）")
    else:
        print("   代码  : !! 面板还是旧进程（state 里没有 trust 字段）")
        print("           → 重启没成功，请执行： sudo systemctl restart llama-panel")
    try:
        h = get(f"http://127.0.0.1:{server_port}/health", timeout=5)
        print(f"   服务  : ok  status={h.get('status')}（端口 {server_port}）")
    except Exception as e:
        print(f"   服务  : !! 端口 {server_port} 不可用：{e}")
    # 工作区检查：Linux 上最常见的坑是 conf 里还留着 Windows 路径，文件工具全落到奇怪的地方
    t = get(f"http://127.0.0.1:{panel_port}/api/tools")
    ws = t.get("workspace") or ""
    note = t.get("workspace_note") or ""
    if ws and os.path.isdir(ws):
        print(f"   工作区: ok  {ws}")
    else:
        print(f"   工作区: !! 不可用 {ws}")
    if note:
        print(f"           {note}")
        print(f"           → 改 {dest}/scripts/llama.conf.ini 的 [tools] workspace，不用重启面板")
except Exception as e:
    print("   面板 API 读取失败:", e)
PY

echo
echo "   llama-server 命令行里的关键参数："
ps -o args= -C llama-server 2>/dev/null | head -1 | tr ' ' '\n' \
  | grep -E -- '--jinja|--mmproj|--reasoning-format|--ctx-size|--n-gpu-layers' \
  | sed 's/^/     /' || echo "     （没抓到进程）"

say "完成"
cat <<EOT
   下一步：
     · 重新打开界面：浏览器访问 http://127.0.0.1:$PANEL_PORT/chat
       （装过桌面入口的话，从应用菜单点「TL Harness」）
     · 先看自检里的「代码」一行：ok 才说明新面板真的生效了
     · 控制台右列应有「模型信任等级」卡，模型参数表头应有「一键推荐」
     · 对话页顶栏应有「控制台」按钮；设置弹窗里不应再有控制台入口
   回滚：把 $BAK 里的文件拷回去，再重启面板即可
EOT
