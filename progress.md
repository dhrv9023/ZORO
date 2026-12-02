# ZORO — Progress

_Last updated: 2026-12-02 (Phase 1 code complete, awaiting verification on the target machine)_

## Verification status

> **Important:** Phase 1 was written on the office laptop, which has no Python, Node or Rust
> toolchain. **None of the code has been executed, built or tested yet.** Nothing below counts as
> "working" until `.\scripts\verify.ps1` passes and the manual checklist is done on the HP Victus.

| Check | How | Status |
|---|---|---|
| Backend lint (ruff) | `verify.ps1` | ⏳ not run |
| Backend types (mypy strict) | `verify.ps1` | ⏳ not run |
| Backend tests (pytest, 24 tests) | `verify.ps1` | ⏳ not run |
| Backend live smoke test (spawn, health, auth, metrics) | `verify.ps1` | ⏳ not run |
| Frontend typecheck | `verify.ps1` | ⏳ not run |
| Frontend tests (Vitest, 20 tests) | `verify.ps1` | ⏳ not run |
| Frontend production build | `verify.ps1` | ⏳ not run |
| Rust shell compiles (`cargo check`) | `verify.ps1` | ⏳ not run |
| App launches, backend auto-starts, UI shows Online | manual, `dev.ps1` | ⏳ not run |
| Telemetry matches Task Manager (CPU/RAM/GPU) | manual | ⏳ not run |
| Chat round trip shows Phase 2 notice | manual | ⏳ not run |
| Close → tray; tray Quit stops backend (no `python.exe` left) | manual + Task Manager | ⏳ not run |
| Start with Windows on/off (registry Run key) | manual, installed build | ⏳ not run |
| Start minimised honoured at sign-in | manual, reboot | ⏳ not run |
| Killing ZORO.exe makes backend exit within ~2 s | manual | ⏳ not run |

## Phase 1 — Foundation

| Item | Code | Notes |
|---|---|---|
| Project structure | ✅ written | `backend/`, `desktop/`, `scripts/` |
| Tauri desktop shell | ✅ written | tray, close-to-tray, single instance, autostart, backend supervisor |
| React interface + visual identity | ✅ written | Reactor (6 states), HUD panels, settings drawer |
| Python backend | ✅ written | FastAPI, SQLite, settings, state, events |
| Backend ↔ frontend communication | ✅ written | REST + WebSocket, token-authenticated |
| Health monitoring | ✅ written | psutil + nvidia-smi telemetry, component health |
| Windows startup configuration | ✅ written | autostart plugin + `start_minimised` |
| Tests | ✅ written | 24 pytest, 20 Vitest (counts include parametrised cases) |
| Docs | ✅ written | README, ARCHITECTURE, this file, CHANGELOG |

## What deliberately does not work yet

- **Conversation:** messages reach the backend, but ZORO only replies with a notice that AI arrives
  in Phase 2. It isn't intelligent yet.
- **Voice:** the mic button is disabled. Voice settings are saved but unused until Phase 3.
- **Reactor states** other than idle and error are reached only through Settings → Reactor preview.
  Nothing in Phase 1 drives listening, thinking, speaking or executing.
- **Schedule, tasks, weather, notifications:** not shown, on purpose. Their panels arrive with real data in Phase 5.

## Known issues and limitations

1. **Untested.** See above. Expect a small number of fixes on first run. mypy strict and exact
   Tauri API signatures are the most likely to need adjustment.
2. **Backend depends on the repo venv.** Even the installed build launches
   `backend\.venv\Scripts\python.exe` from the repo path compiled into the binary. A self-contained
   (PyInstaller) sidecar is planned for after Phase 3.
3. **Stale backend after a Rust hot-reload in dev.** If the shell restarts while an old backend is
   still shutting down, the new shell may attach to the dying backend. The UI then reconnects
   indefinitely. Workaround: restart `dev.ps1`. The fix is to compare the runtime file's PID with the
   process listening on the port.
4. **Autostart registered from `dev.ps1`** points at the debug executable. Enable it from the installed build.
5. **Ollama check** reports reachability only. Model availability (e.g. `qwen2.5:3b` pulled) is checked from Phase 2.

## Next: Phase 2 — AI brain

- `intelligence/`: Claude client (`claude-opus-5-5`, streaming, adaptive thinking, prompt caching,
  refusal fallbacks), Ollama client (`qwen2.5:3b`), model router with a budget guard.
- `core/orchestrator.py`: drives the `thinking` and `speaking` states through the state machine.
- Conversation persistence and initial long-term memory tables.
- Tool registry skeleton (no OS-affecting tools until Phase 4).
- Multilingual prompt and language detection (Devanagari, Roman Hindi, English).
