# 开发说明

> 目录结构、测试与工程细节。架构设计见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 目录结构

```
llama-local-light-harness/
├── chat-app/            原生外壳（C# WinForms + WebView2）
│   ├── src/*.cs         按类拆开：Program / MainForm / ConsoleForm / Dwm / WindowMemory / DarkMenuRenderer
│   ├── build.ps1        编译 src/*.cs → tlh.exe
│   └── lib/             编译用的 WebView2 托管库（不入库）
├── panel/               控制台（Python 标准库，无第三方依赖）
│   ├── app.py           入口：路由分发（do_GET / do_POST）+ main()
│   ├── ctl.py           工具执行与白名单、信任等级、/api/state 汇总
│   ├── httpbase.py      输出、静态资源、回环 Host / 同源 Origin / 口令校验
│   ├── ops.py           应用参数、常驻重启、保活开关、测速
│   ├── tools.py         工具门面：HANDLERS/run() + re-export；实现看 tools_catalog（静态目录）/
│   │                    tools_common（公共）/ tools_fs（文件类）/ tools_exec（命令·系统·网络类）
│   ├── agent/           服务端回合：loop（编排）→ loop_messages（消息/payload）/ loop_finalize（收尾）/
│   │                    http_support（SSE/准入后截断/失败收尾）/ runs（后台回合登记）/ executor / prompt /
│   │                    transport / events / runtime / view / sessions
│   ├── core/            底层模块（jobrunner / keepalive / search / panelproc / webproxy / background_limits /
│   │                    panelsess + panelsess_io / tuning* / tuner* / sandbox/* …）
│   ├── assets/ui/       控制台前端：render*.js（render-card + render-card-trust）/ actions / recommend / trust / theme；
│   │                    i18n-en.js + i18n-en-console.js（`ui/i18n.js` 注册两份词表）
│   ├── assets/ui-console.css  控制台改版/help-dot/focus/reduced-motion 样式（`ui.html` 在 ui.css 后加载）
│   └── ui.html          控制台界面（classic `<script>` 顺序；纯标记，行数守卫唯一例外）
├── web/                 对话前端（静态页）
│   ├── chat.html        只加载 theme-boot / vendor katex / 唯一 module 入口 assets/chat/main.js
│   ├── assets/chat/     main.js 的纯副作用 import 图：core → markdown / render-meta / render-msg / …；
│   │                    settings-markup / events-settings / … 叶子模块 IIFE + 显式 window 导出
│   ├── vendor/katex/    离线 KaTeX
│   └── skins/           默认模型图标（skins.json 只留默认项；背景图不入库）
├── scripts/
│   ├── start-llama.ps1  启动 / 切换 / 停止 / 保活检查（通用辅助在 start-llama-common.ps1）
│   ├── register-keepalive.ps1
│   ├── dev/             开发辅助：browser_sse_smoke.mjs + smoke-*.mjs（真实无头 Edge 冒烟）
│   ├── llama.conf.example.ini
│   └── linux/           Linux 开发/自检脚本（run.sh、06-check-server.sh，见其 README）
├── shell/               Linux 可选 GTK 外壳（双面板 + 浮出，需自行装依赖）
├── docs/                架构、配置说明
├── bin/                 llama.cpp 二进制（自行下载）
├── tests/               unittest + tests/js/*.cjs；公共夹具在 tests/_*.py / tests/_*.cjs
└── models/              GGUF 模型（自行放置）
```

## 测试

```bash
# Linux / macOS 上通常只有 python3
python3 -m unittest discover -s tests -v
# Windows 上一般用 python
python -m unittest discover -s tests -v
```

- **纯逻辑单测**：GGUF 头解析、一键推荐（KV / 显存预算 / 卸载 / tps）、路径与越界、配置读写、模型槽位与命名、信任策略、头像存储、个人资料不进入上下文
- **API 冒烟**：自动起一个临时面板（随机端口 + 临时 conf/data），检查静态页、`state` / `tools` / `skins` / `sessions`、`fs/mkdir` / `fs/move`、已删除的 `tools/exec` 返回 404、未知路由 404；不动真实会话
- 只依赖 Python 标准库，不需要 pytest、外网或模型文件；部分测试会起**本地回环**服务、短暂子进程（最长 30 秒）和硬件探测桩——都是本机行为，不访问外网（审计 P2-15 后如实描述）
- **v0.3.2 LoRA/Skill 专项**：`tests/test_lora_*.py`（存储/模型卡/API/启动参数/预算/CLI/启动脚本/运行时/推荐/精调/集成）、`tests/test_skill_*.py`、`tests/test_skills_api.py`、`tests/test_model_assets_ui.py`、`tests/test_pick_files.py`，以及 `tests/js/model_assets_*.test.cjs`、`pick_files.test.cjs`；`test_lora_launcher.py` 在无 Linux-only `start-llama.sh` 的分支自动 skip，Linux CI 实际运行。运行时缩放门槛、数据目录与 API 形状见 `docs/CONFIG.md`「LoRA 适配器与技能」。
- **浏览器冒烟**：`tests/test_browser_sse_smoke.py` 启动临时面板 + 假上游 + 无头 Edge，覆盖 module/chat/审批/取消/
  续传/prefill/布局/设置/语言/控制台等场景；需要 Node 21+（全局 `WebSocket`）与 Edge/Chrome，缺环境时 skip。
  `scripts/dev/browser_sse_smoke.mjs` 是入口，场景拆在 `scripts/dev/smoke-*.mjs`，共享夹具在 `tests/_browser_smoke.py`。
- **模块化守卫**：`tests/test_module_sizes.py` 要求生产源码/前端 JS/样式/脚本/测试 ≤600 行（`panel/ui.html` 为
  唯一登记例外）；`tests/test_frontend_modules.py` 守两个页面的加载图/导出/重名/同步；
  `tests/test_module_references.py` 守 from-import/`A.*`/未定义全局名（含 `agent.*` 包）。
- 测试文件也可按主题拆（本轮把 tuner/agent_loop/models/launcher/api_smoke/api_agent_http/console_dropdown 等拆成
  多个 <600 行文件）；新测试文件请用 `tests/test_*.py` 或 `tests/js/*.test.cjs` 命名，helper 用下划线前缀，
  确保 `unittest discover -s tests` 与 CI 的 `tests/js/*.cjs` 循环都能收全。

## 发布打包与示例图片

发布资产（双平台源码发布、tag/资产命名与上传检查清单）见 [RELEASING.md](RELEASING.md)。
本页只记打包器的两条硬约束：

- 仓库里的 README / docs 可以放示例截图（建议放在 `docs/` 下，如 `docs/img/`）。
- **发布包永远不带示例图片**（体积考虑）：`scripts/release_pack.py` 打包时会把 Markdown/HTML 的图片嵌入剥掉、
  删除 `docs/`、`screenshots/`、`examples/` 下的图片文件；README 与 tag 的「去图版本」比对。
- 运行期图标（`web/assets/`、`web/skins/`、`chat-app/assets/`）不属于示例图片，会保留。
- 该规则由 `tests/test_release_pack.py` 的「示例图片永远不进包」用例守护。
