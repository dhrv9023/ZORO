# ZORO — System Architecture

> Personal AI Operating Companion for Windows 11. Phases 1–3 (shell, AI brain, voice) are written; see progress.md for what has been verified.
> Target machine: HP Victus 15, AMD Ryzen 5, NVIDIA RTX 2050 (4 GB VRAM), 16 GB RAM.

This document is the source of truth for how ZORO is put together. Sections marked
**(implemented)** exist in the codebase; everything else is the agreed design for later phases.

---

## 1. Design principles

1. **Real or absent.** A feature is either working and verifiable, or it is visibly labelled
   as not yet available. No mock data is ever shown as real.
2. **The LLM never executes directly.** Models propose tool calls. A registered tool layer
   validates them, checks permissions, executes them, and verifies the result.
3. **Local-first, cloud by explicit choice.** The default is `local_only` (Ollama). Cloud providers
   (Groq, Gemini, OpenRouter, Claude, custom) are all optional and need a key, a per-provider switch
   and recorded consent. Paid use needs a separate opt-in and is held to a monthly budget.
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
| **No pretrained "Hey Zoro" wake-word model.** openWakeWord ships models like "hey jarvis", not custom phrases. | Wake word won't work out of the box | Train a custom model with openWakeWord's synthetic-data pipeline (needs Linux, Colab or WSL). Push-to-talk works in the meantime. **Phase 3 status:** the adapter, gate, session and settings are built; no model exists, so wake-word mode reports itself unavailable. |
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

Claude pricing (per million tokens, input/output, Anthropic list prices checked 2026-12-02):
**Opus 5.5: $4 / $20**, **Sonnet 5.5: $2 / $10**, **Haiku 5.5: $0.10 / $0.50**, **Fable 5.2: $8 / $40**.
These four are the only prices built into ZORO (`intelligence/pricing.py`). OpenRouter prices come
from its live model list. Any other paid model needs prices you enter, or it is blocked.

**Default cost is $0.** The default mode is `local_only`. Groq is used on its free tier,
 and OpenRouter defaults to `:free` models. Paid calls need `allow_paid` (off by default)
and are checked before every request against the monthly limit (₹150 by default, at most ₹200), using
this month's spend plus the request's worst-case cost.

For reference: 50 Claude requests a day at about 6K input and 800 output tokens each would cost
around $40–55 a month on Opus 5.5 with prompt caching, but well under $1 a month on Haiku 5.5.
The limit therefore suits Haiku-class models.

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
│  core/       state machine, event bus                                             │
│  intelligence/ (P2) router, budget, orchestrator, 6 provider adapters, prompts    │
│  voice/      (P3) audio I/O, VAD, STT, TTS, wake word, VoiceManager               │
│  memory/     SQLite, settings, (P2) conversations, memories (FTS5), usage ledger  │
│  execution/  (P2) tool registry, routine tools; (P4) Windows/app/file/browser     │
│  personal/   (P5) calendar, gmail, weather, reminders, briefings                  │
│  security/   token, redaction, (P2) keystore, secret filter; (P4) permissions     │
│  system/     health monitor, hardware telemetry                                   │
└───────────────────────────────────────────────────────────────────────────────────┘
          │ SQLite (%LOCALAPPDATA%\ZORO\data\zoro.db)       │ HTTP
          ▼                                                 ▼
     local storage                Ollama :11434 / Groq · Gemini · OpenRouter · Claude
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

### C. Intelligence (`backend/zoro/intelligence/`) **(implemented: Phase 2)**

- **Providers** (`providers/`): six adapters share one streaming interface (`TextDelta`, `ToolCall`, `Usage` and `Finished` events) and one error taxonomy.
  - **Ollama**: native `/api/chat` with NDJSON streaming, `num_ctx` 8192 and `keep_alive`. Only one request runs at a time, because of the 4 GB of VRAM.
  - **Groq, OpenRouter and custom OpenAI-compatible servers**: the official `openai` SDK.
  - **Gemini**: `google-genai`, with automatic function calling off and thought signatures preserved.
  - **Claude**: the official `anthropic` SDK. The system prompt is cached and tools use `strict` mode. There is no `thinking` parameter (current models choose it themselves) and no server-side `fallbacks` (they would bypass the budget rules).
  - **Fake**: a scripted provider for tests.
- **Every provider is optional.** Cloud providers need a key, a per-provider switch, and consent recorded in the app. A key alone never enables anything.
- **Model choice** (`model_select.py`): your explicit model always wins. Otherwise a model is picked from the provider's **live** model list. No model ID is hardcoded. OpenRouter picks only `:free` models by default.
- **Pricing** (`pricing.py`) classes every call as `free`, `paid` or `unknown`:
  - Built-in prices are Anthropic's list prices only, checked 2026-12-02.
  - OpenRouter prices come from its live model list.
  - Gemini is always counted at Google's list price, whatever tier the key is on (4.3).
  - Groq is assumed to be on its free tier unless you declare it paid.
  - Custom endpoints are `unknown` until you declare them.
  - `unknown` is never called.
- **Router** (`router.py`), by mode:
  - `local_only`: Ollama only. This is the default.
  - `hybrid` (4.3): local; demanding questions go to Gemini, then local.
  - `auto`: fast questions go local, then cloud; deep questions go cloud, then local.
  - `cloud_preferred`: cloud, then local.
  - `pinned`: the pinned provider, then local.
- **Paid rules**: a paid model can only be the first candidate, and only with `allow_paid`. If any free provider was skipped because it was failing, there are no paid candidates at all. A failure therefore never silently moves the user to a paid provider.
- **Budget guard** (`budget.py`): before every request, including each tool round, it checks this month's paid spend plus the worst-case cost of the request against `monthly_budget_usd` (default $5). Actual cost goes to `usage_ledger`.
- **Circuit breaker**:
  - 3 consecutive transient failures pause a provider for 60 s.
  - A rate limit pauses it for `retry-after`.
  - A rejected key disables it until the key changes.
- **Orchestrator** (`orchestrator.py`):
  - Runs one turn at a time.
  - Timeouts: the first output within 90 s (local, including model load) or 30 s (cloud); gaps under 45 s; 240 s per turn.
  - Falls back to the next candidate **only before any text has streamed or any tool has run**.
  - Up to 4 tool rounds.
  - Cancelling keeps the partial text, saved as `cancelled`.
  - Text is batched about every 50 ms with sequence numbers.
- **Language** (`language.py`):
  - At least 30% Devanagari characters means Hindi.
  - Roman Hindi is recognised from strong and weak word lists.
  - A fixed language in Settings overrides detection.
  - The model replies in the user's script, and nothing is translated internally.
- **Context**: a system prompt that never changes (so it can be cached) and states honestly what ZORO can't do yet, plus a per-turn block with time, reply language, model location and up to 5 relevant memories. History is limited to about 4K tokens for the local model and 24K for cloud models.

### D. Voice (`backend/zoro/voice/`) **(implemented: Phase 3, not hardware-verified)**

Voice is another input and output for the existing assistant, not a second one. Full guide, protocol and
settings reference: [VOICE.md](VOICE.md).

| Module | Responsibility |
|---|---|
| `state.py` | The voice state machine: `disabled`, `idle`, `wake_word_listening`, `listening`, `recording`, `transcribing`, `thinking`, `speaking`, `interrupted`, `error`. Explicit transition table; an invalid transition raises and is rejected |
| `interfaces.py` | The engine protocols: audio backend, speech recognition, speech output, wake word. Everything else depends on these, so any engine can be replaced and tests need no hardware |
| `audio_devices.py` | PortAudio through `sounddevice`, imported lazily. Devices are stored by name; errors are mapped to actionable ones (permission, disconnect, no device, bad rate) |
| `audio_capture.py`, `vad.py` | A bounded 16 kHz microphone stream (drops its oldest audio rather than growing; falls back to 48 kHz) and a recorder: push-to-talk keeps everything from the first block, hands-free waits for speech with a pre-roll. Voice activity is adaptive energy, in audio time, so it is deterministic |
| `transcription.py` | faster-whisper engine: lazy load, CPU/CUDA with load- and run-time fallback (and the reason), language forcing, partial results, cancellation. Also the model store and the consent-gated, resumable downloader |
| `tts.py`, `speech.py`, `playback.py` | Piper engine (voices discovered from disk), reply-text cleaning and sentence chunking, language-aware voice choice, a pipeline that synthesises one sentence ahead, and a single-stream player that aborts mid-write |
| `wakeword.py` | openWakeWord adapter, 80 ms frame aggregation, and a gate (two consecutive frames over the threshold, then a cooldown). **No model ships**; without one the engine reports `not_configured` |
| `manager.py`, `session.py` | `VoiceManager`: owns the state machine, runs push-to-talk, continuous and wake-word sessions, follows AI turns on the event bus and speaks them, handles interruption, confirm/retry, errors and timings |
| `fakes.py` | Deterministic stand-ins for every engine, used only by tests |

**Decisions**

- **Capture and playback happen in the backend**, not in the browser. The WebView never sees audio, so there is no
  audio transport over the WebSocket to bound, and no microphone permission prompt inside the app: Windows'
  "let desktop apps access your microphone" setting governs the backend process. The UI sends commands and
  receives events only.
- **One brain.** A transcript goes to `Orchestrator.start()` exactly like typed text. The manager subscribes to the
  same event bus the UI uses, and reads `chat.delta` for its own turn to speak. Routing, budget, consent and tools
  are untouched, and voice cannot change those settings.
- **Cancellation is scoped.** Each activity has its own `CancelToken`. Interrupting speech aborts the speaker
  stream and synthesis; it cancels the AI turn only if voice started it, by turn id, so a typed turn is never
  cancelled by voice.
- **The microphone is closed while ZORO thinks and speaks** in hands-free modes, so it cannot hear itself. Talking
  over ZORO is an opt-in that keeps a second, listen-only stream open.
- **Optional engines never break chat.** A missing package or model produces a `voice.error` and an `unavailable`
  engine status with the next step; the manager catches its own task failures.
- **Estimates are labelled.** Model sizes and memory needs are documentation figures; only on-disk size and the
  timings the manager measures are shown as facts.

### E. Memory (`backend/zoro/memory/`)

- **(implemented)** `database.py`: a SQLite connection with WAL and versioned migrations (`PRAGMA user_version`).
- **(implemented)** `settings_store.py`: validated, typed user settings.
- **(implemented, P2)** `conversations.py`: conversation and message history with provider, model, local/cloud and tool summary on each reply. API-key-shaped text is masked before storage.
- **(implemented, P2)** `memories.py`: durable facts (`fact` | `preference` | `note`, source `assistant` | `user`) with FTS5 **trigram** search, so substrings match in English, Devanagari and Roman Hindi. Anything that looks secret is refused, at most 500 characters each and 2,000 in total. Embedding search may come later.
- **(implemented, P2)** `usage.py`: the usage ledger behind the monthly paid-spend budget.
- **(implemented, P2)** `provider_settings.py`: per-provider preferences. `retention.py` purges conversations older than `history_retention_days` (default 90) every 6 hours.
- *(P5)* `tasks`, `reminders`, `projects`.
- Secrets are **never** stored here. Credentials go to Windows Credential Manager via `keyring`.

### F. Execution (`backend/zoro/execution/`): registry in Phase 2, computer control in Phase 4

- **(implemented, P2)** `registry.py`: each tool has a Pydantic argument model (extra fields forbidden;
  arguments sent to a tool that takes none are discarded), a
  strict JSON schema (all arguments required, no extra properties), a declared permission, whether it is
  idempotent, a timeout and optionally a check of its effect. Sensitive tools are refused unless the
  registry was created to accept them; ZORO's own registry is not. Errors never
  echo argument values, and the log records only the tool name, success and duration.
- **(implemented, P2)** Tools: `get_system_status`, `get_datetime`, `remember`, `search_memory`,
  `list_recent_conversations`. None of them run shell commands, run code or write files.
- **(implemented, P4.1)** The Action Engine, `backend/zoro/actions/`. Every tool call passes through it:
  - **Two signals.** `intelligence/intent.py` classifies the user's message by sentence structure, without a
    model. A side effect needs a confident *action* there **and** a valid proposal from the model. Unclear
    requests, and anything containing a negation next to a command, are asked about instead.
  - **Permissions** (`permissions.py`). `read_only` runs for questions and chat, `reversible` only if the policy
    also names the tool, `sensitive` only with the user's approval.
  - **Approval** is bound to a hash of the tool and every argument, expires (5 minutes to answer, 60 seconds to
    use) and is used up in the same transaction that starts the action. It is given only through
    `POST /api/actions/{id}/approve`; a chat message or a model cannot approve.
  - **States** (`model.py`): created → planning → (awaiting_approval) → ready → running → verifying → completed,
    partially_completed, failed or unknown; cancelled only before running. Every change goes through
    `ActionStore._move`, which applies the rules and writes the history entry in one transaction.
  - **Outcome.** A side effect is *completed* only after an independent check. A timeout, crash or missing check
    is *unknown*, is never retried, and can be looked at again with `reconcile`. Reads have nothing to verify and
    are recorded as completed with verification `unavailable`.
  - **Replies to action requests** are written from the stored record (`receipts.py`), not by the model.
  - **Storage.** `actions`, `action_approvals` and the append-only `action_events`. Secrets and the arguments of
    private tools are not stored; deleting a conversation removes its text from the action log. Schema version 3
    is reserved and empty, because an unreleased build used that number.
- **(implemented, P4.4)** Hybrid reasoning. It supersedes "only the message just typed" below.
  - **Structured answers** (`reasoning.py`): a Gemini question turn returns a strict schema. ZORO writes the reply
    from it and passes it through the truth check. Proposed calls are never executed in such a turn; they are offered
    as commands only for applications the user named. Operations still go through the action engine.
  - **Follow-ups** (`cloud.earlier_context`): at most two earlier exchanges. Receipts, private messages and locally
    written answers are not sent; if the follow-up needs one of those, it is answered locally.
- **(implemented, P4.3)** Intelligence gateway (`intelligence/gateway.py`), the only way a model is called. It
  supersedes the earlier notes on cloud history, Gemini's free tier and the dollar budget:
  - **Route.** `router.py` orders the providers. `hybrid` is local unless `cloud.needs_reasoning` finds several signs
    of hard work in a question; operations are never sent. `cloud.keep_local` overrides every mode.
  - **Boundary.** `cloud.minimal` rebuilds each cloud request from an allowlist: a fixed prompt, the date, the
    message, and the desktop tools when an operation was asked for. A tool that was not offered is refused.
  - **Budget.** `budget.py` reserves the worst case in `usage_ledger` in one statement, then corrects it. The limit is
    `min(monthly_budget_inr, 200)`, at `usd_inr_rate` plus 25% for tax and bank charges.
  - **One request per turn** to a cloud model. Failure falls back to the local model once, and says so.
- **(implemented, P4.2.1)** Truthfulness at the response boundary:
  - **Sources.** Operations are reported by `receipts.py` from the current turn's record; application state by a
    recorded read-only look. Neither is taken from model text.
  - **Outgoing model text** is released a sentence at a time through `intelligence/truth.py`, which withholds claims,
    promises and receipt imitations. It is a pattern check, so it reduces this risk and does not remove it.
  - **History.** Backend-written replies are marked (provider `zoro`, model `record`) and are not shown to models.
  - **References** ("it", "that app") are resolved by `desktop/context.py` from this conversation's actions and
    messages; with more than one candidate, or none, ZORO asks.
- **(implemented, P4.2)** Desktop control, `backend/zoro/desktop/` and `execution/desktop_tools.py`: open an approved
  application, switch to it, minimize, maximize or restore its window, and see what is running.
  - **Approved applications** are a fixed list (`catalog.py`). Windows is asked only whether and where each is
    installed. A running process counts only if its file or package identity matches.
  - **The user's words decide.** `requests.py` finds the operation and application independently; a tool is offered
    and accepted only if it matches, so a model cannot substitute another one.
  - **Outcomes** come from a second look at Windows. No input is synthesised, and nothing is closed or ended.
  - See `docs/PHASE_4_2_DESKTOP_CONTROL_IMPLEMENTATION.md`.
- The LLM can only call registered tools. There is no raw shell tool. A `run_command` tool runs
  only allow-listed command templates.
- Planned tools: open URL, search files, read file (allow-listed roots), move/rename
  (with undo journal), system info, Playwright browser actions.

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
- **(implemented, P2)** `keystore.py`: provider keys live in Windows Credential Manager (`keyring`, service
  `ZORO`), with environment-variable or `.env` overrides. Keys are **write-only** over the API
  (`PUT /api/ai/keys/{id}` returns only `{configured, source}`). They are registered with the
  redactor before use and never appear in the UI state, the database, WebSocket events or logs.
  Validation errors (422) never include the submitted values.
- **(implemented, P2)** `secret_filter.py`: detects keys and tokens, private keys, password and PIN phrases in English and Hindi, card numbers that pass the Luhn check, and 12-digit ID numbers.
  Such text is refused as a memory and masked in stored chat.
- **(implemented, P2)** Cloud consent: cloud AI modes return 409 until the user accepts the consent dialog, which shows each provider's privacy summary. Revoking consent returns ZORO to `local_only`.
- *(P4)* Permission policy (auto / ask / always-confirm per risk level), an append-only audit
  log, an emergency stop (a global hotkey plus a UI button that cancels running tools and
  silences voice), and execution timeouts.

### I. System health (`backend/zoro/system/`) **(implemented)**

Real CPU, memory, disk (system drive), battery, uptime and backend-process telemetry via `psutil`.
On NVIDIA machines it also reads GPU utilisation, VRAM and temperature via `nvidia-smi`. Component
health covers the database, Ollama (reachable, and whether the configured model is pulled), cloud AI
(off in `local_only`, otherwise the current mode), and the voice engine (reported as not implemented).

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
| PATCH | `/api/settings` | Partial update. Unknown keys and invalid values return 422. A cloud `ai_mode` without consent returns **409** |
| GET | `/api/conversations` | Conversation list (title, updated time, message count) |
| GET / DELETE | `/api/conversations/{id}[/messages]` | Messages / delete (409 while a reply is streaming) |
| GET / POST | `/api/memories[?q=]` | List or search / add (refuses anything that looks secret) |
| PATCH / DELETE | `/api/memories/{id}` | Edit / delete |
| GET | `/api/ai/providers` | Catalog, privacy summary and link, key **status**, preferences, availability |
| PATCH | `/api/ai/providers/{id}` | Enable, models, declared billing and prices, custom base URL |
| GET | `/api/ai/providers/{id}/models` | Live model list with each model's cost class and prices |
| POST | `/api/ai/providers/{id}/test` | Lists models to check the key. Sends no conversation content |
| PUT / DELETE | `/api/ai/keys/{id}` | **Write-only** key (plain-text body, max 1 KB). Returns `{configured, source}` |
| POST / DELETE | `/api/ai/cloud-consent` | Record consent (`{"accept": true}`) / revoke it and return to `local_only` |
| GET | `/api/ai/usage` | This month's usage per provider, paid spend, budget, remaining |

### 5.2b Voice REST (`/api/voice`, Bearer token)

`GET /status`, `GET /devices`, `GET /voices`, `GET /models`, `POST /models/stt/download` (needs `accept: true`),
`POST /speak-test`. Voice settings use the existing `PATCH /api/settings`. Details: [VOICE.md §8](VOICE.md#8-rest-api).

### 5.3 WebSocket (`/ws?token=…`)

| Direction | `type` | Payload |
|---|---|---|
| server → UI | `hello` | `{version, state, metrics, busy}` |
| server → UI | `state` | `{state, detail}` (never dropped) |
| server → UI | `system.metrics` | Metrics snapshot every 2 s while a client is connected (may be dropped under load) |
| server → UI | `chat.start` | `{id, conversation_id, language, tier}` |
| server → UI | `chat.route` | `{id, provider, provider_name, model, location, cost_class, billing_note, fallback_reason}`, sent again for each fallback |
| server → UI | `chat.delta` | `{id, seq, text}`. `seq` increases by 1 each time, so the UI ignores duplicates |
| server → UI | `chat.tool` | `{id, call_id, name, status: running\|ok\|error}` |
| server → UI | `chat.done` | `{id, conversation_id, status: complete\|cancelled, message_id, usage{input_tokens, output_tokens, cost_usd}}` |
| server → UI | `chat.error` | `{id, conversation_id?, code, message, partial}`. Codes include `busy`, `no_provider`, `offline`, `timeout`, `auth`, `rate_limited` and `budget` |
| server → UI | `pong`, `error` | |
| UI → server | `ping` | |
| UI → server | `chat.message` | `{id, text, conversation_id?}` (1–8000 chars). Runs as a background task, so the socket keeps reading |
| UI → server | `chat.cancel` | `{id?}` |

Voice adds `voice.*` messages in both directions on this same socket (commands from the UI; `voice.state`,
`voice.level`, `voice.recording.*`, `voice.transcription.*`, `voice.speech.*`, `voice.wakeword.*`, `voice.error`,
`voice.timing`, ... from the backend), and `hello` carries the current `voice` state so a reconnecting window
shows the real one. No audio is sent over the socket. Schemas: [VOICE.md §9](VOICE.md#9-websocket-protocol).

`chat.*`, `state` and `voice.state` events are never dropped. If a window falls behind on them, it is
disconnected (close code 1013) and resyncs on reconnect, rather than silently losing text.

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
| Voice audio | `sounddevice` (PortAudio) | One dependency for microphone and speaker on Windows; pure-bytes API, no numpy needed for capture |
| Speech to text | `faster-whisper` | Local, multilingual, GPU or CPU; no PyTorch |
| Speech output | `piper-tts` | Local, CPU, fast; GPL-3.0 package, per-voice licences |
| Wake word | `openwakeword` (ONNX) | Local; needs a custom "hey zoro" model |
| Tests | pytest + Starlette TestClient; Vitest + Testing Library | Voice tests use fake engines and need no hardware |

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
  ARCHITECTURE.md  README.md  VOICE.md  progress.md  CHANGELOG.md
  backend/
    pyproject.toml
    zoro/            api/ core/ memory/ security/ system/ intelligence/ execution/ voice/ (+ later: personal/)
    tests/
  desktop/
    package.json  vite.config.ts  index.html
    src/             components/ lib/ styles/ test/
    src-tauri/       Cargo.toml  tauri.conf.json  capabilities/  icons/  src/
  scripts/
    setup.ps1        create venv, install Python + npm deps
    dev.ps1          run ZORO in development mode
    verify.ps1       toolchain check + all automated tests
    verify-voice.ps1 voice engines, devices, tests, and optional hardware checks (Victus)
```

Packages for later phases are created when those phases start, not as empty placeholders.
