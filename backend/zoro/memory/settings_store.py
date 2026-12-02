from __future__ import annotations

import json
import logging
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from zoro.intelligence.catalog import (
    DEFAULT_DEEP_ORDER,
    DEFAULT_FAST_ORDER,
    CloudProviderId,
    ProviderId,
)
from zoro.memory.database import Database

log = logging.getLogger(__name__)

Language = Literal["auto", "en", "hi", "hinglish"]
AiMode = Literal["local_only", "auto", "cloud_preferred", "pinned"]
ModelName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:/@\-]{1,120}$")]

# Settings the user may not change through PATCH /api/settings.
INTERNAL_KEYS = frozenset({"cloud_consent_at"})


def _check_order(value: list[CloudProviderId]) -> list[CloudProviderId]:
    if len(set(value)) != len(value):
        raise ValueError("provider order contains duplicates")
    return value


class UserSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Language = "auto"
    start_minimised: bool = False
    wake_word_on_startup: bool = False
    microphone_enabled: bool = False
    reduce_motion: bool = False

    # Phase 2: AI
    ai_mode: AiMode = "local_only"
    cloud_consent_at: str | None = None
    allow_paid: bool = False
    monthly_budget_usd: float = Field(default=5.0, ge=0, le=1000)
    local_model: ModelName = "qwen2.5:3b"
    fast_order: list[CloudProviderId] = Field(default_factory=lambda: list(DEFAULT_FAST_ORDER))
    deep_order: list[CloudProviderId] = Field(default_factory=lambda: list(DEFAULT_DEEP_ORDER))
    pinned_provider: ProviderId | None = None
    pinned_model: ModelName | None = None
    history_retention_days: int = Field(default=90, ge=1, le=3650)

    @field_validator("fast_order", "deep_order")
    @classmethod
    def unique_order(cls, value: list[CloudProviderId]) -> list[CloudProviderId]:
        return _check_order(value)


_NULLABLE_PATCH_KEYS = frozenset({"pinned_provider", "pinned_model"})


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Language | None = None
    start_minimised: bool | None = None
    wake_word_on_startup: bool | None = None
    microphone_enabled: bool | None = None
    reduce_motion: bool | None = None
    ai_mode: AiMode | None = None
    allow_paid: bool | None = None
    monthly_budget_usd: float | None = Field(default=None, ge=0, le=1000)
    local_model: ModelName | None = None
    fast_order: list[CloudProviderId] | None = None
    deep_order: list[CloudProviderId] | None = None
    pinned_provider: ProviderId | None = None
    pinned_model: ModelName | None = None
    history_retention_days: int | None = Field(default=None, ge=1, le=3650)

    def changes(self) -> dict[str, Any]:
        """Explicitly set fields; null is only honoured for fields that may be cleared."""
        data = self.model_dump(exclude_unset=True)
        return {k: v for k, v in data.items() if v is not None or k in _NULLABLE_PATCH_KEYS}


class InvalidSettings(ValueError):
    pass


class SettingsStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self) -> UserSettings:
        stored: dict[str, Any] = {}
        for row in self._db.fetchall("SELECT key, value FROM settings"):
            if row["key"] not in UserSettings.model_fields:
                continue
            try:
                stored[row["key"]] = json.loads(row["value"])
            except ValueError:
                log.warning("Ignoring corrupt setting %r", row["key"])
        settings = UserSettings()
        for key, value in stored.items():
            try:
                settings = UserSettings.model_validate({**settings.model_dump(), key: value})
            except ValidationError:
                log.warning("Ignoring invalid stored value for setting %r", key)
        return settings

    def update(self, patch: SettingsPatch) -> UserSettings:
        return self._write(patch.changes())

    def set_internal(self, key: str, value: Any) -> UserSettings:
        if key not in INTERNAL_KEYS:
            raise KeyError(key)
        return self._write({key: value})

    def _write(self, changes: dict[str, Any]) -> UserSettings:
        try:
            merged = UserSettings.model_validate({**self.get().model_dump(), **changes})
        except ValidationError as exc:
            raise InvalidSettings(f"{exc.error_count()} invalid setting value(s)") from exc
        with self._db.transaction() as conn:
            for key, value in changes.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
                    (key, json.dumps(value)),
                )
        if changes:
            log.info("Settings updated: %s", ", ".join(sorted(changes)))
        return merged
