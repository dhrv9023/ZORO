"""Milestone 2.1: Phase 1 hardening, AI settings, provider preferences, key storage."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.conftest import MemoryKeyring
from zoro.config import AppConfig
from zoro.core.events import OVERFLOW_EVENT, EventBus
from zoro.memory.database import Database
from zoro.memory.provider_settings import ProviderPrefs, ProviderPrefsPatch, ProviderSettingsStore
from zoro.memory.settings_store import InvalidSettings, SettingsPatch, SettingsStore
from zoro.security.keystore import SERVICE, InvalidKeyFormat, KeyStore
from zoro.security.redaction import MASK, SecretRedactor, redactor


def _db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "z.db")
    db.migrate()
    return db


# --- database -------------------------------------------------------------------------


def test_migration_accepts_statement_lists_with_triggers(tmp_path: Path) -> None:
    db = Database(tmp_path / "m.db")
    db.migrate(
        [
            "CREATE TABLE a (x INTEGER);",
            (
                "CREATE TABLE log (x INTEGER)",
                # A trigger body contains ';' and would break naive splitting.
                "CREATE TRIGGER a_ai AFTER INSERT ON a BEGIN INSERT INTO log VALUES (new.x); END",
            ),
        ]
    )
    db.execute("INSERT INTO a VALUES (7)")
    assert db.fetchone("SELECT x FROM log")["x"] == 7  # type: ignore[index]
    assert db.schema_version == 2
    db.close()


def test_failed_migration_rolls_back(tmp_path: Path) -> None:
    db = Database(tmp_path / "m.db")
    with pytest.raises(sqlite3.OperationalError):
        db.migrate([("CREATE TABLE ok (x INTEGER)", "NOT VALID SQL")])
    assert db.schema_version == 0
    assert db.fetchone("SELECT name FROM sqlite_master WHERE name = 'ok'") is None
    db.close()


def test_database_run_executes_off_loop(tmp_path: Path) -> None:
    db = _db(tmp_path)
    assert asyncio.run(db.run(db.ping)) is True
    db.close()


# --- event bus ------------------------------------------------------------------------


def test_non_droppable_overflow_cuts_subscriber_off() -> None:
    async def scenario() -> tuple[list[dict], int]:  # type: ignore[type-arg]
        bus = EventBus(queue_size=2)
        queue = bus.subscribe()
        for i in range(3):
            bus.publish({"n": i}, droppable=False)
        items = [queue.get_nowait() for _ in range(queue.qsize())]
        return items, bus.subscriber_count

    items, subscribers = asyncio.run(scenario())
    assert items == [OVERFLOW_EVENT]
    assert subscribers == 0


# --- settings -------------------------------------------------------------------------


def test_ai_settings_defaults_are_safe(tmp_path: Path) -> None:
    s = SettingsStore(_db(tmp_path)).get()
    assert s.ai_mode == "local_only"
    assert s.cloud_consent_at is None
    assert s.allow_paid is False
    assert s.monthly_budget_usd == 5.0
    assert s.local_model == "qwen2.5:3b"
    assert s.fast_order == ["groq", "gemini", "claude"]
    assert s.deep_order == ["gemini", "openrouter", "claude"]


def test_settings_patch_rules(tmp_path: Path) -> None:
    store = SettingsStore(_db(tmp_path))
    store.update(SettingsPatch(pinned_provider="groq", pinned_model="llama-x"))
    s = store.update(SettingsPatch.model_validate({"pinned_provider": None, "language": None}))
    assert s.pinned_provider is None  # nullable field cleared
    assert s.language == "auto"  # null ignored for non-nullable field
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate({"cloud_consent_at": "2026-01-01"})  # internal only
    with pytest.raises(ValidationError):
        SettingsPatch(fast_order=["groq", "groq"])  # type: ignore[list-item]
    with pytest.raises(ValidationError):
        SettingsPatch(local_model="qwen; rm -rf")
    with pytest.raises(ValidationError):
        SettingsPatch(monthly_budget_usd=-1)


def test_set_internal_only_accepts_internal_keys(tmp_path: Path) -> None:
    store = SettingsStore(_db(tmp_path))
    assert store.set_internal("cloud_consent_at", "2026-12-02T10:00:00Z").cloud_consent_at
    with pytest.raises(KeyError):
        store.set_internal("allow_paid", True)
    with pytest.raises(InvalidSettings):
        store.set_internal("cloud_consent_at", 123)


def test_provider_prefs_roundtrip_and_validation(tmp_path: Path) -> None:
    store = ProviderSettingsStore(_db(tmp_path))
    assert store.get("groq") == ProviderPrefs()
    store.update("groq", ProviderPrefsPatch(enabled=True, billing="paid", input_price_per_mtok=0.5))
    assert store.get("groq").billing == "paid"
    cleared = store.update("groq", ProviderPrefsPatch.model_validate({"billing": None}))
    assert cleared.billing is None and cleared.enabled is True
    assert store.update("custom", ProviderPrefsPatch(base_url="http://127.0.0.1:1234/v1/")).base_url == (
        "http://127.0.0.1:1234/v1"
    )
    with pytest.raises(InvalidSettings):
        store.update("custom", ProviderPrefsPatch(base_url="http://example.com/v1"))
    with pytest.raises(InvalidSettings):
        store.update("custom", ProviderPrefsPatch(base_url="file:///etc/passwd"))


# --- key storage ----------------------------------------------------------------------


def _config(tmp_path: Path, **kwargs: object) -> AppConfig:
    return AppConfig(_env_file=None, data_dir=tmp_path, **kwargs)  # type: ignore[call-arg, arg-type]


def test_keystore_set_get_delete(tmp_path: Path) -> None:
    ring = MemoryKeyring()
    keys = KeyStore(_config(tmp_path), ring)
    assert keys.status("groq").configured is False
    keys.set("groq", "  gsk_abcdefghijklmnopqrstuvwx  ")
    assert ring.store[(SERVICE, "groq")] == "gsk_abcdefghijklmnopqrstuvwx"
    assert keys.get("groq") == "gsk_abcdefghijklmnopqrstuvwx"
    assert keys.status("groq").source == "keyring"
    assert keys.delete("groq") is True
    assert keys.get("groq") is None
    assert keys.delete("groq") is False


def test_keystore_env_overrides_keyring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-from-env-1234567890")
    ring = MemoryKeyring()
    ring.set_password(SERVICE, "gemini", "AIza-from-keyring-123456")
    keys = KeyStore(AppConfig(_env_file=None, data_dir=tmp_path), ring)  # type: ignore[call-arg]
    assert keys.get("gemini") == "AIza-from-env-1234567890"
    assert keys.status("gemini").source == "env"


def test_keystore_rejects_malformed_keys(tmp_path: Path) -> None:
    keys = KeyStore(_config(tmp_path), MemoryKeyring())
    for bad in ("short", "has space inside key", "x" * 401):
        with pytest.raises(InvalidKeyFormat):
            keys.set("groq", bad)


def test_keystore_registers_keys_with_redactor(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    keys = KeyStore(_config(tmp_path), MemoryKeyring())
    secret = "plainlookingsecret_9f8e7d6c5b4a"
    keys.set("custom", secret)
    logger = logging.getLogger("zoro.test")
    logger.addFilter(redactor)
    with caplog.at_level(logging.INFO, logger="zoro.test"):
        logger.info("leaking %s", secret)
    logger.removeFilter(redactor)
    assert secret not in caplog.text


def test_keystore_survives_broken_keyring(tmp_path: Path) -> None:
    class Broken(MemoryKeyring):
        def get_password(self, service: str, username: str) -> str | None:
            raise RuntimeError("no backend")

    keys = KeyStore(_config(tmp_path), Broken())
    assert keys.get("claude") is None
    status = keys.status("claude")
    assert status.configured is False and status.error


def test_redactor_masks_provider_key_shapes() -> None:
    r = SecretRedactor()
    samples = [
        "sk-or-v1-0123456789abcdef0123",
        "gsk_0123456789abcdefABCDEF",
        "AIzaSyA0123456789abcdefghijklmnopqrstu",
        "sk-proj-0123456789abcdefghij0123",
    ]
    text = r.redact(" | ".join(samples) + " x-api-key: abcdefgh12345678 url=https://h/m?key=zzz123")
    for s in samples:
        assert s not in text
    assert "abcdefgh12345678" not in text and "zzz123" not in text
    assert text.count(MASK) == 6
