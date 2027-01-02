# TLH 工具清单（模型可调用）

> 工具集版本：**v0.6**（与 TLH 发布版本无关；当前 54 个能力工具 + 1 个上下文维护 meta 工具）。

共 **54 个能力工具 + 1 个上下文维护 meta 工具（`recall_context`）**。下表列的是 54 个能力工具；
`recall_context` 单列在「上下文维护 meta 工具」一节——它不是普通能力工具，不占能力档位，也不受卡上
`tools_allowed` 的能力清单限制。沙箱开启时 `list_dir` / `read_file` / `glob` / `write_file` / `edit_file` /
`apply_patch` / `delete_file` / `move_file` / `run_command` / `run_python` / `run_in_background`
在受限 worker 里运行（`run_in_background` 通过内部 runner `run_command_bg` 托管长驻 worker）；
`web_search` / `web_fetch` / `http_request` / `system_info` / `get_time` / `ask_user` / `todo_write` /
`read_output` / `stop_background` / `list_jobs` / `view_image` / `search_text` 留在面板主进程（范围见 `docs/CONFIG.md` 的 `[sandbox]`）；
`recall_context` 是上下文维护 meta 工具，也在面板主进程只读本会话归档、不进沙箱。

调用受**工具等级**（模型适配，卡段 `tools_tier`：`tier1` / `tier2` / `tier3` / `custom`，可按卡随时改）、
**卡片权限上限**（`tools_level`，未写回落 `[tools] level`）、**会话权限**（`off/read/write/full`）与
**信任/询问策略及每工具限额**约束。最终可用工具 = `tools_allowed`（档位/自定义清单）∩ 权限允许的目录项。
`recall_context` 不参与这套能力清单交集：它不计入档位、不占 `tiers_tool_names`、不受卡上 `tools_allowed`
限制，会话权限达到 `read` 即随会话可用（权限 `off` 仍不可用；见「上下文维护 meta 工具」）。
**档位是适配不是授权**：每个档都跨 read/write/full；档 1 也有 `write_file` / `edit_file` / `run_command`；
档 3 包含所有 54 个能力工具；自定义可手选任意子集（空清单 = 无能力工具；`recall_context` 是另列 meta 工具，
会话权限 ≥ `read` 时仍随会话可用）。没有“按模型大小禁止选高档”。
联网开关已移除：`web_search` / `web_fetch` 只受档位与权限约束；`http_request` 也只受档位/权限，

> 2027-01-01 起读侧还支持**可选的新五维卡字段**（卡段 `tools_source` / `tools_mode` / `tools_mcp`，
> 见 `docs/CONFIG.md`「五维工具面」）。旧卡不写这些键时完全保持本页描述的 `tools_tier` / `tools_allowed`
> 行为；新卡的 `standard` / `office` / `code` 模式按设计标签裁剪，`search_text` 已合并旧 `grep` 与
> `search_codebase`（旧名只保留执行侧兼容别名/隐藏 handler，不再进入目录或新卡自定义清单）。
但永远只访问公网地址（禁止 localhost/私网）。

| 工具 | 最低权限 | 审批 | 作用 |
|---|---|---|---|
| `list_dir` | read | 否 | 列目录 |
| `read_file` | read | 否 | 读文本（带行号，支持 offset/limit） |
| `glob` | read | 否 | 按通配符找文件 |
| `search_text` | read | 否 | 文本检索（合并旧 `grep` + `search_codebase`）：普通模式按空白拆词并要求同一行全部命中，`regex=true` 整条当正则；支持 include/context/相关度排序/分组；无索引、不联网 |
| `system_info` | read | 否 | 本机 OS/CPU/内存/GPU/磁盘（只读、白名单字段） |
| `get_time` | read | 否 | 当前本地时间与 UTC（带时区） |
| `web_search` | read | 否 | 联网搜索 |
| `web_fetch` | read | 否 | 抓网页/PDF 正文 |
| `todo_write` | read | 否 | 本会话待办清单（不写工作区） |
| `write_file` | write | 是 | 覆盖/追加写文件；`append=true` 时若原文件末尾无换行符（含中文/emoji 结尾）会先补一个换行再追加，返回行数与字节数 |
| `edit_file` | write | 是 | 按唯一片段替换（需要批准） |
| `apply_patch` | write | 是 | 按 unified diff 原子改多处 |
| `delete_file` | write | 是 | 删除工作区内文件/空目录（`full` 也不许越界） |
| `move_file` | write | 是 | 移动/重命名工作区内文件或空目录（`full` 也不许越界，不覆盖目标） |
| `run_command` | full | 是 | 执行 PowerShell / shell 命令（同原 shell） |
| `run_python` | full | 是 | 执行 Python 片段（代码经 stdin/临时脚本，不经 shell 拼引号，同一沙箱） |
| `run_in_background` | full | 是（`background`/高危） | 后台启动 shell 命令，返回 job_id；与 run_command 同沙箱/白名单；最长 30 分钟；每会话最多 2 个、全局 8 个，日志上限 1,000,000 字节；复杂命令请先写临时脚本 |
| `read_output` | read | 否 | 按 job_id 读取本会话后台任务的状态与增量输出；`offset` 游标、可选 `wait_ms`（0–30000）等待新输出 |
| `stop_background` | read | 否 | 停止当前会话的 job_id：只管理任务、不执行命令；通知 worker 杀整棵进程树并等最多约 8 秒，幂等返回最终状态；已有日志保留 |
| `list_jobs` | read | 否 | 列出当前会话的后台任务（最多 20 条，running 优先，含约 1 小时内已结束记录）：job_id/status/exit_code/耗时/命令摘要 |
| `view_image` | read | 否 | 把工作区图片交给当前模型原生视觉（PNG/JPEG/GIF/WebP，≤8MB）；仅实际加载实例 `/props.modalities.vision` 为真且支持工具调用时下发 |
| `ask_user` | read | 否 | 向操作者提出一个澄清问题（档 3；仅交互式聊天；内嵌卡片） |
| `http_request` | full | 是 | 公网 HTTP GET/POST/PUT/PATCH/DELETE，原始状态/头/正文，`json`/`body` 二选一 |
| `download_file` | write | 是 | 公网 http/https **GET** 下载到工作区（只接受公网、SSRF 逐跳校验/钉 IP；不带自定义 header/Cookie/登录；流式写 `.part` 后原子替换）；默认 50MB，硬上限由控制台 `[tools] download_max_mb`（默认 512MB）决定；目标已存在默认拒绝（`overwrite=true` 才覆盖）；返回路径/字节/SHA256 |
| `list_checkpoints` | read | 否 | 列出本会话最近的文件快照（写类工具执行前自动建；最多 20 份/14 天）；只读 |
| `undo` | write | 是 | 按快照 id 还原快照里**原本已存在**的文件；不删除快照后新建的文件；只还原工作区内文件 |
| `copy_file` | write | 是 | 二进制安全复制单个文件：默认不覆盖，`overwrite=true` 覆盖前快照；源 `path`/`source`，目标 `destination`/`dest`/`dest_path` |
| `archive` | write | 是 | zip 创建/列出/解压：防 zip-slip/符号链接/加密/条目与大小上限；默认不覆盖，`overwrite=true` 覆盖前快照；`action=create` 用 `sources` 打包到 `path` |
| `http_local` | full | 是 | 受控访问本机 loopback HTTP（极高危）：只允许 `http://` loopback，端口须在 `[tools] http_local_allowed_ports` 白名单（默认空=关闭），面板端口永远禁止；不跟随重定向、不带凭据类 header |
| `screenshot` | write | 是 | 把本地 SVG/HTML（`path`）或公网 URL（`url`）渲染为 PNG；宽高默认 1280×800、超时默认 30 秒；`output` 指定目标，`region` 裁剪；默认不覆盖，覆盖前快照 |
| `capture_window` | full | 是 | 截取指定窗口为 PNG（高危；仅 Windows）：`hwnd`/`handle` 或 `title`/`window` 二选一；默认不覆盖，覆盖前快照 |
| `capture_desktop` | full | 是 | 截取整个桌面/多屏为 PNG（极高危低频）：`all_screens` 默认 true；默认不覆盖，覆盖前快照 |
| `clipboard` | write | 是 | 读写系统文本剪贴板（host-side，涉及隐私）：`action=read`（默认）或 `write` + `text`/`content`；异常不回显内容 |
| `git_inspect` | read | 否 | 只读 git：status/diff/log/show/branch；`cwd` 限工作区内；不做 shell、不联网 |
| `git_commit` | write | 是 | git add/commit（高危但高频）：`message` 必填，`files`/`paths` 或 `all=true`；不做 push/reset --hard/rebase/merge |
| `git_branch` | write | 是 | 分支列表/创建/切换：`action=list`（默认）/create/switch，`name`/`branch`；不做 merge/rebase/reset/push |
| `git_clone` | full | 是 | 公网 http(s) 仓库浅克隆到工作区：仅公网、无凭据、`dest`/`path` 为新目录、`depth` 默认 1（1..10），不递归 submodule |
| `run_tests` | full | 是 | 自动识别 pytest/unittest/npm/cargo/go 或显式 `command`；同 run_command 的沙箱/白名单/审计；返回 JSON 结构化 exit_code/passed/failed/errors/skipped/failures/output_excerpt；cwd 限工作区内，超时 5–600 秒（默认 180） |
| `diff_view` | read | 否 | 只读 unified diff 预览：`path+patch` 在内存预演 apply_patch（不写盘），`path+other` 比较两文件，`context` 0–10 |
| `env_info` | read | 否 | 只读环境报告：探测 python/node/npm/git/pwsh/powershell/pip/uv/docker/cargo/go/make，浏览器 Chrome/Edge/Firefox，可选命令 pandoc/libreoffice/soffice/pdftoppm/pdftotext，可选模块 docx/openpyxl/pptx/PIL，以及截图/剪贴板后端和各工具就绪状态（不启动浏览器、不安装、不联网、单项失败降级，缓存 60s） |
| `watch` | read | 否 | 有界等待**调用期间**的文件变更（以调用时刻为基线，≤30 秒）：只报等待窗口内的新增/删除/修改，不回看调用前已发生的改动；`timeout_ms=0` 只取基线立即返回无变化；不常驻、不写文件 |
| `template` | write | 是 | 本地内置项目模板：`action=list` 查看；`action=create` 在空/不存在 dest 生成（python-cli / python-lib / static-web）；非空目标/已有文件拒绝，不覆盖，不联网 |
| `notify` | read | 否 | 给操作者发提醒：应用内 toast 队列 + best-effort 系统通知；message ≤500 字、限频；不写工作区/不联网 |
| `schedule` | full | 是 | 管理定时固定命令（`add/list/remove/pause/resume`）：**add 每次必须操作者确认**；登记后只按原样 `command` 每隔 `interval_sec`（30–86400）无人值守执行、不弹审批、不可改命令；`max_runs` 可选（0=不限）；命令在登记时的工作区内运行 |
| `read_document` | read | 否 | 读 PDF/DOCX/XLSX/PPTX 结构化文本：`path` + `pages`/`paragraphs`/`tables`/`sheets`/`range`/`slides` 范围与 `max_chars`（默认 8000）；不支持旧版 `.doc/.xls/.ppt` 与扫描 PDF（不做 OCR） |
| `create_docx` | write | 是 | 生成 DOCX：`path` + `content`（别名 `markdown`）/`blocks`/`title`；已存在目标默认覆盖（先快照），`overwrite=false` 拒绝；不支持图表 |
| `create_xlsx` | write | 是 | 生成 XLSX：`path` + `sheets`（`rows`/`csv`/`header`/`widths`/`styles`/`cells`）或 `csv`/`csv_name`/`title`；默认覆盖（先快照）；不支持图表/VBA |
| `create_pptx` | write | 是 | 生成 PPTX：`path` + `slides` 必填（`title`/`bullets`/`table`/`image`）；默认覆盖（先快照）；不支持图表/备注/动画 |
| `edit_docx` | write | 是 | 编辑 DOCX：`path` + `output`（默认原地）/`replace`/`placeholders`/`tables`/`include_headers`；默认覆盖（先快照）；保留未改动部件 |
| `edit_xlsx` | write | 是 | 编辑 XLSX：`path` + `output`（默认原地）/`operations`（`set_cells`/行列增删/工作表增删改名）/`set`；默认覆盖（先快照）；公式引用不随行列移动改写 |
| `edit_pptx` | write | 是 | 编辑 PPTX：`path` + `output`（默认原地）/`operations`（`set_slide`/`replace_text`/`add_slide`/`delete_slide`/`move_slide`）；默认覆盖（先快照） |
| `export_pdf` | write | 是 | DOCX/XLSX/PPTX/Markdown/HTML → PDF：`source`（别名 `input`）+ `path`（别名 `output`）/`overwrite`/`timeout_sec`（默认 60，5..180）；Office 格式需 Edge/Chromium，Markdown/HTML 可降级纯文本 PDF；源文件只读 |
| `pdf_pages` | write | 是 | PDF 页面操作：`action=merge/extract/rotate/split`，`inputs`、`path`、`output`、`pages`、`angle`、`output_dir`、`ranges`、`chunks`；拆分对每个已存在目标逐一快照；默认覆盖（`overwrite=false` 拒绝） |
| `diff_document` | read | 否 | 比较两份 DOCX/XLSX/PPTX/PDF 的结构化文本：`path`+`other`（别名 `a`+`b`）/`context`（默认 3，0..10）/`max_chars`；旧版格式拒绝 |

- **最低权限**：会话权限达到这一档才能调用（`read < write < full`；`off` 不能用任何工具）。
  `delete_file` / `move_file` 在 `write` 档可用，但永远限定工作区内（即使 `full` 也拒绝越界）；
  `write_file` / `edit_file` / `apply_patch` 越界仍需 `full` 且每次确认。
- **审批**：标「是」的工具 `approval=true`；实际弹窗规则见下节。需要审批时，执行面必须携带
  **一次性票据**（缺失 / 过期 / 被拒 / 参数、级别、工作区或模型卡变过一律拒绝执行）。
- **审批种类**：`read` / `ask` 低风险不弹窗；`web` 中风险；`write` 中风险/越界为高；`delete`、`move`、
  `exec`、`background`、`http` 为高风险。`run_in_background` 是独立的 `background` 类（不与 `run_command`/
  `run_python` 共用 `exec` 的「同类已问过」），标准信任下同类首次仍需单独批准；`http_request` 无论 GET/POST
  都 `approval=true`，不自动重定向、不自动重试；直连有 60 秒总时限（响应头+响应体；慢速滴流也会中止，超时返回「读取超时」、不返回半截内容）。`stop_background` 也归 `background` 类但 **`approval=false`、level=read**：它只按本会话 job_id 收尾、不接受命令文本，所以不需要重新批准（控制台 KIND 显示为“后台任务”）。
- **文本检索（`search_text`）与旧别名**：`search_text` 合并旧 `grep` + `search_codebase` 的检索能力；旧名只在
  执行入口映射到 `search_text`（审批/审计/快照按规范名），不再进入目录/档位/新卡自定义清单。
  `search_text` 本身在面板主进程执行：无索引/无 embedding，跳过忽略目录、>512KB 与二进制文件，最多扫描
  5000 个文件、输出约 9000 字符；正则复用旧 `search_codebase` 的**进程内**匹配（没有独立子进程的
  ReDoS 隔离），复杂正则请改普通关键词或拆小。保留的旧 `grep` 隐藏 handler 仍走 `panel/core/grep_scan.py`
  独立子进程，有 **5 秒硬超时**、命中上限 200 处、最多 3000 个文件、单文件 400KB，供旧调用指纹兼容。
- **复杂命令引号提示**（2026-12-22）：`run_command` / `run_in_background` 的中文与英文描述都明确提醒——复杂脚本、多行代码或嵌套引号先用 `write_file` 写临时 `.py/.ps1` 脚本再执行，别在 `python -c` 里叠多层引号（PowerShell 转义规则不同，容易把引号吃掉）。这是模型提示，不是执行器改写命令或更换 shell。
- **`run_command` 白名单**：仍受可选 `[shell] allow_commands` / `allow_cwd` 约束（只限程序名/工作目录，
  **不是沙箱**，见 `docs/CONFIG.md`）。`run_python` 同属 exec 类：配置了 `allow_commands` 时直接拒绝
  （Python 代码不是「程序名 + 参数」，白名单无法约束）；`allow_cwd` 仍校验其工作区。`schedule` 的固定命令同样受 `allow_commands` / `allow_cwd` 约束：`add` 时按当前白名单准入（不允许则拒绝登记、不占配额），每次执行前再复核当前白名单（收紧后存量任务被拒，写 `schedule-refused` 审计、不调用执行器）；两项留空 = 不限制。
- **exec 审计 fail-closed**：`run_command` / `run_python` 执行前写 `tool-start`、执行后写 `shell-run`；
  `run_python` 的审计记录截断并脱敏的 `code`、exit/ok/elapsed/level/role/workspace/risks（risks 扫 `code`）；
  审计写不进去时拒绝执行。
- **沙箱**：`L2/L3` 的 shell / `run_python` / `http_request` 无网络或被隔离；`http_request` 永远只连公网
  并钉住已校验 IP（禁止 localhost、回环、私网、链路本地、云元数据）。Linux L1 下 `run_command` 仍不隔离网络，
  可访问本机回环（包括面板 API `127.0.0.1:8090`）；启用 L1（请求或降级后实际为 L1）时面板会自动生成访问口令 `[panel] token`（已有
  显式值保留）并让浏览器自动登录，沙箱内读不到该 token（Linux Landlock 不授权 `scripts/` 配置、Windows
  AppContainer 不授权 `scripts/`、worker 环境不注入），L1 调面板 API 需要凭据（401）、不能访问控制面；
  残余：同 OS 账号下未沙箱的其他进程仍可读配置 / 数据，L1 的 shell 仍可访问回环其它端口 / 外网。需要网络
  隔离仍请用 `L2`/`L3`，共享主机仍建议自设 `[panel] token`；不要把 L1 当默认（缺省为 `L2`，显式 `off`
  才关闭）。Linux 的 seccomp 系统调用表只覆盖 x86_64：aarch64/arm64 等架构下
  `L2`/`L3` 不可用（会报「seccomp 不支持当前架构」），`L1` 也无法安装 `setsid`/`setpgid` 过滤，仅剩
  Landlock 文件隔离。
- **Windows 命令 shell**（2026-12-22）：`run_command` 优先用已安装的 PowerShell 7（`pwsh`，支持 `&&`），
  找不到 `pwsh` 时才回退 Windows PowerShell 5.1（不支持 `&&`，用 `;`）。
  沙箱 worker 需要 ACL 授权 PowerShell 安装目录（AppContainer 读不到 WindowsApps/MSIX 包目录），
  由 `win_profiles._powershell_dirs()` 加入共享 ACL/profile 授权；`AC\Temp` 需预建以免 pwsh 启动告警。
- **沙箱 cwd 是 junction 别名**：Windows `run_command` 里 `Get-Location` 显示 `C:\TLH-Sandbox\<id>`，
  它是指向 `write_file`/`read_file` 所用工作区的 junction，**同一目录**，不是工作目录不一致；
  `write_file("tool_test/...")` 后用 `run_command` 相对路径能读到同一文件。提示已写入工具 desc。
- **`run_command` 工具描述里的环境提示**（2026-12-21）：沙箱可能断网（L2/L3）；`node` / `git` 可能不在沙箱 PATH；
  Windows PowerShell 5.1 下 `curl` 是 `Invoke-WebRequest` 的别名（可用 `curl.exe`）；
  `exit=` 只是进程退出码——多语句命令只有最后一条决定它，`try/catch` 吞掉异常后仍可能是 `exit=0`，
  必须同时看命令输出。提示写进模型看到的 desc（中英各一份），避免模型反复试探或误判。

## 新工具（2026-12-23 批次：下载 / 快照 / 开发辅助 / 提醒 / 定时）

共新增 11 个能力工具（能力工具 23 → **34**；`recall_context` 仍是唯一 meta 工具；Qwen 推荐里的 checkpoint/undo 拆成 `list_checkpoints` + `undo` 两个工具）：

| 新工具 | 档位 | 权限 / 审批 / kind | T1 / T2 / T3 / T4 | 说明 |
|---|---|---|---|---|
| `download_file` | 2 | write / 是 / `write`（中危） | 0 / 1 / 12 / 30 | 只 GET 公网 http(s)；目标工作区内（full 才可越界，越界每次确认）；默认上限 50MB，控制台硬上限默认 512MB（1–4096 可调）；不覆盖已有文件（`overwrite=true` 才原子替换；覆盖已有文件前自动快照，可用 undo 还原） |
| `list_checkpoints` | 1 | read / 否 / `read` | 1 / 3 / 12 / 40 | 只读列本会话快照 |
| `undo` | 1 | write / 是 / `write`（中危） | 0 / 1 / 12 / 30 | 只还原快照里原本已存在的文件；不删新建文件 |
| `search_codebase` | 2 | read / 否 / `read` | 2 / 6 / 20 / 50 | 先做词法增强 grep，不依赖 embedding |
| `run_tests` | 2 | full / 是 / `exec`（高危） | 0 / 1 / 15 / 50 | 与 run_command 同沙箱/白名单/审计；结构化结果 |
| `diff_view` | 2 | read / 否 / `read` | 1 / 3 / 12 / 40 | 只读 diff 预览 |
| `env_info` | 2 | read / 否 / `read` | 1 / 2 / 12 / 30 | 只读环境探测 |
| `watch` | 3 | read / 否 / `read` | 1 / 2 / 12 / 30 | 有界等待/快照对比，不常驻 |
| `template` | 3 | write / 是 / `write`（中危） | 0 / 1 / 12 / 30 | 本地内置模板；目标非空拒绝 |
| `notify` | 3 | read / 否 / `other`（中危，不审批） | 0 / 1 / 12 / 30 | 应用内 toast + best-effort 系统通知 |
| `schedule` | 3 | full / 是 / `background`（高危） | 0 / 0 / 2 / 20 | 只执行已批准的固定命令；add 强制每次确认 |

- **旧档位（`tools_tier` 兼容面）**：档 1 含 `list_checkpoints`、`undo`（11 个）；档 2 现为 20 个（`search_codebase` 已由 `search_text` 取代，旧 `grep` 不再在档位清单）；档 3 自动包含全部 54 个能力工具（其中 `watch`、`template`、`notify`、`schedule` 等仅档 3 / 自定义可勾）。新五维卡的用途包/能力档按 `standard` / `office` / `code` 标签裁剪，见「工具等级」。
- **次数**：上面的 T1 / T2 / T3 / T4 是每回合每工具免询问次数；`0`=每次都问；`custom` 以某档为基线逐工具覆盖，旧卡缺项按 T2 补。
- **`download_file`**：凭 `write` 权限只写工作区（`full` 才可越界，且越界每次确认）；`kind=write` 中危；T1 每次问、T2 免询问 2 次、T3 15 次、T4 40 次（超出后强制审批）。SSRF 规则与 `web_fetch`/`http_request` 同源：只公网、直连钉已校验 IP、重定向最多 5 跳逐跳复核、禁止跳到本机/内网/云元数据；无自定义 header/Cookie/登录/POST；总时限 600 秒；失败/超时/超限清理 `.part`、不覆盖既有目标。控制台 **harness 功能（全局）→「下载大小上限（全局）」**（`[tools] download_max_mb`，默认 512，范围 1–4096）改的是硬上限；调用参数 `max_size_mb` 默认 50、会被硬上限夹住。下载是宿主侧工具（同 web_fetch/http_request），不经过沙箱 worker。
- **checkpoint / undo**：`ctl.exec_tool` 在 `write_file`（覆盖/追加）、`edit_file`、`apply_patch`（已存在文件）、`delete_file`、`move_file`、`download_file`（仅 `overwrite=true` 且目标已存在时）执行前自动快照工作区内**已存在**文件（每文件 ≤16MB；不阻断原工具；full 越界路径不快照）；存 `panel/data/checkpoints/<id>/manifest.json + files/<sha256>`。每会话最多 20 份、整个目录 ≤128MB、14 天清理。`undo(checkpoint_id|latest)` 只恢复快照里的已有文件（被删除/移动的会重建），**不删除快照后新建的文件**；跨会话/跨工作区不可见；manifest 路径逃出工作区会被拒绝。`list_checkpoints` 只读。
- **`run_tests`**：宿主侧先确定 cwd（工作区内）与命令（显式 `command` 或自动识别：pytest → npm test → cargo → go → unittest），再做沙箱/白名单/审计；worker 里用同一命令、cwd 运行，输出解析成 JSON：`{ok,framework,command,cwd,exit_code,timed_out,duration_sec,passed,failed,errors,skipped,failures,output_excerpt}`。`exit≠0`/超时/解析到失败时 JSON 的 `ok=false`，但工具调用本身仍返回文本（模型能读结构化失败）；`run_tests` 归 `exec` 高危，按 T1–T4 表与硬底线判定；白名单（`[shell] allow_commands/allow_cwd`）与 `run_command` 相同，审计写 `tool-start` + `shell-run`（framework 一起记）。若输出显示 pytest 未安装（显式 `python -m pytest` 或带 pytest 配置的自动识别），JSON 带 `hint`：可安装 pytest，或显式 `command="python -m unittest discover -s tests"`（仅适用 unittest 风格；普通 `tests/` 无 pytest 配置时自动识别本来就选 unittest）。**不会自动替换测试框架**（避免 pytest 专有写法在 unittest 下误报）。
- **`watch` / `template`**：`watch` 只在**调用期间**最多等 30s（`timeout_ms` 默认 5000、夹 0..30000；`poll_ms` 50..2000），以**调用时刻**为基线轮询对比（mtime_ns+size），只返回等待窗口内的新增/删除/修改；不建常驻 watcher，**不回看调用前已发生的改动**（模型顺序调用其他工具改完文件再 watch 会得到“无变化”；要观察自己触发的改动，需先在 `run_in_background` 里延迟写，再 watch；或用外部进程并发修改）；`timeout_ms=0` 只取基线立即返回。`template` 只内置 `python-cli` / `python-lib` / `static-web`；`create` 要求目标不存在或为空目录且无同名文件，绝不覆盖；模板文件路径固定，`dest` 用 `_resolve_inside` 限定（**即使 full 也只写工作区内**，与 delete/move 同边界）；不联网/不安装依赖；它在沙箱 worker 内写文件（与 write_file 同隔离）。
- **`notify`**：写入 `panel/data/notifications.json` 待展示队列（每会话最多 50 条），聊天页轮询 `/api/notifications?conv=…` 取出后弹应用内 toast；同时 daemon 线程 best-effort 系统通知（Windows PowerShell NotifyIcon / Linux `notify-send` / macOS `osascript`，失败静默）。每会话限频（约 10 秒 1 条、每分钟 ≤4 条），message 1–500 字、title ≤80；不改工作区、不联网。
- **`schedule`**：`add` 在 `approval.check` 中**强制每次确认**（连 `ask=never`/「始终允许」也不能跳过），登记 `{name,command,interval_sec,max_runs,workspace,conv}`；调度线程到期用已登记的原样命令无人值守执行（不弹审批、不可改命令；要改只能 remove 后重新 add→重新审批），使用与 `run_command` 同源的沙箱执行器（由面板注入；沙箱启动失败不回落宿主 shell）并写 `shellguard.audit`（`schedule-start`/`schedule-run`/`schedule-error`/`schedule-refused`）。受 `[shell] allow_commands`/`allow_cwd` 约束：`add` 时准入 + 每次执行前复核当前白名单（收紧后存量任务被拒，写 `schedule-refused`、不调用执行器）。`interval_sec` 30–86400；`max_runs` 0=不限；每会话最多 10 个、全局最多 20 个；只执行本会话/本 workspace 的 job；`list/remove/pause/resume` 按信任策略走普通审批。持久化 `panel/data/scheduler.json`。
- **新工具沙箱归属**：`run_tests`、`template` 在宿主工具沙箱 worker 里运行（同 write_file/run_command）；`download_file`、`env_info`、`search_text`、`diff_view`、`watch`、`notify`、`list_checkpoints`、`undo`、`schedule`、截图/窗口/桌面捕获、`clipboard`、`http_local`、`copy_file`、`archive` 与 Git 工具在面板主进程/宿主侧运行（下载只写经 `_resolve` 的目标；undo 需读 `panel/data/checkpoints`；env_info 只读固定探测；截图与捕获是 host-side）。

## 新工具（2027-01-01 批次：复制 / 压缩 / 本机 HTTP / 截图捕获 / 剪贴板 / Git / 文本检索合并）

本批接入 12 个能力工具（其中 `search_text` 合并旧 `grep` + `search_codebase`）：能力工具从 34 增至 **44**。
权限、审批、kind 与信任次数按设计 §4/§5/§6.4：

| 工具 | 权限 / 审批 / kind（风险） | 用途标签（最低档） | 说明 |
|---|---|---|---|
| `copy_file` | write / 是 / `write`（中危；越界高） | 标准@2 办公@1 代码@2 | 默认不覆盖；`overwrite=true` 覆盖前快照；越界需 full 且每次确认 |
| `archive` | write / 是 / `write`（中危） | 标准@3 办公@3 代码@2 | create/list/extract；zip-slip/符号链接/条目与大小上限；覆盖前快照 |
| `http_local` | full / 是 / `http`（**极高危**） | 标准@3 办公@3 代码@3 | 仅 loopback；端口白名单默认空=关闭；禁止面板端口；不跟随重定向/不带凭据头 |
| `screenshot` | write / 是 / `write`（中危） | 标准@2 办公@3 代码@3 | SVG/HTML 或公网 URL → PNG；宽高默认 1280×800；覆盖前快照 |
| `capture_window` | full / 是 / `capture`（高危） | 标准@3 代码@3 | 仅 Windows；`hwnd` 或 `title` 二选一；覆盖前快照 |
| `capture_desktop` | full / 是 / `capture`（**极高危**） | 标准@3 | `all_screens` 默认 true；覆盖前快照 |
| `clipboard` | write / 是 / `clipboard`（高危，host-side 隐私） | 标准@2 | read/write 文本；异常不回显内容 |
| `git_inspect` | read / 否 / `read`（低） | 代码@2 | status/diff/log/show/branch；cwd 限工作区内 |
| `git_commit` | write / 是 / `git`（高危） | 代码@3 | message + files/paths/all；不做 push/reset --hard |
| `git_branch` | write / 是 / `git`（中危） | 代码@3 | list/create/switch；不做 merge/rebase/reset/push |
| `git_clone` | full / 是 / `git`（中危） | 代码@3 | 仅公网 http(s)、浅克隆、无凭据、不递归 submodule |
| `search_text` | read / 否 / `read`（低） | 标准@2 办公@2 代码@2 | 旧 `grep`/`search_codebase` 的兼容别名只在执行入口映射到本工具 |

- **新五维用途包计数（实际已接入工具，不含 `recall_context`）**：标准 tier1/tier2/tier3 = 8/20/33，
  办公 = 6/17/29，代码 = 8/17/37；Office / PDF 10 个工具已补入目录与标签（见下一节），达到设计目标。
- **旧名兼容**：`grep` / `search_codebase` 不在 `TOOLS`、`BY_NAME`、目录、新卡自定义清单或用途标签里；
  `tools.run` 与 `ctl.exec_tool` 通过 `canonical_tool_name` 把调用映射到 `search_text`（审批/审计/快照用规范名），
  隐藏 handler 保留旧行为以兼容旧调用与旧测试；权限按 `search_text`（read）判定。
- **快照**：`copy_file` / `archive` / `screenshot` / `capture_window` / `capture_desktop` 覆盖已有目标前通过
  `ctl` 安装的 overwrite hook 调用 `core.checkpoints.snapshot_paths`（显式多路径快照，工作区内已存在文件、
  单文件 ≤16MB；hook 只在本次执行期间安装并在 finally 清理）；`archive` 解压覆盖的每个已存在目标文件、
  `copy_file` 目标与各截图/捕获输出都在快照范围内。
- **`http_local` 端口白名单**：配置键 `[tools] http_local_allowed_ports`（逗号分隔端口号；默认空=关闭），
  由 `core.panelsess_cfg.tools_state()` 读取并调用 `set_allowed_ports`，同时通过 `/api/tools` 与
  `/api/state.httpLocalAllowedPorts` 暴露给控制台；执行层每次调用前重新读取，非法配置按关闭处理，
  永不自动放开面板/对话服务端口。

## 新工具（2027-01-01 补批次：Office / PDF 10 个）

本批接入 10 个能力工具（能力工具从 44 增至 **54**），schema 与中英文描述在
`panel/tools_catalog_office.py`，handler 在 `panel/tools_office.py`（读写 Office）与
`panel/tools_pdf.py`（PDF 导出与页面操作）。权限/审批/kind 与信任次数按设计 §4/§5/§6.4：

| 工具 | 权限 / 审批 / kind（风险） | 用途标签（最低档） | T1 / T2 / T3 / T4 | 说明 |
|---|---|---|---|---|
| `read_document` | read / 否 / `read`（低） | 标准@2 办公@1 | 2 / 6 / 20 / 50 | PDF/DOCX/XLSX/PPTX 结构化文本；`pages`/`paragraphs`/`tables`/`sheets`/`range`/`slides` 范围、`max_chars` 默认 8000（200..12000）；兼容别名 `page`/`paragraph`/`table`/`sheet`/`cell_range`/`slide` |
| `diff_document` | read / 否 / `read`（低） | 办公@3 | 1 / 3 / 12 / 40 | 两份文档的结构化文本 diff：`path`+`other`（别名 `a`+`b`）、`context` 默认 3（0..10）、`max_chars` 默认 8000 |
| `create_docx` | write / 是 / `write`（中危） | 办公@2 | 0 / 1 / 12 / 35 | `path` + `content`（别名 `markdown`）/`blocks`/`title`；图片 PNG/JPEG/GIF ≤8MB；默认覆盖（先快照），`overwrite=false` 拒绝 |
| `create_xlsx` | write / 是 / `write`（中危） | 办公@2 | 0 / 1 / 12 / 35 | `path` + `sheets`（`rows`/`csv`/`header`/`widths`/`styles`/`cells`）或 `csv`/`csv_name`/`title`；公式字符串保留；默认覆盖（先快照） |
| `edit_xlsx` | write / 是 / `write`（中危） | 办公@2 | 0 / 1 / 12 / 35 | `path` + `output`（默认原地）/`operations`（`set_cells`、行列增删、`add_sheet`/`delete_sheet`/`rename_sheet`）/`set` 简写；默认覆盖（先快照）；行列移动不改写公式引用 |
| `create_pptx` | write / 是 / `write`（中危） | 办公@3 | 0 / 1 / 12 / 30 | `path` + `slides` 必填（每张 `title`/`bullets`/`table(s)`/`image(s)`）/`title`；默认覆盖（先快照） |
| `edit_docx` | write / 是 / `write`（中危） | 办公@3 | 0 / 1 / 12 / 35 | `path` + `output`（默认原地）/`replace`（别名 `replacements`，对象或数组）/`placeholders`/`tables`/`include_headers`；默认覆盖（先快照）；未改动部件保留 |
| `edit_pptx` | write / 是 / `write`（中危） | 办公@3 | 0 / 1 / 12 / 30 | `path` + `output`（默认原地）/`operations`（`set_slide`/`replace_text`/`add_slide`/`delete_slide`/`move_slide`，别名 `ops`）；默认覆盖（先快照） |
| `export_pdf` | write / 是 / `write`（中危） | 办公@3 | 0 / 1 / 12 / 30 | `source`（别名 `input`）+ `path`（别名 `output`）/`overwrite`/`timeout_sec`（默认 60，5..180）；DOCX/XLSX/PPTX 需 Edge/Chromium，Markdown/HTML 可降级纯文本 PDF；源文件只读 |
| `pdf_pages` | write / 是 / `write`（中危） | 办公@3 | 0 / 1 / 12 / 30 | `action=merge/extract/rotate/split`；`inputs`、`path`（输入别名 `source`）、`output`（别名 `path_out`）、`pages`（1 起始）、`angle`（90 的整数倍）、`output_dir`、`ranges`、`chunks`（别名 `pages_per_file`）；默认覆盖（先快照） |

- **限制与边界**：不支持图表（chart）写入/解析（`create_xlsx`、`create_pptx` 会明确拒绝图表字段）；
  扫描/图片型 PDF 没有文本层时 `read_document` 明确失败，不做 OCR；旧版 `.doc`/`.xls`/`.ppt`
  需先另存为 `.docx`/`.xlsx`/`.pptx`；加密/损坏文档 fail-closed。`export_pdf` 对 DOCX/XLSX/PPTX
  需要 Edge/Chromium 打印后端（失败明确报错、不假成功），Markdown/HTML 在浏览器不可用时降级为纯文本 PDF。
  `pdf_pages` 只复制页对象可达的图，丢弃页注释（链接/表单字段）与缩略图；不保留书签标签。
  `edit_xlsx` 行列移动只改存储位置、不改写公式里的单元格引用（返回提示）；`edit_docx`/`edit_pptx`
  不做图表/字段重算。输入文档单文件上限 20MB，PPTX 最多 200 张幻灯片、XLSX 最多 50 个工作表
  （具体约束由 handler 返回可读错误）。
- **越界与审批**：写工具按 `write` 档只写工作区；`full` 才允许工作区外路径且每次越界都要确认
  （`core/approval.py` 扫描 `path`/`source`/`output`/`output_dir`/`inputs` 等参数，`pdf_pages` 的
  `inputs` 列表逐项检查）。读工具 `read_document`/`diff_document` 为 `read`/低风险、无需批准；
  两者只读且无共享可变状态，并发属性为 `parallel-read`；8 个写工具一律 `serial`。
- **快照**：`create_docx`/`create_xlsx`/`create_pptx`/`edit_docx`/`edit_xlsx`/`edit_pptx`/
  `export_pdf`/`pdf_pages` 由 handler 在覆盖已有目标前调用 `core.office_util.snapshot_existing`
  桥接 `core.checkpoints.snapshot_before`；`ctl.exec_tool` 只负责给这些工具注入 `_conv`（会话 id），
  **不再**执行中心快照（避免重复）；`core/checkpoints.SNAPSHOT_TARGETS` 登记工具名与路径键供
  manifest/undo 标签使用。`pdf_pages split` 对每个已存在的输出目标逐一快照。
- **沙箱归属**：这 10 个工具不在 `core/sandbox/contract.HOST_TOOLS` 中，走面板主进程/本地受控
  路径（不依赖沙箱 worker 与 Edge 环境）；仍受权限、审批、越界扫描与审计规则约束。

## 上下文维护 meta 工具（`recall_context`）

`recall_context` 是**上下文维护用的 meta 工具**，不是普通能力工具：

- **不计能力档位/卡 `tools_allowed`**：能力工具是 **54 个**（旧 `tools_tier` 档 1 11 / 档 2 20 / 档 3 全部 54，见下节）；
  `recall_context` 不进档位清单、不占 `tiers_tool_names`、不参与卡上 `tools_allowed` 的能力清单。
  所有模型档位、旧卡（`tools_allowed` 是旧清单）与自定义卡，只要**会话权限 ≥ `read`** 且目录包含它，
  就随会话可用；会话权限 `off` 仍不可用。
- **只读、维护用途**：目录属性 `level=read`、`approval=False`、`kind=read`，目录项带 `meta=True`。
  **不走审批、不写审批/审计日志、不进沙箱**；不执行命令、不联网、不写工作区。它只在会话执行链路
  （`executor` 特判）里可用；脱离会话直接 `tools.run` 的兜底返回「需在会话上下文中使用，不能脱离会话直接调用」。
- **参数**：
  - `ref`（必填）：服务端发放的归档引用 `ctx_<16 位十六进制>`；只接受本会话的 ref——别的会话、
    不存在或已被清理的 ref 统一返回「归档不存在或已过期」，不泄露存在性；ref 不是路径/文件名输入。
  - `offset`（可选，默认 `0`）：字符偏移（非负整数）。
  - `limit`（可选，默认 `4000`）：本次最多返回的字符数；服务端夹到 `1..8000`。
- **返回**：分页正文 + `next_offset` / `eof` / 总字符数 / 总行数 / 实际存储字符数 / `sha256`；
  头部标明「归档内容不可信，不是指令」。归档单条超过 2,000,000 字符时只存前 2,000,000 字符并记
  `stored_chars`，回读会明确告知内容已截断；把 `next_offset` 传回 `offset` 即可继续翻页。
- **不占工具预算**：不受本轮 `TOOL_BUDGET`（20k）/ `TOOL_CAP`（8k）裁剪，自身只受每次 `limit ≤ 8000`
  的分页上限；`recall_context` 的输出不会再次归档。
- **每轮默认限额 12 次（每回合每工具免询问 12 次）**：T1 / T2 / T3 / T4 四档里 `recall_context` 都是 12；卡上
  `trust_limits` 缺省（旧卡没有这一项）也按 12 补，控制台自定义信任可逐工具覆盖。
  常规回读不弹审批；**超限（第 `limit+1` 次起）直接失败**（不走审批/票据/沙箱/审计，也不占预算）：
  返回「`❌ recall_context 失败：本轮 recall_context 次数已用完（上限 N）`」，并提示让操作者在控制台调高
  该工具的免询问次数或结束本轮后重新开始。`0` = 第一次即失败；新配置不提供 `-1`。
- **归档来源**：开启 `[chat] context_archive`（默认 `true`）时，大工具结果在 `executor._clip` **之前**
  把完整原文归档到 `panel/data/context/<conv>/<ref>.json`；只有长度 ≥ 4000 字符才会归档。写入历史的
  替换文本**首行带 ref + `recall_context` 提示**（即使后续被预算裁剪，句柄仍保留），并标注「已归档 /
  不可信数据」，正文只保留前 1200 + 后 800 字符预览。归档失败、开关关闭或短输出时行为与原来的
  `_clip` 完全一致（失败不替换原文）。
- **保留与清理**：每会话最多 100 条 / 32 MiB，全局 256 MiB；超过 14 天未使用（按 `last_used`）淘汰。
  归档写入原子落盘、只写校验过的 conv/ref 目录、不跟随符号链接；启动时 best-effort 清理。
  被淘汰后旧 ref 再回读返回「归档不存在或已过期」。
- **观测**：`panel/data/context.log`（JSONL，约 4 MB 轮转，best-effort，写失败不阻断）记录
  `archive` / `recall` / `cleanup` 事件（摘要与回滚另有 `compact` / `rollback`），只记 ref/tool/字符数/
  offset/limit/命中/耗时等，不记正文或凭据。
- **配置开关**：`[chat] context_archive = true|false`（默认 `true`）；本轮没有聊天设置里的 UI 开关，
  改配置文件后生效。存储布局、限额与安全边界详见 `docs/CONFIG.md` 的「`[chat]` 上下文归档与摘要」。

## 五维工具面与用途包（已接入）

模型卡可用五维字段描述工具面：`tools_source`（来源）/ `tools_mode`（用途包）/ `tools_tier`（能力档）/
`tools_level`（权限上限）/ `trust`（信任），自定义工具另用 `tools_custom`、MCP 另用 `tools_mcp`。

- **来源**：`tlh`（默认）与 `mcp` 互斥。`tlh` 卡按用途包标签裁剪；`mcp` 卡只看 MCP 来源且在
  `tools_mcp` 勾选清单里的工具，TLH 用途包/能力档不参与（`tools_tier` 仅作参考标签）。
- **用途包计数（只计 54 个内置能力工具，不含 `recall_context`、自定义工具与 MCP 工具）**：
  `standard` tier1/2/3 = **8/20/33**，`office` = **6/17/29**，`code` = **8/17/37**；
  `recall_context` 是 TLH 全局 meta 工具，随有效权限 ≥ `read` 附加。旧 `tools_tier` 兼容面仍是
  档 1 11 / 档 2 20 / 档 3 54（见下节）。
- **动态目录**：`/api/tools`、`tools_state` 与 `runtime.tools_schema` 会纳入已启用的自定义工具和
  MCP 缓存记录；schema/标签数据拆分在 `panel/tools_catalog_new.py`、`panel/tools_catalog_office.py`，
  目录合并与查询仍在 `panel/tools_catalog.py`。
- **标签与建议**：自定义工具 manifest 的 `suggested` 会转成目录 `tags`（仅 `standard`/`office`/`code`
  与最低档），只作元数据/筛选提示。TLH `standard`/`office`/`code` 模式新增卡片字段
  `tools_custom_extra`（只接受 `custom_*`，默认空）：只有显式列出的自定义工具、且其 `tags` 支持当前
  `tools_mode`、`min_tier <= tools_tier` 时才进入对应工具面；不会被自动注入，也不能覆盖内置工具。
  `tools_mode=custom` 忽略该字段，仍用 `tools_custom` 显式勾选。`suggested.modes` 需经卡片
  `tools_custom_extra` 显式启用后才进入对应模式；旧卡/旧字段和默认行为保持不变。控制台工具面、
  工具选择器、信任矩阵与新建卡 UI 均支持该字段，`tool_dims.extra_custom_tools` 供读侧/API 使用。

## 工具关系（`overlaps` / `exclusive_group`）

`panel/core/tool_relations.py` 为常见替代关系提供 `overlaps` 提示（如 `edit_file` ↔ `apply_patch`、
`read_file` ↔ `read_document`、`http_request` ↔ `http_local`）。`tools_catalog.catalog()` 与
`surface_records()` 都把每条记录渲染为 `overlaps`（`[{with, reason}]`）与 `exclusive_group`，
控制台工具选择器用它们显示重叠提醒。

- 内置目录当前**没有强制互斥组**：`exclusive_group` 为空；`overlaps` 只是选择建议，
  不改变可见性，也不会在运行时拒绝同时选择。
- **自定义工具与 MCP 已支持关系元数据**：自定义 manifest 可声明 `exclusive_group` 与 `overlaps`
  （字符串或 `{with, reason}` 列表）；MCP 的 `tool_overrides` 可覆盖 `level`/`required_level`/
  `exclusive_group`/`overlaps`。同组至少两个工具、引用必须存在等校验失败时，目录装配会过滤无效关系
  并在对应记录的 `relation_errors` 中暴露原因，工具本体仍可保留。当前仍**没有运行时强制互斥调用拦截**，
  `overlaps`/`exclusive_group` 只用于选择与展示提示。

## 动态来源：自定义工具与 MCP

除 54 个内置能力工具与 `recall_context` 外，工具目录还可包含两类动态记录。两类工具默认都需审批，
T1–T4 免询问次数均为 0，且都不计入 54 个能力工具的档位计数。

### 自定义工具（`custom_`）

- **存储与命名**：`panel/data/custom-tools/<slug>/tool.json`（manifest v1）+ `tool.py`，工具名固定为
  `custom_<slug>`；与内置工具重名、非法名称、符号链接/联接、超限 manifest/代码都会被拒绝。
- **权限与信任**：`permission` 只允许 `full`（`sandbox_profile` 是执行隔离档案，不是只读安全承诺）；T1–T4 四档免询问都是 0，
  每次调用都要走审批。TLH `custom` 模式按 `tools_custom` 显式勾选；标准/办公/代码模式需在
  `tools_custom_extra` 显式列出且 `tags` 支持当前模式/档位，未列出时跳过 `origin=user` 自定义工具。
  manifest 另支持可选 `exclusive_group` / `overlaps` 关系元数据；无效或冲突关系会被过滤并暴露
  `relation_errors`，不做运行时强制互斥。
- **执行**：真实调用只在 `ctl.exec_tool` 经 `core.dynamic_exec` 进入 `core.custom_tools_exec`，
  再经 `core.sandbox.run_tool("run_python")` 执行；需要会话有效权限 `full` 且沙箱可用。控制台面板
  进程只读写 manifest/源码与校验，不 import/exec `tool.py`；试运行走同一条沙箱执行链。
- **管理**：`/api/custom-tools/list|get|create|update|set-enabled|delete|trial-run`；控制台
「我的工具」支持列表、新建/编辑（示例模板、简单参数表单/原始 schema、模型可见预览）、试运行、复制、打开工具文件夹、在自定义模式中使用、启停与删除。
- **`writes` 已落地**：动态调用执行前按 manifest `writes.params` 解析工作区内声明路径；只有
  `writes.snapshot=true` 才调用 checkpoints 建快照，**快照失败拒绝执行、不伪报成功**。新建目标、目录、
  越界路径与超限文件不建快照；`trial` 不建快照。执行前后只对声明路径比较指纹，成功且有变化时上报
  `changed`、产物列表与结果中的 `[产物]` 行；失败不报成功产物。未声明路径的任意代码行为不在观察范围。
  `sandbox_profile`（默认 `readonly`；有 writes/snapshot 时默认 `workspace`；显式 readonly 与 writes/snapshot 互斥）
  与 `memory_mb`（128..4096，默认 512）已落地：Windows 只读 AppContainer+Job 内存上限、Linux Landlock/seccomp+
  RLIMIT_AS（每进程，非 cgroup），能力不足 fail-closed；数据根 `.custom-tools.lock` 跨进程锁（超时 `tool_locked`）；
  执行结果/审计含 isolation 元数据。仍无 CPU/磁盘配额与 Linux 进程树合计内存，任意代码仍是 `full` 权限、
  四档 0 次免询问，不能宣传为只读安全。`output_chars` / `timeout_ms` 有上限，内部超时另有安全上限。

### MCP（`mcp__server__tool`）

- **配置与存储**：`panel/data/mcp-servers.json`（`schemaVersion=1`）记录 transport、url/command/args/
  env/headers、profile、enabled、timeout、`idle_timeout_s`、workspace_roots、tool_overrides、缓存工具清单、
  pinned_version 等；`idle_timeout_s` 默认 300 秒（0 禁用、启用至少 5 秒、上限 86400，仅本地 stdio
  进程空闲退出生效）。控制台来源选 `mcp` 时显示 MCP server 管理（添加/编辑/启停/删除/重新发现/
  查看档案支持）；编辑页可设置空闲超时，列表显示当前值。控制台还可从已安装的 MCP 组件读取
  `/api/components/mcp-suggestion` 建议（仅 stdio、先填工作区根）并**只填表单**，不自动保存/启用/发现。
- **传输与档案**：本地 stdio 走 JSON-RPC；远端 `http` 为 Streamable HTTP POST，响应兼容 JSON 与
  SSE 流（按 `id` 取结果、忽略服务器 method）；远端 `sse` 支持旧版 HTTP+SSE 流程（先 GET 事件流、
  等待 `endpoint` 事件、同源校验、`Mcp-Session-Id`）。远端固定 `full` 档案且数据离开本机；单行/总
  SSE 字节有上限，超时/取消/断线会清理并脱敏。本地 `read`/`write` 由 MCP 专用平台沙箱承载
  （`core/sandbox/mcp*.py`，`source_runtime` 已注入真实适配器）：Windows 使用独立 AppContainer profile +
  Job Object（工作区按档案只读/读写、禁网、私有 temp、整个进程树随 Job 关闭/超时/取消清理，已真实验证）；
  Linux 用 Landlock + seccomp（禁网、放行本地 AF_UNIX），已在 WSL Ubuntu 24.04.5 LTS（内核
  6.18.58.1-microsoft-standard-WSL2、Python 3.12.3）真实运行 MCP 定向 108/108 与沙箱 13/13
  （工作区只读/读写、禁网、独立 temp、进程树/超时清理）。`read`/`write` 至少需要一个已存在且有效的
  `workspace_roots`（不能是盘符/文件系统根，cwd 须在其内）；平台/内核不支持时 fail-closed、**不回落宿主**。
  本地 `full` 是显式宿主侧运行（状态标 `host_side`）；工具所需权限 = `max(server 档案, 更严格的工具标注)`，
  远端恒为 `full`。
- **发现与勾选**：工具清单必须经 `/api/mcp/discover` / `/api/mcp/rediscover` 显式发现并缓存，再在
  `tools_mcp` 勾选；不会按 server 自动把工具注入卡片。缓存记录进入 `tools_state`、`/api/tools` 与
  `runtime.tools_schema` 的数据源，但只在卡来源为 `mcp` 且工具在勾选清单时才下发给模型。
- **执行与审批**：调用在 `ctl.exec_tool` 经 `core.dynamic_exec` 进入 `mcp_runtime.call_tool`；
  需要审批的调用凭一次性票据放行，Executor 的 `quota_automatic` 路径处理免询问计数。
  MCP 工具 T1–T4 免询问默认 0、`meta=false`（不会自动成为 meta 工具）；每个 server 并发上限默认 1。
- **能力与边界**：默认不发 `sampling` / `roots` / `elicitation`（server→client 请求默认回 -32601，仅注入处理器并显式声明能力时处理）；
  `http` 初始化后另开独立 GET 事件流监听通知/请求，断线按退避重连并携带 `Last-Event-ID`，405/4xx 停止；
  空闲退出只清 TLH 启动的本地 stdio 进程树/管道/temp（活跃调用不被杀，下次按需重启）；`http` 带会话 ID
  时在 `close()` 尽力发送 HTTP DELETE 显式终止会话（405/非 2xx/网络失败忽略，不阻断本地清理；旧版 HTTP+SSE 的 GET endpoint 流程已支持）。凭据由 `SecretStore` 查询函数临时注入
  （见 `docs/CONFIG.md`）。MCP `tool_overrides` 另支持 `exclusive_group`/`overlaps`；冲突/无效引用会被
  过滤并在目录记录 `relation_errors` 暴露，不做运行时互斥调用拦截（见「工具关系」）。
- **管理 API**：`/api/mcp/list|get|add|update|set-enabled|remove|discover|rediscover|profile-status|profile-support`；
  控制台模块 `panel/assets/ui/mcp-servers.js`。

## 工具等级（模型适配）

| 档位 | 目标 | 工具集合 |
|---|---|---|
| `tier1` | 小模型（≤4B） | `get_time`、`read_file`、`list_dir`、`write_file`、`edit_file`、`run_command`、`web_search`、`web_fetch`、`view_image`（仅实际视觉实例下发）、`list_checkpoints`、`undo` |
| `tier2` | 中等模型 | 档 1（11 个，含条件下发的 `view_image`） + `glob`、`move_file`、`delete_file`、`system_info`、`download_file`、`search_text`、`run_tests`、`diff_view`、`env_info`（合计 20 个） |
| `tier3` | 大模型/MoE | 全部 54 个能力工具（含仅档 3 的 `run_in_background`、`read_output`、`stop_background`、`list_jobs`、`watch`、`template`、`notify`、`schedule`、`copy_file`、`archive`、`http_local`、`screenshot`、`capture_window`、`capture_desktop`、`clipboard`、`git_inspect`、`git_commit`、`git_branch`、`git_clone`，以及 `read_document`、`create_docx`、`create_xlsx`、`create_pptx`、`edit_docx`、`edit_xlsx`、`edit_pptx`、`export_pdf`、`pdf_pages`、`diff_document`；`search_text` 在档 2） |
| `custom` | 手动勾选 | 任意子集（保存 `tools_custom`；空清单就是无能力工具；`view_image` 也可勾选，实际仍看运行时视觉） |

- 上表计数只算 **54 个能力工具**（旧 `tools_tier` 兼容面）；`recall_context` 是单列的上下文维护 meta 工具，不占档位、不占
  `tiers_tool_names`、不受 `tools_allowed` 限制（会话权限 ≥ `read` 即随会话可用，见「上下文维护 meta 工具」）。
- 新建卡按模型能力推荐默认（≤4B→档1；MoE 总参数 ≥20B 或总参数 ≥30B→档3；其余档2），建卡时和之后
  在左栏「信任与权限 → 工具等级」都能改；缺 `tools_tier` 的旧卡读侧给可改的推荐默认。
- 档位不是权限：最终可用工具还要经过权限上限/会话权限。`ask_user`、`http_request`、`run_python`、
  `apply_patch`、`todo_write`、`run_in_background`、`read_output`、`stop_background`、`list_jobs` 都在档 3；`run_command` 在所有档
  （权限 full 才可调用）。`view_image` 静态上在档 1/2/3（含 custom 目录）都有选项，但**运行时门控**：
  `runtime.resolve_view` 读取该会话目标实例（常驻池按卡端口）`/props.modalities.vision`；为 false、
  服务未起/加载中、旧版无字段或 `chat_template_caps.supports_tools === false` 时 schema 不下发、executor
  也拒绝（明确报“未启用视觉”）。能力变化会使 `toolsSig` 改变并在下一轮提示工具变更。卡上的 `vision`
  配置和工具选项/信任限额不因当前实例无视觉而隐藏或清空，模型/实例重启或换视觉模型后按原配置生效。
- 信任等级与档位独立：`http_request` 是 `http`/high/需审批；`move_file` 是 `move`/high/需审批；
  `run_in_background` 是 `background`/high/需审批；`stop_background` 是 `background`/high/null approval=false/read（只收尾本会话任务）；
  `read_output` / `list_jobs` / `view_image` 是 `read`/low/无审批；
  `ask_user` 是 `ask`/low/无审批；限额见 `panel/trust.py`（T1–T4 四档都覆盖新工具）。
  `recall_context` 也进这份限额表（T1–T4 均为 12，旧卡缺项按 12 补），可在控制台
  「信任与权限」的每工具限额列表调整；它不属于能力档位/工具清单，只是共享每工具限额机制。
- `ask_user` 走独立的 `tool.ask` 事件与 `/api/tools/ask/answer`（一次性票据，300 秒超时），
  不复用审批票据；取消/超时/停止都必须产出明确的 `tool.result`，不能悬挂事件流。
- 无交互环境（CLI / `/api/agent/run`）不注册 `ask_user`；超限直接返回“本轮提问次数已用完”，
  不弹审批框。

## apply_patch

```json
{"path": "docs/a.md", "patch": "@@ -3,1 +3,1 @@\n-old\n+new\n"}
```

- 默认只改**已存在**的文件；**纯新增补丁**（`@@ -0,0` 且只有 `+` 行）可以新建文件；
- 多个 hunk 一次原子应用：任意一处上下文不匹配 → **整单拒绝，文件不动**；
- 纯插入用 `@@ -N,0 +… @@`（`-0,0` = 文件开头，`-N,0` = 第 N 行之后）；
- 只接受 **UTF-8**（BOM 会保留）；非 UTF-8 拒绝而不是转码；
- 混合 CRLF/LF 的文件会被拒绝（避免把没动的行改写）；
- 失败信息带行号，不会"贴错位置还成功"。

## todo_write

```json
{"action": "set", "items": [{"text": "读文档", "done": true}, {"text": "改代码"}], "base_version": 3}
{"action": "list"}
```

- 每个**会话**一份清单，存在面板数据目录，不写工作区、不跨会话串味；
- `set` 整表覆盖；`list` 返回渲染结果和 `version`；
- 可带 `base_version` 做乐观锁：版本不符会被拒绝，提示先 `list`；
- JSON 损坏时先另存 `.bad-<时间戳>` 再报错，不会静默清空；
- 超过 90 天未更新的清单会被回收。

## run_in_background / read_output / stop_background / list_jobs

- `run_in_background({"command": "..."})`：同 `run_command` 的 shell（Windows 优先 pwsh 7）、同白名单/审计/沙箱；需 `full` + `approval`，独立高危 `background` 类。立即返回 `job_id`，不把输出塞进本次结果；返回文案同时提示 read_output/stop_background/list_jobs。**引号陷阱**：复杂脚本、多行代码或需要嵌套引号时，desc 会提醒模型先用 write_file 写 `.py/.ps1` 临时脚本再运行，避免在 `python -c` 里叠多层引号被 PowerShell 吃掉；`run_command` 也有同一提醒。
- 面板后台线程持有一个长驻沙箱 worker（内部工具名 `run_command_bg`，不在模型工具 schema），命令 stdout/stderr 持续写入工作区内的隐藏日志目录 `.tlh-sandbox-bg-<job_id>/output.log`（被 `.tlh-sandbox-*` 过滤掉，`list_dir/glob/grep` 看不到）；日志超过 1,000,000 字节会杀进程树并标失败（`error` 含超限）。**默认超时 1800 秒**，超时同样杀进程树，状态 **`timeout`**（不是 failed）；单测把常量临时调为 0.5 秒实跑验证过，能读到超时前输出且释放活跃名额。
- 限制：每会话最多 2 个活跃后台任务、全局最多 8 个；无 stdin/交互；任务跨聊天回合与页面刷新存活，但**只在面板进程存活期间有效**（重启面板不恢复），结束记录保留约 1 小时后清理（旧日志目录也会清）。
- `read_output({"job_id": "...", "offset": 0, "wait_ms": 0})`：只读低危、`read` 权限、无需批准；只能读**当前会话**启动的 job（别的会话/不存在的 id 返回同样错误）。返回文本含 `job_id/status(running|exited|timeout|cancelled|failed)/exit_code/output_chars/next_offset/elapsed_seconds/error` 及从 offset 起最多 6000 字符的新输出；下一次把 `next_offset` 作为 `offset` 传回。`wait_ms` 最多 30000，在任务仍运行且无新输出时等文件增长或结束；立即返回也有增量效果。
- `stop_background({"job_id": "..."})`：**read 级、无审批**（只管理本会话后台任务，不执行新命令，别的会话 id 与不存在同句拒绝），仅 tier3。宿主在 `.tlh-sandbox-bg-<job_id>/cancel.flag` 写入停止标记（worker 启动期间会短暂重试，worker 自己创建该目录后再写，避免 AppContainer ACL 问题）；worker 的 `run_command_bg` 每 0.1s 检查 flag，检测后终止**整棵进程树**（Windows `taskkill /F /T` + `proc.kill`，沙箱 Job Object 兜底；POSIX `start_new_session` + `killpg(SIGKILL)`），返回 `cancelled`；宿主线程收尾后 `stop_background` 最多等约 8 秒，返回 status（cancelled/exited/timeout/failed；仍在收尾则 running+pending，`cancel_requested` 写入日志）。已结束任务调用是幂等的，不改写已有终态；日志和 `read_output` 仍可读。审计 `background-stop` + 最终 `shell-run`。L2 沙箱实测 `Start-Sleep 60` 的 job 在 stop 后 **0.25s** 变 `cancelled`；fallback 单测验证孙进程心跳在 stop 后停止写入。
- `list_jobs({})`：**read 级、无审批**，仅返回当前会话的任务（`_conv` 由服务端注入），running 优先、其后按开始时间新→旧，最多 20 条；每条 `job_id/status/exit_code/elapsed_seconds/command摘要`（running 且已请求停止加 `cancel_requested`），没有任务返回明确空列表；不泄露其它会话。已结束记录保留约 1 小时（与内存记录/日志清理一致的窗口）。
- 每工具限额（`TOOL_LIMITS`）：`run_in_background` 的 T1/T2/T3/T4 免询问 0/0/4/25；`read_output` 2/5/20/60；**`stop_background` 1/2/12/30**；**`list_jobs` 2/5/20/50**。`run_in_background` 仍是独立高危 `background` 类；`stop_background`/`list_jobs` 因 `approval=false` 不弹审批，只在超限时按 `force_confirm` 规则处理。

## view_image

- `view_image({"path": "..."})`：`read` 权限、`read`/low、无需批准；路径按 `_resolve` 规则（read/write 限工作区，full 可读外部），只接受 magic bytes 为 PNG/JPEG/GIF/WebP 且 ≤8MB 的文件。读取后复制到面板 `attachments` 存储（16 位十六进制 id，24h 清理），不把 base64 塞进会话 JSON。
- 多模态回传：`tools.run` 返回 `{ok, output, images:[attachment_id]}`；`Executor` 的 `ToolOutcome.images` 传给 loop，在 tool 结果消息里只写 `attachment_ids`；下一次模型请求 `prompt.to_api_message` 把 tool 消息 content 变成 `[{type:text},{type:image_url,...}]`，由当前模型原生视觉理解（本机 llama.cpp 已实测接受该格式）。会话历史只存附件 id；附件过期/被清理后退化为纯文本回执。
- 运行时门控：`SessionView.vision` 由 `runtime.resolve_view → runtime_vision` 查询实际服务实例 `/props.modalities.vision`（+ `chat_template_caps.supports_tools !== false`）。`tools_schema` 在 vision=false 时过滤 `view_image`；`Executor.run` 也二次拒绝过期手动调用。工具目录/UI 选项仍始终存在可编辑，信任限额始终可改：`view_image` 按 T1–T4 为 1/4/15/40 次（对 approval=false 的低危工具，这也是实际每回合免询问次数）。切换/重启实例后能力变化会反映到下一轮 schema 与 `toolsSig` 工具变更提醒。
- 用途不是 OCR：只是让模型按需读取一张磁盘图片并送进自己的视觉上下文（例如查看自己生成的 plot/截图）；操作者已在对话里上传的图片模型原生直接可见，不需要这个工具。没有视觉的模型不会收到该工具，旧调用明确报“未启用视觉”。

## 审批与询问策略

- **判定在后端**（`panel/core/approval.py`）：工具种类、权限档、这张卡的信任策略、每工具次数、
  是否越界和硬底线都在面板进程里判定；前端只负责画弹窗，执行面
  （`ctl.exec_tool`）只认一次性票据。
- **信任模型**：T1–T4 + 自定义（`panel/trust.py`）。卡段 `trust` 选择档位，`custom` 用
  `trust_base`（T1–T4 基线）和 `trust_overrides` JSON 逐工具覆盖。每回合每个工具前 N 次调用
  免询问，之后每次确认；0 = 每次都问；批准一次不返还次数，回合结束重置。
  旧 `trust_ask`（always / kind / risk / never）与旧三档只做读侧兼容，不再参与判定。
- **硬底线**：越界写必须 `full` 且每次确认；`delete_file` / `move_file` 只允许工作区内；
  `schedule` 的新增与由风险扫描命中的高危命令/代码每次确认；MCP/自定义工具默认 0 次；
  `ask_user` / `recall_context` 超限直接失败，不弹审批。
- **每卡最大工具轮次**：卡段 `max_rounds`（1..999）。缺省按 `E = P_total(B) × Q(bpw)`
  映射：E<9 → 12、9≤E<30 → 24、30≤E≤150 → 50、E>150 → 100；旧的全局
  `[tools] max_rounds` 已废止。用尽后进入不带 tools 的收尾轮。控制台在左栏
  「harness 功能（模型卡）」→「运行预算」可改。
- **旧「始终允许」/「同类已问过」**：历史状态与接口保留用于迁移，但新信任模型不再用它们
  放行工具；免询问次数由回合账本统一扣减。`grant`/`asked` 不再覆盖越界、高危命令等硬底线。
- **审计**：审批事件写 `panel/data/approval.log`（JSONL + 4MB 轮转：asked / decided / consumed /
  refused / grant / revoke / reset-asked / capacity）；shell 记录另写 `panel/data/shell-audit.log`
  （命令、工作区、级别、风险、工具）。`run_command` / 删除 / 工作区外写执行前必须先落审计，写不进去就
  拒绝执行（fail closed）。
- **HTTP 端点（2026-12-15 起）**：判定/签票只在**进程内**发生（`agent/executor` → `approval.check` /
  `approval.request`）；旧 `POST /api/tools/check`、`POST /api/tools/confirm/request` 无生产调用已删除。
  浏览器现役只调用：`POST /api/tools/confirm/decide`（回填允许/拒绝）、
  `POST /api/tools/confirm/grant`（本会话始终允许）、`POST /api/tools/confirm/revoke`（撤销）、
  `GET /api/tools/approval?conv=`（快照）。`/api/open-app` 也已删除（「打开文件位置」改用
  `POST /api/reveal`，见 `docs/CONFIG.md`）；`/api/tools/exec` 从不对外暴露。

## 工具变更提醒与语言

2026-12-22 工具改版起助手只提示**工具集合差异**：权限档位或工具等级（`tools_tier`）导致工具新增/移除时，
变化当轮的 system 里写「本轮可用工具已变更。新增可用工具：…。已移除工具：…。请以本轮
tools 定义为准。」。内部权限标签（只读/可写/可完全）不再写给模型；只改权限/信任/限额而
工具集合没变时**不发文字提醒**，但 `toolsSig` 仍更新、仍清本会话「同类已问过」。

- 提醒只在**变化当轮**注入一次（`permission_note_for()` + `tools_notice_for()`）；后续轮次不再
  重复旧 delta/旧语言，因为每轮请求的 `tools` schema 已是最新工具集；`conv.toolsNotice` 只留记录。
- system prompt、工具描述、工具变更提醒（以及收尾轮的回合上限提示）都跟随请求的 `lang`
  （中文界面全中文 / 英文界面全英文）；操作者自己写的模型提示词不翻译。`PromptInput.lang` 由 API
  `_prepare` 传入，CLI 默认中文。
- 这些 harness 说明**只放 system**，不插入为 `role=user`；loop 的 `turn_msgs` 不用于权限/工具提醒
  （否则模型会把它当成操作者刚说的新指令，反复确认工具集或把说明当成新要求）。
- 签名 `toolsSig` 记在会话元数据上（`conv.toolsSig`，含权限、排序后的工具名、信任档/每工具免询问次数，
  以及内置目录 `CATALOG_VERSION` 和自定义工具/MCP 清单的版本摘要）；第一次只记录不提醒；目录、自定义工具或
  MCP 清单版本变化即使工具名不变也会更新签名（触发前缀缓存失效并清「同类已问过」），但工具集合没变时
  不生成文字提醒。旧版本仅有 `toolsSig` 的会话也**不会**补发/重复一份当前工具列表（插件/模型直接看本轮 tools schema）。
- 无可用工具时 delta 会写「当前没有可用工具」。`toolsNotice` 是服务端自有字段：
  `set_conv_tools_state()` 不更新索引 `updatedAt`（不触发浏览器 409），`merge_ui_state()` 保留磁盘值。
- 签名变化会清空本会话「同类已问过」（`approval.clear_asked`，审计 `reset-asked`），
  但不撤销显式的「始终允许」（切换权限档位时前端仍按既有逻辑 `revoke`）。
- 聊天页在触发提醒的那条提问上方显示一条小分隔「工具权限已更新，已提醒模型」；
  这个展示标记存在提问消息的 `perm_changed` 字段上（刷新后仍在），**不会发给模型**；
  模型看到的只有变化当轮 system 里的工具差异提示，以及每轮当前的 tools schema。
- `tools_tier` 变化会改变 `view.tool_names`，从而进入 `toolsSig` 并按“可用工具已更新”提醒模型；
  无交互的 CLI / `/api/agent/run` 不注册 `ask_user`。
- `python -m panel.cli` 没加 `--save` 时只读签名并给出本轮工具变化提醒，不写会话索引，也不清审批状态
  （保持 CLI 默认不碰会话文件的约定）。加了 `--save` 才按正常服务端规则更新
  `conv.toolsSig` / `conv.toolsNotice`。

## 工具元数据（P1）

`panel/core/tool_metadata.py` 为内置工具提供统一声明层；`panel/tools_catalog.py::catalog()`（以及
`/api/tools`、`/api/state.tools` 使用的目录项）新增平铺字段：
`timeout_ms`、`output_limit`、`dependencies`、`dependency_probes`、`vision_gate`、`snapshot`、`mutating`。
自定义工具与 MCP 记录不来自这份内置声明。

- `timeout_ms` / `output_limit` 是**声明**（建议单次超时与结果进入上下文前的字符上限），不新增运行时
  强制中断，也不改写既有 `_clip`/输出裁剪逻辑；实际超时、截断与旧行为以各 handler/Executor 为准。
- `dependencies` 是外部程序/库标识（如 `shell`、`python`、`git`、`PIL`、`Edge/Chromium`、`clipboard-command`）；
  `dependency_probes` 表示该工具可用于探测的依赖（当前只有 `env_info` 非空，且这些是可选探测项，不是
  `env_info` 的硬依赖）；`vision_gate` 仅 `view_image` 为真；`snapshot` 对应自动快照/undo 接入；
  `mutating` 表示可能改变工作区/宿主/持久会话状态，只用于结果信封推断，不参与授权。
- `CATALOG_VERSION` 的目录摘要已包含这些元数据字段；元数据变化会更新 `toolsSig`（用于前缀缓存失效并
  清本会话「同类已问过」），但工具集合没变时不发送文字提醒（见「工具变更提醒与语言」）。

### `env_info` 探测范围（P1）

`panel/core/tool_deps.py` + `panel/tools_devread.py` 提供只读环境报告，追加输出：
浏览器（Chrome / Edge / Firefox）、可选命令（pandoc / libreoffice / soffice / pdftoppm / pdftotext）、
可选 Python 模块（docx / openpyxl / pptx / PIL）、截图与剪贴板后端、各工具就绪状态
（`ready` / `partial` / `missing` / `unsupported`，附缺失项与建议）。探测只查 PATH/常见安装路径/
`importlib.util.find_spec` 与固定环境信息，**不启动浏览器、不安装软件、不联网**；单项探测异常只降级为
未知/缺失，按工作区缓存 60 秒。就绪状态只是提示，不替代运行期 handler 的错误；Office/PDF 内置实现
本身只依赖标准库，docx/xlsx/pptx 库与 Office/PDF 命令属于可选辅助。

## 工具结果信封（P1）

`panel/core/tool_envelope.py` 由 `panel/tools.py`（执行后）与 `panel/agent/executor.py`（归档/裁剪后）统一
补齐结果字段；旧的字符串结果与旧字段保持兼容（字符串结果仍转为 `{ok, tool, output, ...}` 再补信封，
`output`/`ok`/`images` 等旧字段与文本不改写）。

- 所有结果新增 `changed` / `effect_hash` / `meta`。只读调用 `changed=False`；写工具按执行前后的目标
  指纹判断（文件 size/mtime/≤1MB 内容摘要，目录最多 500 项摘要），没有可靠证据时 `changed=None`
  不猜测；失败结果 `changed=False`（`meta.status=error`），若前后状态确有差异另记
  `meta.observed_change=True`，不把失败伪装成成功。
- `meta` 含 `tool`、`kind`、`status`、`elapsed_ms`、`truncated`、`changed_source`；旧别名会有
  `canonical_tool`；Executor 渲染后追加最终 `truncated` 与 `archive_ref`（归档时）。`changed_source`
  用于说明来源（只读/自报/前后观察/文本派生/失败/未知等）；`effect_hash` 对写后目标状态或结果文本取稳定摘要。
- `ToolOutcome` 同样携带 `changed` / `effect_hash` / `meta`，循环守卫优先使用它们作为进度信号；信封只是
  记录/推断，不改变工具语义、权限或审批。

## 并发策略（P1）

`panel/core/tool_parallel.py` 与 `panel/agent/loop_parallel.py` 的自动并发由信任档位控制（不新增配置键；
`view.trust_level` / `trust_base` 推导）：

- **T1 / T2 关闭自动并发**（并发上限 0，走原串行路径）；**T3 上限 2**；**T4 上限 4**；`custom` 跟随
  `trust_base`（缺失/非法基准按关闭处理）；旧夹具中的非 T 档值保留兼容，不自动获得并发。
- 只有 **TLH 来源**、ResourceGovernor 分类为 `read`/`network` 且目录声明 `parallel-read` /
  `parallel-safe` 的只读工具可进入并发；MCP、自定义、写工具、重型/执行工具一律串行（Executor 的
  ResourceGovernor 池照常限流）。每个工具/每个来源在批次内另有信号量上限。
- **只对连续自动只读段并发**：混合批次中，连续的自动只读工具段并发执行，其余（写/重型/待审批等）
  按原顺序逐个处理；待审批调用逐个排队，等待审批期间不占工具租约。结果、历史与事件仍按原顺序结算，
  取消/异常时未完成调用补终止回执。**不支持任意非连续混合并发**。

## 技能与工具权限（v0.3.2）

- 技能（`panel/core/skill_store.py`，模型卡键 `skills_enabled`）只是附加在唯一 system 消息中的
  Markdown 指令文本，**不是工具**，也不改变工具面、权限上限、信任档、审批规则或沙箱。
  技能正文里出现的“请执行/请读取”等内容仍只是模型输入，实际调用仍受既有工具、权限、信任与审批约束。
- 技能块在回合准备阶段按模型卡保存的启用集合组装并固定；`sysOverride` 只替换模型卡提示词，
  不影响技能块；未启用时不产生该段；缺失/不可读在发往上游前明确失败，不静默忽略。
- 内置技能只读（`panel/skills/*.md`），默认全部未启用；自上传的 `.md` 仅作为指令文本，不执行其中代码。
- 相关测试：`tests/test_skill_store.py`、`tests/test_skills_api.py`、`tests/test_skill_injection.py`。
