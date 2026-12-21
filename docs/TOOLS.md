# TLH 工具清单（模型可调用）

共 **12 个工具**，全部由面板执行：沙箱开启时 `list/read/glob/grep/write/edit/apply_patch/delete/shell`
等触宿主机工具在受限 worker 里运行；`web_search` / `web_fetch` 与 `todo` 留在面板主进程
（范围见 `docs/CONFIG.md` 的 `[sandbox]`）。

调用受三层约束：**卡片上限**（卡段 `tools_level`，未写回落 `[tools] level`）→ **会话权限**
（`off/read/write/full`）→ **信任/询问策略与每工具限额**。`approval=true` 的工具是否弹窗由后两层、
是否越界与是否已「始终允许」共同决定，**不是每次都问**（见下文「审批与询问策略」）。
路径默认相对**工作区**解析，并先 `resolve()` 再比较边界（符号链接指向外部同样算越界）；
只有 `full` 档才允许访问工作区外，且越界写 / 删除每次都要确认。

| 工具 | 最低权限 | 审批 | 作用 |
|---|---|---|---|
| `list` | read | 否 | 列目录 |
| `read` | read | 否 | 读文本（支持 offset/limit） |
| `glob` | read | 否 | 按通配符找文件 |
| `grep` | read | 否 | 按正则搜内容 |
| `todo` | read | 否 | 本会话待办清单（不写工作区） |
| `write` | write | 是 | 覆盖/追加写文件 |
| `edit` | write | 是 | 按片段替换（整文件重写） |
| `apply_patch` | write | 是 | 按 unified diff 原子改多处 |
| `delete` | write | 是 | 删除工作区内文件/目录（工作区外需 `full`，且每次确认） |
| `shell` | full | 是 | 执行命令 |
| `web_search` | read | 否 | 联网搜索（受联网开关控制） |
| `web_fetch` | read | 否 | 抓网页/PDF 正文（受联网开关控制） |

- **最低权限**：会话权限达到这一档才能调用（`read < write < full`；`off` 不能用任何工具）。
  `delete` 在 `write` 档就能删工作区内的文件/目录，不是 `full`。
- **审批**：标「是」的工具 `approval=true`；实际弹窗规则见下节。需要审批时，执行面必须携带
  **一次性票据**（缺失 / 过期 / 被拒 / 参数、级别、工作区或模型卡变过一律拒绝执行）。
- **联网默认关闭**：`[web] enabled` 默认 `false`，此时 `web_search` / `web_fetch` 不进入模型工具清单；
  卡段 `web = true` 可单独打开（与 `[vision] enabled` / 卡段 `vision` 同一规则）。执行时
  `ctl.exec_tool` 还会再校验这张卡是否允许联网。
- `shell` 另受可选白名单 `[shell] allow_commands` / `allow_cwd` 约束（只限程序名/工作目录，
  **不是沙箱**，见 `docs/CONFIG.md`）。
- 沙箱级另见 `docs/CONFIG.md`：`L1` 只做文件隔离、**不隔离网络**；Linux L1 下 `shell` 可访问本机
  面板 API（默认无 token 时等于控制面）。
- **`shell` 工具描述里的环境提示**（2026-12-21）：沙箱可能断网（L2/L3）；`node` / `git` 可能不在沙箱 PATH；
  Windows PowerShell 5.1 下 `curl` 是 `Invoke-WebRequest` 的别名（可用 `curl.exe`）；
  `exit=` 只是进程退出码——多语句命令只有最后一条决定它，`try/catch` 吞掉异常后仍可能是 `exit=0`，
  必须同时看命令输出。提示写进模型看到的 `shell` 工具 desc（中英各一份），避免模型反复试探或误判。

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

## todo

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

- **越界路径**（`write` / `edit` / `apply_patch` / `delete` 的参数路径解析后在工作区外）：
  每次确认一次，且**不受「始终允许」豁免**——`grant` 按工具名记，无法表达「只允许工作区内」，
  而越界目标是这次调用决定的。审批的越界判定只看 write/delete 类工具的参数路径；`shell`
  由命令与工作区 cwd 决定，不在此列（`full` 档下 shell 仍按上表策略询问）。
- **`never` / C 方案（用户定稿）**：工作区内的写 / 删 / 执行命令都不再弹窗，连高危也不问；
  只剩两道底线仍会确认：① 越界路径（上一条）；② 每工具超过本轮限额时的强制审批
  （`executor.force_confirm`，与 `ask` 无关）。选 `never` 需控制台两道确认（第一道列出不再
  弹窗的操作与仍会问的两种情形，第二道最后确认）。
- **「始终允许」**：只有弹窗里显式勾选（`always` 模式会渲染「本会话内『{kind}』不再询问」复选框）
  才会 `grant`；状态在服务端 `panel/data/approval-state.json`（按会话 + 工具名），刷新/重启
  不丢。切换会话权限档位时前端会调 `confirm/revoke` 清空本会话授权；`grant` 不覆盖越界路径。
- **每工具限额**（`panel/trust.py:TOOL_LIMITS`）：12 个工具各一份，保守 / 标准 / 宽松三套预设；
  自定义档读卡段 `limit_<工具>`。**`0` = 每一次调用都要问**，**`-1` = 不限**（保存时控制台会
  二次确认）。**超限不熔断**：某个工具本轮超过上限后，**每一次**调用都强制审批；批准不写
  `asked`，否则批准一次就绕过了限额。回合上限只有 `max_rounds`（默认 50，夹到 1..999，**不接受 -1**）。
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

## 权限与提醒

权限级别（off/read/write/full）、可用工具名单，或这张卡的信任/询问/限额策略变化时，
服务端会在**下一次请求**里把一条系统提示拼进唯一的 system 消息（`panel/agent/runtime.py`
的 `permission_note_for`），告诉模型新的级别和**哪些工具已不可用/新增可用**。

- 签名 `toolsSig` 记在会话元数据上（`conv.toolsSig`，含权限、排序后的工具名、信任等级、
  询问模式与每工具限额）；第一次只记录不生成说明，之后权限/工具变化才生成提醒。
- **提醒是会话级持久说明**：生成时同时写入 `conv.toolsNotice`；之后每次请求都由
  `tools_notice_for()` 拼进唯一的 system 消息（本轮变化用新文案，其余轮次沿用上一条），
  直到下一次权限/工具变化替换。这样模型在变化后的下一轮、再下一轮仍能看到它，
  不会出现「聊天页永久写着已提醒、模型下一轮却说没收到」。发给模型时由
  `model_tools_notice()` 加上「【系统提醒】工具设置通知：」抬头，避免淹没在长 system 提示里。
- **旧会话兼容**：旧版本曾打过 `perm_changed` 展示标记、但还没有落 `toolsNotice` 的会话，下一轮会用当前有效权限与
  工具清单补发一条「当前工具状态」说明并落盘（补发不伪造新的 `perm_changed` 展示标记），之后按持久说明沿用。
  新会话首轮只记录 `toolsSig`；没有发生过工具变化时，第二轮不会凭空多出一条状态说明。
- 只改信任/询问/限额也会更新签名并清空本会话「同类已问过」，但不会生成新的权限文案
  （没有档位或可用工具变化）；此时保留原有的 `toolsNotice`（权限与工具名单并未变化，原说明仍准确）。
  第一次见到会话（还没有 `toolsSig`）只记录签名并清掉可能残留的旧说明。
- `toolsNotice` 是服务端自有字段：`set_conv_tools_state()` 不更新索引 `updatedAt`（不触发浏览器 409），
  `merge_ui_state()` 保留磁盘值，不会被浏览器旧快照覆盖。
- 无可用工具时明确写「当前没有可用工具」；`web` 工具按这张卡是否允许联网计入工具名单与签名。
- 签名变化会清空本会话「同类已问过」（`approval.clear_asked`，审计 `reset-asked`），
  但不撤销显式的「始终允许」（切换权限档位时前端仍按既有逻辑 `revoke`）。
- 聊天页在触发提醒的那条提问上方显示一条小分隔「工具权限已更新，已提醒模型」；
  这个展示标记存在提问消息的 `perm_changed` 字段上（刷新后仍在），**不会发给模型**；
  真正给模型的是 system 里的持久 `toolsNotice`。
- `python -m panel.cli` 没加 `--save` 时只读签名并给出本轮变化提醒，不写会话索引，也不清审批状态
  （保持 CLI 默认不碰会话文件的约定）；若会话已有持久说明仍会沿用。加了 `--save` 才按正常
  服务端规则更新 `conv.toolsSig` / `conv.toolsNotice`。
