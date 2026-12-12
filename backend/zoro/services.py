from __future__ import annotations

import time
from dataclasses import dataclass, field

from zoro.actions.engine import ActionEngine
from zoro.actions.store import ActionStore
from zoro.config import AppConfig
from zoro.core.events import EventBus
from zoro.core.state import StateManager
from zoro.execution.builtin_tools import build_registry
from zoro.execution.registry import ToolRegistry
from zoro.intelligence.registry import ProviderFactory, ProviderRegistry
from zoro.memory.conversations import ConversationStore
from zoro.memory.database import Database
from zoro.memory.memories import MemoryStore
from zoro.memory.provider_settings import ProviderSettingsStore
from zoro.memory.settings_store import SettingsStore
from zoro.memory.usage import UsageLedger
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
    providers: ProviderRegistry
    conversations: ConversationStore
    memories: MemoryStore
    usage: UsageLedger
    tools: ToolRegistry
    actions: ActionEngine
    metrics: MetricsService
    health: HealthService
    started_at: float = field(default_factory=time.monotonic)

    @classmethod
    def create(
        cls,
        config: AppConfig,
        keyring_backend: KeyringBackend | None = None,
        provider_factory: ProviderFactory | None = None,
    ) -> Services:
        config.ensure_dirs()
        db = Database(config.db_path)
        db.migrate()
        bus = EventBus()
        actions = ActionStore(db)
        actions.recover()
        keys = KeyStore(config, keyring_backend)
        settings = SettingsStore(db)
        provider_settings = ProviderSettingsStore(db)
        return cls(
            config=config,
            db=db,
            bus=bus,
            state=StateManager(bus),
            settings=settings,
            provider_settings=provider_settings,
            keys=keys,
            providers=ProviderRegistry(
                config, db, keys, provider_settings, settings, factory=provider_factory
            ),
            conversations=ConversationStore(db),
            memories=MemoryStore(db),
            usage=UsageLedger(db),
            tools=build_registry(),
            actions=ActionEngine(db, bus, actions),
            metrics=MetricsService(config, bus),
            health=HealthService(config, db, settings),
        )

    @property
    def uptime_s(self) -> float:
        return time.monotonic() - self.started_at
