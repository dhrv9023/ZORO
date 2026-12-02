"""Per-provider preferences, stored in the settings table under `provider.<id>` keys."""

from __future__ import annotations

import ipaddress
import json
import logging
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from zoro.intelligence.catalog import PROVIDER_IDS, ProviderId
from zoro.memory.database import Database
from zoro.memory.settings_store import InvalidSettings, ModelName

log = logging.getLogger(__name__)

DeclaredBilling = Literal["free_tier", "free", "paid"]


def _check_base_url(value: str | None) -> str | None:
    if value is None:
        return None
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("base_url must be an http(s) URL")
    if parsed.scheme == "http" and not _is_private_host(parsed.hostname):
        raise ValueError("plain http is only allowed for this PC or your local network")
    return value.rstrip("/")


def _is_private_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return addr.is_loopback or addr.is_private


class ProviderPrefs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    fast_model: ModelName | None = None
    deep_model: ModelName | None = None
    billing: DeclaredBilling | None = None
    input_price_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    output_price_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    base_url: str | None = None
    display_name: str | None = Field(default=None, max_length=60)

    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value: str | None) -> str | None:
        return _check_base_url(value)


class ProviderPrefsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    fast_model: ModelName | None = None
    deep_model: ModelName | None = None
    billing: DeclaredBilling | None = None
    input_price_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    output_price_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    base_url: str | None = None
    display_name: str | None = Field(default=None, max_length=60)

    def changes(self) -> dict[str, Any]:
        # Every field can be cleared with an explicit null (returns to the provider default).
        return self.model_dump(exclude_unset=True)


class ProviderSettingsStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _key(provider: ProviderId) -> str:
        return f"provider.{provider}"

    def get(self, provider: ProviderId) -> ProviderPrefs:
        row = self._db.fetchone("SELECT value FROM settings WHERE key = ?", (self._key(provider),))
        if row is None:
            return ProviderPrefs()
        try:
            return ProviderPrefs.model_validate(json.loads(row["value"]))
        except (ValueError, ValidationError):
            log.warning("Ignoring invalid stored preferences for provider %s", provider)
            return ProviderPrefs()

    def all(self) -> dict[ProviderId, ProviderPrefs]:
        return {p: self.get(p) for p in PROVIDER_IDS}

    def update(self, provider: ProviderId, patch: ProviderPrefsPatch) -> ProviderPrefs:
        try:
            merged = ProviderPrefs.model_validate({**self.get(provider).model_dump(), **patch.changes()})
        except ValidationError as exc:
            raise InvalidSettings(f"{exc.error_count()} invalid provider setting(s)") from exc
        self._db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
            (self._key(provider), merged.model_dump_json()),
        )
        log.info("Provider %s preferences updated: %s", provider, ", ".join(sorted(patch.changes())))
        return merged
