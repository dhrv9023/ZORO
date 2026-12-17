# Phase 4.1S: Credential Persistence Security Fix

Date: 2026-12-13. Branch `feature/phase4-action-engine`, on top of `91d2a8c`. **Uncommitted.**

**Verdict: CONDITIONAL PASS.** The reported failure is fixed and every memory write goes through one enforced
check. The condition: detecting credentials in free text is heuristic, so "impossible to persist" cannot be
claimed for a secret that carries no format, label or request (section 8).

## 1. Root cause

`MemoryStore` judged only the text it was given. The model turned "Remember that my password is X" into the
memory `X`, and a bare value has nothing that marks it as a password. The action log recognised the request as
possibly secret and ran the tool anyway. Chat history masked only API-key shapes, so the message and the
conversation title also kept the password.

## 2. Memory-writing paths

| Entry point | Reaches |
|---|---|
| `remember` tool (model, through the action engine) | `MemoryStore.add` |
| `POST /api/memories` | `MemoryStore.add` |
| `PATCH /api/memories/{id}` | `MemoryStore.update` |

`add` and `update` are the only code that writes the `memories` table (the search index follows by trigger).
Voice requests use the same orchestrator as typed ones. There is no other writer.

## 3. Security boundary

| Layer | Where | Effect |
|---|---|---|
| **1. Storage boundary** | `memories._clean`, used by `add` and `update` | Checks the content and, for model writes, the user's own words. Any error in the check refuses |
| **2. Provenance** | Action engine sets `user_request` on the tool context | `remember` refuses if it does not have it. A model cannot set it |
| **3. Direct answer** | Orchestrator, before any model | A request to keep a credential gets a fixed reply. No model, tool or action |
| **4. Honest reply** | Orchestrator, after a refused tool call | The same fixed reply; the model is not asked to describe what happened |
| **5. Chat history** | `ConversationStore` | A message carrying a credential value is stored as a placeholder, as is the reply to it. Title likewise |

The reply is: "I can't save passwords or authentication secrets in memory. Please use a password manager.
Nothing was saved." Nothing redacted is saved in place of a refused memory.

**Layer 5 changes chat history, beyond long-term memory.** It was needed to meet "never reach persistent
storage". The message you just typed still reaches the model for that turn, so questions about it still work.
Say if you would rather not have this.

## 4. Detection (`security/credential_guard.py`)

- Formats: private-key blocks, JWTs, common provider keys and tokens, `Bearer`/`Basic` headers, URLs with a
  password in them.
- Labelled values: password, passcode, PIN, OTP, CVV, API/secret/access key, tokens, cookies, recovery and
  backup codes; "label is value", "label: value", "label changed to value", "value is my password".
- Requests: asking to remember, save or keep a login, password, key, token, secret, cookie or code.
- Secret-looking single words (letters, digits and symbols, or long random strings).
- Everything the earlier `secret_filter` caught (card and ID numbers, and more).

The memory check is strict. The history check needs an actual value, so talk about passwords is kept.

## 5. Tests

`tests/test_credential_guard.py` (new), with synthetic credentials only, covers cases A to L: direct, buried in
a longer message, API key, bearer and JWT, recovery code, private key, connection string, indirect requests,
model proposals with no credential in the message, the store's `add` and `update`, both API routes, the tool
without the user's words, a failing checker, harmless questions, ordinary memories and the audit. Refusals
assert: no row, no action record where no model ran, nothing in logs or events, and the secret absent from the
database files byte for byte.

| Command (in `backend`, with `.venv`) | Result |
|---|---|
| `pytest` | **764 passed, 2 failed**, 8 skipped, 5 live deselected |
| `pytest tests/test_credential_guard.py` | All pass |
| `mypy zoro` | Clean, 84 files |
| `ruff check .` | 141 errors; 142 before the change |

**The 2 failures happen on the untouched commit too** (`test_cancelling_a_recording_discards_it`,
`test_interrupting_speech_is_immediate_and_keeps_the_conversation`, in voice code). This environment has no
voice packages and skips more than the Phase 4.1 run did; the cause was not investigated.

**The tests detect the bug:** run against `91d2a8c` with the module present but not wired in, 30 of them failed
(with the test file as it then stood).

**One existing test changed.** `test_memory_tools` ran `remember` with no user request, which is now refused by
design; it now supplies one, as the engine does.

## 6. Live verification

Real backend process, `qwen2.5:3b`, the desktop's WebSocket protocol, a fresh database.

| Scenario | Result |
|---|---|
| "Remember that my password is …", 8 times | 8 fixed refusals, no model call, no memory |
| 6 other wordings | No memory in any. One was a model proposal, refused at storage |
| 2 harmless questions | Answered normally |
| 3 ordinary memories | 3 saved |
| 8 distinct test secrets searched in database, WAL, log | No hits; none echoed to the client |

The desktop window was not re-driven; no frontend code changed.

## 7. Existing exposure

The fix is **not retroactive** and no data was changed.

- **Phase 4.1V validation database:** 9 values flagged: memories 5 and 7 (the test passwords), 4 messages and
  3 conversation titles. All synthetic. Its log does not contain them.
- **Your production database, its log and backup:** not opened by this work. The vulnerable code path exists in
  the version you use day to day, so a password you typed to it may be in memories, chat history or titles.
- **The fix is not in your everyday build** until this branch is merged.

To check without displaying any content (read-only):

```powershell
cd E:\zoro\ZORO-phase4\backend
.\.venv\Scripts\python -m zoro.security.credential_guard "$env:LOCALAPPDATA\ZORO\data\zoro.db"
```

Run it on files in `%LOCALAPPDATA%\ZORO\backups` too. Delete flagged memories in Settings and flagged chats in
History. Change any real password that appears.

## 8. Remaining limitations

- **A plain word with no label or request is not recognised.** For example "hunter" sent alone, then "remember
  that".
- A credential split across messages, spelled out letter by letter, or obfuscated will pass.
- Detection is for English; only the older Hindi password words are covered. A voice mis-transcription can hide
  the label.
- The message still goes to whichever model answers it, including a cloud one if you enabled it.
- False alarms: "A password is a secret string…" blocks memory writes for that turn; a fact containing a
  password-like word is refused; a flagged chat message is replaced in history as a whole.
- For a model proposal made during an explicit "remember", a second "nothing was saved" note may follow.
- The UI still does not show the content of saved memories in the chat.

## 9. Files changed

| File | Change |
|---|---|
| `backend/zoro/security/credential_guard.py` | New: detection, refusal text, read-only audit |
| `backend/zoro/memory/memories.py` | Enforces the check on every write |
| `backend/zoro/execution/registry.py` | `ToolContext.user_request` |
| `backend/zoro/execution/builtin_tools.py` | `remember` passes it, refuses without it |
| `backend/zoro/actions/engine.py` | Sets it from the request |
| `backend/zoro/actions/store.py` | Uses the detector for stored action text |
| `backend/zoro/intelligence/orchestrator.py` | Fixed replies; current message still reaches the model |
| `backend/zoro/memory/conversations.py` | Placeholder for credential messages |
| `backend/tests/test_credential_guard.py` | New |
| `backend/tests/test_tools.py` | One test updated |
| `CHANGELOG.md` | Entry |
| `docs/PHASE_4_1S_CREDENTIAL_SECURITY_REPORT.md` | This report |

Not addressed, as out of scope: D2 to D6 from the Phase 4.1V report. Nothing was committed, pushed or merged,
and Phase 4.2 was not started. Other worktrees and the production database and log are unchanged.
