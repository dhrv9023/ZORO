from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import psutil
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from zoro import __version__
from zoro.api import action_routes, ai_routes, routes, voice_routes, ws
from zoro.config import AppConfig
from zoro.intelligence.orchestrator import Orchestrator
from zoro.intelligence.registry import ProviderFactory
from zoro.memory.retention import retention_loop
from zoro.security.keystore import KeyringBackend
from zoro.services import Services
from zoro.voice.manager import VoiceEngines, VoiceManager, build_default_engines

log = logging.getLogger(__name__)


def create_app(
    config: AppConfig,
    api_token: str,
    on_parent_exit: Callable[[], None] | None = None,
    keyring_backend: KeyringBackend | None = None,
    provider_factory: ProviderFactory | None = None,
    voice_engines: VoiceEngines | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        svc = Services.create(config, keyring_backend, provider_factory)
        svc.settings.english_only = True
        await svc.db.run(svc.keys.register_all)
        app.state.services = svc
        app.state.orchestrator = orchestrator = Orchestrator(svc)
        app.state.voice = voice = VoiceManager(
            svc, orchestrator, voice_engines or build_default_engines(config)
        )
        svc.health.voice_probe = voice.health
        await voice.start()
        tasks = [
            asyncio.create_task(svc.metrics.run(), name="metrics"),
            asyncio.create_task(
                retention_loop(svc.db, svc.conversations, svc.usage, svc.settings), name="retention"
            ),
        ]
        if config.parent_pid and on_parent_exit:
            tasks.append(
                asyncio.create_task(
                    watch_parent(config.parent_pid, on_parent_exit), name="parent-watchdog"
                )
            )
        log.info("ZORO backend %s ready (data dir: %s)", __version__, config.data_dir)
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await voice.aclose()
            await orchestrator.aclose()
            await svc.providers.aclose()
            svc.db.close()
            log.info("ZORO backend stopped")

    app = FastAPI(
        title="ZORO",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,  # nothing needs the schema over HTTP, and it would be unauthenticated
    )
    app.state.api_token = api_token
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.allowed_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.include_router(routes.public)
    app.include_router(routes.protected)
    app.include_router(ai_routes.router)
    app.include_router(voice_routes.router)
    app.include_router(action_routes.router)
    app.include_router(ws.router)
    app.add_exception_handler(RequestValidationError, ai_routes.validation_error_handler)
    return app


async def watch_parent(pid: int, on_exit: Callable[[], None], interval_s: float = 2.0) -> None:
    """Shut down when the desktop shell that launched us is gone (crash, kill, logoff)."""
    while True:
        await asyncio.sleep(interval_s)
        if not psutil.pid_exists(pid):
            log.warning("Parent process %d exited; shutting down", pid)
            on_exit()
            return
