# 致谢 / Acknowledgements

TL Harness（TLH）建立在许多优秀开源项目与产品实践之上。下面列出对 TLH 的设计与实现产生过重要启发的项目与组件。

除明确列出的第三方组件（如 KaTeX、WebView2）外，TLH 的源代码为独立实现。对参考项目，我们借鉴的是设计思路与交互机制，**未复制其代码**；这些项目与 TLH 没有隶属或背书关系，相关名称与许可归各自作者所有。

---

## 中文

- **[llama.cpp](https://github.com/ggml-org/llama.cpp)**（MIT）——TLH 的推理后端。模型加载、采样、KV 缓存、视觉投影、MoE 与同模型并发等能力都由 `llama-server` 提供；没有它，这个项目无从谈起。
- **[Strata](https://github.com/Niko1221/Strata)**——在 MoE 专家放置与显存预算方面给了我们重要启发：先让专家尽量填满显存、再考虑内存（`fitOn` 风格），以及流式正文增量淡入而非整段重绘。TLH 的推荐与 MoE 预算、流式渲染按自身架构独立实现，未复制 Strata 代码。
- **DeepSeek Harness（DSH）**——在工具权限分级、审批 seam、对话宽度拖柄与轮次选择条、上下文压缩等设计上给了我们参考。TLH 保留了独立的信任等级、审批、会话与工具面设计，并按自身架构重写，未复制其代码。
- **[Tranquillitatis-Lab/dsh-live-compact](https://github.com/Tranquillitatis-Lab/dsh-live-compact)**（MIT；部分内容涉及 Apache-2.0 / Penro 相关部分）——上下文压缩、归档回读与可回滚摘要的机制参考。TLH 只借鉴机制，在自己的 `summarize.py` / `prompt.py` / `executor.py` / `sessions.py` / `tools_catalog.py` 中重写；未复制其代码。若未来引入其代码，需按上游要求保留 `NOTICE` / `LICENSE-PENRO`。
- **[KaTeX](https://katex.org/)**（MIT）——数学公式渲染；仓库 `web/vendor/katex/` 附带其构建产物与 `LICENSE`。
- **Microsoft Edge WebView2 与 .NET WinForms**——Windows 桌面外壳使用的窗口与网页运行环境；相关运行时与许可归 Microsoft 所有。
- **LM Studio、llama.cpp 自带前端等同类产品**——在产品定位与交互取舍上提供了有益的参照。

## English

- **[llama.cpp](https://github.com/ggml-org/llama.cpp)** (MIT) — the inference backend behind TLH. Model loading, sampling, KV cache, vision projection, MoE, and parallel requests are provided by `llama-server`; this project would not exist without it.
- **[Strata](https://github.com/Niko1221/Strata)** — an important source of inspiration for MoE expert placement and VRAM budgeting (fill VRAM with experts first, then RAM, in the spirit of `fitOn`), and for incremental streaming fades instead of repainting whole blocks. TLH's recommendations, MoE budgeting, and streaming renderer are independently implemented; no Strata code was copied.
- **DeepSeek Harness (DSH)** — design reference for tiered tool permissions, the approval seam, chat width drag handles and the turn navigator, and context compaction. TLH keeps its own trust levels, approvals, sessions, and tool surface, and was independently rewritten; no DSH code was copied.
- **[Tranquillitatis-Lab/dsh-live-compact](https://github.com/Tranquillitatis-Lab/dsh-live-compact)** (MIT; portions involving Apache-2.0 / Penro) — mechanism reference for context compaction, archive recall, and rollbackable summaries. TLH borrowed mechanisms only and rewrote them in its own `summarize.py` / `prompt.py` / `executor.py` / `sessions.py` / `tools_catalog.py`; no upstream code was copied. If upstream code is ever incorporated, the upstream `NOTICE` / `LICENSE-PENRO` requirements must be retained.
- **[KaTeX](https://katex.org/)** (MIT) — math formula rendering; its build and `LICENSE` live under `web/vendor/katex/`.
- **Microsoft Edge WebView2 and .NET WinForms** — window and web runtime for the Windows desktop shell; the runtime and its license belong to Microsoft.
- **LM Studio, the llama.cpp built-in front-end, and similar products** — useful reference points for product positioning and interaction trade-offs.
