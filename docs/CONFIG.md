# 配置说明

配置文件：`scripts/llama.conf.ini`（从 `llama.conf.example.ini` 复制而来）。
控制台的改动会写回这里，写之前自动备份到 `panel/backups/`。

## 段一览

| 段 | 作用 |
|---|---|
| `[models]` | `active` 指定当前加载哪个槽位，保活也认它 |
| `[model]` | 各槽位的 gguf 路径；`mmproj` 是视觉投影的默认值 |
| `[server]` | host / port / alias / threads / parallel |
| `[gpu]` | base 模型的参数（ngl、ctx、KV 类型、flash-attn、采样、max_tokens） |
| `[qwen36]` `[deepseek]` | 覆盖段：只写和 `[gpu]` 不同的键 |
| `[vision]` | `enabled` 是否加载 mmproj |
| `[extra]` | 追加到命令行的通用参数（如 `--reasoning-budget 512`） |
| `[sampling]` | 采样参数兜底值（模型段没写时用） |
| `[tools]` | 工具权限：`level` 默认级别、`ceiling` 上限、`workspace` 沙箱根、`max_rounds` |
| `[web]` | 联网：`enabled`、搜索链（`searxng` / `custom_api` / `custom_api_headers` / `engine` / `fallback`）、`max_results` / `scan_pages` / `fetch_pages` / `max_chars`、`timeout` 与按引擎的 `timeout_<引擎>`、`engine_fail_limit` / `engine_cooldown`、渲染（`render` / `render_timeout` / `render_max_kb`）、`site_api` / `jina` / `jina_base` / `search_fallback` / `use_system_proxy`、`block_private` |
| `[chat]` | 对话程序：`summarize`、`sum_threshold`、`sum_keep` |
| `[pool]` | **多模型就靠这个**：常驻集合里每张卡各跑一个 llama-server（各自端口），切模型不用重启；`enabled` / `models` / `max_instances` |
| `[panel]` | 控制台自身：`token`（可选访问口令，留空 = 不启用） |
| `[shell]` | shell 工具白名单：`allow_commands` / `allow_dirs`（默认留空 = 不限制） |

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
```

启动器生成的顺序固定在 `extra_args` **之前**；`extra_args` 里如果已经手写了
`--lazy-mode` / `--load-mode` / `-ot` / `--ple` / MoE 或卸载 flag，同名字段会自动跳过并在日志里提示。

控制台「Engram」卡可以直接选位置、填外置表路径（`POST /api/model/engram`），
保存只写 conf，点「应用并重启」后生效；外置表在保存时就会校验（存在、是 GGUF、有表、不与内置表同时）。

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
