"""Builds provider adapters on demand, caches live model lists and resolves tier -> model.

Provider instances hold API keys in backend memory only. They are rebuilt when the key or
base URL changes, and dropped by `invalidate()` when the user edits a provider.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from zoro.config import AppConfig
from zoro.intelligence.base import Provider
from zoro.intelligence.catalog import CATALOG, ProviderId
from zoro.intelligence.circuit import CircuitBreaker
from zoro.intelligence.errors import ProviderError
from zoro.intelligence.model_select import Tier, choose_model
from zoro.intelligence.pricing import BillingDecision, resolve_billing
from zoro.intelligence.types import ModelInfo
from zoro.memory.database import Database
from zoro.memory.provider_settings import ProviderPrefs, ProviderSettingsStore
from zoro.memory.settings_store import SettingsStore
from zoro.security.keystore import KeyStore

log = logging.getLogger(__name__)

MODEL_LIST_TTL = 600.0

ProviderFactory = Callable[[ProviderId, str | None, ProviderPrefs], Provider]


class ProviderUnavailable(Exception):
    """`kind` is "config" when the user hasn't set the provider up, "health" when it is failing."""

    def __init__(
        self, provider: ProviderId, reason: str, kind: Literal["config", "health"] = "config"
    ) -> None:
        self.provider = provider
        self.reason = reason
        self.kind = kind
        super().__init__(f"{provider}: {reason}")


@dataclass(frozen=True)
class ResolvedModel:
    provider: ProviderId
    model: str
    info: ModelInfo | None
    billing: BillingDecision
    location: Literal["local", "cloud"]


def default_factory(config: AppConfig) -> ProviderFactory:
    def make(provider: ProviderId, key: str | None, prefs: ProviderPrefs) -> Provider:
        if provider == "ollama":
            from zoro.intelligence.providers.ollama import OllamaProvider

            return OllamaProvider(config.ollama_url)
        if provider == "gemini":
            from zoro.intelligence.providers.gemini import GeminiProvider

            return GeminiProvider(key or "")
        if provider == "claude":
            from zoro.intelligence.providers.claude import ClaudeProvider

            return ClaudeProvider(key or "")
        from zoro.intelligence.providers.openai_compat import PRESETS, OpenAICompatProvider

        base_url = prefs.base_url if provider == "custom" else None
        return OpenAICompatProvider(PRESETS[provider], key, base_url)

    return make


class ProviderRegistry:
    def __init__(
        self,
        config: AppConfig,
        db: Database,
        keys: KeyStore,
        provider_settings: ProviderSettingsStore,
        settings: SettingsStore,
        factory: ProviderFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._db = db
        self._keys = keys
        self._prefs = provider_settings
        self._settings = settings
        self._factory = factory or default_factory(config)
        self._clock = clock
        self._instances: dict[ProviderId, tuple[tuple[str | None, str | None], Provider]] = {}
        self._models: dict[ProviderId, tuple[float, list[ModelInfo]]] = {}
        self.circuit = CircuitBreaker(clock)

    async def prefs(self, provider: ProviderId) -> ProviderPrefs:
        return await self._db.run(self._prefs.get, provider)

    async def _key(self, provider: ProviderId) -> str | None:
        if provider == "ollama":
            return None
        return await self._db.run(self._keys.get, provider)

    async def get(self, provider: ProviderId) -> Provider:
        """The adapter for `provider`, or ProviderUnavailable when it isn't set up."""
        prefs = await self.prefs(provider)
        key = await self._key(provider)
        if CATALOG[provider].needs_key and not key:
            raise ProviderUnavailable(provider, "No API key configured")
        if provider == "custom" and not prefs.base_url:
            raise ProviderUnavailable(provider, "No server address configured")
        signature = (key, prefs.base_url)
        cached = self._instances.get(provider)
        if cached is not None and cached[0] == signature:
            return cached[1]
        if cached is not None:
            await self._close(cached[1])
            self._models.pop(provider, None)
        instance = self._factory(provider, key, prefs)
        self._instances[provider] = (signature, instance)
        return instance

    async def models(self, provider: ProviderId, refresh: bool = False) -> list[ModelInfo]:
        cached = self._models.get(provider)
        if cached is not None and not refresh and self._clock() - cached[0] < MODEL_LIST_TTL:
            return cached[1]
        adapter = await self.get(provider)
        models = await adapter.list_models()
        self._models[provider] = (self._clock(), models)
        return models

    async def resolve(self, provider: ProviderId, tier: Tier) -> ResolvedModel:
        """Pick the model for this provider and tier and classify its cost."""
        prefs = await self.prefs(provider)
        settings = await self._db.run(self._settings.get)
        try:
            models = await self.models(provider)
        except ProviderUnavailable:
            raise
        except ProviderError as exc:
            explicit = prefs.fast_model if tier == "fast" else prefs.deep_model
            if provider != "ollama" and not explicit:
                raise ProviderUnavailable(provider, f"Could not list models: {exc.message}", "health") from None
            models = []  # an explicitly chosen model can still be tried
        model_id = choose_model(provider, tier, models, prefs, settings.local_model)
        if not model_id:
            hint = " (no free models found)" if provider == "openrouter" else ""
            raise ProviderUnavailable(provider, f"No suitable {tier} model{hint}; choose one in Settings")
        info = next((m for m in models if m.id == model_id), None)
        billing = resolve_billing(provider, model_id, info, prefs)
        return ResolvedModel(provider, model_id, info, billing, CATALOG[provider].location)

    async def invalidate(self, provider: ProviderId) -> None:
        cached = self._instances.pop(provider, None)
        if cached is not None:
            await self._close(cached[1])
        self._models.pop(provider, None)
        self.circuit.reset(provider)

    async def aclose(self) -> None:
        for _, instance in list(self._instances.values()):
            await self._close(instance)
        self._instances.clear()

    @staticmethod
    async def _close(instance: Provider) -> None:
        try:
            await instance.aclose()
        except Exception:  # closing must never break a settings change or shutdown
            log.debug("Error while closing provider client", exc_info=True)
