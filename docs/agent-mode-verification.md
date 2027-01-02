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

## 信任等级与每工具限额（2027-01-02 改为 T1–T4 + 自定义）

信任等级只回答“每回合每工具前 N 次是否免询问”，权限档位回答“能不能用”，两者正交。

- **四档 + 自定义**（`panel/trust.py:TOOL_LIMITS`）：T1 谨慎 / T2 基础 / T3 熟练 / T4 充裕，以及以某档为基准的 `custom`（`trust_base` + `trust_overrides`）。
- **`0` = 每一次调用都要问**；每回合前 N 次免询问，第 N+1 次起每次确认；批准不返还次数，回合结束重置。新配置不提供 `-1` 不限。
- **超限不熔断**：某个工具本轮超过免询问次数后，每一次调用都走审批（`executor.force_confirm`）；`ask_user` / `recall_context` 超限直接失败。
- **每卡 `max_rounds`**（1..999）：缺省按 `E = P_total(B) × Q(bpw)` 推荐 12/24/50/100；旧全局 `[tools] max_rounds` 已废止；用尽进入不带 tools 的收尾轮。
- **硬底线**：越界写（每次确认）、`delete_file` / `move_file` 仅工作区、高危命令/代码、`schedule add` 始终确认；MCP/自定义工具默认 0 次。
- 旧 `trust_ask`（`always/kind/risk/never`）与旧三档只做读侧兼容，不再影响判定；旧「始终允许/同类已问过」不再为新策略放行。

其它配套事实：

- **旧「始终允许/同类已问过」**：历史接口与状态文件保留迁移，但新信任模型不再用它们放行工具，聊天页也不再显示自动批准。
- **审批端点（B-22）**：判定/签票在进程内（`agent/executor` → `approval.check` / `approval.request`），
  旧 `POST /api/tools/check`、`POST /api/tools/confirm/request` 已删除。浏览器只调
  `confirm/decide`、`confirm/grant`、`confirm/revoke` 与 `GET /api/tools/approval?conv=`。
- **审计**：`panel/data/approval.log`（审批事件）与 `panel/data/shell-audit.log`（shell 记录）；
  shell / 删除 / 工作区外写执行前必须先落审计，写不进去就拒绝执行。
- **工具变更提醒**：签名 `conv.toolsSig` 含权限、排序后的工具名、信任档与免询问次数，以及内置目录 `CATALOG_VERSION` 与自定义工具/MCP 清单的版本摘要；
  首次只记录；之后只有工具集合增删/变化（含权限或工具等级导致）才在变化当轮提醒并重置本会话
  「同类已问过」。提醒只列新增/移除工具，不再写内部权限标签；只改信任/限额不会生成文案；
  旧 delta 不再每轮重复（当前 tools schema 才是权威），`conv.toolsNotice` 只留记录；`perm_changed`
  展示分隔见聊天页。提示/提醒语言跟随请求 `lang`。

## P0 控制面验收（2027-01-01）

本轮 P0 的定向单测入口如下（本轮文档改动未跑全量；下列为代码已有覆盖，不代表完整回归）：

- **工具目录/关系/五维**：`tests/test_tool_docs.py`（54+recall、档位 11/20/54）、`test_tool_relations.py`、`test_tool_card.py`、`test_office_wiring.py`。核对 `len(tools.TOOLS)==55`、`TOOLS` 中只有 `search_text` 而没有 `grep`/`search_codebase`；用途包计数 standard 8/20/33、office 6/17/29、code 8/17/37。
- **事件 v2**：`tests/test_agent_events_v2.py`、`test_agent_events.py`、`test_agent_loop_v2.py`；检查每轮 `model.usage`、信封 `proto/seq/turn_id/agent_id`、未知事件忽略与 `guard_stop`/`budget_exhausted` 终止、`http_support.terminal_events` / `runs._fallback_terminal` 信封。
- **上下文账本**：`tests/test_context_ledger.py`、`test_loop_context_ledger.py`、`test_executor_context_ledger.py`、`test_runtime_context.py`；核对实际 `n_ctx` 优先 `/props.default_generation_settings.n_ctx`、工具可见预算、`meta.context`、图片保留最近 2 张。自动摘要仍是旧阈值触发。
- **守卫/重试**：`tests/test_loop_retry.py`、`test_agent_progress.py`；核对 `ToolOutcome.changed/effect_hash/meta`、`plan_progress` 接入、软提醒/硬停止事件、只读瞬时失败重试一次 300ms。
- **编排**：`tests/test_agent_orchestration_wiring.py`、`test_orchestration_state.py`、`test_orchestration_budget.py`、`test_console_orchestration_ui.py`、`test_orchestration_approval_bubbling.py`、`test_chat_orchestration_approval_events.py`、`test_orchestration_api.py`、`test_orchestration_resume.py`、`test_console_orchestration_detail_ui.py`；核对 `linear/plan_execute/manager_worker`、计划持久化/恢复、`update_plan`/`spawn_agent`、共享预算/账本（含续跑继承父已用/上限/用量并继续累加、父预算耗尽拒绝、续跑链累计、无父预算回落）、worker 只读/串行/最多 4/超时取消；worker 审批事件归属/批准/拒绝/超时/票据失效与父取消级联；`GET /api/state.orchestration` 的 `approvals`/续跑信息；控制台策略设置、只读摘要与「编排详情与续跑」面板（步骤/证据/worker/预算/审批/续跑），聊天页可折叠展示计划/worker/资源事件与 worker 审批归属。续跑支持有剩余步骤且父预算未耗尽的 `interrupted`/`cancelled` `plan_execute` 与带 worker 的 `manager_worker`（控制台二次确认、服务端再校验，与父运行共享预算计数、同父只续跑一次，已完成 worker 结果保留、只重跑未完成 worker）；审批票据持久化（`approval-tickets.json`，墓碑/过期/父取消撤销），重启后可继续批准/拒绝但不会自动重放死掉回合；不恢复进行中的流式/单个工具/worker 内部状态（部分流式文本只保留历史）。
- **资源治理**：`tests/test_resource_governor.py`、`test_resource_runtime.py`、`test_resource_integration.py`、`test_resource_config.py`、`test_resource_bytes.py`、`test_resource_background_scheduler.py`、`test_resource_p0_limits.py`；核对 `read/network/exec/heavy/background/storage` 池、`resource_*` 配置键、后台/定时命令 `background` 租约与后台 RAM/磁盘估算、`download_file`/组件安装的 `storage` 字节准入、模型加载 `load:<role>` 租约（JobRunner 启停/切卡/池操作，失败不启动脚本）、Office/PDF/归档 heavy 池字节估算、等待不计 `active_ms`、`resource.queued/granted`、`GET /api/state.resources.config`；容量配置 UI 通过 `/api/tools/config` 局部保存 13 个 `resource_*` 键（需重启面板生效，不自动重启）。边界：精调/保活/更新脚本/外部直接启动未接模型租约；租约仅进程内；真实 VRAM 探测/真实 llama-server 加载未接入；直接工具/调试路径不走字节门。
- **动态来源**：`tests/test_custom_tools_store.py`、`test_custom_tools_schema.py`、`test_custom_tools_exec.py`、`test_dynamic_sources.py`、`test_dynamic_ctl.py`、`test_dynamic_exec.py`、`test_custom_p0_remainder.py`、`tests/js/custom_tools_p0.test.cjs`、`tests/test_mcp_registry.py`、`test_mcp_runtime.py`、`test_mcp_api.py`、`test_mcp_ui.py`、`test_mcp_sandbox.py`、`test_mcp_http.py`、`test_mcp_http_delete.py`、`test_mcp_http_events.py`、`test_p0_components_mcp_api.py`；核对自定义工具 `custom_` 命名/默认 0/full+沙箱、面板不 import/exec、标准/办公/代码通过 `tools_custom_extra` 显式启用且 tags/min_tier 过滤（`custom` 模式忽略）、`writes` 快照/产物/trial 不建快照/失败不伪成功、manifest/MCP `tool_overrides` 关系元数据过滤并暴露 `relation_errors`；MCP 本地 `read`/`write` 需有效 `workspace_roots` 且由平台沙箱承载（Windows 与 WSL Linux 已真实验证；WSL 定向 108/108、沙箱 13/13）、平台/内核不支持时 fail-closed、默认不发 sampling/roots/elicitation、工具需显式发现并勾选。MCP `http` 兼容 JSON/SSE 响应、`sse` 支持旧版 GET endpoint、`idle_timeout_s` 默认 300/0 禁用/5..86400；`http` 带会话 ID 时 `close()` 尽力发送 HTTP DELETE 显式终止会话（405/非 2xx/网络失败忽略，不阻断本地清理），由 `test_mcp_http_delete.py` 覆盖；独立 GET 事件流/Last-Event-ID 重连/服务端请求默认拒绝与注入处理器由 `test_mcp_http_events.py` 覆盖。
- **组件**：`tests/test_components.py`、`test_components_operations.py`、`test_components_support.py`、`test_component_index_default.py`、`test_components_packages.py`、`test_p0_components_mcp_api.py`、`test_component_mirrors.py`、`test_component_mirror_api.py`、`test_component_resume.py`、`test_component_signature.py`、`test_component_tasks.py`、`test_component_container.py`、`test_component_process.py`、`test_component_runtime.py`、`test_component_runtime_api.py`、`test_update_assistant.py`、`test_update_assistant_plan.py`、`test_update_assistant_api.py`、`test_update_assistant_e2e.py`、`test_update_assistant_progress_ui.py`、`test_update_assistant_upstream.py`、`test_update_assistant_upstream_api.py`；核对索引 llama.cpp b13893 三变体、`mcp.filesystem` v3.0.0（13 包、node>=24、真实 URL/大小/SHA/SRI、入口与 postInstall）与 `tlh` v0.3.1 win/linux（真实 GitHub 资产；`restart` 元数据 entry 仅安装/布局校验，Windows 为 setup.ps1，启动器优先 chat-app/tlh.exe / Linux scripts/open-tlh.sh）；node-package/python-package 隔离安装、包名/版本校验、不执行 npm/pip/setup、组件自己的 `node_modules`/`site-packages`、依赖 blob 引用保护；`mcp-config` 只写建议文件、`/api/components/mcp-suggestion`/「从组件填充」只填表单；安装/回滚/pin/link-only/cleanup；容器安装支持受控 docker/podman 固定 digest pull+inspect（无运行时 fail-closed；本机无 docker/podman 仅探测/失败路径）；`mcp.episoda` v1.1.2 Python MCP 条目（社区第三方 PyPI wheel，真实网络安装+stdio 启动实测）；托管 Node 24.21.0 运行时可获取（独立 state、不改 PATH；Python 运行时固定归档缺）；TLH 更新 API/UI（status/check/stage/prepare/apply，apply 需 confirm=true、等待 PID 退出、跨进程锁/结果侧车/备份/健康失败回滚/重启与 `needsManualStart`）已接入，临时安装根真实外部助手 e2e 通过，但真实 live TLH 退出、真实发布 zip 替换、真实浏览器/服务重启探测未验收；固定 SHA/SRI + 可选 RSA-SHA256 上游验签（当前索引未声明签名，状态 unverified，校验失败 fail-closed）、断点续传（Range/If-Range、206/200/416、`.part.json`）、后台进度/取消任务与 UI 已接入；上游真实签名材料未提供。
- **配置/凭据**：`tests/test_config_schema.py`、`test_config_migrate_api.py`、`test_secrets_store.py`、`test_secrets_api.py`；核对 schema v2 迁移映射、`/api/config/migrate` 默认 dry-run/`apply=true` 备份写入、`/api/secrets/list` 只回名称、DPAPI/0600。控制台已有迁移卡片（只读预检/显式应用），不会自动迁移。

手工核对（不改变数据或只在临时配置目录执行）：`GET /api/state.orchestration` / `GET /api/state.resources` 的初始结构与 `resources.config`；`POST /api/config/migrate {}` 的 dry-run 计划；`POST /api/secrets/list {}` 不回显值；控制台「Agent 编排」策略区与只读摘要、聊天页执行动态。`apply=true` 的迁移、组件安装、MCP 沙箱 server 的发现/调用应在临时数据目录或明确备份后验证；MCP 本地 `read`/`write` 需要先在 server 配置中给出有效 `workspace_roots`。

## P1 控制面验收（2027-01-02 第二批）

以下为 P1 已实现能力的定向测试/手工入口（本轮未跑全量；不把单测当作真机/真实模型验收）：

- **工具元数据/env_info**：`tests/test_tool_metadata.py`、`test_tool_deps_env.py`；核对目录新增
  `timeout_ms`/`output_limit`/`dependencies`/`dependency_probes`/`vision_gate`/`snapshot`/`mutating`，
  `timeout_ms`/`output_limit` 只是声明（没有新增运行时强制中断/裁剪）；`env_info` 覆盖浏览器/Office/PDF
  命令/模块/截图/剪贴板/工具就绪，且不启动浏览器、不安装、不联网、单项降级、缓存 60s。
- **结果信封**：`tests/test_tool_result_envelope.py`；核对 `changed`（只读 False、写目标前后观察、无证据
  None、失败 False + `observed_change`）、`effect_hash`、`meta`（tool/kind/status/elapsed_ms/truncated/
  changed_source、Executor `archive_ref`）与旧字符串结果兼容。
- **信任矩阵**：`tests/test_trust_matrix_ui.py`、`tests/js/trust_matrix_core.test.cjs`、
  `tests/js/trust_matrix_ui.test.cjs`；核对来源/用途包/搜索/只看当前卡有效面筛选、当前卡/草稿值、风险
  阈值（30/200/5 工具）与只读草稿行为。
- **配置迁移**：`tests/test_config_migration_p1.py`、`test_migration_ui.py`、
  `tests/js/migration_core.test.cjs`、`tests/js/migration_ui.test.cjs`；核对只读预检字段/引用/工具面/
  备份信息、显式 `apply=true` 备份核验与迁移后核验、旧 `grep`/`search_codebase`→`search_text`、
  `custom_*`/`mcp__*` 稳定 ID、旧卡转五维固定 TLH `custom`、未知引用 `unresolved`、未来版本/坏类型
  安全处理、页面只提示不自动迁移。
- **并发策略**：`tests/test_parallel_tiers.py`；核对 T1/T2 cap 0、T3 cap 2、T4 cap 4、custom 跟随
  `trust_base`、仅 TLH 只读声明工具可并发、连续自动只读段并发/其余串行、待审批不占租约、结果事件顺序
  与取消回执；不支持任意非连续混合并发。
- **信任校准**：`tests/test_trust_calibration.py`；核对 E0 与 12/24/50/100 初判兼容、MoE 活跃参数估计
  与 fallback、家族/模板特征、离线岭回归/更新、`calibrated_e_score`/`calibration_*` 元数据、默认不
  加载/不拟合、显式 `TLH_TRUST_CALIBRATION_FILE`/`LOG`/`LOG_MAX` 才启用。仓库无公开 benchmark 数据。
- **图片裁剪**：`tests/test_agent_prompt.py`；核对 `_slim_old_images` 同时处理 `attachment_ids`/旧
  `images`、按有效位置保留最近 2 张、省略时清展示引用防回退重发、不改落库历史、512 token/张不变。
- **资源队列界面**：`tests/test_resource_status_ui.py` 与 `panel/assets/ui/resource-status.js`（`ui.html#resourceStatusGroup`）；核对控制台「资源与并发」区从 `/api/state.resources` 展示 `pools`/`leases`/`waiting`/`summary`/`config` 与 `parallel` 策略（只读状态默认折叠、展开/刷新取最新状态），并可编辑 13 个 `resource_*` 容量键：校验/确认/错误回显，只 POST `/api/tools/config` 的变更键，备份并 reload 元数据，需重启面板生效、不自动重启；面板不写 live 数据、不申请/释放租约、不改权限/审批。

## P0 遗留补齐验收（2027-01-02 第二批 P0）

以下为第二批 P0 的定向入口；仍不把单测/临时安装根 e2e 等同于真实 live 验收：

- **MCP 传输/空闲/沙箱**：`tests/test_mcp_http.py`（http JSON/SSE 响应、旧版 sse GET endpoint、会话头、
  单行/总字节上限、超时/取消/断线清理、脱敏）、`test_mcp_registry.py`/`test_mcp_ui.py`（transport 三选、
  `idle_timeout_s` 默认 300/0/5..86400、UI 值）、`test_mcp_runtime.py`（空闲退出/重启）、
  `test_mcp_sandbox.py`（Windows/WSL 沙箱行为）、`test_p0_components_mcp_api.py`（`/api/components/mcp-suggestion`
  只读、从组件填充只填表单）。WSL 实测记录：Ubuntu 24.04.5 LTS、内核 6.18.58.1-microsoft-standard-WSL2、
  Python 3.12.3，MCP 定向 108/108、沙箱 13/13；当前 Windows 与 WSL 现有 MCP 定向通过。
- **组件/更新**：`test_components_packages.py`（node-package 隔离安装、13 包、SRI/包名校验、不执行
  npm/pip/setup、组件自有 `node_modules`/`site-packages`、依赖 blob 引用保护）、
  `test_component_index_default.py`（llama.cpp 三变体、`mcp.filesystem` v3.0.0、`tlh` v0.3.1 与 restart
  元数据）、`test_p0_components_mcp_api.py`（建议 API 不写配置）、`test_update_assistant_api.py`
  （status/check/stage/prepare/apply、check 默认只查本地索引、`network:true`/`TLH_UPDATE_CHECK_NETWORK=1` 可选查询 GitHub/npm 且远端不生成资产哈希、apply confirm=true/等待 PID、锁/结果/错误）、
  `test_update_assistant_e2e.py`（临时安装根真实外部助手子进程：备份/替换/静态健康/临时启动器/回滚/
  超时/锁/跨安装根）。真实 live TLH 外壳退出、真实发布 zip 替换、真实浏览器/服务重启未验收；当前仓库/
  索引同为 0.3.1、UI 显示已是最新。
- **自定义工具**：`tests/test_custom_p0_remainder.py`、`test_custom_tools_hardening.py`、`test_custom_tools_sandbox.py`、`test_sandbox_profiles.py`、`tests/js/custom_tools_p0.test.cjs`；核对
  `writes` 声明路径的动态调用前快照/失败拒绝执行/trial 不建快照/成功产物与 `[产物]` 行/失败不报成功、
  `tools_custom_extra` 读写/预览/API/新旧卡兼容、仅 custom_* 且 tags/min_tier 过滤、custom 模式忽略、
  默认不自动注入；已支持 `sandbox_profile`（readonly/workspace）、`memory_mb` 与跨进程存储锁（Windows Job 内存/只读 AppContainer，Linux RLIMIT_AS/Landlock/seccomp，每进程非 cgroup），能力不足 fail-closed；仍无 CPU/磁盘配额与 Linux 进程树合计内存。
- **资源**：`tests/test_resource_p0_limits.py`、`test_resource_bytes.py`、`test_resource_config.py`、
  `test_resource_background_scheduler.py`、`test_resource_status_ui.py`、`test_resource_boundaries.py`、
  `test_resource_model_load_replace.py`；核对模型加载估算与 JobRunner 租约（失败不启动脚本）、Office/PDF/归档
  heavy 池字节估算、后台 RAM/disk 估算与排队/拒绝、13 个 resource_* 键 UI 局部保存/确认/备份/reload/需重启、
  `resources.parallel` 只读展示；真实只读 VRAM 探测（nvidia-smi argv+超时，失败降级未知）、跨进程共享租约
  （`model-load-leases.json`+`.lock`、`TLH_RESOURCE_STATE_DIR`、300s TTL、损坏 fail-closed）、切卡/重启总量预检、
  精调 `slot=tune` 租约、保活/启动器/更新重启检查接入、`tools.run`/`sandbox.run_tool` 的 tool_gate 已测。边界：
  直接绕过启动脚本运行 llama-server 无法拦截，无 nvidia-smi/非 NVIDIA 仅降级未知（无 AMD/Intel 探测），共享租约
  轮询非严格 FIFO、面板卡住需 CLI 释放，真实 llama-server 加载/切卡/更新重启未在 live 验收；直接调用
  `sandbox.engine.run_tool` 的内部路径未经 tool_gate，估算存在执行前文件变化时间窗。
- **编排**：`tests/test_orchestration_approval_bubbling.py`、`test_chat_orchestration_approval_events.py`、
  `test_orchestration_resume.py`、`test_orchestration_budget.py`、`test_orchestration_api.py`、`test_console_orchestration_detail_ui.py`、
  `test_orchestration_approval_tickets.py`、`test_orchestration_worker_resume.py`、`test_orchestration_tool_recovery.py`、`test_orchestration_manager_api.py`、
  `tests/js/orchestration_detail.test.cjs`；核对 worker 审批实时事件归属、批准/拒绝/超时/票据失效/取消、
  approvals 状态、`/api/orchestration/resume|abandon` 的显式恢复/放弃校验、计划/worker/预算/审批/续跑
  详情、续跑共享父预算计数/耗尽拒绝/API 映射、控制台二次确认。边界：不恢复进行中的流式/单个工具/worker
  内部状态，已返回部分流式文本只保留历史；审批票据持久化（`approval-tickets.json`，墓碑/过期/父取消撤销），
  `manager_worker` 可续跑未完成 worker、保留已完成结果，续跑与父运行共享预算计数、不重放已完成/有副作用步骤。
- **上下文自动降级**：`tests/test_context_auto_degrade.py`；核对请求前按校准 chars/token、工具 schema、
  最近 2 图/占位与上一轮 usage 估算；软线缓存高且未近硬线 `defer_summary`；硬线先裁剪最旧工具结果
  （force archive/复用 ref）再摘要最早历史，最多 5 步；保留 system/权限/当前提问与 tool_calls-tool
  成对顺序，只改请求视图/摘要指针、不改落库；摘要成本入同一账本；仍超限/摘要失败/无内容发
  `context_overflow` + `turn.finished(error)`，不发超窗请求。边界：仍以 token 估算预检、实际 usage
  校准；只裁工具结果，当前回合自身超硬线直接报错。
- **后台回合游标**：`tests/test_agent_runs_cursor.py`；核对 `/api/agent/runs` 描述符的 `since_seq`
  （已落库事件游标）与 `event_seq`、SessionSink 落库推进、`/run`/`/stream` 游标绑定、旧字段保留、
  `since_seq` 不跳过未落库增量、无落库提供者回退当前事件数。
- **实现证据边界**：`mcp.filesystem` 13 包真实下载安装并启动 server 完成 initialize/tools/list
  （18 个工具）；TLH 发布包真实下载校验安装成功（entry 仅布局校验）；这些不等于真实 live TLH 外壳
  退出/真实发布 zip 替换/真实浏览器服务重启验收。Node/Python 运行时不自动安装，`mcp.filesystem` 依赖
  本机 PATH 的 Node>=24。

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

## v0.3.2 LoRA 适配器与技能验收（2027-01-02）

### 自动化覆盖

- 专项：`tests/test_lora_store.py`、`test_lora_modelcard.py`、`test_lora_api.py`、`test_lora_args.py`、
  `test_lora_budget.py`、`test_lora_cli.py`、`test_lora_runtime.py`、`test_lora_recommend.py`、
  `test_lora_tuning.py`、`test_lora_integration.py`、`test_skill_store.py`、`test_skills_api.py`、
  `test_skill_injection.py`、`test_model_assets_ui.py`、`test_pick_files.py`；
  JS：`tests/js/model_assets_card.test.cjs`、`model_assets_global.test.cjs`、`pick_files.test.cjs`。
- 重点断言：导入去重/同名冲突/坏文件/删除确认清理；`lora_enabled`/`lora_scales`/`skills_enabled` 读写与
  自动保存只改 scale；启动参数按 `--help` 能力选择、旧构建/缺 `--lora-scaled` 带缩放时失败关闭；
  `/api/apply` 结构化 LoRA 与全局/卡段 `--lora*` 冲突返回 409 且不写配置；运行时按实例返回的路径/id 映射、
  只 POST 已加载项、回读校验、b12410 门槛、失败可见且不发上游、下一条消息重试、未加载项不假装生效；
  推荐/精调预算计入 LoRA 且集合/文件变化后过期、仅 scale 变化不过期；技能内置只读/上传/frontmatter 不注入/
  解析失败回退/固定顺序/唯一 system/无启用无段/`sysOverride` 不影响/缺失失败/API 与 CLI 一致；
  控制台全局与模型卡 UI 行为、多选文件选择器（Windows PowerShell 与 Linux zenity/kdialog 参数、C# 编译）。
- 本批全量结果：`python -X utf8 -m unittest discover -s tests` 见交接与进度记录；`ruff check panel tests shell`、
  `python -m compileall -q panel tests shell`、58 个 `tests/js/*.cjs`、golden
  `scripts/dev/record_prompt_fixtures.cjs --check`、`git diff --check` 全过。

### 尚需在合并/同步后用真实服务确认

- 真实 llama-server 加载 LoRA 后的 `GET/POST /lora-adapters` 缩放与缓存安全（本机为 b13880，满足
  ≥ b12410；自动化使用伪造 HTTP/假 transport，未对 live 模型做真实 LoRA 推理）；
- 真实浏览器/WebView2 外壳里多选上传、缩放输入防抖保存、失败提示与删除确认的交互表现；
- Linux 分支 `start-llama-common.sh` 注入与 `test_lora_launcher.py` 的 CI 实跑结果；
- 未改动 9 个 Linux-only 文件；live 配置/模型卡/会话不在自动化中触碰。
