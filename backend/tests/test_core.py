from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from zoro.config import AppConfig
from zoro.core.events import EventBus
from zoro.core.state import AssistantState, StateManager
from zoro.memory.database import MIGRATIONS, Database
from zoro.memory.settings_store import SettingsPatch, SettingsStore
from zoro.security.redaction import MASK, SecretRedactor
from zoro.security.tokens import remove_runtime_file, tokens_match, write_runtime_file
from zoro.system.telemetry import collect_metrics, parse_nvidia_smi


def test_config_rejects_non_loopback_host(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        AppConfig(_env_file=None, host="0.0.0.0", data_dir=tmp_path)  # type: ignore[call-arg]


def test_event_bus_drops_oldest_when_full() -> None:
    async def scenario() -> list[int]:
        bus = EventBus(queue_size=3)
        queue = bus.subscribe()
        for i in range(5):
            bus.publish({"n": i})
        return [queue.get_nowait()["n"] for _ in range(queue.qsize())]

    assert asyncio.run(scenario()) == [2, 3, 4]


def test_state_manager_publishes_changes_only() -> None:
    async def scenario() -> list[dict]:  # type: ignore[type-arg]
        bus = EventBus()
        queue = bus.subscribe()
        state = StateManager(bus)
        state.set(AssistantState.THINKING)
        state.set(AssistantState.THINKING)
        state.set(AssistantState.ERROR, "boom")
        return [queue.get_nowait() for _ in range(queue.qsize())]

    events = asyncio.run(scenario())
    assert [e["data"]["state"] for e in events] == ["thinking", "error"]
    assert events[1]["data"]["detail"] == "boom"


def test_database_migrations_are_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "z.db")
    db.migrate()
    db.migrate()
    assert db.schema_version == len(MIGRATIONS)
    assert db.ping()
    db.close()


def test_settings_persist_across_connections(tmp_path: Path) -> None:
    path = tmp_path / "z.db"
    db = Database(path)
    db.migrate()
    SettingsStore(db).update(SettingsPatch(language="hi", reduce_motion=True))
    db.close()

    db2 = Database(path)
    db2.migrate()
    settings = SettingsStore(db2).get()
    assert settings.language == "hi"
    assert settings.reduce_motion is True
    assert settings.start_minimised is False
    db2.close()


def test_settings_ignores_corrupt_rows(tmp_path: Path) -> None:
    db = Database(tmp_path / "z.db")
    db.migrate()
    with db.transaction() as conn:
        conn.execute("INSERT INTO settings (key, value) VALUES ('language', '\"klingon\"')")
        conn.execute("INSERT INTO settings (key, value) VALUES ('reduce_motion', 'not json')")
        conn.execute("INSERT INTO settings (key, value) VALUES ('legacy_key', 'true')")
    settings = SettingsStore(db).get()
    assert settings.language == "auto"
    assert settings.reduce_motion is False
    db.close()


def test_token_comparison() -> None:
    assert tokens_match("abc", "abc")
    assert not tokens_match("abd", "abc")
    assert not tokens_match(None, "abc")
    assert not tokens_match("", "abc")


def test_runtime_file_lifecycle(tmp_path: Path) -> None:
    path = tmp_path / "runtime" / "backend.json"
    write_runtime_file(path, port=8765, token="t" * 20)
    assert '"port": 8765' in path.read_text()
    remove_runtime_file(path)
    assert not path.exists()


def test_redactor_masks_secrets_in_records() -> None:
    redactor = SecretRedactor()
    redactor.register("super-secret-token-value")
    record = logging.LogRecord(
        "t", logging.INFO, __file__, 1,
        "token=%s key=%s url=/ws?token=abc123&x=1 auth=Bearer abcdefghijklmnopqrstu",
        ("super-secret-token-value", "sk-ant-api03-abcdefghijklmnop"), None,
    )
    redactor.filter(record)
    text = record.getMessage()
    assert "super-secret-token-value" not in text
    assert "sk-ant-api03" not in text
    assert "abc123" not in text
    assert "abcdefghijklmnopqrstu" not in text
    assert text.count(MASK) == 4


def test_parse_nvidia_smi() -> None:
    gpu = parse_nvidia_smi("NVIDIA GeForce RTX 2050, 17, 812, 4096, 52\n")
    assert gpu is not None
    assert gpu.name == "NVIDIA GeForce RTX 2050"
    assert gpu.memory_total_mb == 4096
    assert gpu.temperature_c == 52
    na = parse_nvidia_smi("NVIDIA GeForce RTX 2050, 3, 100, 4096, [N/A]")
    assert na is not None and na.temperature_c is None
    assert parse_nvidia_smi("") is None
    assert parse_nvidia_smi("garbage") is None


def test_collect_metrics_returns_live_values() -> None:
    m = collect_metrics()
    assert m.memory.total > 0
    assert 0 <= m.memory.percent <= 100
    assert m.disk.total >= m.disk.used
