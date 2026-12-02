# ZORO

**Personal AI Operating Companion for Windows 11.** ZORO is a desktop AI assistant that runs in
the background, shows a futuristic HUD dashboard, and talks to you in English, Hindi and Hinglish.
It understands, remembers and acts on your computer through a permissioned tool layer.

> **Status: Phase 1 (Foundation).** The desktop shell, dashboard, Python backend, live system
> telemetry, settings and Windows startup are built. AI, voice, computer control and personal data
> come in Phases 2–5. See [progress.md](progress.md) for what works today.

![ZORO icon](desktop/src-tauri/icons/128x128.png)

## Architecture at a glance

- **Desktop:** Tauri 2 (Rust) + React 19 + TypeScript. The Rust shell owns the tray, autostart and
  single instance, and starts and supervises the backend.
- **Backend:** Python 3.11+ with FastAPI, REST and a WebSocket on `127.0.0.1:8765`, secured by a
  per-launch token. Uses SQLite for memory.
- **AI (Phase 2):** Claude API for reasoning, and Ollama + Qwen 2.5 3B locally (sized for an RTX 2050 with 4 GB).
- **Voice (Phase 3):** faster-whisper, openWakeWord, Piper.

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
4. The bottom bar shows component health. Core and Memory DB are OK. Ollama is OK if it's running. Claude shows "Not configured" until you set a key. Voice shows "Not built yet".
5. Type a message: it goes to the backend over the WebSocket, and ZORO replies with a notice that
   answers arrive in Phase 2. This proves the round trip. ZORO isn't answering yet.
6. **Settings** (sliders icon) lets you turn on Start with Windows, start minimised, pick a language,
   reduce motion, and preview every reactor state.
7. Closing the window hides ZORO to the tray. Use the tray icon's **Quit ZORO** to exit, which also stops the backend.

### Build an installer

```powershell
cd desktop
npm run tauri build      # produces src-tauri\target\release\bundle\nsis\ZORO_0.1.0_x64-setup.exe
```

In Phase 1, the installed app still runs the backend from this repository's `backend\.venv`, so
keep the repo where it was built. You can also set `ZORO_BACKEND_DIR` / `ZORO_PYTHON`. A
self-contained backend is planned (see ARCHITECTURE.md §6).

### Start with Windows

Turn on **Settings → Startup → Start with Windows**. This adds a per-user entry under
`HKCU\Software\Microsoft\Windows\CurrentVersion\Run` that launches ZORO with `--autostart`.
Turning it off removes the entry. Enable it from the **installed** app, not from `dev.ps1`;
otherwise the entry points at the debug build.

## Configuration

Copy `backend\.env.example` to `backend\.env`. All variables are optional:

| Variable | Default | Purpose |
|---|---|---|
| `ZORO_PORT` | `8765` | Backend port (loopback only) |
| `ZORO_DATA_DIR` | `%LOCALAPPDATA%\ZORO` | Database, logs, runtime files |
| `ZORO_LOG_LEVEL` | `INFO` | |
| `ZORO_OLLAMA_URL` | `http://127.0.0.1:11434` | |
| `ANTHROPIC_API_KEY` | unset | Claude API key, used from Phase 2. A Claude Pro subscription does not include API access |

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
.\scripts\verify.ps1               # everything
cd backend;  .\.venv\Scripts\python -m pytest
cd desktop;  npm test
```

## Security model (Phase 1)

- The backend binds to loopback only and refuses any other host.
- Every API call and WebSocket needs a random token generated at each launch. The token is shared
  with the UI through the Rust shell, never through a URL you could bookmark.
- An Origin allow-list blocks web pages in your browser from reaching the API.
- Secrets and tokens are redacted from logs, and access logging is disabled.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): design, module responsibilities, protocols, risks
- [progress.md](progress.md): what works, what doesn't, what's next
- [CHANGELOG.md](CHANGELOG.md)
