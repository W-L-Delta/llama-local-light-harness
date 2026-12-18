# 开发说明

> 目录结构、测试与工程细节。架构设计见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 目录结构

```
llama-local/
├── chat-app/            原生外壳（C# WinForms + WebView2）
│   ├── src/*.cs         按类拆开：Program / MainForm / ConsoleForm / Dwm / WindowMemory / DarkMenuRenderer
│   ├── build.ps1        编译 src/*.cs → tlh.exe
│   └── lib/             编译用的 WebView2 托管库（不入库）
├── panel/               控制台（Python 标准库，无第三方依赖）
│   ├── app.py           入口：路由分发（do_GET / do_POST）+ main()
│   ├── ctl.py           工具执行与白名单、信任等级、/api/state 汇总
│   ├── httpbase.py      输出、静态资源、回环 Host / 同源 Origin / 口令校验
│   ├── ops.py           应用参数、常驻重启、保活开关、测速
│   ├── tools.py         文件 / 联网工具与安全护栏
│   ├── core/            底层模块（jobrunner / keepalive / search / panelproc …）
│   ├── assets/ui/       控制台前端：render*.js / actions / recommend / trust / theme
│   ├── ui.html          控制台界面
│   └── start.cmd
├── web/                 对话前端（静态页）
│   ├── chat.html
│   ├── vendor/katex/    离线 KaTeX
│   └── skins/           默认模型图标（skins.json 只留默认项；背景图不入库）
├── scripts/
│   ├── start-llama.ps1  启动 / 切换 / 停止 / 保活检查
│   ├── register-keepalive.ps1
│   ├── llama.conf.example.ini
│   └── linux/           Linux 开发/自检脚本（run.sh、06-check-server.sh、26-update-ui.sh）
├── shell/               Linux 可选 GTK 外壳（双面板 + 浮出，需自行装依赖）
├── docs/                架构、配置说明
├── bin/                 llama.cpp 二进制（自行下载）
└── models/              GGUF 模型（自行放置）
```

## 测试

```bash
# Linux / macOS 上通常只有 python3
python3 -m unittest discover -s tests -v
# Windows 上一般用 python
python -m unittest discover -s tests -v
```

- **纯逻辑单测**：GGUF 头解析、一键推荐（KV / 显存预算 / 卸载 / tps）、路径与越界、配置读写、模型槽位与命名、信任策略、头像存储、用户资料不进入上下文
- **API 冒烟**：自动起一个临时面板（随机端口 + 临时 conf/data），检查静态页、`state` / `tools` / `skins` / `sessions`、`fs/mkdir` / `fs/move`、已删除的 `tools/exec` 返回 404、未知路由 404；不动真实会话
- 只依赖 Python 标准库，不需要 pytest、外网或模型文件；部分测试会起**本地回环**服务、短暂子进程（最长 30 秒）和硬件探测桩——都是本机行为，不访问外网（审计 P2-15 后如实描述）

## 发布打包与示例图片

发布资产（v0.3.0 起的混合发布、tag/资产命名、Windows 预编译包与上传检查清单）见 [RELEASING.md](RELEASING.md)。
本页只记打包器的两条硬约束：

- 仓库里的 README / docs 可以放示例截图（建议放在 `docs/` 下，如 `docs/img/`）。
- **发布包永远不带示例图片**（体积考虑）：`scripts/release_pack.py` 打包时会把 Markdown/HTML 的图片嵌入剥掉、
  删除 `docs/`、`screenshots/`、`examples/` 下的图片文件；README 与 tag 的「去图版本」比对。
- 运行期图标（`web/assets/`、`web/skins/`、`chat-app/assets/`）不属于示例图片，会保留。
- 该规则由 `tests/test_release_pack.py` 的「示例图片永远不进包」用例守护。
