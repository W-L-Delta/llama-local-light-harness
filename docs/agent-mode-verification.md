# 服务端控制面验收清单

> **2026-12-12 起浏览器只有一条控制面**：会话的 prompt 组装、工具循环、流式解析、会话写入
> 全在面板里（`panel/agent/*`）。浏览器只剩渲染与 UI 状态，`tools.js` 的 `send()` 是一层
> 委托。旧的浏览器循环与「工具循环走面板」开关已经删除，回退只能靠 `git revert`。
>
> 阶段 3 的退出标准里，「默认走服务端 loop」已达成；「连续使用一周无回归」仍然只能靠时间。

## 五条必做（每条都对应一个曾经出过问题的地方）

前四条已自动化（`tests/test_browser_sse_smoke.py` 用无头 Edge/Chrome 驱动真聊天页；没有浏览器或
CDP 起不来时自动 skip，耗时与机器有关），第五条由 `tests/test_api_agent_http.py` 的并发真面板
进程用例覆盖。

1. **纯文本对话**：发一句普通问题 → 流式出字、思考块正常、结束后用量条显示。
   *自动化：`test_2_chat_page_end_to_end`。*
2. **只读工具**：让它「读一下 README 并总结」→ 工具卡片、第二轮请求里有回执、回答引用文件内容。
   *自动化：`test_1_browser_consumes_the_event_stream` + CLI E2E 的 read 轮。*
3. **写操作审批**：让它写文件 → 弹审批框；拒绝则文件不存在且模型收到"操作者拒绝执行"，
   允许则文件写入、回答继续，审计都有记录。
   *自动化：`test_3_approval_allow_writes_the_file` / `test_4_approval_deny_does_not_write`。*
4. **中断**：长回答中途点停止 → 经显式 `/api/agent/cancel` 取消，半截回答保留；刷新后仍能看到带「中断」标记的这一轮。
   *自动化：`test_5_abort_keeps_partial_answer` + `test_api_agent_http.RefreshResumeContractCase.test_cancel_is_explicit_and_keeps_partial_answer`。*
5. **多窗口**：两个窗口同时用一个会话 → 不互相覆盖。
   *自动化：`test_api_agent_http` 的 6 路并发（真面板子进程）+ `test_agent_sessions` 的 8 线程用例。*
   UI 上的"重新加载"提示仍建议人眼确认一次。
6. **刷新续传**（2026-12-22）：长回答中浏览器硬刷新 → 服务端后台回合继续、新页面自动 `/api/agent/attach` 重放并跟随，最终消息完整且不标 interrupted；原生壳聊天页「刷新」走软刷新，设置弹窗/未保存草稿/进行中的流都保留；首字前/先调工具时气泡有阶段提示而非空白。
   *自动化：`test_browser_sse_smoke` 的 `test_10_prefill...` / `test_11_soft_refresh...` / `test_12_hard_reload...` / `test_13_tool_first...`；HTTP 契约 `RefreshResumeContractCase`；登记表单测 `test_agent_turns`；静态守卫 `test_agent_refresh_resume`；JS 游标续订 `tests/js/agent_client.test.cjs`。*

## 信任等级与每工具限额（2026-12-12 改版；2026-12-15 C 方案收口）

信任等级只回答"问不问、每轮能自动调几次"，权限档位回答"能不能用"，两者正交。

- **询问策略可独立于等级覆盖**：卡上 `trust_ask` 优先于 `trust` 预设默认（任何档位都可在控制台
  「模型权限」卡的「询问」下拉里单独改，只改 ask 不动等级/限额）；切到预设档未显式带 ask 时
  写回该档默认；新建模型卡弹窗也可在任意档位选 ask。
- **每工具每轮上限**（`panel/trust.py:TOOL_LIMITS`）：34 个能力工具 + 上下文维护 meta 工具 `recall_context`
  共 24 项，保守 / 标准 / 宽松三套预设（`recall_context` 三套均为 12；旧卡 `trust_limits` 缺项按 12 补）；
  自定义档读卡段 `limit_<工具>`。
- **`0` = 每一次调用都要问**，**`-1` = 不限**（保存时控制台会二次确认；设成不限等于取消超限这道提示）。
- **超限不熔断**：某个工具本轮超过上限后，**每一次**调用都走审批（`executor.force_confirm`，
  与 `ask` 策略无关）；批准不写 `asked`，否则批准一次就绕过了限额。例外：只读的 `recall_context`
  超限直接失败、不弹审批（`0` = 第一次即失败；`-1` = 不限）。
- **回合上限**只有 `max_rounds`（默认 50，1..999，**不接受 -1**）。

`ask` 四档的实际行为（"越界路径"指 `write_file` / `edit_file` / `apply_patch` 的目标路径经
`resolve()` 后在工作区外，且访问工作区外需要 `full` 权限；`run_command` / `run_python` 由命令与工作区 cwd 决定，
不走这条判定）：

| 模式 | 工作区内写 / 改 / 打补丁 | 删除 / 执行命令 | 越界路径 |
|---|---|---|---|
| `always` | 问（已显式「始终允许」的工具除外） | 问 | 每次问 |
| `kind` | 同类第一次问 | 问（同类第一次问） | 每次问 |
| `risk` | 不问 | 问（删除 / shell 属高危） | 每次问 |
| `never` | 不问 | **不问** | 每次问 |

`never` 连高危也不问（C 方案），代价由控制台的两道确认告知：第一道列出不再弹窗的操作
（shell / delete / 写改文件）与仍会问的两种情形（目标在工作区外、每工具超限），第二道是最后确认，
选择写进配置文件。**越界路径与超限强制审批不受 `ask` 影响；「始终允许」也不覆盖越界路径。**
（控制台选项文案仍写「从不询问（仅越界会问）」，未提超限；实际行为以本表与后端判定为准。）

其它配套事实：

- **「始终允许」**：只有弹窗里显式勾选才会 `grant`（`always` 模式才渲染复选框；`kind` 是批准后记
  「同类已问过」；`risk` / `never` 不记 `asked`）；状态在服务端 `panel/data/approval-state.json`，
  刷新/重启不丢；切换会话权限档位时前端调 `confirm/revoke` 清空授权。
- **审批端点（B-22）**：判定/签票在进程内（`agent/executor` → `approval.check` / `approval.request`），
  旧 `POST /api/tools/check`、`POST /api/tools/confirm/request` 已删除。浏览器只调
  `confirm/decide`、`confirm/grant`、`confirm/revoke` 与 `GET /api/tools/approval?conv=`。
- **审计**：`panel/data/approval.log`（审批事件）与 `panel/data/shell-audit.log`（shell 记录）；
  shell / 删除 / 工作区外写执行前必须先落审计，写不进去就拒绝执行。
- **工具变更提醒**：签名 `conv.toolsSig` 含权限、排序后的工具名、信任等级、询问模式与每工具限额；
  首次只记录；之后只有工具集合增删/变化（含权限或工具等级导致）才在变化当轮提醒并重置本会话
  「同类已问过」。提醒只列新增/移除工具，不再写内部权限标签；只改信任/限额不会生成文案；
  旧 delta 不再每轮重复（当前 tools schema 才是权威），`conv.toolsNotice` 只留记录；`perm_changed`
  展示分隔见聊天页。提示/提醒语言跟随请求 `lang`。

## golden 基线

`tests/fixtures/agent/prompt/*.json` 是迁移阶段 0 从旧浏览器 JS 录下来的逐字节基线，
Python `prompt.py` 必须完全复现它（`tests/test_agent_prompt.py`）。

其中 `notices.json` 已**冻结**：它当年由 `tools.js#permissionSignature` 录制，而那个文件在
阶段 4 被删除。服务端 `runtime.permission_note_for()` 现在用同一份纯函数把提醒接进
`_prepare()`（第一轮只记录、变化才提醒）。**W8 起签名持久化在 `conv.toolsSig`**（含权限、
工具名、信任等级、询问模式、每工具限额），不再依赖进程内 Map；签名变化会重置本会话
「同类已问过」，并把 `perm_changed` 展示标记写到那条提问上（聊天页画分隔，刷新后仍在，
不会进模型请求）。`scripts/dev/record_prompt_fixtures.cjs --check`
仍能校验"系统提示词 / 消息形状"三套（`send.js` 的 `buildSystem` 还在，聊天页用它做预览），
防止预览与服务端 prompt 漂移。

## 回退路径

现在**没有**运行时开关。回退靠 git（命令在仓库根执行；Windows 上把示例里的 `Select-String`
换成 `grep` 也可以）：

```bash
# 找到删除旧控制面的提交（同时会看到冻结旧循环的提交）
git log --all --oneline --grep "legacy browser control plane"
# 在包含该历史的克隆里回退；删除提交是 81fa70a，冻结提交是 9882b85
git revert 81fa70a
```

- 这两个提交**只在原开发分支 `linux` 的历史里**（`git branch --contains 9882b85` 只有 `linux`）；
  如果当前分支/克隆不包含这段历史，或只拿到发布包，就换回旧版本包/旧分支，不要照搬本机路径。
- 删除前最后可用的形态是 `9882b85`（旧循环冻结、默认已走服务端）；回退后需重新验证第 1～5 条。

## 已知差异

- **i18n 词条**仍在浏览器（`web/assets/chat/i18n.js`），工具描述已经由服务端按语言选择；
  参数说明（JSON schema 里的 description）仍是中文。外部设计资料里"全部元数据一份"的目标尚未做完。
- 事件流里的审批交互已覆盖"需要确认"的工具；「始终允许」的长期行为由
  `tests/test_chat_approval_remember.py`（只有显式勾选才 remember）、`tests/test_approval.py`
  （grant 跨重载持久、grant 不覆盖越界写、revoke 恢复询问、超限不写 asked 等）和
  `tests/js/approval_ui.test.cjs` 覆盖，但**没有长时间真机（真实模型 + 真实浏览器）连续会话验证**。
- **延迟预算**（外部设计资料 §9）没有实测：需要真模型 + 真前端，本环境只能测服务端一跳。
- 浏览器冒烟用例依赖本机有 Edge/Chrome 与 node；无浏览器/CI 环境会 skip，不等同于已验证 UI 行为。
