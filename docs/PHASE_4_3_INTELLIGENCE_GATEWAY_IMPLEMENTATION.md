# Phase 4.3 — Intelligence gateway and Gemini

## 1. Verdict: PASS

All criteria pass, including one real request to Gemini. Section 13 lists what the checks cannot cover.

| Acceptance criterion | Result | Evidence |
|---|---|---|
| 1. Qwen still works | PASS | Real app, real `qwen2.5:3b`, real Windows |
| 2. Gemini behind a provider-independent interface | PASS | `gateway.py`; existing `Provider` interface |
| 3. Missing key does not break local use | PASS | Real app |
| 4. Hybrid routing | PASS | Tests; local side also in the real app |
| 5. Local-only makes no cloud request | PASS | Tests |
| 6. Cloud requests privacy-filtered | PASS, with limits | Tests; detection is heuristic (section 13) |
| 7. ₹200 ceiling enforced | PASS, by estimate | Tests; Google's own bill not compared |
| 8. Usage survives restart | PASS | Tests |
| 9. Cloud failures fall back safely | PASS | Simulated failures; missing key in the real app |
| 10–11. Action engine and approvals intact | PASS | Tests; action engine files unchanged in this phase |
| 12. No key in source, logs, database, frontend, Git changes | PASS | Synthetic-key test; pattern scan |
| 13–14. Focused and regression tests | PASS | Section 10 |
| 15. Builds and starts | PASS | Section 12 |
| Live Gemini request | PASS | One request, section 11 |

## 2. Architecture changes

A provider interface, registry, circuit breaker, usage ledger, key store and a Gemini adapter already existed, so
nothing was rebuilt. Added: one gateway all model calls pass through, a defined cloud boundary, a Hybrid mode, and a
budget that reserves money before spending it.

## 3. Files

New: `intelligence/gateway.py`, `intelligence/cloud.py`, `tests/test_gateway.py`, this report.

Modified (backend): `intelligence/` `orchestrator, router, budget, catalog, pricing, model_select, errors, types,
providers/gemini, providers/ollama`; `memory/settings_store, usage`; `api/ai_routes`; `security/redaction,
credential_guard` (one pattern each, for Google's new `AQ.` keys); `tests/test_live, test_orchestrator,
test_providers`.

Modified (desktop): `AiSettings.tsx`, `format.ts`, `types.ts`, `fixtures.ts`, `ai.test.tsx`, `voice.test.tsx`.

Docs: `CHANGELOG.md`, `ARCHITECTURE.md`, `README.md`. No new dependency and no database migration.

## 4. Routing

- **Local only** (default): Ollama only.
- **Hybrid**: local unless a question shows at least two signs of demanding work (planning, comparison, analysis,
  design, depth, constraints), or one in a long message. Operations, app questions and memory requests stay local.
- **Fallback** is behaviour, not a setting: if Gemini is missing, off, failing or over budget, the local model answers
  and the reply ends with "(Gemini was not used: reason. The local model answered.)"
- The older Automatic, Cloud first and Pinned modes remain and follow the same boundary and budget. Cloud first and
  Pinned do send ordinary messages to the cloud.

Cloud use needs consent, the Gemini switch and "Allow paid models". No model is used to choose a model.

## 5. Gemini

Official `google-genai` SDK (2.34.0, already installed). One request, no retries, 60 s timeout, 2,048 output tokens at
most, low thinking, and `store: false`. Structured replies are validated by the backend, and a misfit is an error.
Nothing in the app uses structured replies yet.

## 6. Model and endpoint

`gemini-3.5-flash-lite`, configurable. Google's pages list it as stable, with structured output and function calling
(checked 2026-12-13). Endpoint:
`https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:streamGenerateContent`.
Google's docs now favour a newer Interactions API, and I found no explicit statement that this endpoint serves 3.5
models. The live test settles that. If the model is not on the key's live list, ZORO does not substitute another.

## 7. Key

Read by the backend from `GEMINI_API_KEY` (environment or the Git-ignored `backend/.env`), or from Windows
Credential Manager. Never shown by the API or typed into
the settings page.

## 8. Privacy

A cloud request contains a fixed prompt, the date and the message just typed. Never: history, memories, PC status,
tool results. Messages stay local if they look like they hold credentials, contact details, ID or account numbers,
file paths, environment variables, cookies, or personal matters such as salary or health; if they exceed 6,000
characters; or if they depend on earlier messages. The gateway repeats the check itself, so a caller's mistake cannot
send them.

## 9. Budget

- ₹150 a month by default. No setting, nor an edited database, can exceed ₹200.
- Price: $0.30 per million input tokens and $2.50 per million output (Google's paid tier). Own prices can be entered.
- Conversion: ₹100 per dollar (configurable, 80–200) plus 25% for GST and bank charges.
- The worst case is recorded in the same database statement that checks the limit, before sending. Twenty simultaneous
  reservations against a budget for three gave exactly three.
- If usage is unknown after a timeout or lost connection, the worst case stays charged.
- A free-tier key is counted the same way, because ZORO cannot tell which tier a key is on.

## 10. Tests

| Run | Result |
|---|---|
| `tests/test_gateway.py` | 119 passed |
| Full backend | 1235 passed, 2 failed, 8 skipped, 6 live tests not run |
| Voice tests in the voice environment | 55 passed |
| Desktop | 127 passed; type check clean |
| mypy / ruff | clean / 139 findings, against 140 before this phase |

The 2 failures are voice tests that failed before this phase in this environment. Gemini tests use the real SDK with a
fake network. Existing tests were changed where they asserted free Gemini billing, a larger default model, or the old
budget function.

## 11. Real API smoke test

One request through the gateway, against the validation database, sending only "Reply with exactly: OK" (limit 64
output tokens).

| | |
|---|---|
| Result | Replied "OK", finished normally |
| Model | `gemini-3.5-flash-lite`, on the key's live list |
| Latency | 0.95 s |
| Usage | 118 input tokens, 1 output token, reported by Google |
| Recorded cost | $0.0000379 (about half a paisa) |

A first attempt failed before reaching Google, so nothing was sent or charged: **Norton's HTTPS scanning** re-signs
connections with a root that Windows trusts and Python's bundled list does not. The Gemini client now verifies
against the Windows certificate store; verification remains on. Norton can therefore read this traffic, including the
key, as it can for other programs. The Claude, Groq, OpenRouter and custom adapters were not changed and may fail
the same way.

The key is in `backend/.env`, which Git ignores, on the user's instruction. It was pasted into a chat, so it is also
in that transcript and should be replaced.

## 12. Build and startup

Release build succeeded and started; health `ok`. In the real app with separate data: local chat; consent required
before Hybrid; a ₹201 limit rejected; a demanding question answered locally with the reason; Calculator opened,
minimized and restored, checked by an independent probe; settings page correct, no page errors.

## 13. Limitations

- Private-detail detection is pattern-based and will miss unusual wording ("my sister's illness", names, pasted
  prose). Hybrid lowers this risk and does not remove it.
- Hybrid's signs are English words. A hard question without them stays local.
- Cloud answers have no memory of the conversation.
- The ₹ figures are estimates. Months are counted in UTC, which may differ from Google's. Use of the same key outside
  ZORO is not seen. A spending cap in Google's console is a worthwhile second line.
- Only priced requests count towards the limit. Groq is still treated as free unless declared paid.
- Google may use free-tier content to improve its products. On paid projects created since 26 October 2026, request
  logging is on by default, up to 55 days; it can be turned off in AI Studio. The effect of `store: false` on that is
  not confirmed.
- The text check from Phase 4.2.1 applies to Gemini's words too, with the same limits.

## 14–16. Git

Branch `feature/phase4-action-engine`, HEAD `91d2a8c`. Nothing staged, committed, pushed or merged. All earlier
uncommitted work is kept; files from earlier phases are byte-identical except those in section 3. The other two
worktrees and the production database are unchanged. Phase 4.4 not started.
