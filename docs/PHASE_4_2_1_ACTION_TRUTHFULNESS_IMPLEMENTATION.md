# Phase 4.2.1 — Action truthfulness and conversation context

Branch `feature/phase4-action-engine`, HEAD `91d2a8c`, nothing committed.

## Verdict: CONDITIONAL PASS

The reproduced failure is fixed and verified on the Victus. The condition: the check on free model text matches
wording, so an unusual phrasing can still get through (section 9). Receipts themselves come only from action records.

| Done criterion | Result | Evidence |
|---|---|---|
| 1. Old receipts cannot create false success | Met | History filtered and receipt wording withheld; 0 receipts without an action in 102 real-model no-action turns |
| 2. Every success receipt has a fresh action | Met | Receipts written from the turn's record; imitations withheld |
| 3. Unsupported execution promises prevented | **Partly** | Known wordings withheld; unseen wordings can pass |
| 4. References resolve or ask | Met | Tests, real model, hardware |
| 5. State questions query Windows | Met for recognised wordings | 18/18 real model; recorded `is_app_running` on hardware |
| 6. Voice variations cannot confirm falsely | Met for text | "restore calculators" tested typed; nothing was spoken in this phase |
| 7. Desktop control still works | Met | Full suite, hardware |
| 8. Focused tests pass | Met | 103/103 |
| 9. Type and static checks | Met | mypy clean; ruff at the 140 findings present before this phase |
| 10. No unrelated change lost | Met | Section 11 |

## 1. Root cause of receipt imitation

When a message was not parsed as a desktop command, the model's text went to the user unchecked, and the history
given to it contained earlier receipts. "Bring it back" was not parsed, so the 3B model repeated the latest receipt.

## 2. Root cause of stale-state answers

Looking at Windows depended on the model choosing to call the tool. "Is it still open?" was not recognised as a
state question, so the model answered from the conversation.

## 3. Backend changes

- References and more phrasings are parsed before any model is involved.
- State questions are answered by a recorded read-only look, with no model.
- Model text is released sentence by sentence through a truth check. Harmless text still streams.
- Command-like messages that cannot be read get "I didn't understand that" without a model.
- After an operation, model remarks about applications carry "(I haven't done anything on your PC for that message.)"
- A model that calls a desktop read tool is not asked to word the result; the observation is the reply.
- "I want X" asks before opening. "I need X open" opens.
- A minimized window is no longer described as in front.

## 4. Context resolution

The target is the application of the last desktop action in this conversation. If a later user message names a
different application, ZORO asks which. With no action, a single mention is used; otherwise it asks. Another
conversation contributes nothing. The resolved command ("Minimize Calculator.") is what gets recorded and run.

## 5. Receipt integrity

- Receipts are still written only by `receipts.py` from the current action.
- Backend replies are stored as provider `zoro`, model `record` (no schema change) and hidden from models,
  together with the request that led to them. Older receipts are recognised by their wording.
- Status answers read "From my records. At HH:MM: ...", so history cannot look like a new result.
- The action state machine and permissions are unchanged.

## 6. Files changed in this phase

| File | Change |
|---|---|
| `backend/zoro/intelligence/truth.py` | New: claim check, history filter |
| `backend/zoro/desktop/context.py` | New: reference candidates |
| `backend/tests/test_truthfulness.py` | New: 103 tests |
| `backend/zoro/intelligence/orchestrator.py` | Response boundary, state answers, references |
| `backend/zoro/desktop/requests.py` | Phrasings, references, state questions |
| `backend/zoro/desktop/control.py`, `catalog.py` | Observation, foreground wording, plurals |
| `backend/zoro/execution/desktop_tools.py`, `registry.py` | Pass the resolved request to tools |
| `backend/zoro/actions/receipts.py` | Status wording |
| `backend/tests/test_actions.py`, `test_credential_remediation.py`, `test_desktop.py` | Updated expectations |
| `CHANGELOG.md`, `ARCHITECTURE.md` | Notes |
| this report | New |

No desktop or frontend source changed. No new dependency.

Tests changed on purpose: state questions no longer involve a model, so two `test_desktop.py` tests that scripted a
model answer were replaced and two that no longer apply were removed. The status-answer wording and one assertion
about what a model is shown were updated.

## 7. Tests

`test_truthfulness.py` covers groups A–G: imitated receipts, follow-ups, promises, live state, speech variations,
conversation isolation and regressions, against a simulated Windows.

- Focused file: 103 passed.
- Full backend suite: 1116 passed, 2 failed, 8 skipped, 6 deselected. The 2 failures are the voice tests that
  failed before this phase in this environment (no voice packages); that file passes 55/55 in the voice environment.
- Disabling the new code makes the new tests fail (checked on an earlier 81-test version: 20 failures without the
  text check and history filter, 33 without state questions and parsing).

## 8. Real local model (qwen2.5:3b)

Real model and orchestrator with a **simulated Windows**: 34 conversations, 6 runs each.

| Measure | Result |
|---|---|
| Turns that should act: correct app and operation | 114/114 |
| State questions that looked | 18/18 |
| Turns where nothing ran | 102 |
| Receipts among those | 0 |

I read every distinct reply where nothing ran; none claimed an operation. Several were unhelpful (section 9).

### Real app, real Windows (Victus)

Test build driven by typed messages, separate data directory (`ZORO-phase4-validation-data\v421`, confirmed from
the files it created), window state checked by a probe that imports nothing from ZORO. 43 messages.

- Open → Minimize → "Bring it back" in 5 new chats: 15/15.
- Follow-ups (restore, put back, "restore calculators", maximize, switch back, bring forward): 14/14.
- State and no-action cases: 11 messages, all replies correct. My script marked 3 as failures because it expected
  a UI action event from read-only lookups and no record at all for a "which app?" question. The stored records
  show both lookups ran `is_app_running`, and the question ran nothing.
- Window minimized and restored outside ZORO: both reported correctly.

No page errors. Production database and backup hashes unchanged. The normal executable was restored.

## 9. Known limitations

- **The text check is pattern-based.** On sentences written after the rules, it missed 14 of 15 false claims in
  ordinary turns and 8 of 15 in command-like turns. The later rules (no model for unreadable commands, the added
  "I haven't done anything" line) cover many of the command cases, not all claims. Honest sentences withheld in the
  same checks: 0 of 18.
- A guarantee would need a stronger restriction, for example no free model text in any turn that follows an
  operation in the conversation. That costs ordinary conversation, so it is your call.
- Unrecognised wordings do not act. "Get the calculator up on screen again" reports its state instead of restoring;
  "Same for Chrome" only reports on Chrome; "Undo that" and "Where did it go?" get vague replies.
- "Switch back" means the application last used in this conversation, not the previous foreground window.
- The not-understood reply can catch short chatter, and the added line can be noisy.
- "Open Paint" opened it without bringing it to the front in one hardware run. The receipt claimed only that the
  window was open, which was true.
- Voice was not exercised with a microphone.

## 10. Security considerations

- No new ability: no shell, typing, clicking, closing, file access or arbitrary paths. Catalog and permission
  policy unchanged; the intent classifier remains.
- References resolve only to catalog applications, from this conversation.
- The credential guard runs first, as before. All processing stays local with the local model.

## 11. Git status and preservation

- Branch and HEAD unchanged; nothing staged, committed, pushed, merged, reset or stashed.
- 46 entries in `git status -uall`: the 43 recorded before editing plus the 3 new source and test files (this
  report adds one).
- Files recorded before editing are byte-identical except those listed in section 6, so the Phase 4.1S and 4.2
  work is preserved.
- The other two worktrees have the same status and diff hashes as before. Production database untouched.
