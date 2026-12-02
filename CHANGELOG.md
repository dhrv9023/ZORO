# Changelog

All notable changes to ZORO are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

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
