# TL Harness

[简体中文](README.md) | [English](README.en.md)

> Full name `llama-local-light-harness`; written as **TL Harness** in prose and **TLH** where space is tight.
> Triple L = **llama** + **local** + **light**.

LM Studio is too bulky, and llama.cpp's built-in frontend isn't pleasant to use. So I built this: a lightweight, ready-to-use local chat client that still lets you tune parameters in depth.

On Windows it runs as a native window (WinForms + WebView2); **on Linux the default entry point is the browser** (`open-panel.sh` opens `127.0.0.1:8090/chat`), and the repo also ships an **optional GTK3 + WebKit2 shell** (`shell/tlh_shell.py`; you install the GTK/WebKit dependencies yourself, and it is not part of the default setup flow). Chat, console, tool approvals and trust levels all share the same panel and frontend. The Linux build lives on the `linux` branch and is installed differently from Windows (`install-linux.sh` / `setup-linux.sh` + a systemd user service); see [Linux](#linux-linux-branch) below. Everything runs on your machine: no account, no cloud connection.

> Current version **v0.3.0 (in development, not yet released; latest release v0.2.5)** · Aimed at **everyone running LLMs locally with llama.cpp**: a single GPU with little VRAM, multiple GPUs with plenty of VRAM, and MoE setups are all supported.
> v0.3.0: **control plane moved into the panel** (prompt assembly, context trimming, summarisation, tool loop, stream parsing and session writes are server-side; the browser only renders events); new headless CLI (`python -m panel.cli`), server-side approval/disconnect finishing, attachment uploads and image-id storage.
> v0.2.5: security and data-integrity fixes (approval policy is no longer silently widened; Stop cancels queued tools; SSRF render fallback; `edit` encoding guard; multi-window session conflict protection; recommendation/VRAM estimate fixes; GTK floating-console blank fix).
> v0.2.4: **new default appearance — white theme + blue accent** (old accent-colour semantics are migrated once); each model card can set its own display name / avatar / chat background / theme colour / accent colour in the console's "Model appearance"; the floating console's title bar follows the theme, and native menus / window titles follow the UI language; pre-release audit fixes (shell timeout, non-ASCII token, theme variables, workspace-confirmation bypass, etc.); internal modularisation refactor (no behaviour change).
> v0.2.3.1: UI language (Simplified Chinese / English, switched in Settings, for both chat and console); bilingual README; English backend API errors and tool results; dynamic tuning reference based on local hardware and the current model; console display fixes.
> v0.2.3: workspaces reorganized into three levels ("master workspace → workspace → session"); model cards / user avatars; token info for each answer; settings / floating console; unit tests + API smoke tests.
> How models are placed, how large the context is and how parameters are tuned can all be changed, tested and saved in the console; **one parameter set per model card**, so switching models needs no re-tuning.
> Factory defaults are tuned for a single 8 GB GPU; for anything else, one click on "One-click recommendation" recalculates them for your actual VRAM.

Appearance: the default is a **white theme + blue accent**; each model card can set its own theme colour / accent / chat background / avatar in the console's "Model appearance",
and unconfigured cards fall back to "Settings → default theme / default accent". "Reset" returns to white + blue.

## At a glance

- **Native window on Windows; browser entry point on Linux** (plus an optional GTK shell): Windows uses WinForms + WebView2; on Linux you open `127.0.0.1:8090/chat` in a browser, and the optional GTK3 + WebKit2 shell is at `shell/tlh_shell.py` (install dependencies manually; it is not the installer's default entry point)
- **Chat / console dual panels**: switch with one click in the top bar, and **float the console out into its own window**; opened in a browser it is an ordinary web page (clicking "Console" opens a new tab)
- **One parameter set per model card**: GPU layers, context, KV quantization, Flash Attn, vision, web access, tool limit, concurrency
- **llama.cpp version switching**: browse / scan for a `llama-server` executable in Chat → Settings, then save and restart; the file version and the running version are shown side by side (leave empty = auto-detect by backend)
- **One-click recommendation**: reads the GGUF header + current VRAM and does the math for a single small-VRAM GPU / multiple GPUs / MoE against the real budget; a short questionnaire produces a suggested parameter set, and after a preview it writes to this card only
- **Dynamic tuning reference**: generated from the local GPU / VRAM and the current model’s layers / quant / context / KV / concurrency, instead of hard-coded tips for one machine
- **UI language**: switch between Simplified Chinese and English in Settings; the chat and console follow and keep it after restart
- The English UI covers navigation, settings, the console, common dialogs and backend API errors; raw logs, model output and some dynamic technical text remain in their source language
- **Three layers of tool control**: card permission limit → session permission → trust level (whether to ask / how many times each tool can auto-run per user message)
- **Fully local**: both the panel and llama-server listen on `127.0.0.1` only; web access is an optional tool, on by default but switchable off entirely

## Features

### Chat

- Left sidebar with three levels, "master workspace → workspace → session": the master workspace is chosen in settings, a workspace is a first-level directory under that root, and sessions belong to a workspace; on first use you must pick a root, new workspaces get their directory created automatically, and sessions can be copied / moved to other workspaces
- Workspaces / sessions can be renamed and deleted; a workspace at an old path can be migrated into the current master workspace at any time
- Streaming output, collapsible reasoning; Markdown, code highlighting, KaTeX formulas
- **An action bar under every answer**: copy / regenerate / delete this turn / tokens / tok/s / completion time
- **"Copy" in the top-right of code blocks**: copies the raw code text, without width/height styling or Markdown markers
- **Context usage ring**: accounted per session; click it for a breakdown (usage per segment, remaining space)
- Image input (requires an mmproj vision projector for that card), text / code attachments (language tag added by file extension)
- Automatic summarization of old history: when the context passes a threshold, earlier conversation is condensed into bullet points (threshold configured under `[chat]` in the console)
- The model dropdown lists **all configured models**: loaded ones can be switched to directly; for models not loaded it tells you to switch them in the console first
- Sessions are bound to models: switching models within a session asks for confirmation; if the server swaps models on you, the title notes "≠ previously used xxx"
- Theming: each model card can set its own theme colour / accent colour / chat background / avatar; otherwise it follows the default theme / accent colour in Settings (white + blue by default)

### Tools, permissions and trust levels

The model can call these tools (executed by the panel; llama.cpp itself is not involved):

| Category | Tools | Minimum permission |
|---|---|---|
| Read | `list` / `read` / `glob` / `grep` | read-only |
| Write | `write` / `edit` / `delete` (workspace only) | writable |
| Execute | `shell` | full access |
| Web | `web_search` / `web_fetch` | read-only |

**Three layers of control, from the outside in**:

1. **Card tool limit** (per-card `tools_level` in the console): the highest tier this card may use
2. **Session permission** (🔒 in chat): the tier allowed for this session, never above the card limit
3. **Trust level** (configured per card): at call time, **whether to ask, how detailed the prompt is, and how many times each tool may auto-run per user message**

| Trust level | Default asking mode | Per-tool per-turn limits (examples) |
|---|---|---|
| Conservative | Asks every time (write / delete / execute; reads never prompt) | Smallest: read 5, write 1, shell 0 |
| Standard | Asks the first time per category (write / delete / execute) | read 15, write 4, shell 2 |
| Relaxed | Asks only for high-risk actions (running commands / deleting / writing outside the workspace) | read 30, write 8, shell 5 |
| Custom | Pick one of four asking modes (every time / once per category / high-risk only / never) + per-tool limits for all 12 tools | `0` = always ask, `-1` = unlimited (second confirmation on save and for "never") |

- **"Never ask" is not undefended**: outside-workspace writes / deletes / commands still confirm once; outside operations confirm every time and are not covered by "always allow" (grants are per tool name and cannot express paths).
- **Per-tool limits** (`TOOL_LIMITS` in `panel/trust.py`): how many times one tool may auto-run within a single user message; reaching the limit does **not** break the turn — every further call goes through approval; total rounds are capped by `[tools] max_rounds` (default 50, clamped to 1–999), after which the model is told rounds are exhausted and answers with what it has
- The approval dialog shows the risk level, full arguments and the current trust level; high-risk actions are highlighted in red
- When creating a model card, the trust level is **auto-detected** from model capabilities (whether the GGUF chat template supports tool calls, model family, parameter count); auto-detection never goes above "Standard", and manual changes ask for confirmation
- Long-form writing: `write` supports `append`; after a successful write the body is removed from the context, leaving only "path + character count"

### Console

- **Model cards**: add / delete (cards past the 6th are collapsed by default, expandable); the built-in `base` card can be converted into a regular card and then stays as an empty placeholder slot (not used for launching); shows size, quantization, ctx, ngl and whether it is running
- **Model parameters** (per card): GPU layers, context, threads/concurrency, KV quantization (K/V separately), Flash Attn,
  vision projector, web access toggle, `max_tokens`, sampling parameters, model prompt
- **One-click recommendation**: questionnaire (use case / speed↔quality / context per session / concurrency / allow overflow / vision / web access /
  tool limit; the advanced section also covers KV and `extra_args`) → preview table (current vs suggested, each row editable) → **writes this card only**
  - Reads the GGUF header for real KV math: layer count, Q heads, KV heads, hidden size, training context, expert count
  - Available VRAM = total VRAM − usage of other resident instances − 400 MB headroom
  - When a MoE model doesn't fit in VRAM it **automatically ticks "experts in RAM"** (`--cpu-moe`: experts in system memory, every attention layer on the GPU) — no guesswork; if the whole model fits, everything goes on the GPU
  - For speed it uses this card's measured tok/s first, and only falls back to a rough bandwidth estimate when there is none
- **Model trust level** card: four-tier pills, the actual asking policy / per-tool limits, and the basis for auto-detection
- **Service status**: GPU / RAM bars, context, quantization, PID, keepalive, next check; after changing parameters click "Apply and restart"
- **Chat speed test**: send one sentence to the current model and measure tok/s and latency
- **Runtime logs**: three files — err / server / guard — refreshed automatically
- **Resident keepalive**: a scheduled task checks every 3 minutes and restarts the service if it died, with no console window flashing at any point
- `llama.conf.ini` is backed up automatically before changes (the last 20 copies are kept), so you can roll back at any time

### Web access

`web_search` and `web_fetch` are implemented in Python by the panel — no extra dependencies.

**Search** walks a priority chain and returns on the first hit:

1. **Self-hosted SearXNG**: enter its URL in the console's Web card — no API key, most stable
2. **Custom JSON search API**: `{q}` / `{n}` in the URL template are substituted; auth headers go in `custom_api_headers` in the ini
3. **Vertical APIs**: when the question looks like encyclopedic / repository / paper / tech-news intent, Wikipedia / GitHub / arXiv / Hacker News are queried first
4. **Web engines**: Bing as primary, 360 as fallback; results are cleaned, relevance-checked and fused

Leave the first two empty and you get only level 4 — exactly the old behaviour. Each engine has its own timeout
(`[web] timeout_<engine>`, falling back to `timeout`); repeated failures trigger a cooldown
(`engine_fail_limit` / `engine_cooldown`), and the console's Web card shows each engine's success count and last error.
Turn on "System proxy" if you need one.

**Fetching** degrades through these levels, and every failed level is reported in the result:

1. **Site APIs**: Bilibili / GitHub / Zhihu via their official JSON APIs (most reliable)
2. **Direct fetch**: ordinary pages; if the body text is long enough, it is used as is
3. **PDF**: local `pdftotext` (poppler) for the first 30 pages; otherwise the PDF is handed to Jina
4. **Jina Reader**: JS-heavy / anti-bot pages are converted via `r.jina.ai` (needs internet; can be turned off)
5. **Browser rendering**: local Edge / Chromium headless (`--dump-dom`)
6. **Search-snippet fallback**: if everything fails, search-result snippets are used and marked "possibly incomplete"

SSRF protection: only http/https are allowed; after DNS resolution each IP is checked to block internal / loopback / link-local addresses. For direct connections the request is sent to the **already validated IP** (the original hostname is still used for Host/SNI), and redirects are re-validated hop by hop, closing the DNS-rebinding window. With `[web] use_system_proxy = true` the address is resolved by the proxy and only the pre-check applies (see "Privacy and security").
The console has toggles for rendering (off / auto / always), site APIs, Jina and the snippet fallback. When a fetch fails, the reason for each level is spelled out.

### Multi-model resident pool (optional, costs VRAM)

The toggle at the top-right of "Loaded models" in the console: when on, every model marked "resident" runs its own llama-server on its own port; switching models just switches ports — no restart, no waiting for loading.

- Ports are allocated from `[pool] port_base` (default 8081) and pinned in `[pool] ports`, so adding or removing models never changes the port of a running instance
- Enabling the pool automatically stops the single 8080 instance to free VRAM; disabling it brings that back
- Before enabling, it estimates VRAM/RAM and tells you exactly which resource is short; if a port is taken, it reports the occupant
- "Apply and restart" restarts only the current model's instance; changing global settings such as `threads` restarts all of them

## Quick start (Windows)

### One command

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

> Prerequisites: Windows 10/11 + **Python 3.10+** (on PATH; the panel is written in Python and `setup.ps1` checks for it).
> Without Python the installer says so clearly, but the UI cannot start.

It checks the environment (PowerShell / Python / C# compiler / WebView2 / GPU) → downloads the llama.cpp binaries
(automatically falling back to mirrors if GitHub fails) → downloads the WebView2 managed libraries → builds `tlh.exe` → generates the config → runs self-checks.

Common parameters:

```powershell
# specify the model and VRAM (determines the default ngl / context size)
setup.ps1 -Model D:\models\qwen3-8b-q4.gguf -VramGb 8

# no NVIDIA GPU: use the Vulkan backend (only tens of MB, no CUDA needed)
setup.ps1 -Backend vulkan

# just see what it would do
setup.ps1 -DryRun
```

After installing, put your models in place, then:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-llama.ps1
.\chat-app\tlh.exe
```

### Manual steps

1. **llama.cpp binaries**: follow `bin/README.md` to download and extract them into `bin/cuda/`
2. **Models**: put GGUF files in `models/`
3. **Config**: `copy scripts\llama.conf.example.ini scripts\llama.conf.ini`, then change the model path and `[tools] workspace`
4. **Build the shell**: `powershell -ExecutionPolicy Bypass -File chat-app\build.ps1`
5. **Start**: use the two commands above

### Resident keepalive (optional)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register-keepalive.ps1
```

Registers a scheduled task that checks every 3 minutes, restarts the service if it died, and never flashes a console window.

> The task action must be `bin\windowless-runner.exe` (a GUI-subsystem launcher; otherwise a black box flashes every 3 minutes).
> `setup.ps1` builds it automatically (when csc is available); if you installed manually, run this once first:
>
> ```powershell
> & "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" `
>     /nologo /target:winexe /out:"$PWD\bin\windowless-runner.exe" `
>     "$PWD\scripts\windowless-runner.cs"
> ```

## Linux (`linux` branch)

There is no WinForms shell on Linux. The installer sets up a **browser entry point + systemd user service**; the repo also includes an optional GTK shell (not enabled automatically by the installer):

| Component | Windows | Linux |
|---|---|---|
| Chat UI | native window | open `127.0.0.1:8090/chat` in a browser (or use the optional GTK shell) |
| Console | dual panel inside the app, can float out | new browser tab; inside the GTK shell it is a dual panel + float-out |
| Start service | `start-llama.ps1` | `start-llama.sh` |
| Keepalive | scheduled task (3 minutes) | systemd `Restart=on-failure` (seconds) |

Easiest: one command does clone + setup (arguments pass through, e.g. `| bash -s -- --backend vulkan`):

```bash
curl -fsSL --proto '=https' --tlsv1.2 https://raw.githubusercontent.com/W-L-Delta/llama-local-light-harness/linux/scripts/install-linux.sh | bash
```

> This command executes a remote script. If you want to be safer, download it, take a look, then run it:
> `curl -fsSL --proto '=https' -o install.sh <the URL above> && less install.sh && bash install.sh`

You can also clone manually and run `setup-linux.sh`:

```bash
git clone -b linux --depth 1 https://github.com/W-L-Delta/llama-local-light-harness.git ~/llama-local \
  && bash ~/llama-local/scripts/setup-linux.sh
```

`setup-linux.sh` detects your GPU (NVIDIA / AMD / Vulkan / CPU) → downloads the matching prebuilt llama.cpp package
(SHA-256 verification is mandatory) → generates the config → installs the systemd user service and a desktop entry.

```bash
# pick a backend (cuda / vulkan / rocm / cpu)
bash scripts/setup-linux.sh --backend vulkan
# set up the environment + desktop entry only, leave systemd alone
bash scripts/setup-linux.sh --no-service
# skip the desktop entry too
bash scripts/setup-linux.sh --no-service --no-desktop
# just see what it would do
bash scripts/setup-linux.sh --dry-run
```

> `scripts/linux/` keeps only three development/self-check scripts (`run.sh`, `06-check-server.sh`, `26-update-ui.sh`).
> Day to day you manage the service through `setup-linux.sh`, `open-panel.sh` and `systemctl --user …` — `start-llama.sh` is only for sessions without systemd (SSH / containers) or troubleshooting.

After installing:

```bash
cd ~/llama-local
systemctl --user start tlh-server   # start the inference service (install only enables it)
./scripts/open-panel.sh             # open the UI (makes sure the panel is running)
systemctl --user status tlh-server  # status; restart after switching models / changing launch args
```

> The service is owned by the systemd user unit `tlh-server`; **do not** start it manually with
> `./scripts/start-llama.sh` — the two processes fight over port 8080 and the unit's
> `Restart=on-failure` pulls it back. Switch models from the console (Apply & restart) or run
> `systemctl --user restart tlh-server`; the script's `--stop/--switch/--restart` now goes through
> systemd as well when the unit is active.

Linux still keeps: tool approvals, trust levels, theming / chat backgrounds, Markdown / KaTeX, image paste (browser capabilities).
The default browser entry point has no native-window chrome (dark title bar, window-size memory); if you want a window, run the optional GTK shell manually
(`shell/tlh_shell.py` — install the GTK3 / WebKit2 Python dependencies first; the layout notes inside the script are authoritative).

## Configuration reference

`scripts/llama.conf.ini` is the single source of configuration: the console and Chat → Settings (llama.cpp path) write it, and the startup scripts read it.

| Section | Purpose |
|---|---|
| `[models]` | currently active model cards |
| `[model]` | the GGUF file for each slot |
| `[server]` | port, threads, `--jinja`, alias for each slot |
| `[gpu]` | parameters of the base card (other cards use their own sections) |
| `[llama]` | `server_exe`: explicit / auto-detected llama-server executable |
| `[vision]` | default for the vision toggle |
| `[tools]` | tool permission defaults, limit, default workspace (when a session has no folder set) |
| `[web]` | web-access defaults, search chain (SearXNG / custom API / verticals / web engines), rendering, Jina, proxy, SSRF |
| `[pool]` | multi-model resident pool |
| `[chat]` | history summary threshold |
| `[sampling]` | global sampling defaults |
| `[<slot name>]` | this card's own parameters (override global defaults) |

**Per-card keys** (the base card uses `[gpu]`, other cards use their own sections; anything unset falls back to global):

| Key | Description |
|---|---|
| `n_gpu_layers` / `ctx_size` | GPU layers / context |
| `cache_type_k` / `cache_type_v` | KV quantization (q8_0 is more accurate, q4_0 saves more VRAM) |
| `flash_attn` | Flash Attention |
| `parallel` | concurrency slots (the total context is split evenly among them) |
| `vision` | whether this card enables vision (requires `mmproj`) |
| `web` | whether this card may use web access (`[web] enabled` is only the default) |
| `tools_level` | the **upper limit** of tool permissions for this card |
| `trust` / `trust_ask` / `limit_<tool>` | trust level; the last two only apply to Custom (`trust_ask` = always/kind/risk/never; `limit_shell` etc. for 12 tools: 0 = always ask, -1 = unlimited) |
| `mmproj` | vision projector file |
| `max_tokens` / sampling parameters | this card's own defaults |
| `extra_args` | extra arguments passed to llama-server (e.g. `--n-cpu-moe 30`) |

> Both the startup scripts and the panel read these keys with "card section first, fall back to global". When switching models, the target card's own section is what gets read.

## Keyboard shortcuts

| Key | Action |
|---|---|
| `Enter` | newline (pressed between `{}` / `[]` / `()` it expands and indents) |
| `Ctrl+Enter` | send |
| `Tab` | insert 4 spaces |
| `Esc` | close dialog / image lightbox |

Typing `{` `[` `(` in the input box auto-closes the pair, and backspace deletes both; clicking the `</>` button
to the left of the input box wraps the selected text in a code block.

## Privacy and security

### Security model (v0.3)

- **Paths are resolved before the boundary check**: tool paths are `resolve()`d before comparing with the workspace, so a symlink pointing outside is outside; the confirmation shows the resolved target instead of the relative path you or the model wrote.
- **Loopback only**: `127.0.0.1` / `::1` / `localhost`; a non-loopback `--host` is refused at startup (DNS-rebinding defence).
- **Host and Origin are checked on every request**: non-local Host or cross-origin Origin gets 403, including `/api/ping`.
- **No token by default**: fine for a single machine; on a shared machine set `[panel] token` (browse `/?token=…` once, then a cookie is used). The console warns once while it is unset.
- **Three-layer tool permissions**: card ceiling → session permission → trust level. `read` is read-only, `write` stays inside the workspace, only `full` may escape it or run shell commands.
- **`full + never ask` is for supervised sessions only**: even then, outside-workspace writes, deletes and shell commands still confirm once; outside operations confirm every time and are not covered by "always allow".
- **Approval tickets are single-use**: bound to conversation + tool + argument hash + level + card + workspace; consumed once, expire after 5 minutes, vanish on restart. Kept in memory only; when full, new tickets are **refused instead of dropping old ones**.
- **Audit is fail-closed**: shell, delete and outside-workspace writes must be audited before running; if the audit cannot be written the tool is refused. `read`/`web` are unaffected; state is exposed as `/api/state.audit_warning`.
- **Shell audit stores the command text**: obvious credentials (`sk-`, `--token=`, Bearer, `PASSWORD=`) are redacted, but do not pass secrets on the command line.
- **Shell whitelists are not a sandbox**: `[shell] allow_commands` filters program names only, `allow_cwd` limits the command's working directory only; neither restricts arguments or paths referenced inside the command; putting programs such as `python`, `git` or `sh` in the allow-list is effectively unrestricted execution (see `docs/CONFIG.md`).
- **Multi-window safe**: a full save must carry `baseUpdatedAt`; missing → 428, stale → 409, so one window cannot silently overwrite another's new sessions.
- **500 responses only return an error id**: exception type, paths and tracebacks go to `panel.log`; the client receives "internal error (id xxxx)".


- The panel (8090) and llama-server (8080) listen on `127.0.0.1` only by default and do not accept external connections
- No account, no cloud sync, no telemetry; session files live on your machine under `panel/data/`
- By default, tool calls are confirmed one by one according to permissions + trust level; `shell` is only available at the "full access" tier.
  Confirmation is decided by the **backend** and issued as a one-shot ticket: bypassing the dialog and calling the exec endpoint directly is rejected,
  an approval is valid for that single call only (changing the arguments blocks it), and everything is audited to `panel/data/approval.log`
- Web tools can be turned off entirely; fetching has SSRF protection (direct connections are pinned to the validated IP and validated hop by hop; with a system proxy only the pre-check applies)
- Pages ship a CSP (`script-src 'self'`): even if model output, fetched pages or tool output slip past escaping, injected scripts will not run;
  plus `nosniff` / `no-referrer` / a tightened `Permissions-Policy`
- **Sharing screenshots**: adding `?privacy=1` to the console URL (`http://127.0.0.1:8090/?privacy=1`) hides local paths,
  the GPU model, VRAM/RAM figures, process IDs, generation speed and the model prompt

> Note: approval dialogs and per-tool limits are **flow control in the chat page**, not a security boundary. The real capability boundary is
> the card tool limit + session permission (also validated on the panel side). To defend against malicious pages, use it locally only and never expose the panel port to the outside.

## Directory layout

```
llama-local/
├── chat-app/            native shell (C# WinForms + WebView2)
│   ├── src/*.cs         split by class: Program / MainForm / ConsoleForm / Dwm / WindowMemory / DarkMenuRenderer
│   ├── build.ps1        compiles src/*.cs → tlh.exe
│   └── lib/             WebView2 managed libraries for building (not committed)
├── panel/               console (Python standard library, no third-party dependencies)
│   ├── app.py           entry: routing (do_GET / do_POST) + main()
│   ├── ctl.py           tool execution & whitelist, trust levels, /api/state aggregation
│   ├── httpbase.py      output, static assets, loopback Host / same-origin / token checks
│   ├── ops.py           apply params, pool restart, keep-alive, benchmark
│   ├── tools.py         file / web tools and safety guards
│   ├── core/            low-level modules (jobrunner / keepalive / search / panelproc …)
│   ├── assets/ui/       console frontend: render*.js / actions / recommend / trust / theme
│   ├── ui.html          console UI
│   └── start.cmd
├── web/                 chat frontend (static pages)
│   ├── chat.html
│   ├── vendor/katex/    offline KaTeX
│   └── skins/           default model icon (skins.json keeps only the default entry; no bundled backgrounds)
├── scripts/
│   ├── start-llama.ps1  start / switch / stop / keepalive check
│   ├── register-keepalive.ps1
│   ├── llama.conf.example.ini
│   └── linux/           Linux dev/self-check scripts (run.sh, 06-check-server.sh, 26-update-ui.sh)
├── shell/               optional Linux GTK shell (dual panel + float-out; install dependencies yourself)
├── docs/                architecture, config notes
├── bin/                 llama.cpp binaries (download them yourself)
└── models/              GGUF models (place them yourself)
```

## Tests

```bash
# on Linux / macOS there is usually only python3
python3 -m unittest discover -s tests -v
# on Windows you normally use python
python -m unittest discover -s tests -v
```

- **Pure-logic unit tests**: GGUF header parsing, one-click recommendation (KV / VRAM budget / offload / tps), paths and path escapes, config read/write, model slots and naming, trust policy, avatar storage, user profile not entering the context
- **API smoke tests**: spin up a temporary panel (random port + temporary conf/data) and check static pages, `state` / `tools` / `skins` / `sessions`, `fs/mkdir` / `fs/move`, 404 for the removed `tools/exec`, and unknown routes; real sessions are untouched
- Python standard library only — no pytest, internet or model files required. A few tests do start **loopback** servers, short-lived subprocesses (up to 30 s) and hardware-probe stubs; all local, no internet

## Known limitations

- Factory defaults are tuned for a single 8 GB GPU; for multi-GPU / large-VRAM / MoE use "One-click recommendation" to recalculate for your actual VRAM instead of applying the defaults directly
- The file tool `edit` accepts UTF-8 only (BOM allowed); convert GBK / ANSI files to UTF-8 first to avoid re-encoding the whole file
- Small models (below 7B) often get tool calls wrong; consider setting the trust level to Conservative
- Without SearXNG or a custom search API, web search relies on public Bing / 360 pages and can intermittently return irrelevant results (relevance checks and retries with reworded queries are already in place); a self-hosted SearXNG is the most stable choice
- Page rendering depends on a local Edge / chromium; it still works without one, but JS-heavy pages will not yield body text
- The Windows shell depends on the WebView2 runtime (usually included with Win10/11; setup checks for it)
- On Linux the default is the browser entry point with no native window; the optional GTK shell requires installing GTK3 / WebKit2 dependencies yourself (the installer doesn't handle it)

## About this repository

The repository contains **only source code and documentation**: no model weights, no llama.cpp binaries, no chat history, and no personal information.
Configuration uses the `scripts/llama.conf.example.ini` template, and all paths and model names are placeholders.

## Appearance and assets

The default appearance is a **white theme + blue accent** (for new users, and after "Reset" in Settings):

- Each model card can set its own theme colour / accent colour / chat background / avatar in the console's "Model appearance"; unconfigured cards fall back to "Settings → default theme / default accent"
- The repository **ships no chat background images**; backgrounds are uploaded per model card and stored locally under `panel/data`, never committed
- Icons: the default model icon is the bundled `web/skins/icons/default.png`; user and model avatars can be replaced

> The three early built-in skins (including the Qwen / DeepSeek backgrounds) were removed — they remain in git history; contact the author if anything infringes your rights.

## License

[MIT](LICENSE)
