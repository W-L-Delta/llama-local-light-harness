# TLH 自更新助手（暂存 + 退出后切换/回滚）

内核在 `panel/core/update_assistant*.py`，API 在 `panel/api/post_update*.py`，
聊天设置「组件与下载」提供 TLH 更新卡片（控制台不保留入口），外部助手在本目录。
Windows 不能覆盖正在运行的 exe/DLL，所以流程分成两段：TLH 运行期间只把新版本
**暂存**为组件管理器里的 active（旧版本留在 previous），完全退出后再由外部助手
替换文件、备份、健康检查、失败回滚。

## 文件

| 文件 | 作用 |
|---|---|
| `panel/core/update_assistant.py` | `UpdateAssistant`：`check` / `stage` / `verify_health` / `rollback` / `status`，以及计划入口 `build_plan` / `apply_after_exit` |
| `panel/core/update_assistant_plan.py` | 计划 JSON 校验、受保护路径、PowerShell/Bash 启动脚本文本生成 |
| `panel/core/update_assistant_external.py` | `ExternalPlanMixin`：生成计划与可选写盘（不执行） |
| `panel/core/update_assistant_health.py` | 健康回调上下文与失败关闭判定 |
| `panel/core/update_assistant_semver.py` | SemVer 2.0 比较（忽略非版本 tag） |
| `panel/core/update_assistant_apply.py` | 退出助手的并发锁、等待 `waitForExit` 退出、结果落盘与侧车更新 |
| `panel/api/post_update_assistant.py` | HTTP 路由：状态/检查/暂存/准备计划/显式应用 |
| `panel/api/post_update_support.py` | 路由支持：安装根/索引读取、启动器解析、计划与日志/结果汇总 |
| `panel/assets/ui/update-assistant.js` | 聊天设置 TLH 更新卡片逻辑与 i18n 接入 |
| `scripts/apply-tlh-update.py` | 外部助手：校验计划、等待退出、备份、原子替换、健康检查、回滚、重启 |
| `scripts/apply-tlh-update.ps1` / `.sh` | 薄启动器，只把 `--plan` 参数转给 Python 助手 |

## 流程

1. `UpdateAssistant(...).check(current_version, index)`：只读本地索引，返回更新候选、
   链接（每个变体的 `url` / `mirrors`）、`notes`、每个变体的兼容性；非 SemVer tag
   进 `ignoredTags`，没有更新时 `candidates` 为空、`latest` 为 null。不联网。
2. `stage(version, variant, cancel=None, path=None)`：调用 `ComponentManager.install`
   把 TLH 版本目录装到组件根，active 切到新版本、previous 保留旧版本；`link-only`
   变体改走 `ComponentManager.link`，必须给本地 `path`（或索引 `url` 指向本地路径）。
   `postInstall` 非空的变体直接拒绝（不执行被更新代码）。重复调用同一 active 目标
   幂等；安装失败由组件管理器保留旧 active。
3. `verify_health(version, health_check=None)`：可注入无参回调或接收
   `UpdateHealthContext` 的回调，只有返回 `True` 或 `{"ok": True}` / `{"healthy": True}`
   才算健康。失败调用 `manager.rollback("tlh")` 并返回失败；没给回调时返回
   `health_check_missing`，不宣称健康、不自动回滚。
4. `apply_after_exit(...)`：**不执行**任何替换/重启，返回计划 JSON、JSON 文本与
   PowerShell/Bash 脚本文本；`write=True`（或 `plan_dir=...`）时写到组件根下的
   `.update-assistant/plans/<planId>/`（`plan.json` + 两个脚本）。可传 `wait_pid` /
   `wait_timeout` 生成 `waitForExit`，或传 `derive_restart=False` 禁止按组件 entry 派生重启。
   API 的 TLH 路径只把索引 `restart.launchers`（或 TLH 默认路径）里安装根已有的实际启动器
   写入计划；`entry`（如 `setup.ps1`）仅用于安装/暂存校验，不会被当成重启命令。
5. 操作者完全退出 TLH 后运行脚本，或直接运行：

   ```text
   python scripts/apply-tlh-update.py --plan <计划 JSON>            # dry-run，只校验
   python scripts/apply-tlh-update.py --plan <计划 JSON> --apply    # 真正替换
   python scripts/apply-tlh-update.py --plan <计划 JSON> --rollback # 按 journal 恢复
   ```

   PowerShell 启动器：`.\scripts\apply-tlh-update.ps1 -Plan <计划 JSON> [-Apply|-Rollback]`。

## 计划 JSON（schemaVersion=1，kind=tlh-update-plan）

- 顶层：`planId`、`createdAt`、`component`、`fromVersion`、`toVersion`、`variant`、
  `installType`、`mode`（`files` / `state-only`）、`stagedSha256`、`platform`、
  `installRoot`、`componentsRoot`、`stagedPath`、`backupDir`、`requiresFullExit: true`、
  `notes`。
- `files[]`：`relativePath`、`source`（暂存目录内）、`target`（安装根内）、`sha256`、`size`。
- `skipped[]`：被跳过的受保护/缓存路径与原因（如 `panel/data`、`models`、`__pycache__`）。
- `state`：`statePath`（必须是 `<componentsRoot>/state.json`）、`previous`、
  `rollbackComponent`。
- `healthCheck`：`command`（argv 列表，`command[0]` 为绝对路径）、`cwd`（安装根）、
  `timeoutSeconds`；未提供时为 null。
- `restart`：`command`（argv 列表，可执行文件必须在安装根内）、`cwd`；未提供时为 null。

## 外部助手的校验与边界

- 校验 `active` 必须等于计划的 `toVersion/variant`、`previous` 与计划一致；非
  `link-only` 的 active/暂存路径必须在 `<componentsRoot>/<component>/versions/` 下；
  `link-only` 只接受显式 `state-only` 计划（没有待替换文件）。
- 每个 `source` 必须是暂存目录内的对应文件且哈希/大小一致；每个 `target` 必须等于
  `installRoot/relativePath` 且在安装根内；拒绝 `..`、绝对路径、盘符、符号链接、
  落在组件目录/备份目录内的目标；拒绝 `panel/data`、`models`、`logs`、`backups`、
  `components`、配置、日志、`__pycache__` 等受保护路径。
- `installRoot` 必须是带 `panel/` 的安装目录；`backupDir` 必须在
  `<componentsRoot>/.update-assistant/backups/` 下。
- 替换前先备份全部已存在的目标并写 `journal.json`；复制用同目录临时文件 +
  `os.replace`，复制后复核哈希。失败时按 journal 恢复备份、删除新建目标，并尝试
  用恢复后的 `panel` 调 `ComponentManager.rollback()` 把 active 切回 previous。
  回滚后不自动重启旧版本。
- 健康检查与重启命令只以 argv、`shell=False` 执行，不拼接 shell 字符串；生成的
  PowerShell/Bash 脚本只对路径做单引号转义。健康检查缺失时结果里
  `health.checked=false`、`health.healthy=null`，不宣称健康。
- 计划带 `waitForExit` 时，助手先等待该进程自然退出，再重新校验计划/哈希并持锁执行；
  超时返回 `wait_timeout`，不修改任何文件。助手**不结束**任何进程。
- 应用与回滚都获取 `<componentsRoot>/.update-assistant/update.lock` 跨进程锁；
  锁被占用时返回 `component_busy`，不改动文件。
- 应用/回滚结果写到 `<componentsRoot>/.update-assistant/results/<planId>.json`，
  并更新暂存侧车（applied / rolled-back / apply-failed、健康、备份、重启状态）。
- 重启是文件/健康成功之后的独立阶段：没有可用启动器时返回
  `restart.status=manual_required`，启动器失败时返回 `restart.status=failed` 与
  `needsManualStart=true`；两者都**不**回滚已通过健康检查的替换，也不伪报已重启。
- 助手只处理计划安装根内文件；执行 `--apply`/`--rollback` 时要求计划 `installRoot`
  与助手所在安装根一致（否则 `install_root_mismatch`）。Windows 上对 `.ps1` 等不能直接
  启动的重启命令在计划校验阶段拒绝。
- 计划只覆盖 `files` 列出的文件；不复制空目录，不删除安装根里新版本没有的文件，
  不更新组件索引，不签名验证（沿用组件管理器的 SHA-256 校验）。
- `link-only` 的 `state-only` 计划默认没有重启命令（外部入口可能在安装根之外）；
  需要重启时由调用方传入安装根内的 `restart_command`。
- 计划文件、备份与 journal 都在组件根下，不写 `panel/data`、模型、会话或配置。
- 已有测试：临时安装根（含 `panel/core` 真实副本与助手脚本副本）+ 临时组件根 + 本地
  zip 的端到端测试，覆盖暂存→等待临时进程退出→备份→替换→默认静态健康检查→
  临时启动器重启→手动回滚、健康失败回滚、等待超时、启动器缺失/失败、并发锁与
  跨安装根拒绝。`live` 安装、真实 TLH 外壳退出/重启与真实发布 zip 尚未在本机 live
  验证；测试中的重启是临时可执行文件/脚本模拟。
