from __future__ import annotations

import time
from dataclasses import dataclass, field

from zoro.config import AppConfig
from zoro.core.events import EventBus
from zoro.core.state import StateManager
from zoro.memory.database import Database
from zoro.memory.settings_store import SettingsStore
from zoro.system.health import HealthService, MetricsService


@dataclass
class Services:
    config: AppConfig
    db: Database
    bus: EventBus
    state: StateManager
    settings: SettingsStore
    metrics: MetricsService
    health: HealthService
    started_at: float = field(default_factory=time.monotonic)

    @classmethod
    def create(cls, config: AppConfig) -> Services:
        config.ensure_dirs()
        db = Database(config.db_path)
        db.migrate()
        bus = EventBus()
        return cls(
            config=config,
            db=db,
            bus=bus,
            state=StateManager(bus),
            settings=SettingsStore(db),
            metrics=MetricsService(config, bus),
            health=HealthService(config, db),
        )

    @property
    def uptime_s(self) -> float:
        return time.monotonic() - self.started_at
