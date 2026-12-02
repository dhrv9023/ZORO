"""Provider API keys: Windows Credential Manager (via `keyring`), with env/.env overrides.

Keys never leave the backend: no API route, WebSocket event, log line or database row
contains one. Every key that is read or written is registered with the log redactor first.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Literal, Protocol

from pydantic import BaseModel, SecretStr

from zoro.config import AppConfig
from zoro.intelligence.catalog import CLOUD_PROVIDER_IDS, CloudProviderId
from zoro.security.redaction import redactor

log = logging.getLogger(__name__)

SERVICE = "ZORO"
_KEY_SHAPE = re.compile(r"^[\x21-\x7e]{8,400}$")  # printable ASCII, no spaces

KeySource = Literal["env", "keyring"]


class KeyringBackend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def delete_password(self, service: str, username: str) -> None: ...


class KeyStatus(BaseModel):
    configured: bool
    source: KeySource | None
    error: str | None = None


class KeyStoreError(RuntimeError):
    pass


class InvalidKeyFormat(ValueError):
    pass


def _system_keyring() -> KeyringBackend:
    import keyring

    return keyring.get_keyring()


class KeyStore:
    def __init__(self, config: AppConfig, backend: KeyringBackend | None = None) -> None:
        self._config = config
        self._backend = backend
        self._cache: dict[str, str | None] = {}
        self._lock = threading.Lock()

    def _keyring(self) -> KeyringBackend:
        if self._backend is None:
            self._backend = _system_keyring()
        return self._backend

    def _env_value(self, provider: CloudProviderId) -> str | None:
        secret: SecretStr | None = {
            "claude": self._config.anthropic_api_key,
            "gemini": self._config.gemini_api_key,
            "groq": self._config.groq_api_key,
            "openrouter": self._config.openrouter_api_key,
            "custom": self._config.custom_api_key,
        }[provider]
        value = secret.get_secret_value().strip() if secret else ""
        return value or None

    def _keyring_value(self, provider: CloudProviderId) -> str | None:
        with self._lock:
            if provider in self._cache:
                return self._cache[provider]
            try:
                value = self._keyring().get_password(SERVICE, provider)
            except Exception as exc:  # keyring raises backend-specific errors
                raise KeyStoreError(f"Credential Manager unavailable: {type(exc).__name__}") from None
            self._cache[provider] = value
            return value

    def get(self, provider: CloudProviderId) -> str | None:
        value = self._env_value(provider)
        if value is None:
            try:
                value = self._keyring_value(provider)
            except KeyStoreError:
                log.warning("Could not read %s key from Credential Manager", provider)
                return None
        redactor.register(value)
        return value

    def status(self, provider: CloudProviderId) -> KeyStatus:
        if self._env_value(provider):
            return KeyStatus(configured=True, source="env")
        try:
            value = self._keyring_value(provider)
        except KeyStoreError as exc:
            return KeyStatus(configured=False, source=None, error=str(exc))
        return KeyStatus(configured=bool(value), source="keyring" if value else None)

    def set(self, provider: CloudProviderId, key: str) -> None:
        key = key.strip()
        redactor.register(key)
        if not _KEY_SHAPE.match(key):
            raise InvalidKeyFormat("Key must be 8-400 printable characters without spaces")
        with self._lock:
            try:
                self._keyring().set_password(SERVICE, provider, key)
            except Exception as exc:
                raise KeyStoreError(f"Could not save to Credential Manager: {type(exc).__name__}") from None
            self._cache[provider] = key
        log.info("Stored API key for %s in Credential Manager", provider)

    def delete(self, provider: CloudProviderId) -> bool:
        with self._lock:
            try:
                self._keyring().delete_password(SERVICE, provider)
                existed = True
            except Exception:  # keyring raises PasswordDeleteError when absent
                existed = False
            self._cache[provider] = None
        if existed:
            log.info("Removed API key for %s from Credential Manager", provider)
        return existed

    def register_all(self) -> None:
        """Load every configured key once so the redactor knows them before any request."""
        for provider in CLOUD_PROVIDER_IDS:
            self.get(provider)
