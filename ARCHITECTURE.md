# ZORO — System Architecture

> Personal AI Operating Companion for Windows 11.
> Target machine: HP Victus 15, AMD Ryzen 5, NVIDIA RTX 2050 (4 GB VRAM), 16 GB RAM.

This document is the source of truth for how ZORO is put together. Sections marked
**(implemented)** exist in the codebase; everything else is the agreed design for later phases.

---

## 1. Design principles

1. **Real or absent.** A feature is either working and verifiable, or it is visibly labelled
   as not yet available. No mock data is ever shown as real.
2. **The LLM never executes directly.** Models propose tool calls. A registered tool layer
   validates them, checks permissions, executes them, and verifies the result.
3. **Local-first, cloud-when-useful.** Ollama handles cheap or offline work. Claude handles
   reasoning that needs to be right.
4. **Fits the hardware.** 4 GB of VRAM is the binding constraint. Every model choice is sized to it.
5. **Loopback only.** The backend binds to `127.0.0.1` and requires a per-launch token.
   Nothing listens on the network.

---

## 2. Environment evaluation (Phase 1 audit)

### 2.1 Machines

| | Development machine (office) | Target machine (home) |
|---|---|---|
| CPU | Intel i5-6440HQ (4C/4T) | AMD Ryzen 5 |
| RAM | 7.9 GB | 16 GB |
| GPU | Intel HD 530 | NVIDIA RTX 2050, 4 GB VRAM |
| Toolchain | Git 2.56 only (no Python, Node, Rust, MSVC or Ollama) | Python, Node, Rust/Cargo, MSVC, Ollama (reported installed) |
| Free disk | C: 62.9 GB, D: 81.9 GB | — |

ZORO is **written** on the office machine and **built, run and tested** on the home machine.
`scripts/verify.ps1` checks the toolchain and runs every automated test on the target.

### 2.2 Hardware budget on the target (RTX 2050, 4 GB VRAM, 16 GB RAM)

| Component | Model | VRAM | RAM | Notes |
|---|---|---|---|---|
| Speech-to-text | faster-whisper `small` (int8_float16) | ~1.0 GB | ~0.5 GB | `medium` (~2.0 GB) is possible when Ollama is unloaded |
| Local LLM | Qwen 2.5 3B Instruct (Q4_K_M) | ~2.3 GB | ~0.5 GB | Fits fully on GPU together with Whisper `small` |
| Wake word | openWakeWord (ONNX, CPU) | 0 | ~50 MB | Continuous, about 1–3 % CPU |
| TTS | Piper (ONNX, CPU) | 0 | ~100 MB | Faster than real time on the Ryzen 5 |
| Desktop UI | Tauri / WebView2 | ~shared | ~150–250 MB | WebView2, not a bundled Chromium |
| Backend | Python / FastAPI | 0 | ~80–150 MB | |

**Conclusions**

- A 7B model (Qwen 2.5 7B Q4 ≈ 4.7 GB) does **not** fit in 4 GB VRAM. Ollama would split it
  between GPU and CPU and run at about 3–6 tokens per second. That is too slow for conversation,
  so the default local model is **3B**. 7B stays an opt-in "quality" setting.
- Whisper and Ollama compete for VRAM. The voice engine (Phase 3) asks Ollama to unload its
  model (`keep_alive: 0`) before a large transcription when VRAM is tight. It reads free VRAM
  from `nvidia-smi`, which the Phase 1 health monitor already uses.
- 16 GB of RAM is enough. The whole stack is expected to stay under 4 GB of system RAM.

### 2.3 Technical risks

| Risk | Impact | Mitigation |
|---|---|---|
| **No pretrained "Hey Zoro" wake-word model.** openWakeWord ships models like "hey jarvis", not custom phrases. | Wake word won't work out of the box | Train a custom model with openWakeWord's synthetic-data pipeline (needs Linux, Colab or WSL). Push-to-talk works in the meantime. |
| **Hinglish / Roman-Hindi transcription.** Whisper tends to emit Devanagari for Hindi audio, or to translate. It has no "Roman Hindi" output mode. | Transcripts may not match how the user types | Keep the raw transcript and the detected language. Pass both to the LLM, which understands Devanagari and Roman Hindi equally well. Test on a recorded Hinglish corpus. |
| **Hindi TTS quality.** Piper's Hindi voices are limited, and mixed-script Hinglish sentences can be mispronounced. | Robotic Hindi speech | Route Hindi and English text segments to their own voices. Keep a premium TTS service (e.g. ElevenLabs) as an optional paid backend. |
| **VRAM contention** (Whisper + Ollama + game or browser GPU use) | OOM errors, slow responses | Check free VRAM before loading. Fall back to CPU int8 Whisper. Use Claude when the local model can't load. |
| **Python sidecar packaging.** Tauri bundles the Rust app, not the Python environment. | The installer alone won't run the backend | Phase 1 launches the backend from the repo's `.venv` (fine for a personal machine). A later phase freezes the backend with PyInstaller as a Tauri `externalBin` sidecar. |
| **Localhost exposure.** Any local process, or a web page in a browser, can reach `127.0.0.1`. | Remote triggering of tools (critical once Phase 4 adds computer control) | Per-launch random API token, an Origin allow-list, a loopback-only bind, and no access logging of query strings. **(implemented)** |
| **UI automation fragility** (pywinauto/PyAutoGUI against changing app UIs) | Flaky workflows | Prefer direct APIs (`os.startfile`, the shell, COM, Playwright) over pixel automation. Verify every action after it runs. |
| **Google OAuth for Calendar and Gmail** | Setup friction, token storage | Desktop OAuth flow. Refresh tokens kept in Windows Credential Manager (`keyring`), never in SQLite. |

### 2.4 Dependency compatibility notes

- **Python 3.11 or 3.12** is recommended. faster-whisper (CTranslate2), openWakeWord
  (onnxruntime) and Piper have reliable Windows wheels for these versions. `pyproject.toml`
  requires ≥ 3.11.
- faster-whisper on GPU needs the CUDA 12 runtime and cuDNN 9. These are pip-installable
  (`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`), so no system CUDA toolkit is needed. This is handled in Phase 3.
- Tauri 2 on Windows needs the MSVC C++ build tools and WebView2. WebView2 ships with Windows 11.
- The JavaScript Tauri packages (`@tauri-apps/*`) and the Rust crates (`tauri*`) must share the
  same major.minor version. Both are declared as "latest 2.x", so a fresh install resolves them together.

### 2.5 Cost considerations

| Item | Cost |
|---|---|
| Tauri, React, FastAPI, Ollama, Qwen, faster-whisper, openWakeWord, Piper, SQLite, Playwright | Free / open source |
| Claude API (separate from a Claude Pro subscription, which does **not** include API access) | Pay per token |
| Google Calendar / Gmail APIs | Free within personal quotas |
| Weather (Open-Meteo) | Free, no key |

Claude pricing (per million tokens, input/output): **Claude Opus 5.5 `claude-opus-5-5`: $4 / $20**.
**Claude Haiku 5.5 `claude-haiku-5-5`: $0.10 / $0.50**.

Indicative monthly cost for a personal assistant: 50 Claude requests a day at about 6K input and
800 output tokens each, on Opus 5.5 with prompt caching on the stable system prompt and tool
list. That comes to about $40–55 a month. Most cheap traffic (intent classification, small talk)
goes to the local Qwen model or to Haiku 5.5, which costs well under $1 a month at this volume.
Phase 2 adds a monthly budget guard that tracks `usage` from every response and switches to local
models when the budget is reached.

---

## 3. System overview

```
┌──────────────────────────── ZORO Desktop (Tauri 2) ───────────────────────────┐
│  Rust shell                         │  React + TypeScript UI (WebView2)         │
│  • spawns / supervises backend      │  • Reactor visualiser (state-driven)      │
│  • system tray, close-to-tray       │  • telemetry, conversation, status bar    │
│  • autostart (HKCU Run key)         │  • settings                               │
│  • single-instance guard            │                                           │
│  • exposes backend_info (port+token)│                                           │
└───────────────┬─────────────────────┴───────────────┬───────────────────────────┘
                │ spawn + parent-PID watchdog          │ HTTP (REST) + WebSocket
                │                                      │ 127.0.0.1:8765, Bearer token
┌───────────────▼──────────────────────────────────────▼───────────────────────────┐
│                         ZORO Backend (Python, FastAPI)                            │
│                                                                                   │
│  api/        REST routes, WebSocket hub, auth                                     │
│  core/       state machine, event bus, (P2) orchestrator, planner, verifier       │
│  intelligence/ (P2) model router, Claude client, Ollama client, prompts           │
│  voice/      (P3) audio I/O, wake word, push-to-talk, STT, TTS                    │
│  memory/     SQLite database, settings store, (P2) conversations, long-term memory│
│  execution/  (P4) tool registry, Windows/app/file/browser/terminal tools          │
│  personal/   (P5) calendar, gmail, weather, reminders, briefings                  │
│  security/   API token, log redaction, (P4) permissions, audit, emergency stop    │
│  system/     health monitor, hardware telemetry                                   │
└───────────────────────────────────────────────────────────────────────────────────┘
          │ SQLite (%LOCALAPPDATA%\ZORO\data\zoro.db)       │ HTTP
          ▼                                                 ▼
     local storage                                   Ollama :11434 / Claude API
```

### 3.1 Runtime layout on disk

```
%LOCALAPPDATA%\ZORO\
  data\zoro.db           SQLite database (settings; later conversations, memory, tasks)
  logs\zoro.log          rotating backend log (5 MB × 5), secrets redacted
  runtime\backend.json   {port, token, pid} for the current backend process
```

Override the location with `ZORO_DATA_DIR`.

---

## 4. Module responsibilities

### A. Desktop interface (`desktop/`) **(implemented: Phase 1 scope)**

| Area | Responsibility |
|---|---|
| `src-tauri/src/lib.rs` | Starts the backend (or attaches to one already running), waits for it to be ready, reads `runtime/backend.json`, and serves `backend_info` to the UI. Also handles the tray, close-to-tray, autostart (`--autostart` flag), single instance, and killing the backend on exit. |
| `src/lib/backend.ts` | Resolves the backend address and token. Provides a typed REST client. |
| `src/lib/useZoro.ts` + `store.ts` | Connection lifecycle and WebSocket reconnect (exponential backoff). A pure reducer applies server events. |
| `src/components/Reactor.tsx` | Animated SVG reactor with states `idle`, `listening`, `thinking`, `speaking`, `executing` and `error`. It accepts an audio `level` (0–1) for Phase 3. |
| `TelemetryPanel`, `ConversationPanel`, `StatusBar`, `TopBar`, `SettingsPanel` | Dashboard sections. Each shows only real data, or says plainly that something isn't available yet. |

### B. Core (`backend/zoro/core/`)

- **(implemented)** `state.py`: the assistant state machine. It publishes `state` events.
- **(implemented)** `events.py`: an in-process async pub/sub bus. Each WebSocket gets a bounded
  queue, and the oldest event is dropped when a slow client falls behind.
- *(P2)* `orchestrator.py`: request → intent → plan → tool calls → verification → response.
- *(P2)* `context.py`: assembles the working context: recent turns, relevant memories, active project, time and locale.

### C. Intelligence (`backend/zoro/intelligence/`), Phase 2

- **Model router.** Rules first, then a cheap classifier:
  - Local Qwen 2.5 3B handles greetings and small talk, intent classification, slot extraction
    (time, app name), and simple system questions ("how much RAM is free").
  - Claude Opus 5.5 handles multi-step plans, tool selection with three or more tools, analysis
    of documents, email or projects, and anything where the local model's confidence is low.
  - When offline or Claude is unavailable, everything goes to local, and the user is told when an
    answer may be weaker.
- **Claude client.** Official `anthropic` Python SDK, streaming, adaptive thinking, and tool use
  with `strict: true`. Uses the server-side refusal `fallbacks` and prompt caching on the system
  prompt and tool definitions. The API key is read from Windows Credential Manager or the environment, never sent to the UI and never logged.
- **Ollama client.** `/api/chat` with `keep_alive` management for VRAM.
- **Multilingual handling.** The user's text goes to the model unchanged: Devanagari, Roman Hindi
  or mixed. The system prompt tells ZORO to reply in the user's language and script. A
  lightweight detector (script ratio plus a Roman-Hindi lexicon) sets `language` on each turn for
  TTS voice routing and analytics. Nothing is translated to English internally.

### D. Voice (`backend/zoro/voice/`), Phase 3

The pipeline is mic (sounddevice, 16 kHz mono) → ring buffer → openWakeWord or push-to-talk
hotkey → VAD end-pointing → faster-whisper, which returns `{text, language, segments}` → core.
The response then goes to a language-segmented Piper TTS → audio out. Barge-in stops playback
when the user speaks or presses the hotkey. The frontend gets `audio.level` events for the
reactor's listening and speaking animations.

### E. Memory (`backend/zoro/memory/`)

- **(implemented)** `database.py`: a SQLite connection with WAL and versioned migrations (`PRAGMA user_version`).
- **(implemented)** `settings_store.py`: validated, typed user settings.
- *(P2)* `conversations`, `messages`: short-term conversation history with configurable retention.
- *(P2)* `memories`: durable facts with `kind` (preference | project | decision | event), `source` and `confidence`, retrieved by keyword (FTS5) first and by embeddings later.
- *(P5)* `tasks`, `reminders`, `projects`.
- Secrets are **never** stored here. Credentials go to Windows Credential Manager via `keyring`.

### F. Execution (`backend/zoro/execution/`), Phase 4

- **Tool registry.** Every tool declares a name, a JSON schema, a risk level (`routine` |
  `sensitive` | `destructive`), a timeout and a `verify()` function.
- The LLM can only call registered tools. There is no raw shell tool. A `run_command` tool runs
  only allow-listed command templates.
- Planned tools: launch app, open URL, search files, read file (allow-listed roots), move/rename
  (with undo journal), system info, Playwright browser actions, window focus (pywinauto).

### G. Personal intelligence (`backend/zoro/personal/`), Phase 5

Google Calendar and Gmail use OAuth desktop flow, Open-Meteo provides weather, and APScheduler
handles reminders and the morning briefing. A notification bridge pushes alerts to the UI and to
Windows toast notifications.

### H. Security (`backend/zoro/security/`)

- **(implemented)** `tokens.py`: a 256-bit random API token per launch, compared in constant time.
  Accepted as a `Bearer` header (REST) or a `token` query parameter (WebSocket, because browsers
  can't set WebSocket headers).
- **(implemented)** `redaction.py`: a log filter that masks registered secrets and anything shaped like an API key.
- **(implemented)** Origin allow-list for CORS and WebSocket. The bind is restricted to loopback
  (anything else is rejected at config load). Uvicorn access logging is off, so tokens in query
  strings are never written.
- *(P4)* Permission policy (auto / ask / always-confirm per risk level), an append-only audit
  log, an emergency stop (a global hotkey plus a UI button that cancels running tools and
  silences voice), and execution timeouts.

### I. System health (`backend/zoro/system/`) **(implemented)**

Real CPU, memory, disk (system drive), battery, uptime and backend-process telemetry via `psutil`.
On NVIDIA machines it also reads GPU utilisation, VRAM and temperature via `nvidia-smi`. Component
health covers the database, Ollama reachability and version, whether the Claude API key is
configured, and the voice engine (reported as not implemented).

---

## 5. Communication

### 5.1 Startup sequence **(implemented)**

1. Windows starts `ZORO.exe --autostart`. The registry entry is created by the autostart plugin when the user turns it on.
2. The Rust shell enforces a single instance. On a manual launch it shows the window straight away. On autostart it leaves the window hidden until the UI has read the `start_minimised` setting.
3. The Rust shell checks `127.0.0.1:8765`. If nothing is listening, it starts
   `backend\.venv\Scripts\python.exe -m zoro` with no console window and
   `ZORO_PARENT_PID=<tauri pid>`.
4. The backend sets up logging, refuses to start if the port is taken, writes
   `runtime/backend.json` with a fresh token, opens and migrates SQLite, starts the metrics loop
   and the parent watchdog, and begins listening.
5. The Rust shell sees the port open and reads `backend.json`. `backend_info` changes from `starting` to `ready`.
6. The UI fetches settings and status, opens the WebSocket, and receives `hello` with the current state and metrics.
7. The backend exits by itself within about 2 s if the Tauri process disappears (watchdog). On a normal quit, Rust kills it.

### 5.2 REST API (`/api`, Bearer token unless noted)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | **No auth.** Liveness check: `{status, version, uptime_s}` |
| GET | `/api/status` | Assistant state plus component health |
| GET | `/api/system/metrics` | Latest telemetry snapshot |
| GET | `/api/settings` | User settings |
| PATCH | `/api/settings` | Partial update. Unknown keys and invalid values are rejected with 422 |

### 5.3 WebSocket (`/ws?token=…`)

| Direction | `type` | Payload |
|---|---|---|
| server → UI | `hello` | `{version, state, metrics}` |
| server → UI | `state` | `{state, detail}` |
| server → UI | `system.metrics` | metrics snapshot, every 2 s while a client is connected |
| server → UI | `chat.response` | `{reply_to, text, kind}`. In Phase 1, `kind="system"` explains that the AI engine arrives in Phase 2 |
| server → UI | `pong`, `error` | |
| UI → server | `ping` | |
| UI → server | `chat.message` | `{id, text}` (1–4000 chars) |

---

## 6. Technology choices

| Concern | Choice | Why |
|---|---|---|
| Desktop shell | Tauri 2 | Small footprint (WebView2), Rust-level OS integration, official tray, autostart and single-instance plugins |
| UI | React 19 + TypeScript + Vite | Typed, fast HMR. No UI kit, because the HUD look is custom CSS/SVG |
| Fonts | Chakra Petch (display), Inter (body), bundled via Fontsource | Work offline, no CDN |
| Backend | Python 3.11+/FastAPI/Uvicorn | The AI and voice ecosystem is Python-native. FastAPI has typed routes plus WebSockets |
| Config | pydantic-settings (`ZORO_*` env, `backend/.env`) | Validated, typed |
| Telemetry | psutil, nvidia-smi | No admin rights required |
| Storage | SQLite (stdlib `sqlite3`) | Zero ops. WAL for concurrent reads |
| Tests | pytest + Starlette TestClient; Vitest + Testing Library | |

**Changes from the brief, with reasons**

- **Default local model is Qwen 2.5 3B, not 7B**, because of 4 GB VRAM (§2.2).
- **Python sidecar is launched from the repo venv in Phase 1** instead of being frozen. Freezing
  (PyInstaller) is deferred until the dependency set stabilises in Phase 3, because rebuilding a
  frozen backend with CUDA libraries after every change is slow.
- **Wake word ships after push-to-talk** within Phase 3, because "Hey Zoro" needs custom training (§2.3).

---

## 7. Repository layout

```
ZORO/
  ARCHITECTURE.md  README.md  progress.md  CHANGELOG.md
  backend/
    pyproject.toml
    zoro/            api/ core/ memory/ security/ system/ (+ later: intelligence/ voice/ execution/ personal/)
    tests/
  desktop/
    package.json  vite.config.ts  index.html
    src/             components/ lib/ styles/ test/
    src-tauri/       Cargo.toml  tauri.conf.json  capabilities/  icons/  src/
  scripts/
    setup.ps1        create venv, install Python + npm deps
    dev.ps1          run ZORO in development mode
    verify.ps1       toolchain check + all automated tests
```

Packages for later phases are created when those phases start, not as empty placeholders.
