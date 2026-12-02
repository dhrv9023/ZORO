from __future__ import annotations

import time
from dataclasses import dataclass, field

from zoro.config import AppConfig
from zoro.core.events import EventBus
from zoro.core.state import StateManager
from zoro.memory.database import Database
from zoro.memory.provider_settings import ProviderSettingsStore
from zoro.memory.settings_store import SettingsStore
from zoro.security.keystore import KeyringBackend, KeyStore
from zoro.system.health import HealthService, MetricsService


@dataclass
class Services:
    config: AppConfig
    db: Database
    bus: EventBus
    state: StateManager
    settings: SettingsStore
    provider_settings: ProviderSettingsStore
    keys: KeyStore
    metrics: MetricsService
    health: HealthService
    started_at: float = field(default_factory=time.monotonic)

    @classmethod
    def create(cls, config: AppConfig, keyring_backend: KeyringBackend | None = None) -> Services:
        config.ensure_dirs()
        db = Database(config.db_path)
        db.migrate()
        bus = EventBus()
        keys = KeyStore(config, keyring_backend)
        settings = SettingsStore(db)
        return cls(
            config=config,
            db=db,
            bus=bus,
            state=StateManager(bus),
            settings=settings,
            provider_settings=ProviderSettingsStore(db),
            keys=keys,
            metrics=MetricsService(config, bus),
            health=HealthService(config, db, settings),
        )

    @property
    def uptime_s(self) -> float:
        return time.monotonic() - self.started_at
