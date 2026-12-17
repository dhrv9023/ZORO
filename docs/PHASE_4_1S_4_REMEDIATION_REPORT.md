# Phase 4.1S.4: Credential Protection Remediation

Date: 2026-12-13. **Uncommitted**, on `feature/phase4-action-engine` at `91d2a8c`.

**Verdict: CONDITIONAL PASS.** All three high-severity findings are fixed for every case the reviews demonstrated.
The condition: detection is heuristic, and on wordings it had not been tuned to it still misses some (section 4).

## 1. Findings and fixes

### Finding 1: detection bypasses. Fixed for the demonstrated forms

`my pw is …`, `my password - …` and `"password": "…"` are detected, as are the other forms in the review: arrows,
markup, tags, JSON and `KEY=value`, table bars, "I use … to log in" / "as my password", "the password I use
is …", "changed my password to …", PIN and OTP digits, safe combinations, and Hindi including Devanagari.

One general rule was added: a message that names a credential and contains a password-like token (letters with
digits, or symbols) counts as a disclosure.

For model-written memories the rule is stricter: if the user's message merely **mentions** a credential, nothing is
written, however the model words it.

### Finding 2: refused credentials in chat history. Fixed for the demonstrated forms

One function, `holds_credential`, now decides what the turn treats as sensitive and what the history keeps. It also
covers a request with no separator ("Remember my password hunterseven"). The placeholder is applied in
`ConversationStore` before the row is written, so the value never reaches the database file.

A request with no value in it ("Remember my login.") is kept as context.

### Finding 3: ordinary replies erased. Fixed

Text ZORO or a model wrote is judged by a separate `reply_holds_credential`: private keys, known key formats, a
password inside a URL, or a bearer token. Talk and code about passwords is kept. A reply is still withheld when the
user's own message in that turn disclosed a credential, since it may repeat it.

## 2. Persistence paths

| Path | Behaviour |
|---|---|
| User message and conversation title | Placeholder on disclosure |
| Assistant reply | Placeholder if the turn was sensitive or the text holds a real secret; some shapes are masked in place |
| Error notice after a sensitive turn | Fixed text; the provider's message is not stored |
| Crash log after a sensitive turn | Exception type only |
| Exception from a private tool (`remember`) | Type only in the log |
| Memory: model, Settings create and edit | One storage check |
| Action records | `safe_text` uses the same detector |
| Conversation summaries | None exist |
| Database audit command | Judges user rows and reply rows as they would be judged on the way in |

## 3. Tests

New file `backend/tests/test_credential_remediation.py`, fabricated values only: the three demonstrated bypasses and
about 45 other disclosures (checked against every table and the database bytes), reworded memory proposals, the
two-message path, provider-failure and crash paths, instructional replies kept exactly, real secrets in replies,
non-disclosures, ordinary memories, and input timing. Before the fix, 73 of its first 106 cases failed.

| Run | Result |
|---|---|
| Both credential files, tools, actions, storage, orchestrator, API, WebSocket, intent, foundation, core | **494 passed** |
| `mypy zoro` | Clean, 84 files |
| `ruff check .` | 140 errors; parent 142 |

**Voice baseline** (`test_voice_manager.py`):

| Environment | Parent `91d2a8c` | With the fix |
|---|---|---|
| Phase 4 (no voice packages) | 2 failed, 53 passed | 2 failed, 53 passed (same two tests) |
| With voice packages | 55 passed | 55 passed |

Not regressions. The full suite and the desktop window were not run.

**Real local model** (`qwen2.5:3b`, 5 runs of each of 5 demonstrated cases): 0 of 25 left the value in memory or
history. Two instructional answers, one security answer and one ordinary memory were stored exactly as shown.

## 4. Known limitations

### Measured on a held-out set (15 wordings, run without tuning to it)

| Password | Kept in history | Bare value could become a memory |
|---|---|---|
| Plain word | **6 of 15** | 1 of 15 |
| Letters and digits | 1 of 15 | 1 of 15 |

Missed with a plain word: "you should know my password, it is X", "use X for the router", "login: admin, pass: X",
"the admin pw X", "my password? X", "credentials - admin:X". One of ten ordinary sentences was wrongly redacted
("Show me how to hash a password in Node18.").

A first "unseen" set of 26 went from 19 missed to 1 after tuning; it is not evidence of general accuracy.

### Others

- A value with no label or context ("hunterseven", then "remember that") cannot be recognised.
- Split across messages, spelled out, obfuscated, or in languages other than English and simple Hindi.
- "The default router password is admin." from the user is treated as a disclosure.
- More requests now write no memory, including harmless ones that mention a credential ("Remember that I need to
  change my password on Friday").
- Harmless requests are still refused without a model (review finding M1), for example "Keep the secrets out of
  git". Their text is now kept in history.
- The current message still reaches whichever model answers it, including an enabled cloud model.

## 5. Remaining risks and open items

- The **three "0 matches" database audits were run with the old detector.** The new one is broader; rerunning them
  needs your authorisation. The separate `strict_audit.py` and `wal_audit.py` tools predate this change and judge
  replies with the user-message rule.
- In one real-model run the model wrote "I've saved what you shared" when nothing was saved. This is the model's
  own prose (Phase 4.1V finding D2), not addressed here.
- Not addressed, as outside this phase: review findings M1 to M3 and L2, L4 to L6, and the scanner still opens
  databases with `mode=ro`, which creates side files (L3). L1, the slow pattern, is fixed because the pattern was
  being edited.

## 6. Files changed in this phase

| File | Change |
|---|---|
| `backend/zoro/security/credential_guard.py` | Detection, separate reply check, stricter memory rule, audit |
| `backend/zoro/memory/conversations.py` | User text and written text judged differently |
| `backend/zoro/intelligence/orchestrator.py` | One sensitivity decision; safe error notice and log |
| `backend/zoro/execution/registry.py` | Private tool exceptions logged by type only |
| `backend/tests/test_credential_remediation.py` | New |
| `CHANGELOG.md` | Wording corrected |
| `docs/PHASE_4_1S_4_REMEDIATION_REPORT.md` | This report |

The other Phase 4.1S changes and reports are preserved. `git status` shows 9 modified files and, untracked, the
guard, two test files and the reports. Nothing is staged or committed. The other worktrees and the production
database and backup are unchanged. Phase 4.2 was not started.
