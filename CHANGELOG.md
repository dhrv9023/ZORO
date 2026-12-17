# Changelog

All notable changes to ZORO are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased] — Phase 4.4: hybrid reasoning

### Added
- Gemini answers in a checked, structured form: a reply, steps for a plan, what is missing, or one question back.
- Follow-ups such as "explain the second option" can go to Gemini with the last exchange or two, privacy-filtered.
  An earlier answer is included only if a cloud model wrote it.
- When a Gemini answer suggests opening or arranging an application you named, ZORO offers the command to say. It
  does not run it.

### Changed
- "Recommend", "workflow" and "multi-step" count as signs of a demanding question.
- A reply shows a Fallback badge when Gemini was wanted and the local model answered.

## [Unreleased] — Phase 4.3: intelligence gateway and Gemini

### Added
- **Hybrid** mode: ZORO answers on this PC, and only demanding questions with nothing private in them go to Google
  Gemini (`gemini-3.5-flash-lite` unless you choose another model). Replies show which model answered, and say why
  when Gemini was wanted but not used.
- A monthly cloud limit in rupees: ₹150 by default and never more than ₹200. The worst-case cost of a request is set
  aside before it is sent.

### Changed
- In every cloud mode, only the message just typed is sent: no history, memories, PC status or tool results. A message
  that looks private, or that depends on earlier ones, is answered locally.
- Gemini is always counted at Google's list price, so it needs "Allow paid models" even on a free-tier key.
- The Gemini key is read from `GEMINI_API_KEY` (or Windows Credential Manager), not typed into the settings page.
- A request to a cloud model is never repeated automatically.

## [Unreleased] — Phase 4.2.1: action truthfulness

### Fixed
- A reply written by a model can no longer pass itself off as a receipt: earlier receipts are not shown to the
  model, and its sentences that claim, promise or imitate an operation are withheld.
- "Bring it back", "restore it", "minimize it" and similar now act on the application last used in the
  conversation, or ask which one.
- "Is it still open?" and similar look at Windows instead of being answered from the conversation.

### Changed
- A short command-like message ZORO cannot read gets a plain "I didn't understand that" without a model.
- After an operation, a model's remark about applications is followed by a line saying nothing was done.

The wording check is pattern-based and can miss an unusual phrasing. A receipt always comes from the record.

## [Unreleased] — Phase 4.2: desktop control foundation

### Added
- "Open Chrome", "Switch to Notepad", "Minimize", "Maximize" and "Restore" work for a fixed list of installed
  applications, and "Is Calculator running?" is answered by looking. Every operation is checked afterwards.
- The conversation tells a question back to you and a refusal apart from a failed attempt.

### Changed
- For an operation, or a question about what is running, the model sees only the current message. With earlier
  turns in view the small local model repeated an old "Done" instead of calling the tool.

ZORO still cannot close applications, type, click or run commands.

## [Unreleased] — Phase 4.1S: credentials are never kept

### Security
- A password, key, token or other credential that ZORO recognises is not saved as a long-term memory, whether
  the user asks for it or a model proposes it. The check is made where memories are written, on both the
  proposed text and what the user said, and it refuses when it cannot decide.
- A message that discloses a recognised credential is stored as a placeholder, as is the reply to it. Ordinary
  replies that merely discuss passwords are kept. Detection is heuristic: a password in an unfamiliar wording
  can still be kept.
- `python -m zoro.security.credential_guard <database>` lists, without showing content, stored values that
  look like credentials. Existing data is not changed.

## [Unreleased] — Phase 4.1: Action Engine foundation — 2026-12-12

### Added
- Requests for an operation are told apart from questions, explanations, status queries and prohibitions, and
  every tool call is validated, permission-checked, recorded and reported by the backend. See ARCHITECTURE.md, F.
- `/api/actions`: the record of actions, and approve, deny, cancel and reconcile.
- The conversation shows the recorded state of an operation.

### Changed
- Asked to do something it has no tool for, ZORO says so itself without asking a model.
- "Did you do it?" and "cancel that" are answered from the record.
- The model may save a memory during conversation or when asked, but no longer while answering a question.

No tool that controls the computer, runs commands or changes files was added.

## [Unreleased] — English-only voice — 2026-12-12

### Changed
- The app is English only: speech is decoded as English, replies are in English (typed chat too) and an
  English voice always speaks, `en_US-ljspeech-medium` by default. The API refuses other languages.
- Settings no longer offer a language, a Hindi voice or a speech model choice. The tested `small` model is the
  default; a model saved earlier keeps working, and the others remain available through the API and command line.
- Language settings saved by earlier versions stay in the database but are not used.

## [Unreleased] — Voice on real hardware — 2026-12-04

### Added
- `voice-gpu` extra and `setup.ps1 -Gpu`; ZORO finds the pip-installed CUDA libraries by itself.
- `voice check packages|model|voices`, and a microphone test that shows levels and says whether it
  heard silence, something too quiet, or a signal.

### Fixed
- Empty, damaged or truncated speech models and empty voice files are no longer treated as installed;
  a complete model is never downloaded again.
- Automatic language detection chooses only English or Hindi. Hindi heard as Urdu, and live Hinglish
  heard as Indonesian, were otherwise written as nonsense.
- The speaking voice follows the script of the reply (Devanagari is read by a Hindi voice).
- A muted microphone is reported as "delivered only silence", with what to check.
- The speaking animation: its bars were piling up at the top of the reactor.
- `verify-voice.ps1` no longer fails with a SyntaxError in Windows PowerShell 5.1.

### Verified on the Victus
Whisper Small on CPU and GPU, Piper in English and Hindi, both speakers, the full pipeline with
synthesised input, interruption, and the desktop voice states, and one live English question. **Live
Hinglish was misheard in three attempts; live Hindi is untried.** No "Hey Zoro" wake-word model exists; push-to-talk is the way in.

## [0.3.0] — Phase 3: Voice — 2026-12-02 (code complete; **not hardware-verified**, no "Hey Zoro" model)

Backend and frontend tests were run on the office laptop against fake engines only (see progress.md). Nothing
has been run with a real microphone, speaker, GPU, faster-whisper, Piper or openWakeWord.

### Added (3.1) Architecture
- `zoro.voice` package: validated voice state machine (`disabled`, `idle`, `wake_word_listening`, `listening`,
  `recording`, `transcribing`, `thinking`, `speaking`, `interrupted`, `error`), engine interfaces (audio,
  speech recognition, speech output, wake word), cancellation tokens, typed errors with hints, PCM helpers
  and deterministic fake engines for tests.
- 26 persisted voice settings (all conservative: voice is off, local, push-to-talk).
- `voice.*` WebSocket message schemas (every client message validated).

### Added (3.2) Audio
- PortAudio backend (lazy `sounddevice`), device selection by name, permission/disconnect error mapping.
- Adaptive energy voice-activity detection, a bounded microphone stream (rate fallback, drops oldest audio
  rather than growing) and a recorder with push-to-talk and wait-for-speech modes.

### Added (3.3) Speech to text
- faster-whisper engine: lazy load, CPU/CUDA with load- and run-time fallback and the reason shown, language
  forcing, a Hinglish prompt, partial results, cancellation, low-confidence flagging, size limits.
- Speech-model store and a resumable, consent-gated downloader. Nothing is downloaded or loaded at startup.

### Added (3.4) Text to speech
- Piper engine with on-disk voice discovery (no invented voices), speed control, markdown/URL/code cleaning,
  a streaming sentence chunker, language-aware voice choice with an honest "no Hindi voice" notice, and
  playback that is serialised and aborts mid-write.

### Added (3.5) Voice and the AI
- `VoiceManager`: transcripts go to the existing orchestrator, replies are spoken as they stream.
  Push-to-talk, continuous conversation, confirm/retry, interruption (cancels only voice-started turns),
  typed-reply reading, measured timings, error recovery, `/api/voice/*` and the voice health component.

### Added (3.6) Wake word
- openWakeWord adapter, detection gate with cooldown, wake session, false-activation handling, manual
  activation, opt-in talk-over interruption. **No "Hey Zoro" model is included; the mode stays unavailable
  until one is configured.**
- `python -m zoro voice status|devices|voices|mic-test|speak-test|stt-test|download-stt|setup-wakeword`.

### Added (3.7) Interface
- Voice dock and microphone button driven by backend events, live microphone indicator, timer, waveform,
  reactor states for voice, in-window push-to-talk shortcut (tap or hold), Esc to cancel/silence.
- Settings → Voice: every control in the brief, device lists, consent-gated model download, engine status.

### Added (3.8) Release
- Security tests, size/limit hardening, `scripts\setup.ps1 -Voice`, `scripts\verify-voice.ps1`, VOICE.md.

### Fixed
- A paid request that is stopped, times out or loses its connection is now charged at its worst case, so the
  monthly budget cannot be undercounted.
- A cancelled microphone or speaker call no longer leaves the stream open, and a stream is never closed while
  another thread is using it.
- A binary WebSocket frame is refused instead of dropping the connection.
- `/openapi.json` is no longer served (it needed no token).
- Tools without parameters ignore invented arguments; free RAM is stated plainly to the model.
- `setup.ps1` no longer stops when one Python version is missing; telemetry panel scrollbars.

### Changed
- `SettingsPatch` now rejects duplicate provider orders (found by the first test run).
- The `voice` health component is now `not_configured` / `ok` / `degraded` instead of `not_implemented`.
- The Phase 3 placeholder in Settings is replaced by the real voice section.
- Version 0.3.0.

### Known
- First real run of Phase 2 code found 1 failing test (fixed) and 56 `mypy` errors (since resolved: `mypy`
  is clean as of 2026-12-04). `ruff check` still fails with 141 line-length findings.
- Not run: any real microphone, speaker, GPU or voice engine.

## [0.2.0] — Phase 2: AI brain — 2026-12-02 (code written; not yet executed or tested)

### Added (2.1)
- AI settings: `ai_mode` (default `local_only`), cloud consent timestamp (internal), `allow_paid`
  (default off), `monthly_budget_usd` (default 5), `local_model` (default `qwen2.5:3b`), fast/deep
  provider order, pinned provider/model, history retention.
- Per-provider preferences (enabled, models, declared billing, prices, custom base URL) stored as `provider.<id>` settings.
- Provider catalog with location, default billing and privacy summaries plus policy links.
- `KeyStore`: Windows Credential Manager via `keyring`, with env/.env overrides.
- `python -m zoro keys list|set|delete` CLI.
- Database: statement-list migrations and `Database.run()`, which runs blocking SQLite calls on a worker thread.
- Rust shell: restarts a crashed backend (up to 3 times) and adds a `refresh_backend` command that re-reads the token.

### Added (2.2)
- Provider layer: Ollama, Groq, OpenRouter, custom OpenAI-compatible, Gemini and Claude adapters behind one streaming interface, plus a scripted fake provider for tests.
- Models are chosen from each provider's live model list or set explicitly by you; no model IDs are hardcoded.
- Billing classification: only verified Anthropic list prices are built in, OpenRouter uses its live prices, and unknown pricing is flagged `unknown`.
- Provider registry with a model-list cache and a per-provider circuit breaker.
- Dependencies: `anthropic`, `google-genai`, `openai`.

### Added (2.3)
- Database migration v2: conversations, messages, memories with FTS5 trigram search, and a usage ledger.
- Conversation, memory and usage stores, plus a background retention purge.
- Secret filter: memories that look like secrets are refused, and keys are masked in stored chat text.

### Added (2.4)
- Tool registry: typed arguments, strict JSON schemas, a risk gate that accepts only `routine` tools in Phase 2, per-tool timeouts, and audit logging that records names only.
- Tools: `get_system_status`, `get_datetime`, `remember`, `search_memory`, `list_recent_conversations`.

### Added (2.5)
- Language detection for English, Hindi and Hinglish; a cacheable system prompt and a per-turn context block; a token-budgeted history window.
- Router: `local_only`, `auto`, `cloud_preferred` and `pinned` modes, with consent and enable gating. Unknown prices are blocked, and paid models are used only as the first choice, never as a fallback.
- Budget guard: a worst-case check before every request and tool round, with actual cost recorded afterwards.
- Orchestrator: one turn at a time, first-chunk/gap/turn timeouts, fallback only before any output, up to 4 tool rounds, cancellation, ~50 ms text batching, and `chat.*` events.

### Added (2.6)
- REST: conversations, memories, providers (preferences, live models with cost class, connection test), write-only keys, cloud consent, and usage.
- WebSocket: `chat.message` and `chat.cancel` from the client; streamed `chat.start`, `chat.route`, `chat.delta`, `chat.tool`, `chat.done` and `chat.error` from the server.

### Added (2.7)
- Streaming chat UI: reply badges for provider, model, local/cloud, cost and fallback; tool lines; a Stop button; New chat and a history list.
- AI settings: mode selection behind a consent dialog with privacy information, a confirmation step for paid models, budget and usage, provider cards with a write-only key field, model pickers, a connection test, and memories management.
- UI re-detects the backend and its token after 3 failed reconnects.

### Added (2.8)
- Opt-in live provider tests (`pytest -m live`, `verify.ps1 -Live`). They use free tiers and free models only; the paid Claude test also needs `ZORO_LIVE_PAID=1`.
- README AI providers guide; ARCHITECTURE intelligence, memory, execution and security sections; full REST and WebSocket protocol reference.
- Version 0.2.0.

### Changed (2.6)
- Switching to a cloud AI mode without recorded consent now returns 409.
- Validation errors (422) no longer include submitted values.
- The WebSocket no longer waits for a reply to finish before reading the next message.
- The Phase 1 placeholder chat reply is removed.

### Changed (2.1)
- Event bus: events can be non-droppable. A window that overflows on them is disconnected rather than silently losing data.
- `state` events are non-droppable.
- Health: the `claude` component is replaced by `cloud`, and the Ollama check verifies that the configured model is pulled.
- Pydantic validators no longer use names starting with `_`.
- Log redaction covers Gemini, Groq, OpenRouter and OpenAI-style keys, plus `x-api-key` and `?key=`.

## [0.1.0] — Phase 1: Foundation — 2026-12-02

### Added
- Architecture document with hardware budget for RTX 2050 / 16 GB, risk register and cost model.
- Python backend (FastAPI): loopback-only, per-launch API token, Origin allow-list, log redaction,
  rotating logs, SQLite with versioned migrations, typed user settings, assistant state machine,
  event bus, WebSocket hub, live system telemetry (CPU, memory, disk, battery, uptime, NVIDIA GPU),
  component health (database, Ollama reachability, Claude key presence, voice), and a parent-process watchdog.
- Tauri 2 desktop shell: supervises the backend process, system tray with close-to-tray, single
  instance, Windows autostart with `--autostart` and start-minimised handling.
- React dashboard: animated ZORO Reactor with idle, listening, thinking, speaking, executing and
  error states; clock; live telemetry with CPU history; conversation panel over WebSocket; component
  status bar; settings drawer; reactor state preview.
- Test suites: pytest (API, WebSocket, core, telemetry, security) and Vitest (reducer, formatting, components).
- Scripts: `setup.ps1`, `dev.ps1`, `verify.ps1` (toolchain report, lint, types, tests, live smoke test, `cargo check`).
