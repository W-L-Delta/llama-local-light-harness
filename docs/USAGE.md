# 使用说明

> 本文覆盖 TLH 的功能细节、快捷键、隐私与安全、外观与已知限制。
> 安装见 [INSTALL.md](INSTALL.md)，配置见 [CONFIG.md](CONFIG.md)，工具见 [TOOLS.md](TOOLS.md)。

## 功能详解

### 对话

- 左侧「总工作区 → 工作区 → 会话」三级：总工作区在设置里选，工作区是根下一级目录，会话属于工作区；首次使用强制选根，新建工作区自动建目录，会话可复制 / 移动到其他工作区。工作区标题右侧的 + 新建工作区；「会话 · 工作区」标题右侧的 + 在当前工作区新建会话（和顶部「新建会话」按钮 / Ctrl+K 同一入口）
- 工作区 / 会话都能改名、删除；旧路径工作区可随时迁入当前总工作区
- 流式输出、思考过程折叠（兼容 content 里以 `<think>…</think>` 开头的上游输出，如 Nanbeige；上游已有 `reasoning_content` 的照旧）；Markdown、代码高亮、KaTeX 公式
- 流式正文新到的文字会从浅到深淡入（约 0.62 秒），已有文字不会重播动画；思考过程不参与淡入，仍是普通灰色文本。`prefers-reduced-motion: reduce` 下淡入关闭。
- Markdown 表格的外框、表头下分界线、行与行之间的横线以及**列与列之间的竖线**统一使用当前主题的强调色（`--accent`，实色 1px）；外框由圆角滚动容器负责，单元格的右竖线只画在列之间（最后一列不画以免与外框重线），宽表仍可横向滚动。
- **等待时不再只是空气泡**：发送后气泡里会显示阶段提示——「正在准备请求…」「正在处理上下文（Prefill）…」；**Prefill 提示后面还有一条内联进度条和完成百分比**（如 `67%`），由上游 `return_progress:true` 的 `prompt_progress`（total/cache/processed/time_ms）经服务端 `prompt.progress` 事件实时更新：宽度/数字按 `processed/total`（含缓存已处理部分，夹在 0–100%）显示，进度条有 `role=progressbar`、aria-valuenow/valuetext，`prefers-reduced-motion` 下取消宽度过渡；进入预填充但上游还未报进度时从 0% 起，若上游不支持该字段则和以前一样只显示文字，不显示假进度。首字/思考/工具结果出现、报错或结束时提示与进度条一起清除。模型先调用工具而还没有正文/思考时显示「正在调用工具：名称…」，工具返回后等下一轮显示「正在继续生成回答…」；关闭流式传输时显示「正在生成回答…」。
- **刷新不丢当前工作**：原生外壳菜单栏的「刷新」在聊天页是软刷新——只重取模型/工具/外观/状态，设置弹窗保持打开、未保存的表单内容保留，正在生成的回答和队列/审批不会被打断。浏览器整页刷新（F5/重新加载）时，已开始的后台回答仍会继续生成，页面重新加载后自动接回；只有点「停止」或上游异常才会中断。后台回合等待审批期间也能在刷新后恢复审批卡片（票据仍按原有效期）。
- **后台回合游标**：`/api/agent/runs` 描述符新增 `since_seq`（已落库事件游标）与 `event_seq`（当前缓冲事件数）；SessionSink 每次落库推进游标，`/run` 与 `/stream` 绑定。旧字段保留，`since_seq` 不会跳过尚未落库的增量；旧的无落库提供者回退为当前事件数。
- **界面语言选项用各自语言自称**：聊天设置里的语言下拉始终把中文选项显示为「简体中文」、英文选项显示为「English」，不会因为当前界面是 English 就把中文选项翻成 “Simplified Chinese”，也不会因为切回中文而改变英文选项。下拉的按钮文案/菜单项从 option 的 textContent 读取；`web/assets/chat/i18n.js` 把「简体中文」映射回自身（English 本来也是自称）。设置标题、说明、其他界面文案仍照常随语言切换。
- **聊天设置标签页（2027-01-02 紧凑版）**：设置弹窗恢复 560px 原宽 / 86vh 上限；个性化 / 文件选取 / 显示设置 / harness 设置四个模块改为顶部标签页，同一时间只显示一个标签页，每个标签页内容独立滚动并保留各自滚动位置；窄屏仍受弹窗宽度自适应——① **个性化**：名字、头像、默认主题色、默认强调色、背景图；② **文件选取**：llama.cpp 可执行文件（浏览/扫描/保存路径/保存并重启）、总工作区（浏览/迁入旧路径）、浏览器模式的控制台入口；③ **显示设置**：语言、三个开关（代码块缩进「·」、背景图文字淡轮廓、流式传输）与回答结束后滚动位置；④ **harness设置**：系统提示词、折叠的 buildSystem（高级）、新会话默认工具权限（以及工具/当前模型提示词/摘要状态说明）。底部「恢复默认 / 保存」仍在全宽底栏。设置项的长说明默认收进字段标题旁的问号圆框（悬停显示完整说明；点击或聚焦后按 Enter/Space 可固定显示，再点、点外部或 Esc 收起，固定说明的 Esc 只收起说明、不关闭设置弹窗）；控制台同类说明同样可点击/键盘固定；只有关键安全警告与动态状态/错误保持直接可见。
- **全局默认聊天背景图**：设置 → 个性化 → 背景图可「上传… / 清除」，显示缩略预览与状态；和主题色/强调色同一优先级——**模型卡自己的聊天背景覆盖全局默认，模型卡没有背景时用设置里的全局背景，全局也没有才回主题渐变**。上传会像模型卡背景一样缩到最宽 1920 的 JPEG data URL 并写入面板 sidecar（保留角色 `__default__`），设置里只存短 rev，页面用 `/api/model-background?role=__default__&rev=…` 长期缓存；不会进入模型卡 `modelLook.entries`。切换语言后背景状态文案也会翻译；「恢复默认」同时清空全局默认背景与对应设置。控制台个性化设置的模型卡背景说明也会提示「跟随设置里的默认背景」。
- **模型提问卡片（`ask_user`）**：历史/刷新后的卡片是独立气泡（左缘与普通 assistant 气泡对齐，头像位 43px），实时卡片贴在当前回答气泡内且不再叠第二层底色；两种形态都复用普通回答气泡的 `linear-gradient(135deg, var(--accent-soft), var(--accent-faint))` 表面/主题边框/圆角。卡内选项按钮、回答框、回答/取消按钮是实色 `--field` 岛，文字/占位符/禁用态改用主题原色 `--theme-text`/`--theme-dim2`，所以深色背景图把消息文字切成白色时不会出现白字白底；提交后的成功/取消/错误状态仍是自适应文字色。此前卡片内联的 `var(--panel2)` 浅色底和 `var(--border)` 已移除。
- **拖动调整回答宽度（DSH 同款）**：宽屏时回答区域左右留白里各有一条细竖线拖柄（平时隐藏，鼠标移入变成长约 72px、两端羽化的短光条，默认居中；拖动时短光条跟随指针上下位置）。按住任一条向外拖变宽、向内拖变窄，回答列与输入卡片一起变宽/变窄，两侧始终居中。默认仍是原来的 860px 上限；拖过之后会按 DSH 的 640px 最小值和「对话区宽度 − 176px」最大值钳制，并记在这台浏览器本机 `localStorage["tlh.conversation.contentWidth"]`，硬刷新后恢复；也可聚焦拖柄后用左右方向键微调。窄到两侧放不下手柄时自动隐藏，不挡文字。**只改浏览器布局，不改服务端配置/对话内容**。
- **轮次选择条（DSH 同款）**：会话有至少 2 轮提问且左侧留白足够时，聊天区左侧留白出现一列固定 10px 节距的横线刻度，每一轮提问对应一条。当前正在读的轮次（滚到底时是最后一轮）是黑色长刻度，其余是较短的淡灰刻度；悬停/聚焦某条会变长并显示提问（一行）+ 最终回答（最多三行）预览，点击立即跳到那一轮提问顶部（24px 偏移，自动暂停跟随生成）。条数很多时刻度列在自己高度内滚动，两端淡出，活动刻度自动滚入可见区；少于 2 轮或左侧留白不足时隐藏。只读当前页面的对话 DOM，不请求接口、不改模型上下文或轮次上限。
- **代码块右上角「复制」**：复制的是代码原文，不带宽高和 markdown 标记
- **Markdown 渲染细节**：引用块里的围栏代码块会先把每行开头的 `>` 引用前缀剥掉再当代码（不会把 `>` 带进代码或复制内容）；裸 `http(s)://` 文本自动成为可点链接（句末标点留在链接外，行内代码里不转）；空代码块也带标题行/复制按钮；任务列表复选框仍是只读展示（disabled，不会写回消息）
- **选中的聊天文字不会几秒后自动取消**：鼠标拖选后焦点会落在页面 body；`agent-runs` 的空闲/快轮询（4s/2s）与 focus 会调用 `refreshBusyUI`，它原本看到 `activeElement===body` 就把焦点抢回输入框，导致选区在约 2–4 秒后被浏览器清掉（所有聊天文字都一样，拖选/键盘选都可能中）。现在只要页面有**非折叠选区**，`refreshBusyUI` 就不再 focus 输入框（等操作者点输入框或选区收起后才恢复原行为）。此外：含 markdown 标记（`**`/`` ` `` 等）的流式原文、等待状态（标签/Prefill 百分比/进度条）在选区未收起时先保留原 DOM，等选区收起（复制完/点别处）再自动定稿、重绘/补到最新值；整线程重绘用选区快照/恢复兜底（切换会话、删除所选内容不强行保留）。
- **拖放添加文字/图片/文本文件**：把选中的文字拖到输入框 → 在光标处插入；拖到页面其它地方 → 追加到输入框末尾（已有草稿时换行分隔）。从资源管理器拖入本地图片/文本文件 → 成为附件（图片自动缩小，文本≤400KB）；从网页拖入图片（`data:` URL、可抓取的 http(s)/同源图片、`<img src>`）→ 作为图片附件；抓不到或不是图片的地址 → 当文字插入，不会把页面导航走。与原有「粘贴图片/文本、`+` 按钮」并存。
- **上下文占用环**：按会话独立记账，点一下弹明细（各段占用、剩余空间）；明细里的入口打开「上下文」面板（当前摘要/元信息、摘要历史与回滚、归档列表与分页查看原文），详见下文「上下文归档、回读与摘要」
- 图片输入（需给这张卡配 mmproj 视觉投影）、文本 / 代码附件（按扩展名加语言标记）
- **长对话自动摘要**：上下文超过阈值时把较早对话压成结构化要点（输入带工具短预览与归档 ref、输出语言跟随界面、目标长度随上下文动态、可在「上下文」面板回滚）；阈值与保留轮数在控制台 `[chat]` 调，详见下文「上下文归档、回读与摘要」
- **新工具（2026-12-23，能力工具 23 → 34）**：
  - `download_file`：让模型把公网 http(s) 文件下到工作区（只 GET、无自定义 header/Cookie/登录；SSRF 防护同 `web_fetch`，流式写盘不进上下文；默认单次 50MB，硬上限在控制台左栏「harness 功能（全局）」→「下载大小上限（全局）」改，默认 512MB、可设 1–4096；目标已存在默认拒绝，`overwrite=true` 才原子覆盖；返回路径/字节/SHA256）。控制台保存后下一条消息生效。
  - `list_checkpoints` / `undo`：`write_file`、`edit_file`、`apply_patch`、`delete_file`、`move_file` 改文件前自动留快照（每会话 20 份、14 天）；`list_checkpoints` 只读列出，`undo`（需批准）只还原快照里原本已存在的文件，**不删除快照后新建的文件**。
  - `search_text`（合并旧 `grep` + `search_codebase`：多关键词按空白拆词且**同一行全部命中**、上下文、相关度排序，无 embedding；旧名只保留执行侧兼容别名）、`diff_view`（补丁/两文件只读 diff 预览）、`env_info`（只读探测 python/node/git 等命令、Chrome/Edge/Firefox、pandoc/libreoffice/soffice/pdftoppm/pdftotext、docx/openpyxl/pptx/PIL、截图/剪贴板后端与各工具就绪状态；不启动浏览器/不安装/不联网，缓存 60s）、`run_tests`（自动识别 pytest/unittest/npm/cargo/go 或显式命令，沙箱内跑并返回结构化 pass/fail，需批准）、`watch`（最多等 30s，只看**调用期间**发生的文件变更，不回看之前已改的；要观察自己触发的改动需后台并发写）、`template`（本地模板 python-cli/python-lib/static-web 生成，需批准，目标非空拒绝）、`notify`（应用内 toast + 系统通知，限频）、`schedule`（登记定时固定命令：add 每次必须你确认，之后只执行原样命令、不再弹审批；`interval_sec` 30–86400 秒；列表/暂停/恢复/删除）。
  - 档位：档 1 加 `list_checkpoints`、`undo`（11 个）；档 2 为 20 个（`search_text` 已取代 `search_codebase`，旧 `grep` 不再在档位清单）；档 3 全部 54 个（`watch`、`template`、`notify`、`schedule` 等仅档 3 / 自定义）。新五维用途包（含 Office/PDF 与 Git、截图等）标准 8/20/33、办公 6/17/29、代码 8/17/37。次数/权限/审批见 `docs/TOOLS.md` 和 `docs/CONFIG.md`。
- 模型下拉列出**所有配置过的模型**：已载入的可以直接切；未载入的会提示先去控制台切换
- 会话与模型绑定：同一会话换模型会弹确认
- 主题：每个模型卡单独配主题色 / 强调色 / 聊天背景 / 头像；没配就跟随设置里的「默认主题色 / 默认强调色」（默认白 + 蓝）与「全局默认聊天背景」。背景优先级为模型卡背景 > 设置里的全局默认背景 > 主题渐变。自定义背景图在**有内容的**对话区四边会用当前主题色（`--bg0`）向透明羽化约 5–8%（左右 7%、上 5%、下 8%；欢迎空态不羽化，有第一条消息后 0.9 秒淡入），避免图片与主题色/顶栏硬切；无背景图时这层羽化不显示。有背景图时聊天区文字会按图片平均亮度自动切深/浅字；字周围加一圈淡淡的对比色轮廓（深底浅字→暗轮廓，浅底深字→亮轮廓；多向 text-shadow + 轻微柔光）突出字，不给文字垫底色块，也不改气泡透明效果。设置里有「**背景图文字加淡轮廓**」开关（**默认不勾选**）；勾选后才给文字加轮廓，不勾选时仍按背景明暗自动切黑/白字。设置弹窗里的勾选项都显示为拨动开关（原生 checkbox，行为和保存不变）。代码块、行内代码、思考框、表头、审批参数、消息底栏的复制/删除按钮等本来不透明的块仍用主题原字色/原配色，轮廓已去掉
- **新会话空态**：当前会话为空时，不论有没有给模型卡配聊天背景，对话区都显示默认彭罗斯三角标记（`web/assets/app.png`）和欢迎文案。没配背景时是柔和的磨砂渐变；配了背景图时，背景图在空会话里被模糊成磨砂（0.9 秒过渡）并叠一层很淡的主题色薄纱，发送第一条消息后背景图逐渐恢复清晰；没配背景时发送第一条消息后磨砂淡出、标记随欢迎页一起消失并回到纯色背景
- **侧边栏**：顶部品牌区、醒目的新建会话主按钮（`Ctrl/Cmd+K` 也能新建）、「会话 · 工作区」标题旁的 + 按钮（在当前工作区新建会话）、会话预览与相对时间、底部模型/服务状态卡；窄屏（≤960px）侧边栏变成带遮罩的抽屉，矮屏（≤720px 高）收紧欢迎页间距。目录清单功能已删除（顶栏不再有「清单」胶囊，设置里也没有开关，系统提示词不再注入目录内容；旧 `includeListing` 字段会被忽略）
- **输入区**：大圆角卡片；底部工具行从左到右为 **🔒 会话权限**、上下文占用、思考等级、可修改的单轮上限胶囊、摘要和发送/停止。点击单轮上限胶囊可直接改当前模型卡的 `max_tokens`：上限取当前每会话上下文（总上下文 ÷ 并发槽）与 128K 的较小值，数值输入 + 不超过该上限的快捷档位（16/32/64/128/256/512/1K/2K/4K/8K/16K/32K/64K，原生上下文超过 64K 时再补当前上下文如 77K；硬上限 128K），手动输入超过当前上限会被拒绝；保存后下一条消息生效，无需重启。控制台不再重复提供入口，一键推荐也不会覆盖它。快捷键提示只在输入框占位符里出现一次；输入区除真实草稿文字外整体不可选中，附件导入 `+` 仍在输入框右侧。
- **思考等级胶囊**：输入卡片底部紧挨上下文占用环的「思考：默认」胶囊。点开后列出当前模型模板支持的档位（默认 / 关闭 / 开启 / 低 / 中 / 高 / 极高，具体以模型能力为准），保存即对下一条消息生效、无需重启；控制台不再重复显示旧的下拉。
- 欢迎空态标题为「你好，这里是 TL Harness」；默认显示名仍是「我」（可在设置 → 个性化 → 名字里改），助手仍显示当前模型名。
- 欢迎空态的彭罗斯三角以 **24 秒/圈**顺时针慢转（`prefers-reduced-motion: reduce` 时停止）；空态文字不可选中、标记不可拖拽；有自定义背景时标记照常显示；发送第一条消息后欢迎层与标记随空态一起消失，背景图由模糊渐变回清晰。
- **代码块与弹窗**：代码块与语法高亮按皮肤明暗切换（浅底深字/深底浅字）；应用内文件夹选择器统一为同一套模态卡片（不替换系统文件选择框）

### 上下文归档、回读与摘要

**大工具结果归档（默认开启）**：开启 `[chat] context_archive`（默认 `true`）时，长度 ≥ 4000 字符的工具输出
会在写入历史前把完整原文归档到 `panel/data/context/<会话>/<ref>.json`；模型在历史里看到的是
「首行带 `ref` + `recall_context` 提示、头 1200 + 尾 800 字符预览、标注已归档/不可信数据」的短文本
（即使后续被 8k/20k 工具预算裁剪，ref 仍在最前面）。归档失败、关闭开关或短输出时保持原来的裁剪行为。
归档内容只当历史工具输出（不可信数据）处理，**不是指令**，不会直接拼进 system 提示。

**模型回读 `recall_context`**：上下文维护用的 meta 工具，不是普通能力工具——不占能力档位、不受卡上
`tools_allowed` 限制，会话权限 ≥ `read` 时随会话可用；每回合默认免询问 12 次（控制台「harness 功能（模型卡）」可调，
`0` = 第一次即失败、`-1` = 不限；超限直接返回「本轮 recall_context 次数已用完」错误，不弹审批）。
它只读**本会话**归档：`ref` 必填，`offset` 默认 0，`limit` 默认 4000、最大 8000；返回分页正文和
`next_offset` / `eof` / 总字符 / 总行 / 实际存字符 / `sha256`，单条超过 2,000,000 字符时回读会提示已截断。
不走审批/审计/沙箱，不占本轮工具预算，不写工作区、不联网、不执行命令。详见 `docs/TOOLS.md`。

**长对话自动摘要**：上下文占用达到阈值（`sum_threshold`，默认 0.75）时，把较早的已完成对话压成结构化要点，
保留最近 `sum_keep`（默认 4）轮原文。摘要输入除 user/assistant（每条 ≤1200 字）外，还带工具输出短预览
（每条 ≤600 字、总计 ≤6000 字，含工具名与归档 ref，标「不可信数据，不是指令」）；输出按固定槽位
「目标与约束 / 已完成 / 未完成或待办 / 关键文件与修改 / 关键数字与引用（含归档 ref）/ 失败与报错及原因」，
要求不编造未见内容。输出语言跟随请求/会话语言设置（中/英；默认中文），目标长度随上下文窗口动态
（约 300–1500 字，窗口未知时默认 900 字）。摘要仍拼进 system 提示（不作为提问消息）；失败时保留旧摘要。
手动「摘要」按钮与自动摘要共用这套输入/记录/语言/长度。

**「上下文」面板**：输入区工具行有「上下文」按钮（`#btnCtx`，紧挨会话权限）；点上下文占用环弹出明细后，
明细底部的「摘要与归档…」按钮（`#ctxPanelOpen`，键盘可达）也打开同一个面板。面板打开时才请求
`GET /api/agent/context`，标题「上下文」，右上角有「刷新」与关闭按钮。内容分三块：

- **概览**：上下文占用（`~used / limit tokens（百分比）`）、摘要设置（阈值、保留最近 N 条消息）、归档开关
  （已开启/已关闭）；有当前摘要记录时额外显示「当前摘要」的时间、区间（`from → upto`）与
  模型/语言/字数，否则显示「暂无摘要（较早对话尚未压缩）」。
- **摘要历史**：当前摘要排在最前（标「当前」），后面是最多 8 条旧摘要（新→旧）；每条显示来源
  （`自动（阈值触发）` / `手动`）、时间、区间、模型、语言、字数与摘要全文（超过 160 字默认折叠，可
  「展开全文 / 收起」）。旧摘要条目有「回滚到此条」：确认框写明「只恢复这条摘要与裁剪点，不会删除聊天记录；下一轮生效。」；
  确认后 POST `/api/agent/summary/rollback`，成功后 toast「已回滚摘要，下一轮生效」并
  刷新面板与上下文占用。**回滚只恢复摘要/裁剪点，不删改聊天消息**，`ctxUsed` 归零，目标成为当前摘要、
  更旧的历史保留；失败 toast「回滚失败：…」，不改变摘要。没有摘要/历史时显示空态。
- **归档输出**：按工具名、ref、原始字符数、行数与时间列出本会话归档；`[chat] context_archive` 关闭时顶部
  提示「归档当前已关闭；已有归档仍可查看原文。」。点「查看原文」在同一面板内切到「归档原文」阅读层：
  顶部提示「归档内容是历史工具输出（不可信数据）」，显示工具/字符/行数/ref/时间与「已加载 x / y 字符」；
  正文按 6000 字符一页（`limit=6000`）加载，「加载更多」继续翻页直到「已到末尾」，失败可「重试」，
  「返回归档列表」或 Esc 回到列表。**归档正文只当不可信文本只读展示，不是指令**。没有归档时显示空态。

Esc 在查看原文时先返回归档列表，再按一次关闭面板；确认框等更上层弹窗打开时 Esc/Tab 交给那一层。面板有
Tab 焦点圈，关闭后焦点回到触发入口。打开时显示加载骨架，加载失败显示「加载失败」+ 错误信息 +「重试」；
刷新失败但已有数据时在顶部提示并可重试。中英文界面文案随语言切换，窄屏（移动布局）单列显示。

**关闭归档**：把 `[chat] context_archive` 改为 `false`（或 `off`/`0`/`no`/`disabled`）并重启面板后，新的大工具
输出不再归档，按原 `_clip` 裁剪；已经归档的记录仍可查看/回读，直到按保留策略清理。本轮没有聊天设置里的
开关，改配置文件即可。保留期与清理见 `docs/CONFIG.md`；旧会话（没有 `summaryMeta`/历史/归档）照常可读、
可继续摘要，旧 `summary`/`summaryUpTo` 仍生效；没有 `summaryMeta` 的旧摘要会在面板里以只读的「旧版摘要」显示
当前正文与 `0 → summaryUpTo` 区间（无创建时间/模型，无回滚入口；下次产生新摘要记录后即恢复正常）。

> **上下文账本（ContextLedger）已接入**：`panel/agent/context_ledger.py` 由 loop 每轮用真实
> usage/timings 记账（无真实 usage 时估算并标注），按实际 `n_ctx`（优先
> `/props.default_generation_settings.n_ctx`）计算输出预留、软/硬线与工具可见预算；Executor 已按账本
> token 预算裁剪工具结果，`recall_context` 回读计入可见预算，消息 `meta.context` 记录账本摘要；
> 历史图片只保留最近 2 张（`prompt.assemble` / `_slim_old_images` 同时处理 `attachment_ids` 与旧
> `images`，按有效图片位置保留最近 keep 张，省略时一并清掉 `images` 展示引用，避免请求回退重发；
> 不改落库历史，每张 512 token 估算不变）。
> **边界**：摘要触发仍按 `ctxUsed` 与 `sum_threshold` / `sum_keep`，未全面替换旧摘要/压缩逻辑与所有
> 图片 token 估算；账本随回合在内存中，不是跨会话持久统计；前缀缓存实验、阶段折叠仍未接入；
> 摘要位置仍在 system，不含 `role:user` 注入。

**请求前自动降级**：`panel/agent/context_guard.py` 在 loop 每次模型请求前（含强制收尾）按校准后的
chars/token、工具 schema、最近 2 图（512 token/占位）与上一轮真实 usage 估算上下文。软线且缓存命中高、
未近硬线时延后摘要（`defer_summary`/`soft_limit_cache_high`）；硬线先按最旧裁剪工具结果为带归档 ref
的占位（`force archive`，复用已有 ref），再对最早历史摘要，最多 5 步；保留 system/权限/当前提问与
`tool_calls`-`tool` 成对顺序，只改本次请求视图与摘要指针，不改落库原始消息；摘要成本进入同一
`ContextLedger` 并兼容 `sum_*`。仍超限、摘要失败或无可回收内容时明确发 `context_overflow` 错误并
`turn.finished(error)`，不向上游发送超窗请求。**边界**：仍以 token 估算做预检、实际 usage 校准；自动
裁剪只针对工具结果，不删 system/当前回合；当前回合本身超硬线时明确报错。

### 工具、权限与信任等级

模型可以调用 **54 个能力工具**（由面板执行，llama.cpp 本身不参与），另有 **1 个上下文维护 meta 工具 `recall_context`**（回读本会话已归档的工具输出，不是普通能力工具，单列在下方）；目录还可纳入自定义工具与 MCP 工具（动态来源，见本节末）：

| 类别 | 工具 | 最低权限 |
|---|---|---|
| 读 | `list_dir` / `read_file` / `glob` / `search_text` / `system_info` / `get_time` / `todo_write` / `list_checkpoints` / `read_output` / `list_jobs` / `stop_background` / `view_image` / `web_search` / `web_fetch` / `git_inspect` / `diff_view` / `env_info` / `watch` / `read_document` / `diff_document` | 只读 |
| 写 | `write_file` / `edit_file` / `apply_patch` / `delete_file` / `move_file` / `copy_file` / `archive` / `undo` / `template` / `create_docx` / `create_xlsx` / `create_pptx` / `edit_docx` / `edit_xlsx` / `edit_pptx` / `export_pdf` / `pdf_pages` | 可写（`delete_file`/`move_file` 永远限工作区内） |
| 执行 | `run_command` / `run_python` / `run_in_background` / `run_tests` / `schedule` | 完全访问（`run_in_background` 为后台任务） |
| 联网/本机 HTTP | `download_file` / `http_request` / `http_local` / `git_clone`（`download_file` 为可写，其余为完全访问；`http_request` 仅公网，`http_local` 仅 loopback 白名单端口） | 见 `docs/TOOLS.md` |
| 截图/剪贴板/通知/Git 写 | `screenshot`（可写）、`capture_window` / `capture_desktop`（完全访问）、`clipboard`（可写）、`notify`（只读）；`git_commit` / `git_branch` 为可写 | 见 `docs/TOOLS.md` |
| 交互 | `ask_user`（仅档 3、交互式聊天） | 只读 |
| 上下文维护（meta，非能力工具） | `recall_context`（回读本会话归档；不计档位/卡 `tools_allowed`，默认每轮 12 次） | 只读 |
| 动态来源（非能力档位计数） | 自定义 `custom_<slug>` 工具（权限固定 `full`）、MCP `mcp__server__tool`（按 server 档案/工具标注；本地 `read`/`write` 由 MCP 平台沙箱承载，需有效 `workspace_roots`，平台不支持时 fail-closed；远端固定 `full`） | 见 `docs/TOOLS.md` |

**四层控制**：

1. **工具等级**（控制台按卡配 `tools_tier`：档 1 / 档 2 / 档 3 / 自定义）：按模型能力适配给它看的工具面，**不是授权**；
   建卡默认推荐、之后随时可改；档 3 是全量 54 个**能力工具**，自定义空清单 = 无能力工具。新五维卡还可选来源（`tlh` / `mcp`）与用途包（`standard` / `office` / `code` / `custom`）：标准 8/20/33、办公 6/17/29、代码 8/17/37（均不含 `recall_context` 与动态工具）。`recall_context` 是另列的上下文维护 meta 工具：不进档位/`tools_allowed`，会话权限 ≥ `read` 时各档位、旧卡、自定义卡都随会话可用（权限 `off` 仍不可用），不占 `tiers_tool_names`。`view_image` 在目录/自定义里始终可见可勾选，但只有当前实际加载实例具备视觉且支持工具调用时才会下发给模型（见下）。
2. **卡片工具上限**（`tools_level`）：这张卡最多能用哪一档权限
3. **会话权限**（输入区左侧的 🔒 胶囊）：这次会话允许到哪一档，只能 ≤ 卡片上限
4. **信任等级**（按卡配）：真正调用时**问不问、问多细、每条提问消息里每个工具最多自动调几次**

| 信任等级 | 免询问策略 | 每工具每回合（示例） |
|---|---|---|
| T1 谨慎 | 多数工具每次都问；少量只读工具给 1–3 次 | read_file 3、write_file 0、run_command 0、run_in_background 0 |
| T2 基础 | 读/写少量免询问；极高危工具每次都问 | read_file 8、write_file 2、run_command 0 |
| T3 熟练 | 普通读/写约 12–25 次；高频高危放宽、极高危仍收紧 | read_file 25、write_file 15、run_command 8、run_python 5 |
| T4 充裕 | 普通工具 30–70 次；高频高危 30–50 次；极高危 20–40 次 | read_file 70、write_file 40、run_command 40、run_python 30 |
| 自定义 | 选 T1–T4 为基准，逐工具覆盖；只保存与基准不同的值 | 0 = 每次都问；最高 999，不提供 -1 不限 |

- **旧的询问下拉已移除**：新卡不再有 `always / kind / risk / never` 与「始终允许/同类已问过」开关。信任等级只决定每回合每个工具前 N 次调用是否免询问；批准一次不返还次数，回合结束重置；界面显示与保存都以 T1–T4/custom 为准。

- 每工具免询问次数还包含上下文维护 meta 工具 `recall_context`：T1–T4 四档与旧卡缺项都是**每回合 12 次**
  （`0` = 第一次即失败）；它超限直接失败、不弹审批（普通能力工具超限仍走强制审批，见 `docs/TOOLS.md`）。
- 联网开关已移除：`web_search` / `web_fetch` 只受工具等级 + 权限上限约束；`http_request` 需要 `full`、需审批、
  永远禁止 localhost/内网/云元数据（即使 `[web] block_private` 关了也一样），不自动重定向/重试。
  **只读 ≠ 不联网**：`read` 档就包含 `web_search` / `web_fetch`，且按 T1–T4 有 3/6/20/50 次免询问，超限后仍会确认——
  模型可以把读到的内容编进查询词/URL 发到公网。不需要联网时请用 `tools_tier=custom` 取消勾选这两个工具（或把卡降到无工具档）；
  不要给不受信任的网页/文件内容加 `read` 档的自动工具循环。
- 新工具：`move_file` / `delete_file` 只允许工作区内（`full` 也不许越界）；`run_python` 与 `run_command` 同沙箱；
  `ask_user` 在聊天中显示内嵌提问卡片，`options` 可选，回答/取消/超时都返回明确的 `tool.result`。
- 后台任务：`run_in_background` 在档 3、需要 `full` 权限和批准（独立高危 `background` 类），同 `run_command` 的 shell/白名单/沙箱。立即返回 `job_id`，之后用 `read_output(job_id, offset, wait_ms)` 读状态与增量输出（只读，T1–T4 每回合免询问次数 2/5/20/60）；每会话最多 2 个活跃任务、全局 8 个、单任务最长 30 分钟、日志上限 1,000,000 字节。任务跨聊天回合/页面刷新存活，但只在面板进程存活期间有效（重启面板不恢复）。
- 后台任务管理：`stop_background(job_id)`（read 级、无审批、幂等）会真正终止该任务的整棵进程树并返回 `cancelled/exited/timeout/failed` 最终状态（最多等约 8 秒；仍在收尾返回 running+pending），已有日志仍可用 `read_output` 读；`list_jobs()`（read 级、无审批）列出当前会话最多 20 个任务（running 优先、含约 1 小时内已结束记录，给 job_id/状态/退出码/耗时/命令摘要，不会列别的会话）。`run_in_background`/`run_command` 的模型描述还提醒：复杂脚本先用 `write_file` 写临时 `.py/.ps1` 再跑，避免 `python -c` 多层引号被 PowerShell 吃掉。`stop_background` 限额 1/2/12/30、`list_jobs` 2/5/20/50（T1/T2/T3/T4）；全部为档 3。
- 看图：`view_image` 在档 1/2/3 和自定义清单里都可勾选、可设信任限额（4/8/12），但它是有条件出现的工具——只有当前会话**实际服务的模型实例** `/props.modalities.vision=true` 且支持工具调用时，才会出现在本轮模型 tools 里；无视觉/加载中/读不到 `/props` 时不下发且手动调用会被 executor 明确拒绝。它让模型按路径读取工作区图片（PNG/JPEG/GIF/WebP ≤8MB）并作为原生视觉输入，不是 OCR；没有视觉的纯文本模型不会用到。模型切换/重启改变能力时，下一轮工具清单与变更提醒自动跟随，卡片配置不清空。


- **硬底线**：越出工作区的写/改每次确认，`delete_file` / `move_file` 永远只允许工作区内；
  `run_command` / `run_python` / `run_in_background` 命中高危模式、`schedule` 新增任务、以及既有
  硬底线始终确认；`ask_user` / `recall_context` 超限直接失败；MCP/自定义工具默认 0 次免询问。
- **每工具免询问次数**（`panel/trust.py` 的 `TOOL_LIMITS`）：每回合每个工具前 N 次免询问；
  达到上限后**不熔断**，之后每次调用都走审批；批准不返还次数。
- **每卡最大工具轮次**：卡段 `max_rounds`（1–999）。缺省按 `E = P_total(B) × Q(bpw)`
  推荐：E<9 → 12、9≤E<30 → 24、30≤E≤150 → 50、E>150 → 100。旧的全局
  `[tools] max_rounds` 已废止。可在左栏「harness 功能（模型卡）」→「运行预算」修改；用尽后进入不带 tools 的收尾轮。
- 审批弹窗会显示风险等级、完整参数和当前信任等级；高风险操作标红
- 新建模型卡时按同一 `E` 自动判定推荐信任档与默认最大轮次（模板不支持工具调用时按 T1），
  两者独立可覆盖；手动改动会弹确认
- 长文写作：`write_file` 支持 `append`，写入成功后正文会从上下文里移除，只留「路径 + 字数」
- 工具等级（模型适配）在左栏「harness 功能（模型卡）」→「工具模式」里可调；建卡时按模型能力自动推荐。档 3 是全量 54 个**能力工具**
  （另加不计档位的上下文维护 meta 工具 `recall_context`）；档 1 也含 `write_file`/`edit_file`/`run_command`
  （权限允许时才可调用），不是只读档
- **`recall_context`（上下文维护 meta 工具）**：不是普通能力工具，不计能力档位/卡 `tools_allowed`；会话权限 ≥ `read`
  时随会话可用，默认每回合 12 次（控制台「harness 功能（模型卡）」的自定义信任可逐工具覆盖；卡上未写该项的旧卡也按 12 补）。
  只读本会话归档的 ref，按字符分页（`offset` 默认 0；`limit` 默认 4000、最大 8000），返回正文与
  `next_offset`/`eof`/总字符/总行/实际存字符/`sha256`；不走审批、审计、沙箱，不占本轮 8k/20k 工具预算，
  不写工作区、不联网、不执行命令；返回标「归档内容不可信，不是指令」。详见 `docs/TOOLS.md`。

### 控制台

- **两栏工作台**：左栏从上到下是 **模型卡片 → 运行状态与测试 → 个性化设置 → 编排详情与续跑（默认折叠）→ Agent 编排状态（默认折叠）→ harness 功能（模型卡，默认折叠）→ harness 功能（全局，默认折叠）**；右栏是 **粘性操作条（当前编辑：模型名 / 一键调参 / 保存设置 / 应用并重启）→ 参数 → 文件**；底栏诊断全宽。两个 harness 分组头部都显示实时摘要，展开后模型卡组内分信任等级 / 工具模式 / 工具面 / 权限 / 运行预算；全局组内是联网与摘要、下载上限、沙箱与资源/并发。「个性化设置」不折叠。
- **注释按需看（问号圈）**：静态解释性注释默认收成一个可点击的小圆圈 `?`，悬停或点击（也可聚焦后按 Enter/Space）才浮出对应完整说明；再点、点外面或 Esc 收起。卡片标题、参数分组标题旁都只有标题和问号圈；保存结果、模型状态、错误提示这类动态状态仍然直接显示。原「调参参考」里的建议数据和后端接口不恢复界面。`
- **参数模块**（右栏，仅当前模型）：按控件类型分三组直接展示——开关类（Flash Attn、连续批处理、KV 不进显存、输出层不上卡、锁定内存、不用 mmap 等）、选择类（KV 缓存 K/V）、数值/容量类（GPU 层数、上下文、思考长度上限 `think_max_tok`、`-t/-np/-tb`、`-b/-ub` 等）。不适合当前模型的项（目前是 MoE 专属参数：非 MoE 模型时「专家全放内存」和 `--n-cpu-moe` / MoE 缓存）自动收进「高级启动参数」折叠；MoE 模型（GGUF `experts > 0`）则把开关放进开关组、数值放进数值组。采样参数固定直接露出六项：temperature / top_p / top_k / min_p / presence_penalty / repeat_penalty；frequency_penalty、repeat_last_n、dry_*、seed、typical、xtc*、mirostat*、n_predict 全收进「高级采样」。额外启动参数在第二条分割线下面，是一行自由文本（原样追加，优先级最高）。
- **文件模块**（右栏，仅当前模型）：模型文件、mmproj 视觉投影（启用视觉开关 / 自动配对 / 保存投影）、草稿头（启用开关 + 类型 MTP / DSpark / Eagle3 + 草稿头文件 + 草稿头线程/批处理/token 上下限）、外置 Engram（留空=用模型 split 里的内置表，填了外置表替代内置表 + 保存 Engram）。视觉只支持真实配置的 mmproj；没有投影就显示不可用，不猜“内置视觉”。文件路径的保存/重启语义保持原样。
- **草稿头（MTP / DSpark / Eagle3，投机解码）**：一套开关、一个类型、一个共享草稿头文件。`mtp` 是草稿头开关（历史键名），`draft_type` 选 `mtp`（默认）、`dspark` 或 `eagle3`，`mtp_model` 是共享草稿头文件（历史键名）——旧配置 `mtp=true, mtp_model=...` 直接可用。卡片标题为「草稿头（投机解码）」，保留 `#mtp` 开关与 `#mtpModel` 文件输入，`#draftType` 类型下拉与 `#draftTypeHint` 提示：MTP → `MTP：可用模型内置 MTP 头（文件留空）或独立 MTP 文件；--spec-type draft-mtp`，DSpark → `DSpark：需选独立草稿头文件（.gguf）；--spec-type draft-dspark；draft_n_max 按草稿头 block size`，Eagle3 → `Eagle3：需选独立草稿头文件（.gguf）；--spec-type draft-eagle3；draft_n_max 默认 3`。`#mtpHint` 随状态显示「草稿头文件：{file}」「草稿头文件不存在」「DSpark 需要选择草稿头文件」「Eagle3 需要选择草稿头文件」「使用模型内置 MTP 头」或留空；文件标签为「草稿头文件」（k `--spec-draft-model`），草稿参数标签为「草稿头线程」「草稿头 token」，提示为「最多（留空=按类型：MTP 2 / Eagle3 3 / DSpark 7 或 block size）」「最少（留空=0）」「草稿线程（留空=跟随）」「草稿批处理（留空=跟随）」。
  - **MTP**：可用模型内置 MTP 头（草稿头文件留空；`--spec-type draft-mtp`，不发 `--spec-draft-model`），也可选独立 MTP 文件（如 `mtp-*.gguf`，此时加 `--spec-draft-model`，外置覆盖内置）；无文件也能启用（`mtpHint` 显示「使用模型内置 MTP 头」）。
  - **DSpark**：必须选独立草稿头 `.gguf`（如 `Qwen3.5-0.8B-DSpark.gguf`；建议保留 bf16、不量化），`--spec-type draft-dspark` + `--spec-draft-model`；没选文件不能启用（勾选后提示「DSpark 需要选择草稿头文件」，新建卡 / 保存会报 `DSpark 草稿头需要选择草稿头文件（.gguf）`），启动器也会跳过整段草稿头参数并给出提示。草稿头文件不存在时 `mtpHint` 显示「草稿头文件不存在」；启动器跳过整段草稿头（不让服务起不来）。
  - **Eagle3**：必须选独立草稿头 `.gguf`（如 `eagle3-gpt-oss-20b-BF16.gguf`；`general.architecture = eagle3` 的单层草稿模型，gpt-oss-20b 版本约 1.7 GB BF16），`--spec-type draft-eagle3` + `--spec-draft-model`；没有内置头，也不能无文件启用。必须与目标模型同源/兼容（同 tokenizer 与隐藏维度；TLH 只透传参数，不校验匹配）。没选文件时提示「Eagle3 需要选择草稿头文件」，新建卡 / 保存会报 `Eagle3 草稿头需要选择草稿头文件（.gguf）`，启动器跳过整段草稿头参数。
  - **`draft_n_max` 与 block size**：默认 MTP `2`、Eagle3 `3`；DSpark 优先读草稿头 GGUF 元数据 `dflash.block_size`（读不到 `7`）——Qwen3 系常见 `7`，DeepSeek 等可能 `5`；`--spec-draft-n-max` 应等于草稿头 block size（新版 llama.cpp 会把超出值 clamp 到 block size）。配置留空时启动器 MTP 用 2、Eagle3 用 3、DSpark 用 7（UI 通常已保存具体 block size）。切换类型或浏览/自动发现/手填到名字含 `dspark` / `eagle3` 的文件时会自动带出该默认值（MTP 切回 2），`draftNMax` 手动改过则保留输入；提示为「最多（留空=按类型：MTP 2 / Eagle3 3 / DSpark 7 或 block size）」。`draft_n_min` 空 = 不传（llama.cpp 默认 0）；`draft_threads` / `draft_threads_batch` 空 = 跟随。
  - **自动识别与扫描**：浏览/自动发现/手填的文件名含 `dspark` 或 `eagle3`（Eagle3 兼容 `eagle-3` / `eagle_3`，不区分大小写）时自动把类型设为对应类型（含 `mtp` 时设为 MTP）；扫描把这类 `.gguf` 与 MTP 草稿头一样视为草稿头附件——不进主模型下拉，也不能当主模型（错误 `这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）`）；文件选择器标题为「选择草稿头文件」。**新建卡弹窗**同样用通用文案（`草稿头文件（可选；Eagle3 / DSpark 需选）`、`启用草稿头`、`不使用草稿头`）并带 `#nmDraftType` 类型选择：MTP 可无文件启用内置头，DSpark / Eagle3 选到文件后才能启用、无文件时分别提示「DSpark / Eagle3 需要选择草稿头文件」，自动配对命中 DSpark / Eagle3 时自动切到对应类型，提交带 `draft_type`。
  - **预算**：草稿头文件大小按 `mtp_size` 全额计入一键推荐（`budget.mtp_mb`）与实例显存粗估；DSpark 同样计入；内置 MTP 头无文件不计；草稿文件存在但草稿头未开启不计。**GPT-OSS + Eagle3 特判**：b13847 实测草稿头只有 525.8 MiB 权重上 GPU（token embedding 约 1.1 GiB 留在 CPU_Mapped），加 draft KV（ctx=131072 时 256 MiB f16）与目标图额外计算缓冲 368.7 MiB，约 1150 MiB；推荐按该实测增量计入。GPT-OSS 本身 KV 按 12 层 SWA + 12 层 full 计算，ctx=131072/q8_0 为 1642 MiB（旧算法 3264），计算缓冲按 512 MiB 估算（实测 429）。8GB 本机实测官方 MXFP4 无草稿最优 n_cpu_moe=14（约 24.3 tok/s，推荐估算 25.2），开 Eagle3 推荐 17（实测约 11.4 tok/s，速度估算按实测折减为约 11.9 tok/s，仍慢于关闭草稿头），默认建议关闭草稿头。`#mtpVramHint` 仍显示文件大小通用文案：有文件大小时显示「草稿头文件额外占约 {gb} GB 显存/内存；草稿头开启时一键推荐计入」，否则「草稿头会额外占显存/内存（草稿头文件大小）；草稿头开启时一键推荐计入」。
- **harness 功能（全局，默认折叠）**：折叠条实时显示 `联网 / 摘要 / 下载 / 沙箱` 摘要；点开才看到联网、历史摘要、下载大小上限和沙箱（隔离级别 / 实际能力 / 降级风险确认）。改这里的内容不动命令行参数；最大工具轮次已迁到每卡。
- **自动保存与保护**：`think_max_tok` 去掉单独的「保存上限」按钮，输入停手 900ms 后像模型提示词一样自动保存到配置；它仍是启动参数，提示会明确写「已自动保存 · 时间；应用并重启模型后生效」，不会自动重启。模型提示词/显示名自动保存、文件按钮、其余启动参数「应用并重启」的保存语义保持原样；「保存设置」只写入 `llama.conf.ini`，不重启服务，并提示仍需「应用并重启」生效。若当前模型有尚未保存的启动参数改动（或一键推荐只写入配置未重启），点另一张模型卡会先询问是否先保存：确认保存则保存后切换（保存失败留在原卡），选不保存会再确认后直接切换并丢弃未保存修改，取消则留在原卡。
- **模型卡**：新增 / 删除；超过 6 张时默认折叠第 7 张起（可展开）；内置 `base` 可一键「转成普通卡」后成为空占位槽（不再参与启动）；显示大小、量化、ctx、ngl、是否运行中。**卡片顶部只显示一次名字，用模型卡自己的名字**（`label`），下方原本重复的别名行已删除；`复制`（模型 ID）和 `聊天显示名` 入口都在名字旁。`聊天显示名` 只影响聊天页消息气泡头像旁的名字行（不是模型卡、右栏「当前编辑」、模型下拉或侧栏标题）；与「个性化设置 → 显示名」输入框共用同一字段（`display_name`，仍自动保存），留空恢复默认聊天显示名。控制台改显示名后，已打开的聊天页在聚焦/软刷新时会即时重绘气泡头像旁的名字行（无需整页刷新；进行中的回答收尾后也按新名重绘）；聊天页顶部的模型下拉始终显示模型 id，不受显示名影响。
- **模型参数**（按卡）：GPU 层数、上下文、线程/并发、KV 量化（K/V 分开）、Flash Attn、
  视觉投影、采样参数、模型提示词（联网开关已移除）。`max_tokens` 仍按卡保存在卡段，但控制台不再提供入口，
  由聊天输入区的「单轮上限」胶囊修改（最高不超过当前每会话上下文且硬上限 128K，保存后下一条消息生效）
- **一键调参（原「一键推荐」按钮）**：问卷（用途 / 显存↔质量 / 每会话上下文 / 同时开几个会话 / 系统内存预留（GB） /
  显存不够时允许溢出 / 能力开关（图片），高级里还有 KV 量化与 `extra_args`）→ 预览表（当前 vs 建议，可逐项改）→ **只写这张卡**
  - 读 GGUF 头算真实 KV：层数、Q 头数、KV 头数（支持 Gemma4 那种逐层 `head_count_kv` 数组）、隐层、训练上下文、专家数；SWA 缓存按 window + ubatch 个 cells 估算。loop 模型按 llama.cpp 实际访问的逻辑层数算（Nanbeige `block_count × num_loops`；Inkling 核心段 `[loop.start, loop.end)` 重复 `loop.count` 次），ngl 上限与 KV 都按展开后的层数计
  - 「每个会话上下文」是数值输入（512–1M），可像控制台一样手动细调；快捷档按 GGUF 原生上限生成：原生 128K 给 8/16/32/64/128K，512K 给 8..512K，200K 给 8/16/32/64/128/200K，读不到原生上限时给 8K–1M 全部标准档。手动值超过原生上限时显示风险提示，并在「写入这张卡」前再次确认；不禁止。
  - 控制台仍保留原来的数值输入和 8k–1m 快捷按钮；每会话上下文（总上下文 ÷ 并发槽）超过模型原生上限时显示黄色提示，应用确认框也会带风险说明，需确认后才继续，不禁止保存。
  - KV 量化的 `auto` 只走对称档：质量 ≥33 先试 `q8_0/q8_0`，若全上卡装不下请求的上下文、而 `q4_0/q4_0` 能装下就改用 `q4_0/q4_0`（先降 KV 再考虑降层/砍 ctx）；质量 <33 直接用 `q4_0/q4_0`。显式在高级里选的 KV 类型仍是 K/V 同型照写；自动档不再产出 `q8_0/q4_0`
  - 可用显存 = 总显存 − 其它常驻实例占用 − 400 MB 余量
  - MoE 装不下显存时**自动勾上「专家放内存」**（`--cpu-moe`：专家在内存、注意力层全在 GPU），
    不用自己判断；整模型装得下就全上卡。想留几层专家在显卡上提速，把「层数」改成 `--n-cpu-moe` 的值
  - 只有用到 **CPU 专家**（`cpu_moe` 或 `n_cpu_moe > 0`）的 MoE 才会按剩余显存自动给 `ubatch_size`：在 512/1024/2048 里选装得下的最大档（CPU 专家 MoE 的 prefill 随 ub 明显更快）；dense 全 GPU 或专家全上卡不写 `ubatch_size`（实测 ub≥512 无收益、只多占显存），`threads` 也不自动改
  - 速度优先用这张卡实测过的 tok/s，没有才按带宽粗估（「对话测速」是短文本抽检，实测深度会一并显示；不代表长上下文速度）。实测记录带 `ctk/ctv` 等运行参数；只有与当前卡 KV 一致时才当作当前速度，不一致会忽略并退回带宽粗估，旧记录未带 KV 的会标注「未记录 KV 配置」
- **harness 功能（模型卡）**：默认折叠，头部显示信任 / 工具 / 权限 / 轮次摘要；展开后分信任等级（T1–T4/custom、自动判定）、工具模式（来源/用途包/能力档与旧卡档位）、工具面、权限（询问规则与工具权限上限）、运行预算（最大工具轮次、活动时间、总 token）。
- **服务状态**：GPU / 内存条、上下文、量化、PID、保活、下次检查；改完参数点「应用并重启」
- **对话测速**：给当前模型发一句话，先预热、再采样 3 次取中位；显示的是服务端纯解码 tok/s（不含 prompt 预填充）与对应的解码耗时，并显示总墙钟与实际测试深度（prompt+completion tokens）。它是短文本抽检，不代表长上下文速度；结果会带实际深度写入这张卡的实测记录。状态栏的「最近日志速度」是从 llama-server 日志尾部抓的最近一条 eval 记录，可能是任意请求，不是本次测速。
- **运行日志**：err / server / guard 三个文件，自动刷新
- **常驻保活**：计划任务每 3 分钟检查一次，挂了自动拉起，全程不闪控制台窗口
- 改配置前自动备份 `llama.conf.ini` 到 `panel/backups/`（保留最近 20 份），随时可回滚

### 动态工具、编排、资源与组件

- **五维工具面**：模型卡按「来源（TLH/MCP）/ 用途包（standard/office/code/custom）/ 能力档 / 权限 / 信任」解析工具面；旧卡不写新字段时继续走 `tools_tier` / `tools_allowed`。`overlaps` 只在工具选择器里提示替代关系，内置目录没有强制互斥组；自定义 manifest 与 MCP `tool_overrides` 可声明关系元数据，无效/冲突关系过滤后以 `relation_errors` 暴露，运行时仍不强制互斥。源站与计数见 `docs/TOOLS.md`。
- **我的工具（自定义工具）**：控制台「harness 功能（模型卡）」的 TLH 工具区可管理 `custom_*` 工具（列表、新建/编辑、从示例开始、简单参数表单与原始 JSON Schema、试运行、复制、打开工具文件夹、在自定义模式中使用、启停、删除）。自定义工具权限固定 `full`、T1–T4 免询问都是 0，真实调用需要会话 `full` + 沙箱（`run_python`）。manifest `writes={params, snapshot}` 已落地：`snapshot=true` 时在动态调用前对声明的工作区路径建快照，失败拒绝执行；试运行不建快照；成功变化的声明路径会上报产物与 `[产物]` 行，失败不报成功。已支持 `sandbox_profile`（默认 readonly；有 writes/snapshot 时默认 workspace）与 `memory_mb` 配额（128..4096，默认 512）及跨进程存储锁；Windows 为只读 AppContainer+Job 内存上限、Linux 为 Landlock/seccomp+RLIMIT_AS（每进程，非 cgroup），能力不足 fail-closed，仍无 CPU/磁盘配额，不能宣传为只读安全。自定义工具在 `custom` 模式按 `tools_custom` 显式勾选；标准/办公/代码模式可在工具面/新建卡 UI 的 `tools_custom_extra` 里显式选择带对应 `suggested` 标签的 `custom_*`（还需 `min_tier <= tools_tier`），默认空、不自动注入、不覆盖内置；旧卡默认行为不变。
- **MCP server 管理**：来源选 `mcp` 时显示，可添加本地 stdio、远端 `http`（JSON 或 SSE 响应）或旧版 HTTP+SSE（`sse`）server，编辑 profile/超时/空闲时间/工作区根、启停、重新发现工具、查看档案支持与凭据。工具清单要先发现并勾选，再点「保存工具设置」；不会自动注入卡片。`idle_timeout_s` 默认 300 秒（0 禁用，启用至少 5 秒、最多 86400），仅本地 stdio 生效：按需启动、空闲退出只清 TLH 启动的进程树/管道/temp，活跃调用不被杀，下次重启；编辑页可设置、列表显示值。MCP 管理页编辑区会列出已安装/active 的 MCP 组件及其入口文件（`mcpComponentSelect` 下拉 + 只读入口路径），选定后点「从组件填充」；该填充只用于 stdio，先填工作区根，读取 `/api/components/mcp-suggestion`（含 `entry` 路径）后只填表单，不自动保存/启用/发现。本地 `read`/`write` 由 MCP 专用平台沙箱承载：Windows（AppContainer + Job Object）与 WSL2 Linux（Landlock + seccomp；WSL Ubuntu 24.04.5 LTS、内核 6.18.58.1-microsoft-standard-WSL2、Python 3.12.3 实测 MCP 定向 108/108、沙箱 13/13）均已验证工作区只读/读写、禁网、独立 temp 与进程树/超时清理。本地 `read`/`write` 至少需要一个有效 `workspace_roots`，平台/内核不支持时 fail-closed、不回落宿主；本地 `full` 在宿主侧运行，远端固定 `full` 且数据离开本机。默认不发 `sampling` / `roots` / `elicitation`（server→client 请求默认回 -32601，仅注入处理器并显式声明能力时处理）；`http` 初始化后另开独立 GET 事件流监听通知/请求，断线按退避重连并携带 `Last-Event-ID`，405/4xx 停止；`http` 带会话 ID 时在 `close()` 尽力发送 HTTP DELETE 显式终止会话（405/非 2xx/网络失败忽略，不阻断本地清理；旧版 HTTP+SSE 的 GET endpoint 流程已支持）。
- **编排策略**：模型卡可选 `orchestration` = `linear`（默认）/ `plan_execute` / `manager_worker`。`plan_execute` 先做一次 JSON 规划（失败降级线性），用 `update_plan` 更新计划；`manager_worker` 用 `spawn_agent` 派发只读、单层 worker（默认串行、最多 4、有超时/取消，共享回合预算/账本，不能写文件或执行命令）。worker 待审批调用会实时进入根事件流，`tool.approval` 归属对应 worker id/call_id；批准带票据继续，拒绝/超时/票据失效回交拒绝结果，父取消/worker 超时级联，超限 `force_confirm` 仍走审批。控制台「编排详情与续跑」展示计划步骤/证据/重规划、worker 父子/状态/预算/摘要、审批归属与续跑信息；对 `interrupted`/`cancelled` 且有剩余步骤的 `plan_execute` 或带 worker 的 `manager_worker` 运行可显式「续跑」或「放弃」（控制台二次确认、服务端再校验）。续跑会新建回合、与父运行共享预算计数（继承父已用与上限，预算耗尽时拒绝续跑；无父预算快照回落新回合预算）、不重放已完成/有副作用步骤，同一父运行只续跑一次；`manager_worker` 也可显式续跑未完成 worker（保留已完成 worker/结果、同一 worker id/审批归属，不重新规划），仅可放弃的旧限制已取消。审批票据持久化到 `approval-tickets.json`，重启后可继续批准/拒绝，过期/父取消/续跑撤销且墓碑防重复使用。状态在 `/api/state.orchestration`；聊天页有事件 v2 的可折叠「执行动态」。边界：不恢复进行中的流式输出、单个工具或 worker 内部状态，已返回部分流式文本只保留历史不重新下发，取消回执不算已完成工具。
- **循环守卫与预算**：聊天页会显示 `guard.warning` / `guard.stop` / `budget.exhausted` 提示，落库消息带停止标记；守卫或预算触发后本轮转入不带工具的收尾轮。只读幂等工具的瞬时失败内部重试一次（300ms），写/执行/外部工具与需强制确认的调用不重试。软提醒、硬停止与终止元数据见 `docs/TOOLS.md` / `docs/CONFIG.md`。
- **资源排队**：工具按 `read`/`network`/`exec`/`heavy` 池、每个模型实例与每个 MCP server 各 1 个槽位排队；后台任务/定时命令整个运行期持有 `background` 池租约，下载与组件安装按 disk/RAM 申请 `storage` 池。模型加载/启停/切卡经 JobRunner 申请 `model` 池的加载租约（权重+KV+运行时余量估算，VRAM 未知保守并入 RAM），准入失败不启动脚本；Office/PDF 与归档的 RAM/disk 估算以 heavy 池租约交给 Executor 限流；后台任务按命令估算 RAM（默认 32MB、可配、封顶 512MB）与日志盘占用。等待时间不计入模型 `active_ms`（后台任务没有 active_ms 语义）。只在资源等待时发 `resource.queued` / `resource.granted`；状态与有效配置在 `/api/state.resources`。控制台「资源与并发」区既展示只读资源池、租约、等待队列与并发策略，也可编辑 13 个 `[tools] resource_*` 容量键（8 池、3 预留、2 个后台键；保存只写变更键、备份并校验、需重启面板生效，不自动重启）。已接入真实只读 VRAM 探测（nvidia-smi，失败降级未知并保守回退 RAM）、跨进程模型加载租约账本（`model-load-leases.json`+`.lock`，`TLH_RESOURCE_STATE_DIR` 可覆盖，300s TTL，损坏 fail-closed）、切卡/重启总量预检、精调 `slot=tune` 租约、保活/启动器与更新重启检查、`tools.run`/`sandbox.run_tool` 的 tool_gate。边界：直接绕过启动脚本的 llama-server 无法拦截；无 nvidia-smi/非 NVIDIA 仅降级未知（无 AMD/Intel 探测）；共享租约轮询非严格 FIFO、面板卡住需 CLI 释放；真实 llama-server 加载/切卡/更新重启未在 live 验收；直接调用 `sandbox.engine.run_tool` 的内部路径未经 tool_gate，估算存在执行前文件变化时间窗。
- **组件与下载**：设置 →「文件选取」→「组件与下载」可查看/安装/回滚/清理/pin/link-only 组件；列表通过 `POST /api/components/list` 获取，组件卡显示分类徽标（推理运行时 / MCP 服务器 / TLH 更新 / 扩展）；默认索引已收录 llama.cpp `b13893` 三变体、`mcp.filesystem` v3.0.0（node-package，`@modelcontextprotocol/server-filesystem@3.0.0`，主包+12 依赖，Node>=24，真实 URL/大小/SHA-256/npm SRI）、`mcp.episoda` v1.1.2（PyPI python-package，社区第三方，入口 `site-packages/episoda_core_mcp/server.py`，默认 DB 在当前账号主目录、需 `ENGRAM_DB_PATH`）与 `tlh` v0.3.1 win-x64/linux-x64（真实 GitHub 资产大小/SHA-256；`restart` 元数据标记 entry 仅安装/布局校验（Windows 为 `setup.ps1`）、不是隐式启动器，启动器优先已有 `chat-app/tlh.exe` 或 `scripts/open-tlh.sh`）。`node-package`/`python-package` 隔离安装到组件版本目录自己的 `node_modules`/`site-packages`，校验包名/版本、不执行 npm/pip/setup 脚本、不污染全局；复用原子切换、回滚、pin、清理与锁；Node 运行时可经 `/api/components/runtimes/status|install` 托管获取（独立 state.json、不改 PATH，现有 install API 默认不自动预检；Python 运行时固定归档缺）。`mcp-config` 只生成 `mcp.config.suggested.json`，不写 MCP 配置/工具/卡片/信任；MCP 管理页可按 `/api/components/mcp-suggestion` 只填表单。容器安装已支持受控 docker/podman 固定 digest pull+inspect（不启动容器/不挂载/不特权；本机无 docker/podman 仅失败路径，未做真实成功 e2e）；固定 SHA/SRI 之外可选 RSA-SHA256 上游验签（当前索引未提供签名，状态 unverified），已支持断点续传、后台进度/取消任务及 UI（`/api/components/tasks/start|status|cancel`，重启后未结束任务报 `interrupted`，重新安装可续传 `.part`）。TLH 更新 API/UI 已接入（`/api/components/update/status|check|stage|prepare|apply`，apply 需 `confirm=true`）：check 默认只查本地索引不联网（`network:true` 或 `TLH_UPDATE_CHECK_NETWORK=1` 可选查询 GitHub/npm 并返回 `upstream` 报告，远端不生成 size/SHA、不能绕过本地固定哈希），当前仓库/索引同为 0.3.1；应用时等待当前面板 PID 退出后由外部助手备份/替换/健康检查/失败回滚/重启，启动器缺失或启动失败不回滚已通过健康检查的更新并返回 `needsManualStart`。临时安装根真实 e2e 已通过；真实 live TLH 退出、真实发布 zip 替换与真实浏览器/服务重启探测未验收。
- **国内镜像/回退**：默认索引已为 llama.cpp 三变体与 `tlh` win/linux 配置 `gh-proxy.com`、`gh-proxy.org`，为 `mcp.filesystem` 主包及 12 个依赖配置 `registry.npmmirror.com`；官方 `url` 优先，失败或校验不符时依次尝试镜像，所有候选都按同一 size/SHA-256（npm 另加 SRI）核验后才安装。
- **镜像顺序**：聊天设置 →「文件选取」→「组件与下载」的 `mirror_order` 输入框可填写备用镜像的尝试顺序（逗号/分号/空白分隔的主机名或 URL 前缀，例如 `gh-proxy.org, gh-proxy.com, registry.npmmirror.com`）；首次打开回填保存值，未保存时回填当前生效顺序。点「保存」写入 `[components] mirror_order` 并备份配置；清空输入框再保存即恢复默认（回退索引顺序）。环境变量 `TLH_COMPONENTS_MIRROR_ORDER` 优先于保存的配置，生效时输入框回填其值。官方 `url` 永远第一，未列出的镜像不会被禁用，固定大小/SHA-256/SRI 校验与失败换源不变。
- **凭据与配置迁移**：`/api/secrets/list|set|delete` 管理凭据（Windows DPAPI、POSIX `0600`），列表只返回名称/后端/时间（设置页的 MCP 凭据区可保存，值不回显）。`POST /api/config/migrate` 默认只读预检（cards/tools/warnings/backup 等），显式 `apply=true` 才备份、核验并写入；控制台已有「配置迁移」卡片（只读预检/应用迁移），页面只提示旧 schema，不会自动迁移。

### 工具信任矩阵、配置迁移与 P1 并发

- **工具信任矩阵（只读）**：控制台「harness 功能（模型卡）」内的矩阵展示当前卡工具面，可按来源（全部 / TLH 内置 / 自定义 / MCP）、用途包（标准/办公/代码/自定义）、搜索文本筛选，并可勾选「只看当前卡有效面」；逐工具显示权限、审批、T1–T4 每回合每工具免询问次数与超限确认、当前卡值（含草稿/自定义覆盖）。写/命令/需审批工具在任一档 ≥30 次会标「明显放宽」；单工具 ≥200 或负数（不限）、或全部高风险工具都 ≥30 会标「全放开」；未到全放开但至少 5 个高风险工具 ≥30 会标「大范围放宽」。重置为默认选择、导入当前预设只改信任草稿，不会自动保存。
- **配置迁移**：控制台「harness 功能（模型卡）」内的「配置迁移」卡片提供「只读预检」与「应用迁移…」。预检逐卡展示字段 diff、warning、工具引用别名/稳定来源 ID、工具面变化、schema 版本与备份信息；旧 `grep`/`search_codebase` 映射到 `search_text`，`custom_*`/`mcp__*` 作为稳定 ID 保留，旧卡转五维固定走 TLH `custom` 面，未知/缺失引用作为 `unresolved` warning 保留。只有显式点「应用迁移…」并确认后才会备份配置、核验备份、写入并做迁移后核验（字段落盘、schema、幂等、未计划字段与密钥引用不变）；备份/写入失败不写半截配置。页面加载只提示旧 schema，不会自动迁移，也不会自动重启服务。
- **工具并发**：T1/T2 关闭自动并发（走原串行路径）；T3 并发上限 2，T4 上限 4；`custom` 跟随 `trust_base`（缺失/非法基准关闭）。只有 TLH 来源、分类为 `read`/`network` 且目录声明 `parallel-read`/`parallel-safe` 的只读工具可并发；MCP、自定义、写、重型/执行工具仍串行（Executor 的资源池照常限流）。混合批次只对**连续自动只读段**并发，其余按原顺序逐个处理；待审批调用逐个排队且不占工具租约；结果/历史/事件顺序不变，取消时未完成调用补终止回执。不支持任意非连续混合并发。
- **工具元数据与结果信封**：目录元数据新增 `timeout_ms`/`output_limit`/`dependencies`/`dependency_probes`/`vision_gate`/`snapshot`/`mutating`；`timeout_ms`/`output_limit` 只是声明，不新增运行时强制中断或改写裁剪。工具结果统一补 `changed`/`effect_hash`/`meta`（含 `changed_source`、`truncated`，归档时 `archive_ref`）；只读 `changed=False`，写工具按执行前后目标状态判断，找不到可靠证据时 `changed=None` 不猜测；失败 `changed=False`，实际观察到目标变化时另记 `observed_change`。旧输出字段/字符串结果仍兼容。
- **信任校准**：默认仍按 `E0 = P_total × Q(bpw)` 初判，T1–T4 对应的 12/24/50/100 轮次与既有 `level/max_rounds/reasons/e_score` 不变；MoE 会估算活跃参数（缺激活专家数时保守回退总参数并标 `fallback`），可选用本地校准模型（`TLH_TRUST_CALIBRATION_FILE`）与脱敏本地日志（`TLH_TRUST_CALIBRATION_LOG`、`TLH_TRUST_CALIBRATION_LOG_MAX`）。仓库不含公开 benchmark 数据，默认不拟合；无模型/样本不足/坏数据时保持初判并标 `fallback`，输出中可看 `calibrated_e_score` 与 `calibration_*` 元数据。

### 联网

`web_search` / `web_fetch` 都是面板用 Python 实现的，不需要额外依赖。

**搜索**按一条优先级链走，命中即返回：

1. **自建 SearXNG**：在控制台右下「harness 功能（全局）」→「联网」里填地址，零 key，最稳
2. **自定义 JSON 搜索接口**：URL 模板里的 `{q}` / `{n}` 会被替换；鉴权头写 ini 的 `custom_api_headers`
3. **垂类接口**：问题像是「百科 / 仓库 / 论文 / 技术新闻」时，先查 Wikipedia / GitHub / arXiv / Hacker News
4. **网页引擎**：Bing 为主、360 兜底，多引擎结果做清洗与相关性校验后融合

前两级留空时就只有第 4 级——和旧版行为一致。每个引擎有独立超时（`[web] timeout_<引擎>`，缺省用 `timeout`），
连续失败会冷却一段时间（`engine_fail_limit` / `engine_cooldown`），控制台「harness 功能（全局）」→「联网」显示每个引擎的成功次数与最后错误；
需要代理时打开「系统代理」。

**抓取**按下面的顺序降级，每一级失败都会写进结果里：

1. **站点接口**：B 站 / GitHub / 知乎走官方 JSON API（最稳）
2. **直连**：普通网页，正文够长就直接用
3. **PDF**：本地 `pdftotext`（装 poppler）抽前 30 页；没有就把 PDF 交给 Jina
4. **Jina Reader**：JS 重页面 / 风控页交给 `r.jina.ai` 转成正文（需要外网，可关）
5. **浏览器渲染**：调用系统 Edge / Chromium 无头渲染（`--dump-dom`）
6. **搜索摘要兜底**：全失败时用搜索结果摘要顶上，并标注「可能不完整」

带 SSRF 防护：只允许 http/https，解析后逐个 IP 拦内网 / 回环 / 链路本地地址；直连时**直接连到已校验的 IP**（Host/SNI 仍用原主机名）再发请求，重定向逐跳重新校验，避免 DNS 重绑定窗口。`[web] use_system_proxy = true` 时地址由代理解析，只做前置校验（见「隐私与安全」）。直连有**总时限（默认 60 秒，含响应头与响应体读取；重定向各跳共享）**，慢速滴流不会无限拖住回合；超时返回「读取超时」错误、不返回半截正文；显式配置更大的逐次 `timeout` 时总时限会相应放宽。
控制台可开关渲染（关闭 / 自动 / 总是）、站点接口、Jina、搜索兜底。抓不到时会写清每一级失败原因。

### 多模型常驻（可选，吃显存）

控制台「加载的模型」右上角开关：打开后，勾了「常驻」的模型各自占一个端口跑一份 llama-server，
切模型直接换端口，不用重启、不用等加载。

- 端口从 `[pool] port_base`（默认 8081）分配，结果写进 `[pool] ports` 固定，增删模型不会让已跑的实例换端口
- 开常驻会自动停掉 8080 单实例腾显存；关掉会自动拉回来
- 开启前会估算显存/内存，缺哪项提示哪项；端口被占会返回占用者
- 「应用并重启」只重启当前模型那个实例；改 `threads` 这类全局项才重启全部

## 快捷键

| 按键 | 行为 |
|---|---|
| `Enter` | 换行（在 `{}` / `[]` / `()` 中间按会展开并缩进） |
| `Ctrl+Enter` | 发送 |
| `Tab` | 插入 4 个空格 |
| `Esc` | 关闭弹窗 / 图片灯箱 |

输入框里输入 `{` `[` `(` 会自动补配对，退格会成对删除；点输入框下方的 `</>` 按钮
可以把选中文字包成代码块。

## 隐私与安全

### 安全模型（v0.3）

- **路径按真实落点判断**：工具路径会先 `resolve()` 再比工作区边界，符号链接指向外部同样算越界；越界确认框里显示的是真实目标路径，而不是你/模型写的相对路径。
- **只监听回环**：`127.0.0.1` / `::1` / `localhost`；`--host` 给非回环地址会拒绝启动（防 DNS rebinding）。
- **每个请求校验 Host 与 Origin**：缺 `Host` 头 → 400；非本机 Host / 跨源 Origin → 403；带 `Sec-Fetch-Site: cross-site` 的跨站请求 → 403（`/api/ping` 同样要求 Host；无 `Sec-Fetch-Site` 的 curl/脚本不受影响）。
- **默认免登录（未启用 L1 且未显式设置时）**：单人本机够用；未启用 L1 且未显式设置 `[panel] token` 时不启用口令。启用 L1（含确认降级到 L1）时面板会自动生成访问口令并让浏览器自动登录（见下）；多人共用这台机器仍请自设 `[panel] token`（浏览器访问 `/?token=…` 引导一次，之后走 cookie；在控制台切到 L1 或确认降级到 L1 时，该响应也会 `Set-Cookie` 自动登录当前浏览器）。共享主机还应收紧数据目录：Linux 下 `panel/data` 默认按 umask 创建（常见 755/644），同机其他系统账号可读会话 / 审批 / 审计 / 测速等文件，建议 `chmod 700 panel/data`、其中文件 `600`（Windows 依赖账号主目录 ACL；详见 `docs/CONFIG.md` 的 `[panel]` 段）。
- **沙箱 L1 不隔离网络，但自动启用访问口令**：`L1` 只做 Landlock 文件隔离、不隔离网络。Linux 下 L1 的 `run_command`（shell）仍可访问本机回环，包括面板 API（`127.0.0.1:8090`）。启用 L1（请求 L1，或 L2/L3 确认降级后实际为 L1）时，若 `[panel] token` 为空，面板会自动生成访问口令写回（已有显式值保留）并让浏览器自动登录；沙箱内读不到该 token（Linux Landlock 不授权 `scripts/` 配置、Windows AppContainer 不授权 `scripts/`、worker 环境不注入），所以 L1 shell 调面板 API 得到 401、不能访问控制面。残余：同 OS 账号下未沙箱的其他进程仍可读配置 / 数据；L1 的 shell 仍可访问回环其它端口 / 外网。需要网络隔离仍请用 `L2`/`L3`，共享主机仍建议自设 `[panel] token` 并收紧配置 / 数据权限，不要把 L1 当默认。Linux 的 seccomp 系统调用表只覆盖 x86_64：aarch64/arm64 等架构下 `L2`/`L3` 不可用（会报「seccomp 不支持当前架构」），`L1` 也无法安装 `setsid`/`setpgid` 过滤，仅剩 Landlock 文件隔离；控制台沙箱状态会显示提示。
- **沙箱默认 L2**：没有 `[sandbox]` 段、`level` 留空或未知值都默认按 `L2` 运行（与示例配置一致）；只有显式 `level = off` 才关闭（老配置升级后没有该段也会默认 `L2`）。平台能力不足时按降级 / 待确认流程处理（不会静默降级或静默回落）；需要关闭或降到 `L1` 可在控制台「harness 功能（全局）→ 沙箱」选择。
- **工具权限四层隔离**：工具等级（模型适配）→ 卡片上限 → 会话权限 → 信任等级；`read` 只读，`write` 限工作区，`full` 才能越界与执行命令。
- **`full` 不是免审批**：`full` 只表示允许执行到这一档；免询问次数、越界写与高危命令硬底线仍由 T1–T4/custom 与确定性代码决定。
- **审批票据一次性**：绑定会话 + 工具 + 参数哈希 + 级别 + 卡片 + 工作区，只能核销一次、5 分钟过期、重启即失效；只存内存，满额时**拒绝新票而不是丢旧票**。
- **审计 fail-closed**：`run_command` / 删除 / 移动 / 工作区外写在执行前先写审计，写不进去就拒绝执行；`read` / `web` 不受影响，状态见 `/api/state.audit_warning`。
- `http_request` 永远只允许公网 http/https（DNS 钉 IP、禁止 localhost/私网/云元数据，不自动重定向/重试）；直连有 60 秒总时限（响应头+响应体，慢速滴流也会在时限内中止，超时返回「读取超时」、不返回半截内容）；`ask_user` 只出现在档 3 的交互式聊天中（CLI/非流式不注册）。
- **shell 审计记录命令原文**：明显凭据（`sk-`、`--token=`、Bearer、`PASSWORD=`）已脱敏，仍不要在命令里传敏感信息。
- **shell 白名单不是沙箱**：`[shell] allow_commands` 只按程序名过滤、`allow_cwd` 只限命令的工作目录；都不限制参数和命令里引用的路径；`python`、`git`、`sh` 等本身能执行任意代码的程序放进白名单≈放开执行（详见 `docs/CONFIG.md`）。
- **多窗口安全**：整包保存必须带 `baseUpdatedAt`，缺失返回 428、过期返回 409，不会悄悄覆盖另一个窗口的新会话。
- **500 只回错误号**：异常类型、路径、堆栈只进 `panel.log`，客户端拿到「内部错误（错误号 xxxx）」。


- 面板（8090）和 llama-server（8080）默认只监听 `127.0.0.1`，不接受外部连接
- 没有账号、没有云同步、没有遥测；会话文件存在本机 `panel/data/`
- **归档与摘要数据**：大工具结果归档在 `panel/data/context/`，摘要元数据/历史保存在会话元数据里（与会话同级信任域）。归档正文是不可信数据，只经工具结果包装或摘要短预览进入上下文，**不当作 system 指令**；`recall_context` 只认本会话 ref，不写工作区、不联网、不执行命令。`panel/data/context.log` 只记结构化事件与计数，不记正文/凭据。Linux L1 的 Landlock 不授权 `panel/data`，沙箱内读不到归档；Windows L1 的 AppContainer 可读 `panel/` 树是既有边界（token 在 `scripts/` 不在 `panel/data`）；同 OS 账号下未沙箱进程仍可读 `panel/data`，共享主机请按 `docs/CONFIG.md` 收紧目录权限。
- 工具调用默认按权限+信任等级逐次确认；`run_command` 只有「完全访问」档才能用。
  确认由**后端**判定并发一次性票据：绕过弹窗直接调执行接口会被拒绝，批准只对这一次调用有效
  （参数被改过也不执行），审计写 `panel/data/approval.log`
- 联网工具由工具等级 + 权限上限控制（没有单独的联网总开关）；`[web]` 的搜索引擎 / Jina / 渲染 / SSRF 等配置仍保留，但不再决定工具是否可用；抓取有 SSRF 防护（默认直连钉住已校验 IP、逐跳校验；走系统代理时只做前置校验）
- **注意「只读」档仍可外发**：`web_search` / `web_fetch` 在 `read` 档可用且**无审批**，可把对话/文件内容编码进查询词或 URL 发往公网；需要纯本地时用 `tools_tier=custom` 禁用这两个工具，或给卡/会话降为无工具。`http_request` 仅在 `full` 档且需审批（只连公网）。
- 页面带 CSP（`script-src 'self'`）：模型输出、网页内容或工具回显即使漏了转义，注入的脚本也不会执行；
  另带 `nosniff` / `no-referrer` / 收紧的 `Permissions-Policy`
- **截图分享**：控制台地址加 `?privacy=1`（`http://127.0.0.1:8090/?privacy=1`）会隐藏本机路径、
  显卡型号、显存/内存数值、进程号、生成速度、模型提示词

> 说明：审批弹窗和每工具限额是**对话页的流程控制**，不是安全边界；真正的能力边界是
> 卡片工具上限 + 会话权限（面板侧也会校验）。要防住恶意页面，请只在本机使用、不要对外开放面板端口。

## 外观与素材

默认外观是**白色主题 + 蓝色强调色**（首次使用时未设置，以及设置里点「恢复默认」）：

- 每个模型卡可以在控制台左栏底部「个性化设置」里单独配主题色 / 强调色 / 聊天背景 / 头像；没配的模型卡回落「设置 → 默认主题色 / 默认强调色」
- 仓库**不自带聊天背景图**；背景图由操作者在模型卡里上传，存在本机 `panel/data`，不进仓库
- 界面图标：默认模型图标为仓库自带的 `web/skins/icons/default.png`；个人头像 / 模型头像均可自行更换

> 早期版本内置的三套皮肤（含 Qwen / DeepSeek 背景图）已移除，需要可从 git 历史里取回；如涉及版权请联系作者删除。

## 已知限制

- 出厂默认值按 8 GB 单卡调过；多卡 / 大显存 / MoE 建议用「一键调参」按实际显存重算，不要直接套默认值
- 文件工具的 `edit_file` 只接受 UTF-8（可带 BOM）；GBK / ANSI 文件请先转成 UTF-8，避免整篇被重编码
- 小模型（7B 以下）工具调用经常调不对，信任等级可以调保守一点
- 没配 SearXNG / 自定义接口时，联网搜索走 Bing / 360 的公开页面，会间歇性返回无关结果（已做相关性校验和换词重试）；自建 SearXNG 最稳
- 渲染网页依赖本机 Edge / chromium；没装也能用，只是 JS 重的页面抓不到正文
- Windows 外壳依赖 WebView2 运行时（Win10/11 一般自带，setup 会检查）
- Linux 默认是浏览器入口，没有原生窗口；可选 GTK 外壳需要自己装 GTK3 / WebKit2 依赖（安装脚本不处理）
- MCP：`stdio`、`http`（JSON/SSE 响应）与旧版 `sse`（GET endpoint）可用；本地 `read`/`write` 由 MCP 平台沙箱承载（Windows 已验证，Linux 已在 WSL2 实测工作区只读/读写、禁网、独立 temp 与进程树/超时清理），需至少一个有效 `workspace_roots`，平台/内核不支持时 fail-closed、不回落宿主；本地 `full` 为宿主侧运行，远端固定 `full` 且数据离开本机；默认不发 `sampling`/`roots`/`elicitation`；空闲退出只清本地 stdio 进程（默认 300 秒，活跃调用不被杀，下次重启）。`http` 初始化后另开独立 GET 事件流监听通知/请求并支持 `Last-Event-ID` 重连（405/4xx 停止）；带会话 ID 时在 `close()` 尽力发送 HTTP DELETE 显式终止会话（405/非 2xx/网络失败忽略）；MCP 工具需显式发现并勾选，每个 server 默认并发 1
- 自定义工具：权限固定 `full`；已支持 `sandbox_profile`（默认 readonly；有 writes/snapshot 时默认 workspace）、`memory_mb`（128..4096，默认 512）与跨进程存储锁（Windows 只读 AppContainer+Job 内存上限，Linux Landlock/seccomp+RLIMIT_AS 每进程，非 cgroup）；仍无 CPU/磁盘配额，不能宣传为只读安全；`writes` 快照/产物只覆盖声明的工作区路径，不是通用追踪；试运行不建快照；标准/办公/代码模式需卡片 `tools_custom_extra` 显式启用
- 上下文账本：自动摘要触发仍是 `ctxUsed` / `sum_threshold` / `sum_keep` 的阈值语义，未全面替换旧摘要/压缩逻辑与所有图片 token 估算；账本不是跨会话持久统计；请求前自动降级只裁剪工具结果（不删 system/当前回合），当前回合自身超硬线时明确报 `context_overflow`
- 编排：控制台可设置策略、查看计划/worker/审批/预算详情并显式续跑或放弃；中断的 `plan_execute` 与 `manager_worker` 续跑会新建回合、与父运行共享预算计数（已用预算累加，耗尽时拒绝续跑）、只执行剩余步骤/未完成 worker 且同一父运行只续跑一次，已完成 worker 结果保留；审批票据持久化（`approval-tickets.json`），重启后可继续批准/拒绝但不会自动重放死掉回合；不恢复进行中的流式/单个工具/worker 内部状态，已返回部分流式文本只保留历史；资源容量有配置 UI（13 个 `[tools] resource_*` 键，需重启面板生效），状态区只读展示池/租约/等待队列/并发策略
- 组件与下载：索引含 llama.cpp `b13893` 三变体、`mcp.filesystem` v3.0.0（node-package，13 包）、`mcp.episoda` v1.1.2（Python MCP，社区第三方 PyPI wheel）与 `tlh` v0.3.1（win-x64/linux-x64）；`node-package`/`python-package` 隔离安装且不执行 npm/pip/setup 脚本，Node 运行时可托管获取（`/api/components/runtimes/*`，默认 install API 不开启自动预检；Python 运行时固定归档缺，未托管时需本机 PATH）；容器安装支持受控 docker/podman 固定 digest pull+inspect（不启动/不挂载/不特权，本机无运行时仅失败路径）；固定 SHA/SRI + 可选 RSA-SHA256 上游验签（当前索引未提供签名，状态 unverified）、断点续传、后台进度/取消已接入；TLH 更新已接 API/UI（检查/暂存/应用退出并重启，check 默认本地、可选联网上游查询且不绕过固定哈希），临时安装根 e2e 已通过，但真实 live TLH 退出、真实发布 zip 替换与真实浏览器/服务重启探测未验收
- 配置迁移：已有只读预检/显式应用的迁移卡片，页面只提示旧 schema；仍不会自动迁移或自动重启；未来版本/坏类型/未知引用只给 warning 或 `unresolved`，不会猜改或静默修正
- 工具并发：只对连续自动只读段生效；T1/T2 关闭，MCP/自定义/写/重型/执行串行，不支持任意非连续混合并发；`timeout_ms`/`output_limit` 只是元数据声明，不新增运行时强制中断或裁剪
- 信任校准：默认不加载模型、不拟合；仓库不含公开 benchmark 数据，需显式 `TLH_TRUST_CALIBRATION_FILE`/`TLH_TRUST_CALIBRATION_LOG`；样本不足或无模型时保持 E0 初判并标 `fallback`
