# TL Harness

[简体中文](README.md) | [English](README.en.md)

**TLH** (short for `llama-local-light-harness`) is a lightweight, ready-to-use local llama.cpp client with deep tuning: models, chat, and tuning live in one local app.

- **Windows**: a native window (WinForms + WebView2)
- **Linux**: a browser entry by default, on the [`linux` branch](https://github.com/W-L-Delta/llama-local-light-harness/tree/linux); an optional GTK shell is included

Everything runs locally. No account, no cloud service.

**Current version: v0.3.1** (toolset v0.6, 54 capability tools + `recall_context`)

## Screenshots

### Chat

![English · Chat interface](docs/screenshots/en/chat.png)

### Console

![English · Console](docs/screenshots/en/console.png)

### Context and summaries

![English · Context panel](docs/screenshots/en/context.png)

### Settings

![English · Settings](docs/screenshots/en/settings.png)

### Welcome page (black theme, red accent)

![English · Welcome page with a black theme and red accent](docs/screenshots/en/welcome.png)

> Screenshots use clean demo data and the default appearance (the welcome page demonstrates a black theme with a red accent). The UI ships in Simplified Chinese and English (see [README.md](README.md) for the Chinese set).

## Why TLH

### Where it fits

Local model clients broadly fall into a few camps: all-in-one platforms such as LM Studio, the front-end bundled with llama.cpp, and general-purpose chat clients. TLH sits between them as a **lightweight tuning workbench for llama.cpp**:

- **Compared with all-in-one platforms such as LM Studio**: TLH bundles no models or large runtime, installs lighter, and stays closer to llama.cpp itself — a good fit if you want to control the backend and its parameters.
- **Compared with the llama.cpp built-in front-end**: it is more than a model test page — complete sessions and workspaces, streaming rendering, model management, tool calls, and approvals are built in.
- **Compared with most general local clients**: you can choose and switch llama.cpp builds, and tune launch flags, KV cache quantisation, context, parallelism, MoE and more per model card; if you do not know the knobs, One-click recommendation and measured auto-tuning help.

### Everyday experience

- **Ready to use**: one command checks the environment, downloads llama.cpp, and writes the config; you can also prepare llama.cpp and GGUF files manually.
- **More than chat**: streaming replies with collapsible reasoning, Markdown / code highlighting / KaTeX, image and text attachments, archived large tool-output recall, rollback-capable long-conversation summaries, workspaces and sessions.
- **One parameter set per model card**: GPU layers, context, KV quantisation, parallelism, sampling, vision and tool permissions are all tunable; includes One-click recommendation, measured auto-tuning, and a chat speed test.
- **Built to get work done**: file, shell, and web tools with approvals, per-tool limits, trust levels, auditing, and platform sandboxes.
- **Local first**: the panel and llama-server listen on `127.0.0.1` by default; sessions, config, and models stay on this machine.

## Quick start

### Windows 10/11 (x64)

Prerequisites: Python 3.10+, WebView2 Runtime (usually included in Windows 10/11), and a GGUF model.

Download `TLH-v0.3.1-win.zip` (Windows source package) from [Releases](https://github.com/W-L-Delta/llama-local-light-harness/releases), extract it, and run inside that directory:

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
powershell -ExecutionPolicy Bypass -File scripts\start-llama.ps1
.\chat-app\tlh.exe
```

`setup.ps1` checks the environment, downloads the matching llama.cpp backend, prepares the shell, and writes the config. Put model files in `models/`, or pass `-Model` during setup.

### Linux (`linux` branch)

Prerequisites: x86_64 Linux, Python 3.10+, a browser, preferably a systemd `--user` session.

Download `TLH-v0.3.1-linux.zip` from the [v0.3.1 Release](https://github.com/W-L-Delta/llama-local-light-harness/releases/tag/v0.3.1), or clone directly:

```bash
git clone -b linux --depth 1 https://github.com/W-L-Delta/llama-local-light-harness.git ~/llama-local-light-harness
bash ~/llama-local-light-harness/scripts/setup-linux.sh

systemctl --user start tlh-server
~/llama-local-light-harness/scripts/open-panel.sh
```

Linux has no WinForms shell by default: `open-panel.sh` opens the browser UI. The repository also includes an optional GTK shell (install GTK3 / WebKit2 dependencies yourself; setup does not do it).

> **Bring your own model weights**: weights are not included in the repository or release packages — supply your own GGUF. Common download sites:
> - [Hugging Face (GGUF models)](https://huggingface.co/models?library=gguf)
> - [ModelScope](https://modelscope.cn/models)
> - [hf-mirror (Hugging Face mirror in China)](https://hf-mirror.com/)
>
> Search for the model name + GGUF and pick a quantisation that fits your VRAM (for example `Q4_K_M`); put it in `models/` (that is all Linux needs; on Windows you can also pass `-Model <gguf>` during setup to write it into the config).
>
> The Windows source package uses `setup.ps1` to check the environment and build the shell; it still requires Python 3.10+, WebView2 Runtime, and llama.cpp. The Linux package still depends on system Python and systemd.
> Backend options, mirrors, manual setup, upgrades and uninstall are covered in [docs/INSTALL.md](docs/INSTALL.md).

## Feature overview

### Chat

- Streaming replies with collapsible reasoning
- Markdown, syntax highlighting and copy, KaTeX formulas
- Image input; text/code attachments
- Context usage ring and a Context panel: current summary, summary history with rollback, and paged viewing of archived tool output
- Automatic summaries for long conversations (short tool-output previews with `ref`, structured slots, UI language following); large tool outputs are archived and can be read back with `recall_context`, and summaries can be rolled back
- Workspace-oriented sessions; sessions are bound to a model
- Copy / regenerate / delete the latest answer, with token count, tok/s, and completion time
- Same-model parallel chats across sessions (bounded by the model's parallel slots)
- The input area edits the current model card's single-turn limit (`max_tokens`, 16–32768, applied to the next message)

### Console and tuning

- Per-model-card launch parameters, sampling, KV quantisation, context, parallelism, vision projection, and model prompt
- **One-click recommendation**: suggests parameters from your GPU, GGUF metadata, use case, context and parallel needs; preview, edit, then write only the current card
- **Auto-tuning**: finds better parameters with real probes and measured speed
- Chat speed test, run logs, config backups and rollback
- Optional **multi-model residency**: each model runs on its own port; switching models needs no reload
- **Draft heads (MTP / DSpark)**: one switch / type / shared draft-head file (`mtp` and `mtp_model` are legacy key names; `draft_type=mtp|dspark`) — MTP can leave the file empty to use the model's built-in MTP head or pick a standalone file; DSpark requires a `.gguf` draft head (bf16 recommended), passed with `--spec-type draft-mtp` / `draft-dspark`; `draft_n_max` defaults to 2 for MTP and, for DSpark, to the GGUF `dflash.block_size` (7 if absent; 7 for Qwen3, possibly 5 for DeepSeek); GGUF files whose names contain `dspark` are treated as draft heads and excluded from the main-model dropdown
- Advanced options such as MoE expert placement, draft heads (MTP / DSpark), and Engram tables

### Tools, permissions and security

- 54 capability tools: `list_dir` / `read_file` / `write_file` / `copy_file` / `edit_file` / `move_file` / `delete_file` / `run_command` / `run_python` / `run_in_background` / `read_output` / `stop_background` / `list_jobs` / `view_image` (requires actual vision support) / `web_search` / `web_fetch` / `http_request` / `http_local` / `system_info` / `get_time` / `todo_write` / `ask_user` / `download_file` / `list_checkpoints` / `undo` / `search_text` / `archive` / `run_tests` / `diff_view` / `env_info` / `watch` / `template` / `notify` / `schedule` / `screenshot` / `capture_window` / `capture_desktop` / `clipboard` / `git_inspect` / `git_commit` / `git_branch` / `git_clone` / `read_document` / `create_docx` / `create_xlsx` / `create_pptx` / `edit_docx` / `edit_xlsx` / `edit_pptx` / `export_pdf` / `pdf_pages` / `diff_document`, etc.
- Plus 1 context-maintenance meta tool, `recall_context`: reads back this session's archived large tool outputs; it is not part of capability tiers or card tool lists and defaults to 12 calls per turn
- Office / PDF (DOCX/XLSX/PPTX/PDF): read, create, edit (placeholders/tables/cells/rows/slides), document diff, PDF export and page operations; no chart writing or OCR for scanned PDFs, legacy `.doc`/`.xls`/`.ppt` must be saved in the newer format first; browser-dependent PDF export falls back to a plain-text PDF for Markdown/HTML when Edge/Chromium is unavailable
- **Dynamic tool sources**: "My tools" in the console manages custom tools (`tool.json` v1 + `tool.py`, `custom_` prefix, fixed `full` permission, executed through the `run_python` sandbox; declared `writes` paths support pre-execution snapshots and artifact reporting); the MCP server manager supports local stdio, remote http (JSON or SSE responses), and legacy HTTP+SSE (`sse`) transport, with tools discovered and selected explicitly; `idle_timeout_s` defaults to 300 seconds and can be set to 0 to disable idle exit; installed MCP components can fill the form with a suggestion. Local `read`/`write` profiles run in a dedicated MCP platform sandbox (verified on Windows and on WSL2 Linux), require at least one valid `workspace_roots`, and fail closed without host fallback when the platform/kernel cannot support them; local `full` runs host-side, and remote servers are fixed to `full` with data leaving the host. Streamable HTTP independent GET listener, auto reconnect/`Last-Event-ID`, server `sampling`/`roots`/`elicitation` callbacks, and explicit DELETE session termination are not supported. Standard/office/code modes can explicitly enable tagged custom tools through card field `tools_custom_extra` (`custom_*` only); `tools_custom` remains for `custom` mode only
- **Orchestration, context and resources**: per-card `linear` (default) / `plan_execute` / `manager_worker`; the console can set the strategy, show orchestration details, and explicitly resume or abandon interrupted/cancelled `plan_execute` runs (a new turn with an independent budget runs only remaining steps; `manager_worker` can only be abandoned, and in-flight tool execution is not resumed); the chat page shows collapsible execution activity for plans/workers/resources plus worker approval ownership. Real usage is accounted every round and tool results are trimmed against a token budget based on the actual `n_ctx`; only the latest 2 historical images are kept; pre-request automatic degradation trims the oldest tool results, then summarizes the earliest history, and reports a clear `context_overflow` error if the hard limit is still exceeded; tool pools (including `background`/`storage`) and each MCP server queue calls, the 13 `resource_*` capacity keys are editable in the console (panel restart required), and `/api/state.resources` and the "Resources & concurrency" panel show pools/leases/wait queue (read-only status, with an editable capacity-config subsection); model-load, Office, archive, and background-job byte admission is wired in, and wait time is excluded from model active time
- **Components and credentials**: the "Components & downloads" settings area installs and rolls back bundled llama.cpp variants (b13893 three variants), `mcp.filesystem` v3.0.0 (node-package, 13 packages), and `tlh` v0.3.1 (win-x64/linux-x64), all with real sizes and SHA-256 (npm packages also carry SRI); node-package/python-package installs are isolated under the component's own `node_modules`/`site-packages`, never run npm/pip scripts, and do not pollute global paths; Node/Python runtimes are not installed automatically. The `mcp-config` post-install only writes a suggestion file, and `/api/components/mcp-suggestion` plus the console "fill from component" action only fill the form. TLH update API/UI supports check/stage/apply-exit-and-restart (apply requires `confirm=true`; an external helper backs up, replaces, health-checks, rolls back, and restarts after exit); the temporary-install-root e2e passed, but real live TLH exit, real release zip replacement, and real browser/service restart probes are not yet verified; there is no signature verification (SHA/SRI only), resumable download, or background progress/cancel UI; container installation and a real python MCP entry are not included. MCP credentials are stored through `/api/secrets/*` (Windows DPAPI, POSIX 0600)
- **Trust matrix and config migration**: the console provides a read-only "Tool trust matrix" (filter by source, purpose pack, or the current card's effective surface; per-tool permission, approval, T1–T4 per-tool/per-turn allowance and relaxation-risk hints; reset/import only change the draft); "Config migration" is a read-only preflight by default, and backup, verification, and writes happen only on explicit apply, handling tool aliases/stable IDs, unresolved references, and old-card schema notices; nothing migrates automatically
- **Tool concurrency and trust calibration**: automatic tool concurrency follows the trust tier (off at T1/T2, at most 2 at T3, at most 4 at T4, custom follows `trust_base`), and only **contiguous automatic read-only segments** of TLH tools declared read-only/idempotent can run concurrently; MCP/custom tools, writes, and heavy tools stay serial. Trust calibration defaults to the initial `E0=P_total×Q(bpw)` judgment; offline fitting and optional local redacted logging require explicit environment variables, the repository ships no benchmark data, and no model is fitted by default
- Four layers: tool tier (capability-adapted, editable/custom) → per-card permission ceiling → session permission → trust level
- Risk-aware approvals, per-tool limits, single-use approval tickets, and audit logs
- Path boundary checks, SSRF protection, and child-process sandboxes (native platform isolation)
- Sessions and config stay on this machine; the panel and llama-server listen on loopback by default

### Appearance

- Light theme with blue accent by default
- Each model card can set its own theme colour, accent colour, chat background, and avatar
- Simplified Chinese / English UI

## Documentation

| Document | Contents |
|---|---|
| [docs/README.md](docs/README.md) | Documentation index: usage guides and maintainer docs |
| [docs/INSTALL.md](docs/INSTALL.md) | Windows / Linux setup, release packages, prerequisites, mirrors, manual steps |
| [docs/USAGE.md](docs/USAGE.md) | Detailed features, web search strategy, multi-model residency, shortcuts, security details, appearance, known limitations |
| [docs/CONFIG.md](docs/CONFIG.md) | Config sections and keys, sampling, MoE / draft heads (MTP / DSpark) / Engram, model pool, auto-tuning, environment variables |
| [docs/TOOLS.md](docs/TOOLS.md) | Tool list, permissions and trust, approvals and reminders |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Architecture, data flow, server-side control plane, front-end and security design |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Repository layout, tests, and engineering notes |
| [docs/RELEASING.md](docs/RELEASING.md) | Release asset naming, build and release checklist (maintainers) |
| [docs/release-notes-v0.3.1.md](docs/release-notes-v0.3.1.md) | v0.3.1 release notes |
| [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md) | Acknowledgements and referenced projects |

## Acknowledgements

TLH's design and implementation drew on many excellent projects (ideas and mechanisms only; no code copied — see [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)):

- **[llama.cpp](https://github.com/ggml-org/llama.cpp)**: the inference backend — model loading, sampling, KV cache, vision, MoE, and parallel requests.
- **[Strata](https://github.com/Niko1221/Strata)**: inspiration for MoE expert placement and VRAM-first budgeting, and for incremental streaming fades.
- **DeepSeek Harness (DSH)**: design reference for tiered tool permissions, the approval seam, chat width drag handles, and the turn navigator.
- **[Tranquillitatis-Lab/dsh-live-compact](https://github.com/Tranquillitatis-Lab/dsh-live-compact)**: mechanism reference for context archive, recall, and rollbackable summaries (MIT; portions involving Apache-2.0 / Penro).
- **[KaTeX](https://katex.org/)**: math formula rendering (MIT; `LICENSE` under `web/vendor/katex/`).

## Notes

- The repository contains source code and documentation only: no model weights, llama.cpp binaries, chat history, or personal information.
- Config template: `scripts/llama.conf.example.ini`.
- License: [MIT](LICENSE)
