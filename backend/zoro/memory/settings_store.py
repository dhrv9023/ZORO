from __future__ import annotations

import json
import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from zoro.memory.database import Database

log = logging.getLogger(__name__)

Language = Literal["auto", "en", "hi", "hinglish"]


class UserSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Language = "auto"
    start_minimised: bool = False
    wake_word_on_startup: bool = False
    microphone_enabled: bool = False
    reduce_motion: bool = False


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Language | None = None
    start_minimised: bool | None = None
    wake_word_on_startup: bool | None = None
    microphone_enabled: bool | None = None
    reduce_motion: bool | None = None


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
        changes = patch.model_dump(exclude_unset=True, exclude_none=True)
        merged = UserSettings.model_validate({**self.get().model_dump(), **changes})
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
