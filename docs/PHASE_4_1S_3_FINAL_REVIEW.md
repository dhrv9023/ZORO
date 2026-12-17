# Phase 4.1S.3: Final Security Review

Date: 2026-12-13. Reviewed: the uncommitted changes on `feature/phase4-action-engine`, against parent `91d2a8c`.

## Verdict: FAIL. Phase 4.1S is not ready to commit.

The design is sound: one enforced boundary covers every memory write, and no test regressed. The **detector** and
its wiring are not. Common ways of stating a password still reach memory and disk, refused passwords are still
written to chat history, and ordinary text is now erased from history.

| Critical | High | Medium | Low |
|---|---|---|---|
| 0 | 3 | 3 | 6 |

This report consolidates two reviews of the same code made the same day: this one, and one from a second session,
kept unchanged in `PHASE_4_1S_3_FINAL_REVIEW_OFFICE_SESSION.md`. The second session's findings were reproduced
here before being included (L5 excepted). The earlier version of this file said CONDITIONAL PASS and rated H3 as
Medium; both were too lenient.

All values below are fabricated. "Scripted model" means a fake model that proposes the bare value as a memory,
which is what the real model did in Phase 4.1V.

## High

### H1. A bare password can still become a memory

This is the original bug with different wording. If the sentence is not recognised and the model proposes only
the value, it is saved, and the message and conversation title are kept too.

| Not recognised at all (all reproduced) |
|---|
| `my pw is hunterseven` |
| `my password - hunterseven` |
| `my password → hunterseven` |
| `**password**: hunterseven` |
| `<password>hunterseven</password>` |
| `{"password": "hunterseven"}`, `"api_key": "hunterseven"` |
| `I use hunterseven to log in` |
| `my credentials are admin and hunterseven` |
| `the combination to my safe is 12-34-56` |

Also reproduced: "I use hunterseven as my password", "The password I use is hunterseven", "My password will be
hunterseven", "My pin number is 4821".

A second path uses H2: "Remember my password hunterseven" is refused but kept in history, and a following
"Remember what I just told you" saves the bare word.

The **real local model did not propose the bare value in 30 attempts** (6 scenarios, 5 runs each).

### H2. A refused password is still written to chat history and the title

The reply says "Nothing was saved" while the whole message is stored.

`asks_to_store` decides the refusal; `holds_credential` alone decides what is stored. A value with no "is", ":" or
"=" passes the first and not the second. Deterministic, and seen in 30 of 30 real-model runs.

Examples: "Remember my password hunterseven", "Save my wifi password hunterseven", "my password hunterseven,
remember it", "Remember my login: admin / hunterseven", "Remember my recovery codes 4821 9930 1177".

### H3. Ordinary text is permanently erased from history (new regression)

A flagged message is stored as a placeholder. It is gone from History after reload and from later context.

All of these were withheld: `password = input("Enter password: ")`,
`token = response.json()["access_token"]`, `api_key = os.getenv("API_KEY")`,
`def login(user, password: str) -> bool:`, "Your API key is found under Settings.", "Your password was rejected by
the server.", "Forgot password: click the link below.", "The default router password is admin.", "Passwords are
sensitive data."

End to end: asked how to read a password in Python, the answer containing `getpass.getpass()` was stored as the
placeholder. The parent commit keeps it. Coding help is the likeliest case.

## Medium

- **M1. Harmless requests are refused without asking a model:** "Note the token expiry is 15 minutes", "Save the
  password reset email template to drafts", "Store passwords hashed with bcrypt", "Can you keep the SSH keys
  section short?", "Keep the secrets out of git".
- **M2. Some secrets are refused as memories but kept in history and titles:** `mera password X hai`,
  `मेरा पासवर्ड X है`, `meri pin 4821 hai`, card numbers, Aadhaar numbers. The parent also kept these, so it is not
  a regression, but the changelog says otherwise.
- **M3. The three "0 matches" audits share these blind spots.** The scanner reads chat messages and titles with the
  narrower check, so H1, H2 and M2 wordings would not have been reported.

## Low

- **L1. A long unbroken string stalls the backend.** `_REVERSED` is quadratic: about 0.4 s for 8,000 characters
  (the message limit), 1.8 s for 16,000, on the event loop. Normal prose of that length takes 2 ms.
- **L2. Untidy refusals.** Text streamed before a refused save stays on screen ("I've saved that for you!" then the
  refusal). During an explicit "remember" a second "nothing was saved" note follows.
- **L3. Documentation.** The scanner's docstring and the Phase 4.1S report call it read-only; run directly it
  creates `-shm` and `-wal` files. The report still gives that command. Its claim that detection includes all of
  `secret_filter` holds for memories only. The changelog overstates the protection.
- **L4. Harmless facts refused as memories:** "User's pin code is 110001", "User collects vintage pins", "User
  wants to learn about API tokens".
- **L5. A tool name invented by a model is stored as given** (up to 64 characters) in action records. Not
  reproduced.
- **L6. Not introduced here:** with `ZORO_LOG_LEVEL=DEBUG` and a cloud provider, the SDKs' "Request options" log
  may include message text. Seen in their source, not run. Off by default.

Also: `MemoryStore.add` takes the user's words as an optional argument, so a future caller that omits it gets the
content check only. Two reports contain `C:\Users\…` paths; consider that before pushing.

## Persistence paths

| Path | Protection | Result |
|---|---|---|
| User message | `ConversationStore.add_message` → `_storable` | H1, H2, H3, M2 |
| Assistant reply | `_storable`, plus placeholder when the request is recognised (including failed and interrupted turns) | H3; missed wording stores both sides |
| Conversation title | `_storable` on the first message | H1, H2, M2 |
| Summaries, rename | None exist | Not applicable |
| Memory from the model | Content and the user's words | H1 |
| Memory API, create and update | Content only | Enforced, same detector |
| Search index | Trigger on `memories` | Follows memories |
| Action records and events | `safe_text`; tool parameters private | No leak found (see L5) |
| Error notices | `_storable` | No leak found |
| Application log | Lengths, codes, categories | No leak found at the default level |
| Voice | Same path as typed text; audio stays in memory | As above |

**Refusal behaviour:** a recognised request gets a fixed reply with no model call; a refused model proposal ends
the turn with the same reply; `remember` refuses without the user's words; a failing check refuses.

## Compatibility and scope

No schema or migration change; existing rows are untouched and reverting is safe. Every changed code file serves
this fix; no desktop or voice file changed. The one edited existing test is required by the new design.
`git diff --check` is clean. The untracked `docs/` also holds the Phase 4.1V report and the audit reports.

## Tests

| Run | Parent `91d2a8c` | With the fix |
|---|---|---|
| Tools, actions, storage, orchestrator, API, WebSocket, intent (plus the fix's new file) | 275 passed | 337 passed (rerun for this version) |
| `test_voice_manager.py`, Phase 4 environment, twice | 2 failed, then 1 failed | 2 failed, 2 failed |
| `test_voice_manager.py`, environment with voice packages | 55 passed | 55 passed |
| `mypy zoro` | Not run | Clean, 84 files |
| `ruff check .` | 142 errors | 141 errors |

The two voice failures are **not regressions**: they occur on the untouched parent, one intermittently, and pass
in the environment that has the voice packages. The cause was not established. The full suite and the desktop
window were not run.

**Normal use:** ordinary questions, ordinary memories and saving through Settings work, apart from H3, M1 and L4.

### Coverage gaps

1. Unrecognised wordings paired with a bare-value model proposal (H1).
2. Every refused request leaving no value in `messages` or the title (H2), and the two-message path.
3. Assistant replies with code and ordinary sentences about passwords, tokens and keys (H3).
4. Ordinary "save", "note" and "keep" requests (M1).
5. Hindi, card and ID numbers in history (M2). Long input timing (L1).

The existing tests mostly use the wordings the detector was written for, which is why they pass.

## Limitations that would remain after fixes

A password with no label or context, one split across messages, spelled out or obfuscated; languages other than
English; text already stored; and the model that answers (including an enabled cloud model) still sees the current
message.

## Files reviewed

`CHANGELOG.md`; in `backend/zoro`: `security/credential_guard.py`, `memory/memories.py`,
`memory/conversations.py`, `intelligence/orchestrator.py`, `actions/engine.py`, `actions/store.py`,
`execution/registry.py`, `execution/builtin_tools.py`; in `backend/tests`: `test_credential_guard.py`,
`test_tools.py`; the uncommitted reports in `docs`. Read for tracing: `security/secret_filter.py`,
`security/redaction.py`, `logging_setup.py`, `memory/database.py`, `api/ai_routes.py`, parts of
`voice/manager.py`.

## Recommendation

**Do not commit.** Suggested fixes, not implemented:

1. One decision for "refused" and "not stored" (H2).
2. Refuse a model-proposed memory whenever the request mentions a credential at all; add the label forms in H1.
3. Hide a reply only when the request was sensitive or the reply holds a real key format; skip code (H3, M1).
4. Fix the slow pattern (L1), add the tests above, correct the documents, and rerun the three audits.

If the protection is wanted sooner, committing the memory boundary without the history placeholder is an option.
It drops H3, leaves passwords in chat history as before, and needs your approval.

No application code, database or user data was changed. Nothing was staged, committed or pushed. Phase 4.2 was
not started. Probes used throwaway databases, since removed.
