# 配置说明

配置文件：`scripts/llama.conf.ini`（从 `llama.conf.example.ini` 复制而来）。
控制台和聊天页「设置」（目前只有 llama.cpp 路径）的改动会写回这里，写之前自动备份到 `panel/backups/`。

## 段一览

| 段 | 作用 |
|---|---|
| `[models]` | `active` 指定当前加载哪个槽位，保活也认它 |
| `[model]` | 各槽位的 gguf 路径；`mmproj` 是视觉投影的默认值 |
| `[server]` | host / port / alias / threads / parallel |
| `[gpu]` | base 模型的参数（ngl、ctx、KV 类型、flash-attn、采样、max_tokens） |
| `[llama]` | `server_exe`：指定 llama-server 可执行文件（留空自动按 `[gpu] backend` 探测；非空严格使用，不回退）；聊天页「设置」可选/扫描并重启 |
| `[qwen36]` `[deepseek]` | 覆盖段：只写和 `[gpu]` 不同的键 |
| `[vision]` | `enabled` 是否加载 mmproj |
| `[extra]` | 追加到命令行的通用参数（如 `--reasoning-budget 512`） |
| `[sampling]` | 采样参数兜底值（模型段没写时用） |
| `[tools]` | 工具权限：`level` 默认级别、`workspace` 沙箱根、`max_rounds`；单卡上限在卡段 `tools_level`（未写回落 `level`） |
| `[sandbox]` | 触宿主机工具的平台原生隔离：`level`（`off` / `L1` / `L2` / `L3`）；`ack` 是控制台风险确认写入的内部签名 |
| `[web]` | 联网：`enabled`、搜索链（`searxng` / `custom_api` / `custom_api_headers` / `engine` / `fallback`）、`max_results` / `scan_pages` / `fetch_pages` / `max_chars`、`timeout` 与按引擎的 `timeout_<引擎>`、`engine_fail_limit` / `engine_cooldown`、渲染（`render` / `render_timeout` / `render_max_kb`）、`site_api` / `jina` / `jina_base` / `search_fallback` / `use_system_proxy`、`block_private` |
| `[chat]` | 对话程序：`summarize`、`sum_threshold`、`sum_keep` |
| `[pool]` | **多模型就靠这个**：常驻集合里每张卡各跑一个 llama-server（各自端口），切模型不用重启；`enabled` / `models` / `max_instances` |
| `[panel]` | 控制台自身：`token`（可选访问口令，留空 = 不启用） |
| `[shell]` | shell 工具的可选白名单（默认留空 = 不限制，**不是沙箱**）：`allow_commands`（只限程序名） / `allow_cwd`（只限命令工作目录；旧名 `allow_dirs` 兼容） |

> `[tools] ceiling`（本机上限）已于 2026-12-15 删除：旧配置里残留该键会被忽略；
> 单卡上限写卡段 `tools_level`，未写时回落 `[tools] level`。

### `[llama]` 可执行文件与版本切换（2026-12-15）

- `server_exe` 留空时按 `[gpu] backend` 自动探测（cuda → vulkan → rocm → cpu）。
- 非空时严格使用：文件不存在 / 不是 `.exe`（Windows）/ 不可执行（Linux）时启动脚本直接失败，
  不会回退到自动探测。路径可绝对，或相对项目根；带空格的路径直接写，不要加引号。
- 聊天页「设置 → llama.cpp 可执行文件」可以浏览、扫描候选、保存并重启。扫描只查安装目录
  `bin/`（最多 3 层）和当前可执行文件所在目录，不执行候选；「保存并重启」走正常重启流程。
- 版本显示：**文件版本**来自 `llama-server --version`；**运行版本**来自运行中 `/props` 的
  `build_info`。两者 build/commit 不一致时提示重启后生效。

### `[sandbox]` 平台原生隔离（2026-12-15）

- **级别只按隔离强度分**：`L1` 文件隔离；`L2` 文件 + 网络隔离；`L3` 文件 + 网络 + 权限/系统调用加固。
  与工具权限 `off/read/write/full`、审批、审计互相独立，不改变原来的权限/审批逻辑。
- **请求高于可用**：触宿主机工具默认被拦住。必须在控制台「权限与外观 → 沙箱」里显式确认风险，
  才按**实际可用级别**运行；`ack` 存的就是这个确认的签名。平台能力或请求级别一变，签名失效、重新拦住。
  `off` 不启用沙箱；无原生能力又已确认时按显式回落到原执行路径。
- **Windows**：AppContainer + 工作区 ACL。L1 保留网络能力，L2/L3 去掉网络能力；L3 需要 LPAC，
  当前 Python worker 在 LPAC 下启动失败，因此报告为不可用并提示降为 L2。Job Object 只用于资源上限和
  收尸，不作为隔离。数据盘（如 D:）根目录 AppContainer 不可挂载，shell 的 cwd 用 `C:\TLH-Sandbox`
  下的 junction 别名，文件/工具仍按真实工作区路径执行。Windows 构建低于 26300 时（Windows PowerShell
  5.1 的 AppContainer/C: 根初始化问题，PowerShell #27253），sandbox 内 PowerShell 模块可能加载不了、
  部分 cmdlet 不可用；文件/网络隔离与 `cmd.exe` 这类外部命令仍可用，控制台/聊天会显示这条提示；
  Windows 11 26H2（build 26300+）已修复。
- **Linux**：Landlock（文件）+ seccomp-bpf（网络；L2 还禁 io_uring 与 ptrace/process_vm_*，
  L3 额外拒绝危险系统调用与 pidfd_*/process_madvise 等）。seccomp 同时拒绝 x32 ABI 系统调用号
  （`__X32_SYSCALL_BIT`）；L3 不拦 `clone3`（避免破坏 glibc fork/线程的 ENOSYS 回退）。需要
  Landlock 5.13+ 与 seccomp；能力不足时报告缺失并降级提示。
- **范围**：`list/read/glob/grep/write/edit/apply_patch/delete/shell` 走沙箱 worker；`web_search` /
  `web_fetch` 仍在面板主进程（联网隔离后置），`todo` 也留在面板。
- **审计**：`panel/data/sandbox.log`（JSONL，4MB 轮转）记录 `level-set`、`risk-accepted`、`blocked`、
  `fallback`、`run`、`error`；现有 shell / 审批审计沿用不变。审计写入失败会走统一审计告警出口，不静默。
- `ack` 由控制台自动写入，不要手工编辑；删除它或改 `level` 等于撤销风险确认。

### `[shell]` 白名单的边界（2026-12-14 审计收口）

- `allow_commands = ls, ...`：命令按 `; & |` 换行 逐段拆，只看每段**第一个 token（程序名）**；
  含 `$( )` 或反引号直接拒绝。**不限制参数、子命令和程序内部行为**——`python -c`、`python x.py`、
  `git -c core.fsmonitor=...`、git hooks/alias 都能执行任意代码；`python`、`git`、`sh`、`node`
  这类程序放进白名单 ≈ 放开执行。示例里不再放它们；触发拒绝时 hint 也会带这条警告。
- `allow_cwd = D:\work, /home/me/work`：只校验命令的**工作目录**是否落在这些目录里；
  **不限制命令参数里引用的路径**（`cat /etc/passwd` 照样能读）。要限路径得用 OS 级沙箱/容器。
- 两条都只是"防手滑"的粗粒度护栏；真正边界是工具权限（`shell` 仅在 `full` 档可用）+ 审批 + 审计。
- 改配置后重启面板生效；面板没有给这两个键做 UI。

### `[web]` 联网与 SSRF（2026-12-14 审计收口）

- **直连（默认 `use_system_proxy = false`）**：先解析并逐个 IP 拦截内网 / 回环 / 保留地址；
  连接时**钉在已校验的 IP** 上（Host / SNI 仍用原主机名，TLS 证书按主机名校验），
  重定向逐跳重新校验并钉 IP。旧实现「解析 → 连接之间二次解析 + 请求先发出再核对对端」的
  DNS 重绑定窗口已去掉，对端校验不再需要。
- **`use_system_proxy = true`**：请求交给代理，目标地址由代理解析；本端只做解析前置校验，
  无法防代理侧的 DNS 重绑定——已知残余，只在需要代理上网时打开。
- **`block_private = false`** 或 `trusted_local`（用户显式配置的本机端点，如 SearXNG）：
  跳过内网拦截，走普通 urllib 路径。
- 无头渲染兜底是独立网络客户端：直连被 SSRF 拒绝时不进入渲染；含 meta refresh 的页面不渲染；
  渲染前对目标主机做第二次解析并用 `--host-resolver-rules` 钉 IP（残余风险见 `panel/core/fetch.py` 注释）。

## 常用键

```ini
[server]
port        = 8080
alias       = qwen3.5-9b
threads     = 8        ; 线程；卡段可覆盖（W7-04）
threads_batch = 8     ; -tb 批处理线程；留空 = 跟随 threads（MoE/大模型 prefill 吃 CPU 时可单独调）
batch_size  = 2048    ; -b；留空 = llama.cpp 默认
ubatch_size = 512     ; -ub；必须 <= batch_size，留空 = 默认
cont_batching = true  ; 连续批处理；false 才发 --no-cont-batching
parallel    = 1        ; 并发槽位，1 = 满上下文给单会话

[gpu]
n_gpu_layers = 35      ; 全上卡；装不下就调小
ctx_size     = 163840
cache_type_k = q4_0    ; KV 量化，q8_0 更准、q4_0 更省
flash_attn   = on

[qwen36]
ctx_size     = 65536
n_gpu_layers = 99
extra_args   = --cpu-moe   ; MoE 专家放内存，8G 卡也能跑 35B

[extra]
args = --reasoning-budget 512 --cache-reuse 256 --keep 256
```

`extra_args` 与卡上字段同名时**以 `extra_args` 为准**：启动器把 `extra_args` 拼在命令行末尾
（llama.cpp 取最后一次），Engram/MoE 这类由卡片生成的参数在检测到手写同名 flag 时会直接跳过生成。
控制台保存并重启时如果发现两边值不同，会先弹窗列出冲突，确认后才写入并重启；取消则配置和服务都不动。
「一键推荐 → 写入本卡」走同一套确认。

## 卸载 / Engram（按卡）

```ini
[qwen4]
; 卸载 / 内存（W7-07）：卡段可写，留空回落 [server]，再默认关
no_kv_offload = false   ; true = KV 留在内存（--no-kv-offload）
no_op_offload = false   ; true = 输出层不上卡（--no-op-offload）
mlock         = false   ; true = 锁定内存（--mlock）
no_mmap       = false   ; true = 不用 mmap（--no-mmap）
cpu_moe       = false   ; true = 专家全放内存（--cpu-moe）
n_cpu_moe     = 0       ; 前 N 层专家放内存（--n-cpu-moe N）；与 cpu_moe 二选一

; Engram（W3-06）：表放哪里；留空 = 不生成 Engram 参数（按普通权重处理）
engram_mode = ssd       ; ssd | ram | vram
engram_path =           ; 空 = 用模型 split 里的内置表；非空 = 外置 --ple 文件
; vram 会额外发 --lazy-mode off（W3-10 真机：lazy 默认 on 时 -ot CUDA0 不生效，表仍在 CPU_Mapped）
```

启动器生成的顺序固定在 `extra_args` **之前**；`extra_args` 里如果已经手写了
`--lazy-mode` / `--load-mode` / `-ot` / `--ple` / MoE 或卸载 flag，同名字段会自动跳过并在日志里提示。

控制台「Engram」卡可以直接选位置、填外置表路径（`POST /api/model/engram`），
保存只写 conf，点「应用并重启」后生效；外置表在保存时就会校验（存在、是 GGUF、有表、不与内置表同时）。

## MTP / 草稿参数（按卡，W7-06）

```ini
[qwen4]
mtp = true
mtp_model = C:\Temp\Qwen4-35B-A3B\mtp-Qwen4-35B-A3B-Q4_K_M.gguf
draft_threads =            ; -td；空 = 跟随 --threads
draft_threads_batch =      ; -tbd；空 = 跟随草稿线程
draft_n_max = 2            ; --spec-draft-n-max；空 = 2（保留旧行为；3 是 llama.cpp 默认）
draft_n_min =              ; --spec-draft-n-min；空 = 不传（默认 0）
```

草稿参数只在 `mtp = true` 时传给启动器；`extra_args` 里手写同名 flag 仍按最后出现者生效，
控制台保存/推荐时会先做冲突确认。

## 三级回退

同一个键可以出现在三个地方，优先级：

```
模型自己的段  >  [gpu] / [sampling]  >  脚本内置默认
```

所以新增模型时，只写和默认不同的部分即可。

## 环境变量

| 变量 | 作用 |
|---|---|
| `LLAMA_CPP_ROOT` | 项目根目录（默认取 `panel/` 的上一级） |
| `LLAMA_PANEL_CONF` | 指定别的配置文件 |
| `LLAMA_PANEL_DATA` | 会话数据目录（**测试隔离用**，指向临时目录即可跑一份独立实例） |

例：起一个不碰真实数据的测试面板

```powershell
$env:LLAMA_PANEL_DATA = "$env:TEMP\llama-test"
python panel\app.py --port 8091
```

## 调参经验

**显存不够时，先压 KV 再降 ngl。**

- KV 量化 `q8_0 → q4_0` 大约省一半 KV 显存，精度损失通常比降 ngl 小
- ngl 每降一层，并行度就少一层，生成速度掉得比省下的显存划算得多
- 上下文翻倍，KV 缓存也跟着翻倍——长上下文的成本常常被低估

**MoE 模型看内存带宽，不是显存。**

把专家留在内存（`--cpu-moe`）往往比硬塞进显存更快：塞不下会溢出，反而更慢。
这类模型真正需要关注的是内存容量与带宽。

**给小显存卡的建议顺序：**

1. 先定 ngl（能全上卡就全上）
2. 再定上下文（够用就行）
3. 最后调 KV 量化（吃紧了才降）

具体数值取决于模型大小、量化、显卡和内存，没有通用答案——用控制台的「对话测速」在你自己的机器上量。
