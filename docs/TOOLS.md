# TLH 工具清单（模型可调用）

共 **18 个工具**。沙箱开启时 `list_dir` / `read_file` / `glob` / `grep` / `write_file` / `edit_file` /
`apply_patch` / `delete_file` / `move_file` / `run_command` / `run_python` 在受限 worker 里运行；
`web_search` / `web_fetch` / `http_request` / `system_info` / `get_time` / `ask_user` / `todo_write`
留在面板主进程（范围见 `docs/CONFIG.md` 的 `[sandbox]`）。

调用受**工具等级**（模型适配，卡段 `tools_tier`：`tier1` / `tier2` / `tier3` / `custom`，可按卡随时改）、
**卡片权限上限**（`tools_level`，未写回落 `[tools] level`）、**会话权限**（`off/read/write/full`）与
**信任/询问策略及每工具限额**约束。最终可用工具 = `tools_allowed`（档位/自定义清单）∩ 权限允许的目录项。
**档位是适配不是授权**：每个档都跨 read/write/full；档 1 也有 `write_file` / `edit_file` / `run_command`；
档 3 包含所有工具；自定义可手选任意子集（空清单 = 无工具）。没有“按模型大小禁止选高档”。
联网开关已移除：`web_search` / `web_fetch` 只受档位与权限约束；`http_request` 也只受档位/权限，
但永远只访问公网地址（禁止 localhost/私网）。

| 工具 | 最低权限 | 审批 | 作用 |
|---|---|---|---|
| `list_dir` | read | 否 | 列目录 |
| `read_file` | read | 否 | 读文本（带行号，支持 offset/limit） |
| `glob` | read | 否 | 按通配符找文件 |
| `grep` | read | 否 | 按正则搜内容 |
| `system_info` | read | 否 | 本机 OS/CPU/内存/GPU/磁盘（只读、白名单字段） |
| `get_time` | read | 否 | 当前本地时间与 UTC（带时区） |
| `web_search` | read | 否 | 联网搜索 |
| `web_fetch` | read | 否 | 抓网页/PDF 正文 |
| `todo_write` | read | 否 | 本会话待办清单（不写工作区） |
| `write_file` | write | 是 | 覆盖/追加写文件；返回行数与字节数 |
| `edit_file` | write | 是 | 按唯一片段替换（需要批准） |
| `apply_patch` | write | 是 | 按 unified diff 原子改多处 |
| `delete_file` | write | 是 | 删除工作区内文件/空目录（`full` 也不许越界） |
| `move_file` | write | 是 | 移动/重命名工作区内文件或空目录（`full` 也不许越界，不覆盖目标） |
| `run_command` | full | 是 | 执行 PowerShell / shell 命令（同原 shell） |
| `run_python` | full | 是 | 执行 Python 片段（代码经 stdin/临时脚本，不经 shell 拼引号，同一沙箱） |
| `ask_user` | read | 否 | 向用户提出一个澄清问题（档 3；仅交互式聊天；内嵌卡片） |
| `http_request` | full | 是 | 公网 HTTP GET/POST/PUT/PATCH/DELETE，原始状态/头/正文，`json`/`body` 二选一 |

- **最低权限**：会话权限达到这一档才能调用（`read < write < full`；`off` 不能用任何工具）。
  `delete_file` / `move_file` 在 `write` 档可用，但永远限定工作区内（即使 `full` 也拒绝越界）；
  `write_file` / `edit_file` / `apply_patch` 越界仍需 `full` 且每次确认。
- **审批**：标「是」的工具 `approval=true`；实际弹窗规则见下节。需要审批时，执行面必须携带
  **一次性票据**（缺失 / 过期 / 被拒 / 参数、级别、工作区或模型卡变过一律拒绝执行）。
- **审批种类**：`read` / `ask` 低风险不弹窗；`web` 中风险；`write` 中风险/越界为高；`delete`、`move`、
  `exec`、`http` 为高风险。`http_request` 无论 GET/POST 都 `approval=true`，不自动重定向、不自动重试。
- **`run_command` 白名单**：仍受可选 `[shell] allow_commands` / `allow_cwd` 约束（只限程序名/工作目录，
  **不是沙箱**，见 `docs/CONFIG.md`）。
- **沙箱**：`L2/L3` 的 shell / `run_python` / `http_request` 无网络或被隔离；`http_request` 永远只连公网
  并钉住已校验 IP（禁止 localhost、回环、私网、链路本地、云元数据）；Linux L1 下 `run_command` 可访问本机
  面板 API（默认无 token 时等于控制面），不要把 L1 当默认。
- **Windows 命令 shell**（2026-12-22）：`run_command` 优先用已安装的 PowerShell 7（`pwsh`，支持 `&&`），
  找不到 `pwsh` 时才回退 Windows PowerShell 5.1（不支持 `&&`，用 `;`）。本机已安装 PowerShell 7.7.1；
  沙箱 worker 需要 ACL 授权便携 PowerShell 目录（AppContainer 读不到 WindowsApps/MSIX 包目录），
  由 `win_profiles._powershell_dirs()` 加入共享 ACL/profile 授权；`AC\Temp` 需预建以免 pwsh 启动告警。
- **沙箱 cwd 是 junction 别名**：Windows `run_command` 里 `Get-Location` 显示 `C:\TLH-Sandbox\<id>`，
  它是指向 `write_file`/`read_file` 所用工作区的 junction，**同一目录**，不是工作目录不一致；
  `write_file("tool_test/...")` 后用 `run_command` 相对路径能读到同一文件。提示已写入工具 desc。
- **`run_command` 工具描述里的环境提示**（2026-12-21）：沙箱可能断网（L2/L3）；`node` / `git` 可能不在沙箱 PATH；
  Windows PowerShell 5.1 下 `curl` 是 `Invoke-WebRequest` 的别名（可用 `curl.exe`）；
  `exit=` 只是进程退出码——多语句命令只有最后一条决定它，`try/catch` 吞掉异常后仍可能是 `exit=0`，
  必须同时看命令输出。提示写进模型看到的 desc（中英各一份），避免模型反复试探或误判。

## 工具等级（模型适配）

| 档位 | 目标 | 工具集合 |
|---|---|---|
| `tier1` | 小模型（≤4B） | `get_time`、`read_file`、`list_dir`、`write_file`、`edit_file`、`run_command`、`web_search`、`web_fetch` |
| `tier2` | 中等模型 | 档 1 + `glob`、`grep`、`move_file`、`delete_file`、`system_info` |
| `tier3` | 大模型/MoE | 全部 18 个工具（+ 后续新工具） |
| `custom` | 用户手选 | 任意子集（保存 `tools_custom`；空清单就是无工具） |

- 新建卡按模型能力推荐默认（≤4B→档1；MoE 总参数 ≥20B 或总参数 ≥30B→档3；其余档2），建卡时和之后
  在「权限与外观 → 工具等级」都能改；缺 `tools_tier` 的旧卡读侧给可改的推荐默认。
- 档位不是权限：最终可用工具还要经过权限上限/会话权限。`ask_user`、`http_request`、`run_python`、
  `apply_patch`、`todo_write` 都在档 3；`run_command` 在所有档（权限 full 才可调用）。
- 信任等级与档位独立：`http_request` 是 `http`/high/需审批；`move_file` 是 `move`/high/需审批；
  `ask_user` 是 `ask`/low/无审批；限额见 `panel/trust.py`（保守/标准/宽松三套都覆盖新工具）。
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

## 审批与询问策略

- **判定在后端**（`panel/core/approval.py`）：工具种类、权限档、这张卡的信任策略、每工具限额、
  是否越界、是否已「始终允许」都在面板进程里判定；前端只负责画弹窗，执行面
  （`ctl.exec_tool`）只认一次性票据。
- **询问模式 `ask`**（`trust_ask`，或 `trust` 预设）：

  | 模式 | 预设 | 工作区内写 / 删 / shell | 越界写 / 删除 |
  |---|---|---|---|
  | `always` | 保守 | 每次都问（已显式「始终允许」的工具除外） | 每次问 |
  | `kind` | 标准 | 同类第一次问（写入 / 删除 / 执行命令各算一类） | 每次问 |
  | `risk` | 宽松 | 删除与 shell 每次都问；工作区内写 / 改 / 打补丁不问 | 每次问 |
  | `never` | 自定义 | 不问（C 方案；连高危也不问） | 每次问 |

- **越界路径**（`write_file` / `edit_file` / `apply_patch` 的参数路径解析后在工作区外）：
  每次确认一次，且**不受「始终允许」豁免**——`grant` 按工具名记，无法表达「只允许工作区内」，
  而越界目标是这次调用决定的。`delete_file` / `move_file` 永远只允许工作区内（`full` 也拒绝）；
  `run_command` / `run_python` 由命令与工作区 cwd 决定，不在此列；`http_request` 永远只允许公网。
- **`never` / C 方案（用户定稿）**：工作区内的写 / 删 / 执行命令都不再弹窗，连高危也不问；
  只剩两道底线仍会确认：① 越界路径（上一条）；② 每工具超过本轮限额时的强制审批
  （`executor.force_confirm`，与 `ask` 无关）。选 `never` 需控制台两道确认（第一道列出不再
  弹窗的操作与仍会问的两种情形，第二道最后确认）。
- **「始终允许」**：只有弹窗里显式勾选（`always` 模式会渲染「本会话内『{kind}』不再询问」复选框）
  才会 `grant`；状态在服务端 `panel/data/approval-state.json`（按会话 + 工具名），刷新/重启
  不丢。切换会话权限档位时前端会调 `confirm/revoke` 清空本会话授权；`grant` 不覆盖越界路径。
- **每工具限额**（`panel/trust.py:TOOL_LIMITS`）：18 个工具各一份，保守 / 标准 / 宽松三套预设；
  自定义档读卡段 `limit_<工具>`。**`0` = 每一次调用都要问**，**`-1` = 不限**（保存时控制台会
  二次确认）。**超限不熔断**：某个工具本轮超过上限后，**每一次**调用都强制审批；批准不写
  `asked`，否则批准一次就绕过了限额。回合上限只有 `max_rounds`（默认 50，夹到 1..999，**不接受 -1**）；
它是全局 `[tools]` 设置，不是每卡/每会话，也不是每工具限额的一部分，可在控制台「权限与外观 → 模型权限」
底部的「总回合上限（全局）」输入框修改（POST `/api/tools/config {max_rounds}`，下一条消息生效，所有卡共用）。
- **审计**：审批事件写 `panel/data/approval.log`（JSONL + 4MB 轮转：asked / decided / consumed /
  refused / grant / revoke / reset-asked / capacity）；shell 记录另写 `panel/data/shell-audit.log`
  （命令、工作区、级别、风险、工具）。`shell` / 删除 / 工作区外写执行前必须先落审计，写不进去就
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
  （中文界面全中文 / 英文界面全英文）；用户自己写的模型提示词不翻译。`PromptInput.lang` 由 API
  `_prepare` 传入，CLI 默认中文。
- 这些 harness 说明**只放 system**，不插入为 `role=user`；loop 的 `turn_msgs` 不用于权限/工具提醒
  （否则模型会以为用户在反复确认工具集或用户说回合上限到了）。
- 签名 `toolsSig` 记在会话元数据上（`conv.toolsSig`，含权限、排序后的工具名、信任等级、
  询问模式与每工具限额）；第一次只记录不提醒；旧版本仅有 `toolsSig` 的会话也**不会**补发/重复
  一份当前工具列表（插件/模型直接看本轮 tools schema）。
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
