# Phase 4.2: Desktop Control Foundation

Date: 2026-12-13. Branch `feature/phase4-action-engine`, HEAD `91d2a8c`. **Uncommitted**, on top of the uncommitted
Phase 4.1S work.

**Verdict: PASS.** All seven kinds of request work through the real ZORO window, the real local model and real
Windows. Section 11 lists what still needs a person.

## 1. Execution flow

```
"Minimize Chrome"
  → intent.py          a confident ACTION? (rules, no model)
  → requests.py        operation = minimize, target = chrome   (rules, no model)
  → model              offered only minimize_app; proposes {"app": "Chrome"}
  → registry           name, schema, characters
  → tool.suits         does the user's sentence ask for this operation?
  → permission policy  reversible, and listed
  → tool.prepare       resolve the user's target; refuse if the model named another app
  → ActionStore        planning → ready → running
  → control.py         asks Windows, notes which window it aimed at
  → control.check      looks at Windows again → verified / partial / contradicted / inconclusive
  → receipts.py        the reply, from the stored record
```

The model supplies only an application name, and even that must agree with what the backend found in the user's
own words.

## 2. Modules

| File | Role |
|---|---|
| `zoro/desktop/winapi.py` | The only code that calls Windows |
| `zoro/desktop/catalog.py` | Approved applications, discovery, identity, names |
| `zoro/desktop/requests.py` | The operation and target in the user's words |
| `zoro/desktop/control.py` | Operations and their independent check |
| `zoro/execution/desktop_tools.py` | The registered tools |

Additions to existing code: `Tool.relevant` and `Tool.prepare` (optional hooks), a `final` flag on refused
proposals so a hopeless request is answered at once, and what the check saw in receipts. No state, transition or
database schema changed.

## 3. Tools

| Tool | Arguments | Permission |
|---|---|---|
| `open_app` | `app` | reversible |
| `focus_app` | `app` | reversible |
| `minimize_app` | `app` | reversible |
| `maximize_app` | `app` | reversible |
| `restore_app` | `app` | reversible |
| `is_app_running` | `app` | read-only |
| `list_running_apps` | none | read-only |
| `list_available_apps` | none | read-only |

`app`: required string, 1 to 60 characters, letters, digits, spaces and `.+'-` only. Extra arguments are refused.
Each reversible tool is also listed in `DEFAULT_POLICY`. None is sensitive. The approval rules are unchanged.

## 4. Application discovery

Fourteen approved applications: Chrome, Edge, Firefox, Brave, Notepad, Calculator, Windows Terminal, File Explorer,
VS Code, Paint, Word, Excel, PowerPoint, VLC. All fourteen were found on this laptop, in 56 ms.

| Source | Used for |
|---|---|
| Package registration | Store-style apps: Calculator, Notepad, Terminal, Paint, Firefox |
| `App Paths` registry keys | Desktop programs |
| Start Menu shortcuts | Fallback. Only the target is read, never the arguments |
| Windows folder | File Explorer, classic Notepad |

- A path must have the expected file name and be on a local fixed disk. One that could have been written without
  administrator rights must also be in a usual install folder.
- Names match exactly after tidying, through aliases. There is no fuzzy matching. "Browser" and "Office" stand for
  several apps and produce a question if more than one is installed.
- Cached for 5 minutes; a miss looks again after 10 seconds. The path is checked again just before starting.
- Paths never reach the model, the action record or the reply.

## 5. Windows APIs

| Purpose | API |
|---|---|
| Start | `CreateProcess` through `Popen([path], shell=False)`, no arguments, environment without ZORO settings or keys; `IApplicationActivationManager` for packaged apps |
| Identity | `QueryFullProcessImageNameW`, `GetPackageFamilyName`, the window's AppUserModelID |
| Windows | `EnumWindows`, `IsIconic`, `IsZoomed`, `DwmGetWindowAttribute` (hidden by Windows) |
| Arrange | `ShowWindowAsync`, `SetForegroundWindow`, `AttachThreadInput` |

Not used: synthetic keyboard or mouse input, closing windows, ending processes, or reading window titles. A test
fails if any such call is added. No administrator rights are needed.

**No dependency was added.** `ctypes` and the existing `psutil` are enough.

## 6. Behaviour and verification

- **Open:** if the app already has a window, that window is brought forward and no second copy starts. Otherwise it
  is started and ZORO waits up to 15 seconds for its window.
- **Several windows:** the most recently used one that is not minimized; for Restore, the most recent minimized one,
  then a maximized one. The reply says when there were several.
- **"The previous window"** is the app ZORO last arranged in this session.

| What the check sees | Recorded | The user is told |
|---|---|---|
| Window open, in front, or in the asked state | completed, verified | What it saw, and that it was checked |
| Started, but no window yet; or open but not in front | partially completed | Which part is missing |
| The state did not change | failed | That Windows did not do it |
| No sign of it, or its window has gone | unknown | That it cannot be confirmed |
| Not running, no window, or Windows refused to start it | failed | Why; nothing was changed |
| Not installed, unknown or ambiguous | failed, not attempted | Why, or which one is meant |

## 7. Interface

`action.updated` already carried the reason code; the conversation now uses it. Working states are unchanged.
Completed, **Not done** (attempted), **Refused** and **Needs your answer** are distinct.

A clarification is not a pending state: answer with a full request, such as "Open Google Chrome".

## 8. A problem found and fixed by the end-to-end run

Single-turn tests were perfect, but in a longer conversation the 3B model copied its earlier "Done: …" instead of
calling the tool, and said Calculator was not running without looking. The backend reported the failed operations
honestly, but the question was answered wrongly. For operations, and for questions about what is running, the model
now sees only the current message.

## 9. Tests

| Run | Result |
|---|---|
| `tests/test_desktop.py` (new, fake Windows) | All pass, on Python 3.12 and 3.13 |
| Full backend suite | **1,014 passed**, 2 failed, 8 skipped, 6 live deselected |
| Desktop interface | 125 passed; TypeScript clean |
| `mypy zoro` | Clean, 90 files |
| Real Windows, Calculator (`tests/test_desktop_windows.py`) | 8 of 8 operations verified |
| Real model, single requests, fake Windows | 80 of 80 |
| Real model, 10 conversations of 16 turns, fake Windows | 160 of 160 (156 before "previous window" was added to the tool's description) |
| Real ZORO window, model and Windows | Open, minimize, switch, maximize, restore and "is it running" all correct |

The 2 failures are the known voice tests (`test_cancelling_a_recording_discards_it`,
`test_interrupting_speech_is_immediate_and_keeps_the_conversation`). They fail on the untouched parent in this
environment and pass where the voice packages are installed.

**Four existing tests changed**, because they stated that ZORO has no computer control: the tool list, the list of
allowed writes, the "no tool" example (now "Close Chrome"), and which files may start a process, which now also
checks how. The test suite is blocked from ever touching the real desktop.

## 10. Known limitations

- Only the fourteen listed apps. Adding one means adding an entry to `SPECS`.
- One operation per request. Files, websites and "open a new window" are not supported.
- A window of an app running as administrator cannot be arranged. Windows on another virtual desktop are not seen.
- Web apps installed from Chrome or Edge count as Chrome or Edge.
- Follow-ups such as "minimize it" are asked about. "Is it still open?" is answered by the model with the
  conversation in view, so it may not look.
- "Switch to" an app ZORO has never heard of is treated as conversation; the model's reply is its own prose and is
  not backed by a record.
- A yes/no answer about running apps is worded by the model from the tool's result. The tool call was made every time
  in testing, but the wording is not enforced.
- The apps are matched by install location or package, not by digital signature.
- Focus is as of the moment of the check; you can click elsewhere straight after.

## 11. Manual checks on the Victus

With the release build (`desktop\src-tauri\target\release\zoro-desktop.exe`) and Ollama running. This build uses your
**real ZORO data** and upgrades its database to version 4; to avoid that, set `ZORO_DATA_DIR` to a new folder first.

1. "Open Chrome" with Chrome closed, then again with it open: no second window the second time.
2. "Launch Notepad" (not tried here: it reopens your earlier tabs).
3. Two Chrome windows: "Minimize Chrome", "Restore Chrome".
4. Click into another app, then press the voice shortcut and say "Switch to Chrome".
5. "Open File Explorer", "Open Terminal", "Open Word".
6. Run Notepad as administrator, then "Minimize Notepad": expect an honest failure.
7. "Open the browser": expect a question. "Close Chrome": expect a refusal.

Optional automated check with Calculator closed, from `backend`:
`.venv\Scripts\python -m pytest -m live tests/test_desktop_windows.py -s`

## 12. Files

**New:** the five modules in section 2, `zoro/desktop/__init__.py`, `tests/test_desktop.py`,
`tests/test_desktop_windows.py`, this document.

**Changed in `backend`:** `actions/engine.py`, `actions/permissions.py`, `actions/receipts.py`,
`execution/registry.py`, `execution/builtin_tools.py`, `intelligence/intent.py`, `intelligence/orchestrator.py`,
`intelligence/prompts.py`, `services.py`, `tests/conftest.py`, `tests/test_actions.py`, `tests/test_tools.py`.

**Changed in `desktop`:** `ConversationPanel.tsx`, `store.ts`, `types.ts`, `global.css`, `ai.test.tsx`.

**Docs:** `ARCHITECTURE.md`, `README.md`, `CHANGELOG.md`.

## 13. Git and data

Nothing was staged, committed or pushed. All 19 files of uncommitted Phase 4.1S work are preserved: 13 are unchanged
and 6 were added to (`engine.py`, `registry.py`, `builtin_tools.py`, `orchestrator.py`, `test_tools.py`,
`CHANGELOG.md`). Because those six now hold both phases, committing the phases separately needs care.

The production database and backup, the other worktrees, and the ASR and character-design files were not changed. End-to-end
runs used a throwaway data folder. Phase 4.3 was not started.
