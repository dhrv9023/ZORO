# Phase 4.1S.3: Final Security Code Review

Date: 2026-12-13. Branch `feature/phase4-action-engine`, uncommitted changes on top of `91d2a8c`. Review only.

## Verdict: FAIL. Not ready to commit.

The refactoring is sound: every memory write goes through one check, and the tests pass. The **detector** is the
problem. It misses common ways of stating a password, and it also flags ordinary text, which is then removed
from chat history for good.

| Severity | Count |
|---|---|
| Critical | 0 |
| High | 3 |
| Medium | 3 |
| Low | 3 |

All findings were reproduced with synthetic values only, using a fake model and throwaway databases.

## High

### H1. A bare password can still become a memory

This is the original bug, with different wording. If the user's sentence is not recognised and the model
proposes only the value, the value is saved.

| User says (synthetic) | Model proposes | Result |
|---|---|---|
| `my pw is hunterseven` | `hunterseven` | Saved as memory; message and title kept |
| `my password - hunterseven` | `hunterseven` | Same |
| `**password**: hunterseven` | `hunterseven` | Same |
| `{"password": "hunterseven"}` | `hunterseven` | Same |
| `I use hunterseven to log in` | `hunterseven` | Same |

Also not recognised: `"api_key": "..."` (quoted keys, as in JSON or config), `my password → X`,
`<password>X</password>`, `my credentials are admin and X`, `the combination to my safe is 12-34-56`.

The proposal was forced by the test. The first desktop failure showed a real model proposing a bare value.

### H2. A refused request is still written to chat history and the title

| User says | Reply | Stored |
|---|---|---|
| `my password hunterseven, remember it` | "...Nothing was saved." | The full message, in `messages` and as the conversation title |
| `Remember that my pass word hunterseven` | Same | Same |

The request check recognises these and the history check does not. The reply's claim is false.

### H3. Ordinary text is replaced in history (new regression)

A flagged message is stored as a placeholder, permanently. It disappears from History after reload, and the
model cannot see it in later turns. These were all withheld:

- `password = input("Enter password: ")`
- `token = response.json()["access_token"]`
- `api_key = os.getenv("API_KEY")`
- `def login(user, password: str) -> bool:`
- `Your API key is found under Settings.`
- `Your password was rejected by the server.`
- `Forgot password: click the link below.`

End to end: asked "How do I read a password in Python?", the answer containing
`password = getpass.getpass()` was stored as the placeholder. The parent commit keeps it.

This contradicts the Phase 4.1S report, which says talk about passwords is kept. Coding help is the likeliest
case to hit it.

## Medium

- **M1. Ordinary requests are refused without asking a model.** `Note the token expiry is 15 minutes...`,
  `Save the password reset email template to drafts`, `Store passwords hashed with bcrypt`,
  `Can you keep the SSH keys section short?`, `Keep the secrets out of git`.
- **M2. Some secrets are refused as memories but kept in chat history and titles:** `mera password X hai`,
  `मेरा पासवर्ड X है`, `meri pin 4821 hai`, card numbers, Aadhaar numbers. The parent commit also kept these, so
  it is not a regression, but the CHANGELOG says a message with a credential is stored as a placeholder.
- **M3. The three "0 matches" audits share these blind spots.** The audit uses the same detector, and reads
  chat messages with the narrower history check. A zero result does not cover H1, H2 or M2 wordings.

## Low

- **L1.** `python -m zoro.security.credential_guard` opens with `mode=ro` only, so on a WAL database it can
  create `-shm` and `-wal` files. The Phase 4.1S report still gives this command for the production database.
- **L2.** A tool name invented by a model is stored as given (64 characters at most) in the action record and
  message tool list. Not reproduced.
- **L3.** The Phase 4.1S report says detection includes everything `secret_filter` caught. That is true for
  memories only.

## Persistence paths

| Path | Protection | Result |
|---|---|---|
| User message | `ConversationStore.add_message` → `_storable` | H2, H3, M2 |
| Assistant reply | Same, plus placeholder when the request is sensitive | H3 |
| Error notice | `_storable` | Covered, same detector |
| Conversation title | `_storable` on the first message | H2, M2 |
| Summaries, rename | None exist | Not applicable |
| Memory: model `remember` | `_clean`, with the user's words | H1 |
| Memory: API create and update | `_clean`, content only | Covered, same detector |
| Search index | Trigger on `memories` | Follows memories |
| Action records | `safe_text`; all current tools with arguments are `private` | Covered, same detector |
| Usage ledger, settings | No message text | Not applicable |
| Log | Lengths, codes and tool names; redaction filter | No message text found in any log statement |
| Voice | Submits to the same orchestrator | Same as typed text |

## Other checks

- **Refusal behaviour:** a recognised request gets a fixed reply with no model call. A refused model proposal
  ends the turn with the same reply. `remember` refuses without the user's words. A failing check refuses.
- **Database and migrations:** no schema or migration change. Existing rows are not touched.
- **Scope:** every code hunk belongs to 4.1S; the one changed test is required by the new design.
  `docs/` is untracked and also holds the Phase 4.1V report and two audit documents. Decide which to commit.
- **Whitespace:** `git diff --check` is clean.

## Tests

| Run | Result |
|---|---|
| Credential guard, tools, orchestrator, actions, storage, API (two files), intent, websocket | **345 passed** |
| `test_cancelling_a_recording_discards_it`, `test_interrupting_speech_is_immediate_and_keeps_the_conversation` | Fail here and on an untouched copy of `91d2a8c`: **existing failures** |
| `mypy zoro` | Clean, 84 files |
| `ruff check .` | 141 errors; parent 142 |

The full suite, the live model and the desktop window were not run. No new test failures.

## Coverage gaps

The tests use mostly the wordings the detector was written for. Missing:

1. A table of unrecognised wordings paired with a bare-value model proposal (H1).
2. An assertion that every refused request also leaves no value in `messages` or the title (H2).
3. Assistant replies containing code and ordinary sentences with "password", "token" or "key" (H3).
4. Refusal of ordinary "save", "note" and "keep" requests (M1).
5. Hindi, card and ID numbers in history (M2).

## Known limitations that remain by design

Free-text detection cannot recognise a password with no label or context, one split across messages, spelled out
or obfuscated. The current message still reaches whichever model answers it, including an enabled cloud model.

## Suggested direction (not implemented)

- Use one decision for "refused" and "not stored", which closes H2.
- Narrow the history check to values that look secret, or skip code, which addresses H3.
- Extend the label forms (`pw`, dash, quoted keys, markup) and add the cases above as tests.

## A choice for you

The uncommitted change is still much safer than `91d2a8c` for memories. Its one change for the worse is H3, plus
M1. If you want the protection in your everyday build soon, committing the memory boundary while dropping or
narrowing the history placeholder is an option. It needs your approval and a small change.

## Boundaries kept

Only this file was added. No application code, database or user data was changed. Nothing was staged, committed
or pushed, and Phase 4.2 was not started.
