# ZORO

**Personal AI Operating Companion for Windows 11.** ZORO is a desktop AI assistant that runs in
the background, shows a futuristic HUD dashboard, and talks to you in English.
It understands, remembers and acts on your computer through a permissioned tool layer.

> **Status: Phase 3 (voice) code complete; not yet run with real audio hardware.** Phase 1 built the desktop shell, dashboard, backend, telemetry, settings and Windows startup. Phase 2 added streaming local-first chat, optional cloud providers, memory and safe read-only tools. Phase 3 adds voice: push-to-talk, hands-free conversation, local speech recognition and speech output, and an interruptible reply. **There is no "Hey Zoro" wake-word model yet**; push-to-talk does not need one.
> Computer control and personal data come in Phases 4–5. See [progress.md](progress.md) for what has been verified, and [VOICE.md](VOICE.md) for voice.

![ZORO icon](desktop/src-tauri/icons/128x128.png)

## Architecture at a glance

- **Desktop:** Tauri 2 (Rust) + React 19 + TypeScript. The Rust shell owns the tray, autostart and
  single instance, and starts and supervises the backend.
- **Backend:** Python 3.11+ with FastAPI, REST and a WebSocket on `127.0.0.1:8765`, secured by a
  per-launch token. Uses SQLite for memory.
- **AI (Phase 2):** local-first. Ollama + Qwen 2.5 3B by default (sized for an RTX 2050 with 4 GB), with
  optional Groq, Gemini, OpenRouter, Claude API or any OpenAI-compatible server. Cloud and paid use
  each need an explicit opt-in.
- **Voice (Phase 3):** faster-whisper (speech to text), Piper (speech output), openWakeWord (wake word, needs a model you train). All local, all optional extras. See [VOICE.md](VOICE.md).

Full design, hardware budget and risk analysis: [ARCHITECTURE.md](ARCHITECTURE.md).

## Requirements (target machine)

| Tool | Version | Check |
|---|---|---|
| Windows | 11 | |
| Python | 3.11 or 3.12 (3.12 recommended) | `py -3.12 --version` |
| Node.js | 20 LTS or newer | `node --version` |
| Rust | stable (MSVC toolchain) | `rustc --version` |
| Visual Studio C++ Build Tools | 2022, "Desktop development with C++" | needed by Rust/Tauri |
| WebView2 | ships with Windows 11 | |
| Ollama | optional in Phase 1 | `ollama --version` |

## First-time setup

```powershell
git clone https://github.com/dhrv9023/ZORO.git
cd ZORO
.\scripts\setup.ps1      # creates backend\.venv, installs Python + npm dependencies
.\scripts\setup.ps1 -Voice # ...and the optional voice packages (see VOICE.md)
.\scripts\verify.ps1     # lint, type-check, all tests, live backend smoke test, cargo check
```

`setup.ps1` only touches the repository. It installs nothing system-wide and changes no PATH or registry entries.

If PowerShell blocks the scripts, allow local scripts for your user once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

## Running ZORO

```powershell
.\scripts\dev.ps1                 # development mode: Vite + Tauri; the shell starts the backend itself
.\scripts\dev.ps1 -BackendOnly    # just the Python backend, logs in this console
```

The first `dev.ps1` run compiles the Rust shell, which takes a few minutes. Later runs take seconds.

What you should see:

1. The ZORO window opens with the animated reactor in **Standing by**.
2. The top-right pill turns **Online** within a few seconds, once the backend is up.
3. The left panel shows live CPU (with history), memory, GPU (RTX 2050 VRAM and temperature), disk, battery and uptime.
4. The bottom bar shows component health. Core and Memory DB are OK. Ollama is OK if it's running
   and the model is pulled; otherwise it shows the `ollama pull` command. Cloud AI shows "Not configured"
   while ZORO is in local-only mode. Voice shows "Not built yet".
5. Type a message in English. ZORO streams a reply from the local model. Badges
   show the model and **Local**, and tool use appears as a line ("Checked system status"). **Stop**
   interrupts a reply. **History** and **New chat** manage saved conversations. If Ollama isn't
   running, ZORO says so instead of answering.
6. **Settings** (sliders icon) lets you turn on Start with Windows, start minimised, pick a language,
   reduce motion, and preview every reactor state. **AI mode**, providers, keys, budget and memories
   are there too (see [AI providers](#ai-providers-phase-2)).
7. Closing the window hides ZORO to the tray. Use the tray icon's **Quit ZORO** to exit, which also stops the backend.

### Build an installer

```powershell
cd desktop
npm run tauri build      # produces src-tauri\target\release\bundle\nsis\ZORO_0.3.0_x64-setup.exe
```

The installed app still runs the backend from this repository's `backend\.venv`, so
keep the repo where it was built. You can also set `ZORO_BACKEND_DIR` / `ZORO_PYTHON`. A
self-contained backend is planned (see ARCHITECTURE.md §6).

### Start with Windows

Turn on **Settings → Startup → Start with Windows**. This adds a per-user entry under
`HKCU\Software\Microsoft\Windows\CurrentVersion\Run` that launches ZORO with `--autostart`.
Turning it off removes the entry. Enable it from the **installed** app, not from `dev.ps1`;
otherwise the entry points at the debug build.

## AI providers (Phase 2)

ZORO starts in **local-only** mode: every answer comes from Ollama on this PC, and nothing is sent
online. Every cloud provider is optional.

| Provider | What you need | Default cost |
|---|---|---|
| Ollama (local) | `ollama pull qwen2.5:3b` (`qwen3:4b` is an alternative to benchmark) | Free |
| Groq | API key from console.groq.com | Free tier (rate-limited) |
| Google Gemini | API key from aistudio.google.com | Counted at list price within the rupee limit. **Google may use free-tier prompts to improve its products** |
| OpenRouter | API key from openrouter.ai | Only `:free` models unless you pick a paid one |
| Claude API | API key from console.anthropic.com (**not** included in Claude Pro) | Paid per token |
| Custom | Any OpenAI-compatible server (LM Studio, llama.cpp, vLLM…) | Blocked until you declare its billing |

To use a cloud provider:

1. Open Settings → **Cloud providers** and paste the key. It's stored in Windows Credential Manager
   and never shown again. You can also store it from a terminal with
   `backend\.venv\Scripts\python -m zoro keys set groq`, or set it as an environment variable.
2. Switch the provider on, and use **Test connection** to check the key.
3. Change **AI mode** to Hybrid (recommended), Automatic, Cloud first or Pinned. The first time, ZORO shows what will be
   sent and each provider's privacy terms, and asks for your consent.

Paid models stay blocked until you turn on **Allow paid models**. Before every paid request, ZORO
checks this month's spend plus that request's worst-case cost against your monthly limit
(₹150 unless you change it, never above ₹200). A model with an unknown price is never called, and when a provider fails ZORO never
switches you to a paid one on its own. Every reply shows which provider and model answered, and
whether it ran locally or in the cloud.

## Voice (Phase 3)

Voice is another way into the same assistant: speech is turned into text on this PC and goes through the
same AI layer as typed chat, so memory, routing, the budget and permission rules all still apply. The reply
is read aloud as it streams, and you can interrupt it.

1. Install the packages: `.\scripts\setup.ps1 -Voice`.
2. Download a speech model when you are ready (nothing downloads by itself): Settings → Voice → Download model,
   or `backend\.venv\Scripts\python -m zoro voice download-stt small` (about 485 MB).
3. Add an English Piper voice (`.onnx` + `.onnx.json`; `en_US-ljspeech-medium` is the tested default) to `%LOCALAPPDATA%\ZORO\voices`. ZORO lists only voices that are really there.
4. Settings → Voice → **Enable voice (microphone)**, then click the microphone or press **Ctrl+Shift+Space** (tap to start/stop, or hold to talk). **Esc** cancels or silences ZORO.

The microphone is closed unless voice is on, a red indicator shows whenever it is open, audio is never saved
or sent anywhere. Voice is English only for now.
**"Hey Zoro" needs a model you train yourself**: until then, push-to-talk and continuous conversation are the
ways in. Full guide, API, settings, privacy, troubleshooting and the Victus checklist: [VOICE.md](VOICE.md).

## Configuration

Copy `backend\.env.example` to `backend\.env`. All variables are optional:

| Variable | Default | Purpose |
|---|---|---|
| `ZORO_PORT` | `8765` | Backend port (loopback only) |
| `ZORO_DATA_DIR` | `%LOCALAPPDATA%\ZORO` | Database, logs, runtime files |
| `ZORO_LOG_LEVEL` | `INFO` | |
| `ZORO_OLLAMA_URL` | `http://127.0.0.1:11434` | |
| `ANTHROPIC_API_KEY` | unset | Claude API key (overrides Credential Manager). A Claude Pro subscription does not include API access |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | unset | Gemini key |
| `GROQ_API_KEY` | unset | Groq key |
| `OPENROUTER_API_KEY` | unset | OpenRouter key |
| `ZORO_CUSTOM_API_KEY` | unset | Key for a custom OpenAI-compatible server (often not needed) |

A key in the environment or `.env` only makes the provider *available*. It's still unused until you
switch it on and allow cloud AI in Settings.

Logs are written to `%LOCALAPPDATA%\ZORO\logs\zoro.log`, with secrets redacted.

### Browser-only UI development

To iterate on the UI in a normal browser without the Tauri shell:

```powershell
$env:ZORO_API_TOKEN = 'dev-only-token-123456'; .\scripts\dev.ps1 -BackendOnly
# second terminal
cd desktop; $env:VITE_ZORO_TOKEN = 'dev-only-token-123456'; npm run dev   # open http://localhost:1420
```

Settings → Start with Windows is unavailable in this mode.

## Tests

```powershell
.\scripts\verify.ps1               # everything offline (no network, no keys needed)
.\scripts\verify.ps1 -Live         # also real providers: local Ollama plus any cloud keys in the environment
cd backend;  .\.venv\Scripts\python -m pytest
cd desktop;  npm test
.\scripts\verify-voice.ps1 -Tests          # voice engines, devices and tests (add -Hardware to try the mic and speaker)
```

Live tests (`pytest -m live`) send one tiny prompt to each provider that has a key in the
environment. They use free tiers and free models only. The paid Claude test also needs
`ZORO_LIVE_PAID=1` and costs a fraction of a cent.

## Security model

- The backend binds to loopback only and refuses any other host.
- Every API call and WebSocket needs a random token generated at each launch. The token is shared
  with the UI through the Rust shell, never through a URL you could bookmark.
- An Origin allow-list blocks web pages in your browser from reaching the API.
- Secrets and tokens are redacted from logs, and access logging is disabled.
- API keys live in Windows Credential Manager and are write-only through the API. They never reach
  the UI, the database, WebSocket events or logs.
- Cloud AI needs recorded consent, and paid AI needs a separate opt-in plus a budget.
- Memories that look like passwords, keys, PINs, card numbers or ID numbers are refused.
- AI tools are limited to reading system status and time, managing ZORO's own memory, and opening and arranging
  the windows of a fixed list of applications when you ask. There is no shell, code execution, file writing,
  typing, clicking or closing of apps. Voice cannot change that: a spoken request goes
  through the same tool checks.
- Voice is off until you turn it on, runs locally, never writes audio to disk, never logs transcripts, and
  needs the same token as everything else ([VOICE.md](VOICE.md#10-privacy-and-security)).

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): design, module responsibilities, protocols, risks
- [VOICE.md](VOICE.md): voice install, models, API and WebSocket reference, privacy, troubleshooting, Victus checklist
- [progress.md](progress.md): what works, what doesn't, what's next
- [CHANGELOG.md](CHANGELOG.md)
