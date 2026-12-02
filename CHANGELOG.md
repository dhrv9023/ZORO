# Changelog

All notable changes to ZORO are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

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
