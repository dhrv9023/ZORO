from __future__ import annotations

import asyncio
import logging
import time
from typing import Literal

import httpx
from pydantic import BaseModel

from zoro.config import AppConfig
from zoro.core.events import EventBus
from zoro.memory.database import Database
from zoro.system.telemetry import GpuInfo, SystemMetrics, as_event, collect_metrics, query_nvidia_gpu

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
    def __init__(self, config: AppConfig, db: Database) -> None:
        self._config = config
        self._db = db
        self._ollama_cache: tuple[float, ComponentHealth] | None = None

    async def components(self) -> list[ComponentHealth]:
        return [
            ComponentHealth(name="core", status="ok", detail="Backend running"),
            self._database(),
            await self._ollama(),
            self._claude(),
            ComponentHealth(
                name="voice", status="not_implemented", detail="Voice engine arrives in Phase 3"
            ),
        ]

    def _database(self) -> ComponentHealth:
        if self._db.ping():
            return ComponentHealth(
                name="database", status="ok", detail=f"SQLite schema v{self._db.schema_version}"
            )
        return ComponentHealth(name="database", status="unavailable", detail="SQLite not responding")

    def _claude(self) -> ComponentHealth:
        if self._config.anthropic_api_key:
            return ComponentHealth(
                name="claude", status="ok", detail="API key configured (used from Phase 2)"
            )
        return ComponentHealth(
            name="claude", status="not_configured", detail="ANTHROPIC_API_KEY not set"
        )

    async def _ollama(self) -> ComponentHealth:
        now = time.monotonic()
        if self._ollama_cache and now - self._ollama_cache[0] < 30:
            return self._ollama_cache[1]
        try:
            async with httpx.AsyncClient(timeout=1.5) as client:
                resp = await client.get(f"{self._config.ollama_url}/api/version")
                resp.raise_for_status()
                version = resp.json().get("version", "unknown")
            result = ComponentHealth(name="ollama", status="ok", detail=f"Ollama {version} reachable")
        except (httpx.HTTPError, ValueError):
            result = ComponentHealth(
                name="ollama",
                status="unavailable",
                detail=f"Ollama not reachable at {self._config.ollama_url}",
            )
        self._ollama_cache = (now, result)
        return result
