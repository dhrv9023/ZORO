from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from zoro import __version__
from zoro.memory.settings_store import SettingsPatch, UserSettings
from zoro.security.tokens import require_token
from zoro.services import Services
from zoro.system.telemetry import SystemMetrics

public = APIRouter(prefix="/api")
protected = APIRouter(prefix="/api", dependencies=[Depends(require_token)])


def services(request: Request) -> Services:
    svc: Services = request.app.state.services
    return svc


@public.get("/health")
def health(svc: Services = Depends(services)) -> dict[str, Any]:
    return {"status": "ok", "version": __version__, "uptime_s": round(svc.uptime_s, 1)}


@protected.get("/status")
async def status(svc: Services = Depends(services)) -> dict[str, Any]:
    components = await svc.health.components()
    return {
        "version": __version__,
        "uptime_s": round(svc.uptime_s, 1),
        "state": svc.state.current.model_dump(mode="json"),
        "components": [c.model_dump() for c in components],
    }


@protected.get("/system/metrics")
async def metrics(svc: Services = Depends(services)) -> SystemMetrics:
    return svc.metrics.latest or await svc.metrics.sample()


@protected.get("/settings")
def get_settings(svc: Services = Depends(services)) -> UserSettings:
    return svc.settings.get()


@protected.patch("/settings")
def patch_settings(patch: SettingsPatch, svc: Services = Depends(services)) -> UserSettings:
    return svc.settings.update(patch)
