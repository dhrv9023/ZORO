from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Literal

import httpx
from pydantic import BaseModel

from zoro.config import AppConfig
from zoro.core.events import EventBus
from zoro.memory.database import Database
from zoro.memory.settings_store import SettingsStore
from zoro.system.telemetry import (
    GpuInfo,
    SystemMetrics,
    as_event,
    collect_metrics,
    query_nvidia_gpu,
)

log = logging.getLogger(__name__)

ComponentStatus = Literal["ok", "degraded", "unavailable", "not_configured", "not_implemented"]


class ComponentHealth(BaseModel):
    name: str
    status: ComponentStatus
    detail: str


class MetricsService:
    """Samples host metrics periodically and broadcasts them while anyone is listening."""

    def __init__(self, config: AppConfig, bus: EventBus) -> None:
        self._config = config
        self._bus = bus
        self._latest: SystemMetrics | None = None
        self._gpu: GpuInfo | None = None
        self._gpu_checked_at = 0.0

    @property
    def latest(self) -> SystemMetrics | None:
        return self._latest

    async def sample(self) -> SystemMetrics:
        now = time.monotonic()
        if now - self._gpu_checked_at >= self._config.gpu_interval_s:
            self._gpu_checked_at = now
            self._gpu = await asyncio.to_thread(query_nvidia_gpu)
        self._latest = await asyncio.to_thread(collect_metrics, self._gpu)
        return self._latest

    async def run(self) -> None:
        await self.sample()  # primes psutil.cpu_percent
        while True:
            await asyncio.sleep(self._config.metrics_interval_s)
            if self._bus.subscriber_count == 0:
                continue
            try:
                self._bus.publish(as_event(await self.sample()))
            except Exception:
                log.exception("Metrics sampling failed")


class HealthService:
    def __init__(self, config: AppConfig, db: Database, settings: SettingsStore) -> None:
        self._config = config
        self._db = db
        self._settings = settings
        self._ollama_cache: tuple[float, str, ComponentHealth] | None = None
        # Set by the app once the voice manager exists.
        self.voice_probe: Callable[[], Awaitable[ComponentHealth]] | None = None

    async def components(self) -> list[ComponentHealth]:
        settings = await self._db.run(self._settings.get)
        return [
            ComponentHealth(name="core", status="ok", detail="Backend running"),
            await self._db.run(self._database),
            await self._ollama(settings.local_model),
            self._cloud(settings.ai_mode),
            await self._voice(),
        ]

    async def _voice(self) -> ComponentHealth:
        if self.voice_probe is None:
            return ComponentHealth(name="voice", status="not_configured", detail="Voice is not started")
        try:
            return await self.voice_probe()
        except Exception:
            log.exception("Voice health check failed")
            return ComponentHealth(name="voice", status="unavailable", detail="Voice health check failed")

    def invalidate_ollama(self) -> None:
        self._ollama_cache = None

    def _database(self) -> ComponentHealth:
        if self._db.ping():
            return ComponentHealth(
                name="database", status="ok", detail=f"SQLite schema v{self._db.schema_version}"
            )
        return ComponentHealth(name="database", status="unavailable", detail="SQLite not responding")

    @staticmethod
    def _cloud(ai_mode: str) -> ComponentHealth:
        if ai_mode == "local_only":
            return ComponentHealth(
                name="cloud", status="not_configured", detail="Local-only mode: no cloud AI calls"
            )
        return ComponentHealth(name="cloud", status="ok", detail=f"Cloud AI allowed (mode: {ai_mode})")

    async def _ollama(self, model: str) -> ComponentHealth:
        now = time.monotonic()
        if self._ollama_cache and self._ollama_cache[1] == model and now - self._ollama_cache[0] < 30:
            return self._ollama_cache[2]
        try:
            async with httpx.AsyncClient(timeout=1.5) as client:
                resp = await client.get(f"{self._config.ollama_url}/api/tags")
                resp.raise_for_status()
                names = {m.get("name") for m in resp.json().get("models", [])}
            if model in names or f"{model}:latest" in names:
                result = ComponentHealth(name="ollama", status="ok", detail=f"Local model {model} ready")
            else:
                result = ComponentHealth(
                    name="ollama",
                    status="degraded",
                    detail=f"Ollama running but {model} is not pulled (run: ollama pull {model})",
                )
        except (httpx.HTTPError, ValueError, AttributeError):
            result = ComponentHealth(
                name="ollama",
                status="unavailable",
                detail=f"Ollama not reachable at {self._config.ollama_url}",
            )
        self._ollama_cache = (now, model, result)
        return result
