# ZORO — Progress

_Last updated: 2026-12-04 (Phase 3 code complete, version 0.3.0. Automated tests pass against fake engines; voice is not hardware-verified.)_

## How to read this file

ZORO is written on an office laptop with no Python, Node or Rust toolchain. All execution,
integration and hardware testing happens later on the HP Victus. Every item therefore has three
separate states:

- **Written**: the code or test exists in the repository.
- **Executed**: it has been run (on the Victus) and the result is recorded here.
- **Passed / failed**: the outcome of that run.

The Phase 1 and 2 sections below were written before anything had run. The Phase 3 section records
what has been executed since, which is automated tests only unless it says otherwise.

## Phase 3 on the Victus — 2026-12-04

| Item | Status |
|---|---|
| Whisper Small installed and loaded (CPU and CUDA) | Verified |
| Piper voices (English, Hindi), audible on both speakers | Verified (heard by the user) |
| Pipeline: audio, Whisper, orchestrator, Ollama, Piper, speaker | Verified with synthesised input |
| Interruption, voice states in the app, settings after restart, missing device and model errors | Verified |
| Live voice, English, microphone to spoken answer | Verified once (command line pipeline) |
| **Live voice, Hinglish** | **Failed in 3 of 3 attempts** |
| Live voice, Hindi | Not tried |
| Push-to-talk from the app window with a live voice | Not verified |
| "Hey Zoro" wake word | Pending: no model; training needs Linux or Colab |

Next: turn off the microphone's audio enhancements, then retry Hinglish and Hindi with push-to-talk in the app.

## Phase 3 — Voice intelligence

Backend tests for Phase 3 are executed on the office laptop in a throwaway virtual environment
**outside the repository** (Python 3.13, project dependencies only, no audio/GPU/model packages).
That checks logic against fakes. It says nothing about microphones, speakers, CUDA, faster-whisper,
Piper or openWakeWord, which only the Victus can verify.

| Milestone | Code | Tests written | Executed (office, fakes only) |
|---|---|---|---|
| 3.1 Voice architecture: state machine, interfaces, settings, schemas, fakes | ✅ written | ✅ `test_voice_foundation.py` | ✅ passed (fakes) |
| 3.2 Audio devices, PortAudio adapter, VAD, microphone stream, recorder | ✅ written | ✅ `test_voice_audio.py` | ✅ passed (fakes + stub `sounddevice`) |
| 3.3 Speech-to-text: faster-whisper engine, model store, consent-gated download, CPU fallback | ✅ written | ✅ `test_voice_stt.py` | ✅ passed (fake `faster_whisper`) |
| 3.4 Text-to-speech (Piper), sentence chunking, voice choice, interruptible playback | ✅ written | ✅ `test_voice_tts.py` | ✅ passed (fake `piper`, fake speaker) |
| 3.5 VoiceManager on the real orchestrator; PTT, continuous, barge-in, confirm/retry; WS + REST | ✅ written | ✅ `test_voice_manager.py` | ✅ passed (fakes, real orchestrator + DB) |
| 3.6 Wake word: openWakeWord adapter, detection gate, wake session, manual activation, opt-in barge-in, voice CLI | ✅ written, **no model** | ✅ `test_voice_wakeword.py`, `test_voice_cli.py` | ✅ passed (fake engine; **the real "Hey Zoro" path is NOT verified**) |
| 3.7 Frontend: voice dock, mic button, waveform, reactor states, voice settings, shortcuts | ✅ written | ✅ 90 new Vitest tests (`voiceState`, `shortcuts`, `voice.test.tsx`) | ✅ typecheck, vitest and `vite build` passed (jsdom; **not seen in a real window**) |

### Execution log (automated tests; no real audio hardware used)

- **Baseline before Phase 3:** 1 Phase 2 backend test failed, all others passed (`test_settings_patch_rules`:
  `SettingsPatch` did not reject duplicate provider orders). Fixed in 3.1. `mypy --strict` then reported
  56 errors in Phase 2 code, and `ruff` at least 70 line-length findings (only part of the code was counted).
- **2026-12-04**, `verify.ps1 -SkipRust` plus the earlier frontend run. The machine reports an NVIDIA RTX 2050
  (4 GB) and 15.2 GB of RAM, which matches the target laptop:

| Check | Result |
|---|---|
| Backend `pytest` | 441 passed, 0 failed, 0 skipped (5 live tests deselected) |
| `mypy --strict` | no issues in 75 source files |
| `ruff check zoro tests` | **fails**: 141 line-length (E501) findings |
| Frontend typecheck and Vitest | typecheck clean; 121 passed, 0 failed |
| Backend live smoke test (real process) | passed: voice starts `disabled`, 401 without a token |
| Voice engines in that smoke test | `stt=model_missing`, `tts=model_missing`, `wake=not_configured` |
| `vite build` | passed |
| `cargo check` | NOT RUN (`-SkipRust`) |
| Microphone, speaker, GPU inference, speech recognition, speech output, wake word | NOT RUN |

| Milestone 3.8 | State |
|---|---|
| Security tests (`test_voice_security.py`), audio size limits, version 0.3.0, VOICE.md, README, ARCHITECTURE, CHANGELOG, `verify-voice.ps1`, `setup.ps1 -Voice` | written; `verify-voice.ps1` and `setup.ps1 -Voice` have no recorded run; committed |

### 3.2 notes

- Capture runs **in the backend** (PortAudio via `sounddevice`, optional extra `voice-audio`); the UI never
  receives audio. Blocks are 20 ms, 16 kHz mono; 32/48 kHz capture is decimated, and if 16 kHz is
  refused the stream retries at 48 kHz.
- Memory is bounded: the block queue drops its oldest block when the reader falls behind, and a
  recording stops at the configured maximum (hard cap 120 s). Nothing is written to disk.
- Voice activity detection is adaptive **energy** based (no model). It cannot tell speech from other
  loud sounds. A steady noise level above the threshold is not absorbed: use the "low" sensitivity.
- The real PortAudio calls (`sounddevice`) are only exercised against a stub module here. Whether
  Windows MME accepts 16 kHz, how device names look, and the permission-denied error text are
  assumptions to verify on the Victus.

### 3.3 notes

- **No model is downloaded or loaded at startup.** A model loads on first use and only from disk
  (`local_files_only=True`). Downloading is a separate, explicit action (the consent step lands with
  the API in 3.5) into `%LOCALAPPDATA%\ZORO\models\whisper\<size>`; an interrupted download stays in
  `<size>.partial` and is resumed, never used.
- **Device**: `auto` uses the GPU only when CTranslate2 reports one *and* loading and the first run
  succeed; otherwise it falls back to CPU (int8) and the reason is shown ("cuDNN not found", "GPU out
  of memory"…). After a GPU failure ZORO stays on CPU until you pick another device setting or restart.
- **Language**: automatic detection, or forced `en` / `hi`. Hinglish decodes as Hindi with a
  Roman-script prompt. **That bias is untested**; whisper may still return Devanagari for Hindi
  speech. The transcript is kept exactly as heard and never translated.
- Model size and VRAM figures in the UI are documentation estimates, labelled as such. Only the size on
  disk is measured.
- Whether `faster_whisper.utils.download_model(size, output_dir=...)`, `WhisperModel(..., local_files_only=True)`
  and the CUDA error texts match the installed faster-whisper version is **not verified**.

### 3.4 notes

- **Voices are whatever is in `%LOCALAPPDATA%\ZORO\voices`** (a `.onnx` plus its `.onnx.json`). ZORO
  lists only those files, reads the language from each config, and never downloads or invents a voice.
  If no Hindi voice is installed, Hindi replies use an English voice and the UI says so.
- Reads the AI's reply text with markdown, URLs, emoji and code blocks removed; nothing is rewritten.
  Sentences are spoken as they stream in, with synthesis one sentence ahead of playback.
- Playback is one stream at a time (a lock), written in 100 ms slices; **stop aborts the speaker
  stream immediately** and cancels synthesis. Stopping speech never cancels an AI turn by itself.
- Piper's Python API changed between 1.2 and 1.3; both are handled. **Neither was run against the real
  package.** `piper-tts` 1.3+ is **GPL-3.0** and every voice has its own licence: check before redistributing.
- Hinglish (Roman Hindi) text read by an English or Hindi voice may be mispronounced. The voice used
  for Hinglish is a setting (`voice_hinglish_voice`, default English) to be judged by ear on the Victus.

### 3.5 notes

- **One brain.** A transcript goes to `Orchestrator.start()` exactly like typed text, and the reply is
  followed on the shared event bus and spoken as it streams. So history, memory, routing, the budget guard,
  cloud consent and tool permissions are the Phase 2 ones. Tests assert: local-only never reaches a
  cloud provider, a paid model is never called without opt-in, an unregistered tool is refused.
- **Interrupting** speech stops the speaker immediately and cancels only the AI turn that voice itself
  started (turn-id guarded). A typed turn is never cancelled by voice, and a Stop in the chat silences speech.
- **Hands-free modes close the microphone while ZORO thinks and speaks** (no echo of its own voice).
  Voice barge-in (talking over ZORO) is a later opt-in; the mic button and Esc interrupt now.
- Continuous mode never sends low-confidence or empty speech; push-to-talk asks you to confirm it.
- Transcripts and replies are never written to the log (only lengths), and no audio is ever written to disk.
- `voice.*` messages are validated like every other WebSocket message; voice settings are changed through
  the existing settings store (`PATCH /api/settings` or `voice.configure`, which only accepts voice keys).
- Existing test updated on purpose: `test_api.py` expected the voice component to be `not_implemented`; it is
  now `not_configured` (voice exists and is off by default).

### 3.6 notes: wake word (read this before expecting "Hey Zoro" to work)

- **ZORO ships no wake-word model, and none is trained.** openWakeWord provides pre-trained phrases such
  as "hey jarvis", not "Hey Zoro". Wake-word mode therefore stays **unavailable** until you train a model
  (openWakeWord's synthetic-data training notebook; needs Linux, Colab or WSL) and set its `.onnx` path in
  Settings → Voice → Wake word. ZORO never substitutes another phrase and never calls the mode working
  when no model is set: it shows "No 'Hey Zoro' wake-word model is set" with what to do.
- openWakeWord also needs two small feature models: `python -m zoro voice setup-wakeword` (an explicit
  download you run yourself). On Windows it runs with ONNX (no TFLite).
- Everything else is implemented and tested with a fake engine: the 80 ms frame aggregation, the
  detection gate (2 consecutive frames over the threshold, then a cooldown, so one phrase wakes once),
  sensitivity, a session that closes the mic while ZORO thinks and speaks, **false activations** (woken
  but no request within 6 s: counted, not sent anywhere), and **manual activation** (the mic button
  works as if the phrase was heard, so push-to-talk is always a fallback).
- **Barge-in is opt-in** (`voice_barge_in`, off by default): the microphone stays open while ZORO speaks;
  talking over it interrupts it (continuous mode), or the wake phrase does (wake mode). With speakers
  and no echo cancellation ZORO can hear itself; headphones avoid that. Unverified on real audio.
- Wake-word processing is local; no audio leaves the PC.
- `python -m zoro voice status|devices|voices|mic-test|speak-test|stt-test|download-stt|setup-wakeword`
  exist so each piece can be checked on the Victus without the UI.

### 3.7 notes

- The UI only mirrors the backend. The reactor, the mic button and the dock are driven by `voice.state`,
  `voice.level` and the other `voice.*` events; there are no frontend-only voice states. A reconnect
  replaces the voice state with the one in `hello` and drops stale recording/transcription state.
- Reactor: recording and listening use the existing listening look, with the live level driving its glow;
  transcribing and thinking use the thinking look; speaking uses the wave ring scaled by the speaker level;
  interruption flashes briefly; waiting for the wake phrase shows a calm dashed ring; errors use the error look.
- A spoken message appears in the conversation like a typed one (with a "Voice" badge) and its reply streams in normally.
- Settings (Settings → Voice) cover every control in the brief and save through the existing
  `PATCH /api/settings`. Model sizes and memory needs are shown as estimates; the size on disk, the device
  speech recognition actually runs on, the GPU-fallback reason and every timing are measured values.
- A model is only downloaded after an explicit "Download now" in a dialog that states size, memory and device.
- Shortcuts are **in-window** (they work while ZORO has focus): tap to start or stop, hold to talk, Esc cancels or
  silences. A system-wide hotkey would need a Tauri plugin and is not part of this phase.
- Not done: a visual check in the real window. These tests render with jsdom only. Layout, the reactor
  animation and the waveform need an eye on the Victus.

## Phase 2 — AI brain

| Milestone | Code | Tests written | Tests executed |
|---|---|---|---|
| 2.1 Phase 1 hardening, AI settings, secure key storage | ✅ written | ✅ 14 new (`test_foundation_p2.py`) + 1 updated | ⏳ not run |
| 2.2 Provider layer (Ollama, Groq/OpenRouter/custom, Gemini, Claude, fake) | ✅ written | ✅ 20 new (`test_providers.py`) | ⏳ not run |
| 2.3 Conversation + memory storage, usage ledger, retention | ✅ written | ✅ 10 new functions / 20 cases (`test_storage.py`) | ⏳ not run |
| 2.4 Tool registry + Phase 2 tools | ✅ written | ✅ 6 new (`test_tools.py`) | ⏳ not run |
| 2.5 Context builder, language detection, router, budget guard, orchestrator | ✅ written | ✅ 12 new functions / 18 cases (`test_orchestrator.py`) | ⏳ not run |
| 2.6 REST + WebSocket streaming protocol | ✅ written | ✅ 8 new (`test_api_p2.py`) + 2 updated (`test_websocket.py`) | ⏳ not run |
| 2.7 Frontend: streaming chat, AI settings, consent, memories | ✅ written | ✅ 12 new (Vitest: 5 reducer, 7 component) + 1 replaced | ⏳ not run |
| 2.8 Docs, `verify.ps1 -Live`, live provider tests | ✅ written | ✅ 5 live tests (`test_live.py`, opt-in) | ⏳ not run |

### 2.1 details

- **Migrations** can be lists of statements (needed for full-text-search triggers). `Database.run()` moves blocking SQLite calls off the event loop.
- **Event bus**: chat and state events are non-droppable. A window that falls behind is disconnected (`_overflow` → WebSocket close 1013) instead of silently losing text.
- **AI settings**:
  - `ai_mode` defaults to `local_only`.
  - `cloud_consent_at` is internal and can't be set through PATCH.
  - `allow_paid` defaults to false; monthly budget $5.
  - `local_model` is `qwen2.5:3b`.
  - Fast and deep provider order follow your decisions.
  - Also added: pinned provider/model and history retention.
- **Provider preferences** (`provider.<id>` rows):
  - Each provider is disabled by default, even when it has a key.
  - You can declare billing (free tier, free or paid) and prices.
  - A custom `base_url` must be https, or http only to this PC or your local network.
- **Key storage**:
  - Windows Credential Manager via `keyring`, overridable by environment variables or `.env`.
  - Malformed keys are rejected, and every key is registered with the log redactor.
  - `python -m zoro keys list|set|delete` stores keys from a terminal with hidden input.
- **Redaction** now covers OpenRouter, Groq, Gemini, OpenAI-style, `x-api-key` and `?key=` secrets.
- **Health**: Claude's "key present" check is replaced by `cloud` (mode). Ollama now reports whether the configured model is pulled.
- **Rust shell**: restarts a crashed backend up to 3 times, re-reading the token each time, and has a new `refresh_backend` command. The UI side of the token refresh lands with 2.7.

### 2.2 details

- **Common types**: every adapter takes a provider-neutral `ChatRequest` and streams `TextDelta`, `ToolCall`, `Usage` and `Finished` events.
  - Errors use one taxonomy: auth, rate limit, timeout, offline, overloaded, bad request, model not found, refused, empty.
  - Error messages are redacted when they're created.
- **Adapters** (`zoro/intelligence/providers/`):
  - **Ollama**: native `/api/chat` NDJSON streaming, `num_ctx` 8192, `keep_alive` 15m. Only one generation runs at a time, because of the 4 GB GPU.
  - **Groq, OpenRouter, custom**: the official `openai` SDK with `max_retries=0`. Streamed tool calls are reassembled. When a custom server reports no usage, usage is estimated and flagged.
  - **Gemini**: `google-genai`, with automatic function calling disabled. Thought signatures are kept for tool calls, and unsupported schema keywords are stripped.
  - **Claude**: `anthropic` SDK. The system prompt is cached, tools use `strict`, and `effort` is sent only to non-Haiku models. Thinking blocks are replayed unchanged. There is no `thinking` parameter and no server-side `fallbacks`.
  - **Fake**: a scripted provider for tests.
- **No hardcoded model IDs** (`model_select.py`):
  - Your explicit choice always wins.
  - Otherwise the model is chosen from the provider's live model list:
    - Gemini: the newest stable Flash-Lite for fast, and Pro (falling back to Flash) for deep.
    - Groq: `-instant` for fast, the largest model for deep.
    - Claude: the newest Haiku for fast, the newest Opus for deep.
    - OpenRouter: only `:free` models.
- **Pricing** (`pricing.py`):
  - Only Anthropic list prices are built in, checked 2026-12-02.
  - OpenRouter prices come from its live list.
  - Groq and Gemini count as free tier unless you declare them paid.
  - Custom endpoints are *unknown* until declared.
  - Anything unknown is classed `unknown`, which the budget guard (2.5) will always block.
- **Registry**:
  - Builds adapters only when a key exists (and a base URL, for custom).
  - Rebuilds an adapter when its key or URL changes.
  - Caches model lists for 10 minutes.
  - Resolves provider + tier into model + billing.
- **Circuit breaker**:
  - 3 consecutive transient failures pause a provider for 60 s.
  - A rate limit pauses it for `retry-after` (capped at 5 min).
  - A rejected key disables it until the key is changed.
  - Bad requests don't count against provider health.

### 2.3 details

- **Migration v2** adds these tables:
  - `conversations`
  - `messages`: role `user`, `assistant` or `notice`; status `complete`, `partial`, `error` or `cancelled`; provider, model and location badge; language; tool summary.
  - `memories`
  - `memories_fts`: FTS5 with the trigram tokenizer, kept in sync by insert/delete/update triggers.
  - `usage_ledger`
- **Conversations**:
  - Titles come from the first message.
  - API-key-shaped text is masked before anything is stored.
  - History for model context includes only user and assistant turns that have content.
  - Deleting a conversation deletes its messages too.
- **Memories**:
  - At most 500 characters each and 2,000 in total. Exact duplicates are merged.
  - **Anything that looks secret is refused**: API keys, tokens, private keys, password or PIN phrases in English or Hindi, card numbers that pass the Luhn check, and 12-digit ID numbers.
  - Search uses trigram matching, so substrings work in English, Devanagari and Roman Hindi. Queries shorter than 3 characters fall back to `LIKE`.
- **Usage ledger**: one row per provider request. It powers the monthly paid-spend total and the per-provider summary, and records when token counts were estimated.
- **Retention**: every 6 hours, conversations older than `history_retention_days` (default 90) are purged, and usage rows older than 400 days.
- **Needs checking on the Victus**: the trigram tokenizer requires SQLite 3.34 or newer with FTS5. The Python 3.11+ Windows builds include both. `verify.ps1` will reveal it if not.

### 2.4 details

- **Registry** (`zoro/execution/registry.py`):
  - **Risk gate**: only `routine` tools can be registered in Phase 2. Registering a `sensitive` or `dangerous` tool raises an error.
  - **Typed arguments**: each tool's arguments are a Pydantic model that rejects extra fields.
  - **Strict schemas**: every argument is required and extra properties are not allowed. Keywords that some providers' strict modes reject (min/max, length, pattern, title, default) are removed from the schema sent to the model, but Pydantic still enforces them.
  - **Safe failures**: validation errors list field names only, never values. Unexpected exceptions return a generic message, with details only in the local log.
  - **Limits**: each tool has a timeout (5 s by default) and results are cut to 4,000 characters.
  - **Logging**: the log records each tool's name, success and duration, never its arguments.
- **Tools**:
  - `get_system_status`
  - `get_datetime`
  - `remember`: goes through the 2.3 secret filter.
  - `search_memory`: updates each memory's `last_used_at`.
  - `list_recent_conversations`: leaves out the current conversation.
- There is no shell, Python, file-write or computer-control tool.

### 2.5 details

- **Language** (`language.py`):
  - At least 30% Devanagari characters means Hindi.
  - Roman Hindi (Hinglish) is detected from two lists of Hindi words:
    - Strong words such as "kya" or "nahi": one is enough in a short message.
    - Weak words such as "se" or "ko": these count only toward a ratio.
  - Ambiguous words such as "main" are ignored.
  - A fixed language in Settings overrides detection.
- **Prompt** (`prompts.py`):
  - The system prompt never changes, so providers can cache it.
  - It lists what ZORO can and can't do yet, so ZORO doesn't claim actions it can't perform.
  - A context block added to each turn carries the local time, reply language, which model is answering, and up to 5 relevant memories.
- **History window**: about 4K tokens for the local model (8K context) and 24K for cloud models. Turns are newest-first within that budget, start with a user turn, and consecutive turns from the same speaker are merged.
- **Tier**: a message is "deep" when it has 400 or more characters or uses words like explain, analyse, plan, code, samjhao or "detail mein". Otherwise it's "fast".
- **Router** (`router.py`), by mode:
  - `local_only`: Ollama only.
  - `auto`: fast goes local, then cloud; deep goes cloud, then local.
  - `cloud_preferred`: cloud, then local.
  - `pinned`: the pinned provider, then local.
- **Router rules**:
  - Cloud needs both your consent and the provider switched on.
  - Unknown prices are never used.
  - A **paid model is only ever the first choice**, and only with "allow paid".
  - If a free provider was skipped because it was failing, paid models are removed for that turn entirely.
- **Budget guard**: before *every* request, including each tool round, it checks this month's paid spend plus the worst-case cost of the request against your budget. Actual cost is recorded after each request.
- **Orchestrator**:
  - Runs one turn at a time; a second message gets `busy`.
  - **Timeouts**: the first output must arrive within 90 s (local, including model load) or 30 s (cloud); gaps can't exceed 45 s; a whole turn is capped at 240 s.
  - **Fallback** to the next candidate happens only if no text has streamed and no tool has run.
  - **Tools**: up to 4 rounds.
  - **Streaming**: text goes out about every 50 ms with sequence numbers.
  - **Cancellation** saves the partial text as `cancelled`. An error after output saves it as `partial`.
  - **State**: assistant state moves through thinking, executing, idle, and error, which resets to idle after 8 s.
  - **Events**: `chat.start`, `chat.route` (provider, model, local/cloud, cost class, fallback reason), `chat.delta`, `chat.tool`, `chat.done` (status, tokens, cost) and `chat.error`.

### 2.6 details

- **REST** (all need the per-launch token):
  - **Conversations**:
    - `GET /api/conversations`
    - `GET /api/conversations/{id}/messages`
    - `DELETE /api/conversations/{id}`: refused with 409 while a reply is streaming.
  - **Memories**:
    - `GET /api/memories?q=`
    - `POST /api/memories`: refuses anything that looks secret.
    - `PATCH /api/memories/{id}` and `DELETE /api/memories/{id}`
  - **Providers**:
    - `GET /api/ai/providers`: catalog, privacy summary and link, key *status*, prefs and availability.
    - `PATCH /api/ai/providers/{id}`
    - `GET /api/ai/providers/{id}/models`: live list with each model's cost class and prices.
    - `POST /api/ai/providers/{id}/test`: lists models only, so no conversation content is sent.
  - **Keys** (`PUT` / `DELETE /api/ai/keys/{id}`):
    - **Write-only**: the body is the plain key, max 1 KB.
    - The response is only `{configured, source}`. A key is never returned, logged or echoed.
  - **Consent and usage**:
    - `POST /api/ai/cloud-consent` (`{"accept": true}`) records consent.
    - `DELETE /api/ai/cloud-consent` revokes it and returns ZORO to `local_only`.
    - `GET /api/ai/usage` returns this month's usage, budget, remaining amount and the allow-paid flag.
  - **`PATCH /api/settings`**:
    - Returns **409** if you switch to a cloud mode before giving consent.
    - Changing the local model refreshes the Ollama health check and adapter.
- **Validation errors (422)** never include the submitted values, so a mistyped key can't be echoed back.
- **WebSocket**:
  - The client sends `chat.message {id, text, conversation_id?}` (text up to 8,000 characters) and `chat.cancel {id?}`.
  - Turns run as background tasks, so the socket keeps reading. This fixes the Phase 1 audit item R6 (chat handling blocked the socket). A second message during a reply gets `chat.error {code: "busy"}`.
  - The server streams the `chat.*` events from 2.5. `hello` now includes `busy`.
- **CORS** now allows `PUT`, which key storage needs.
- **Phase 1 WebSocket test**: it now checks the real path. With no Ollama running, ZORO reports `chat.error` with code `offline` instead of the Phase 1 placeholder text.

### 2.7 details

- **Chat**:
  - Replies stream in live. The reducer ignores duplicate or out-of-order sequence numbers.
  - Each reply shows **Local/Cloud, provider, model, Free/Paid and Fallback** badges, plus a line for each tool used.
  - While a reply streams, a **Stop** button replaces Send.
  - A reply that's stopped or fails partway is marked as such, and the error appears in red.
  - **New chat** and **History** buttons open, list and delete saved conversations; deletion needs a confirming click.
- **Reconnection**: after 3 failed reconnects, the UI asks the shell to re-detect the backend (`refresh_backend`) and reconnects with the new port and token. This is the UI half of audit item R7. Reconnecting also clears a reply that was left marked as live.
- **AI settings** (inside Settings):
  - **Mode**: picking any mode other than local-only first shows the **consent dialog**. It lists what gets sent (message, recent chat, relevant memories) and each provider's privacy summary and policy address. Declining changes nothing, and consent can be revoked later.
  - **Paid models** need a confirmation step. You set the budget there and see this month's usage per provider.
  - **Local model** name.
- **Provider cards**:
  - The key field is a password input that **never holds the key in React state**. It's cleared as soon as you save, and the key goes to the backend once.
  - You can remove a key or switch a provider on or off. A provider can't be switched on without a key (or, for custom, without a server address).
  - Custom servers get an address field. You can declare billing and enter prices.
  - Fast and deep models can be picked from the live list, which shows whether each model is free, paid or has an unknown price.
  - A **Test connection** button checks the key.
  - Privacy policy addresses are shown as selectable text, not links, so the app window never navigates away.
- **Memories**: a searchable list, with a confirming click to delete.
- **Status bar**: the old `claude` entry is now `Cloud AI`.

### 2.8 details

- **Docs**:
  - ARCHITECTURE.md updated:
    - Design principle 3, and the cost model: $0 by default, the built-in Claude prices, and the budget guard.
    - The diagram, and modules C (intelligence), E (memory), F (execution) and H (security).
    - The full REST and WebSocket protocol tables.
  - README gains an "AI providers" guide, key environment variables, live-test instructions and the Phase 2 security model.
- **Live tests** (`tests/test_live.py`, marker `live`): excluded by default through `addopts`, and run with `pytest -m live` or `verify.ps1 -Live`. Each test skips itself, with the reason shown, when its prerequisite is missing.
  - **Ollama**: a short reply, plus a tool call. If the 3B model answers without calling the tool, the test records an expected failure rather than failing.
  - **Groq, Gemini and OpenRouter**: before calling, each test **asserts the chosen model is classified free**, and refuses to call it otherwise.
  - **Claude Haiku**: paid, so it also needs `ZORO_LIVE_PAID=1`.
- **Version** is 0.2.0 everywhere: backend, `package.json`, `tauri.conf.json` and `Cargo.toml`.

### Phase 2 test totals (written, **none executed**)

| Suite | New in Phase 2 | Notes |
|---|---|---|
| pytest (offline) | 70 test functions: 14 foundation, 20 providers, 10 storage, 6 tools, 12 orchestrator, 8 API | Plus 3 Phase 1 tests updated (1 API, 2 WebSocket) |
| pytest (live, opt-in) | 5 | Skip when their prerequisite is missing |
| Vitest | 12 new, 1 replaced | Reducer streaming and component tests |

### What to run first on the Victus

1. Run `.\scripts\setup.ps1`. It installs the new dependencies: `anthropic`, `google-genai` and `openai`.
2. Run `.\scripts\verify.ps1`. Expect first-run fixes; mypy strict and the exact SDK signatures are the most likely spots.
3. Run `ollama pull qwen2.5:3b`, then `.\scripts\verify.ps1 -Live`. To include cloud providers, set the free-tier keys you want to test as environment variables first.
4. Manual checks with `.\scripts\dev.ps1`:
   - Chat in English, Hindi and Hinglish.
   - Ask "how much RAM is free" (tool call) and "remember that I like chai" (memory).
   - Press Stop mid-reply.
   - Switch to Automatic mode and check the consent dialog appears.
   - Save a Groq key and confirm it never appears in the UI or in `zoro.log`.

## Phase 1 — Foundation (code complete, not executed)

| Check | How | Status |
|---|---|---|
| Backend lint, types, tests | `verify.ps1` | ⏳ not run |
| Backend live smoke test | `verify.ps1` | ⏳ not run |
| Frontend typecheck, tests, build | `verify.ps1` | ⏳ not run |
| Rust shell compiles | `verify.ps1` | ⏳ not run |
| App launches, backend auto-starts, UI shows Online | manual, `dev.ps1` | ⏳ not run |
| Telemetry matches Task Manager (CPU/RAM/GPU) | manual | ⏳ not run |
| Close → tray; tray Quit stops backend (no `python.exe` left) | manual | ⏳ not run |
| Start with Windows on/off; start minimised | manual, installed build | ⏳ not run |
| Killing ZORO.exe makes backend exit within ~2 s | manual | ⏳ not run |

## Known issues and limitations

1. **Nothing has been executed.** Expect first-run fixes. The most likely spots are mypy strict and exact third-party SDK signatures (Tauri, google-genai, openai, anthropic).
2. **Backend depends on the repo venv.** A self-contained (PyInstaller) sidecar is planned for after Phase 3.
3. **Autostart registered from `dev.ps1`** points at the debug executable. Enable it from the installed build.
4. **`keys delete`** reports "No stored key" if Credential Manager itself fails, because keyring backend errors and a missing key look the same.

## What deliberately does not work yet

- **Voice:** Phase 3.
- **Computer control:** later in Phase 4. Phase 4.1 (the Action Engine foundation) is implemented and tested with
  fake tools only; ZORO still has no tool that operates the computer.
- **Schedule, tasks, weather, notifications:** Phase 5.

## Phase 2 known limitations

1. **Gemini, Claude and the OpenAI-compatible adapters** are written to the SDK documentation and tested only against fakes and simulated HTTP. `verify.ps1 -Live` is their first real check.
2. **Model choice** depends on rules about model names (for example "flash-lite", "instant", "haiku"). If a provider renames its models, ZORO may pick badly or find nothing. Choosing a model explicitly in Settings always overrides the rules.
3. **Token estimates** (used for budget checks and history limits, and for usage from custom servers that don't report it) assume about 4 characters per token. That undercounts Devanagari text. The worst-case budget check offsets some of that.
4. **Groq and Gemini are assumed to be free tier.** If billing is on in your account, set the provider's billing to Paid and enter its prices in Settings; otherwise ZORO can't count that spend against your budget.
5. **Fast or deep** is decided by keywords and message length.
6. **qwen2.5:3b tool calling** may be unreliable. The live test measures it.
7. **Secret detection** is a heuristic. It may refuse a harmless 12-digit number as a memory, or miss an unusual secret.
8. **Conversation history** doesn't store the cost of each message, so older cloud replies show their provider and model but not Free or Paid. The usage totals are still accurate.
9. **No editor for the fast/deep provider order** in the UI. It can be changed through `PATCH /api/settings`.
