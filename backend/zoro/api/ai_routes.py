"""Phase 2 REST API: conversations, memories, providers, keys, consent and usage.

API keys are write-only: they arrive in a PUT body, go straight to the key store and are never
returned, logged or echoed in errors (see `validation_error_handler`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from zoro.intelligence.budget import inr_per_usd, limit_inr
from zoro.intelligence.catalog import (
    CATALOG,
    PROVIDER_IDS,
    CloudProviderId,
    PrivacyInfo,
    ProviderId,
)
from zoro.intelligence.errors import ProviderError
from zoro.intelligence.orchestrator import Orchestrator
from zoro.intelligence.pricing import resolve_billing
from zoro.intelligence.registry import ProviderUnavailable
from zoro.memory.conversations import ConversationSummary, StoredMessage
from zoro.memory.memories import Memory, MemoryNotFound, MemoryRejected
from zoro.memory.provider_settings import ProviderPrefs, ProviderPrefsPatch
from zoro.memory.settings_store import InvalidSettings
from zoro.memory.usage import MonthUsage
from zoro.security.keystore import InvalidKeyFormat, KeyStatus, KeyStoreError
from zoro.security.tokens import require_token
from zoro.services import Services

router = APIRouter(prefix="/api", dependencies=[Depends(require_token)])

MAX_KEY_BODY = 1024


def services(request: Request) -> Services:
    svc: Services = request.app.state.services
    return svc


def orchestrator(request: Request) -> Orchestrator:
    orch: Orchestrator = request.app.state.orchestrator
    return orch


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Like FastAPI's default 422, but without the `input` values, which could be secrets."""
    assert isinstance(exc, RequestValidationError)
    detail = [{"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
              for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": detail})


# --- conversations ---------------------------------------------------------------------------


@router.get("/conversations")
async def list_conversations(
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), svc: Services = Depends(services)
) -> list[ConversationSummary]:
    return await svc.db.run(svc.conversations.page, limit, offset)


@router.get("/conversations/{conversation_id}/messages")
async def conversation_messages(conversation_id: str, svc: Services = Depends(services)) -> list[StoredMessage]:
    if not await svc.db.run(svc.conversations.exists, conversation_id):
        raise HTTPException(404, "Conversation not found")
    return await svc.db.run(svc.conversations.messages, conversation_id)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(
    conversation_id: str, svc: Services = Depends(services), orch: Orchestrator = Depends(orchestrator)
) -> Response:
    if orch.busy:
        raise HTTPException(409, "Wait for the current reply to finish")
    if not await svc.db.run(svc.conversations.delete, conversation_id):
        raise HTTPException(404, "Conversation not found")
    return Response(status_code=204)


# --- memories --------------------------------------------------------------------------------


class MemoryCreate(BaseModel):
    content: str = Field(min_length=1, max_length=500)
    kind: Literal["fact", "preference", "note"] = "fact"


class MemoryUpdate(BaseModel):
    content: str = Field(min_length=1, max_length=500)


@router.get("/memories")
async def list_memories(
    q: str | None = Query(None, max_length=200),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    svc: Services = Depends(services),
) -> list[Memory]:
    if q:
        return await svc.db.run(svc.memories.search, q, limit)
    return await svc.db.run(svc.memories.page, limit, offset)


@router.post("/memories", status_code=201)
async def create_memory(body: MemoryCreate, svc: Services = Depends(services)) -> Memory:
    try:
        return await svc.db.run(svc.memories.add, body.content, body.kind, "user")
    except MemoryRejected as exc:
        raise HTTPException(422, str(exc)) from None


@router.patch("/memories/{memory_id}")
async def update_memory(memory_id: int, body: MemoryUpdate, svc: Services = Depends(services)) -> Memory:
    try:
        return await svc.db.run(svc.memories.update, memory_id, body.content)
    except MemoryRejected as exc:
        raise HTTPException(422, str(exc)) from None
    except MemoryNotFound:
        raise HTTPException(404, "Memory not found") from None


@router.delete("/memories/{memory_id}", status_code=204)
async def delete_memory(memory_id: int, svc: Services = Depends(services)) -> Response:
    if not await svc.db.run(svc.memories.delete, memory_id):
        raise HTTPException(404, "Memory not found")
    return Response(status_code=204)


# --- providers -------------------------------------------------------------------------------


class ProviderView(BaseModel):
    id: ProviderId
    name: str
    location: Literal["local", "cloud"]
    needs_key: bool
    default_billing: str
    billing_note: str
    privacy: PrivacyInfo
    key: KeyStatus | None
    prefs: ProviderPrefs
    available: bool
    unavailable_reason: str | None


class ModelView(BaseModel):
    id: str
    name: str | None
    context_window: int | None
    cost_class: str
    input_per_mtok: float | None
    output_per_mtok: float | None
    billing_note: str


class TestResult(BaseModel):
    status: str
    detail: str


async def _provider_view(svc: Services, provider: ProviderId) -> ProviderView:
    info = CATALOG[provider]
    key = None if provider == "ollama" else await svc.db.run(svc.keys.status, provider)
    available, reason = svc.providers.circuit.available(provider)
    return ProviderView(
        id=provider,
        name=info.name,
        location=info.location,
        needs_key=info.needs_key,
        default_billing=info.default_billing,
        billing_note=info.billing_note,
        privacy=info.privacy,
        key=key,
        prefs=await svc.providers.prefs(provider),
        available=available,
        unavailable_reason=reason or None,
    )


@router.get("/ai/providers")
async def list_providers(svc: Services = Depends(services)) -> list[ProviderView]:
    return [await _provider_view(svc, p) for p in PROVIDER_IDS]


@router.patch("/ai/providers/{provider}")
async def patch_provider(
    provider: ProviderId, patch: ProviderPrefsPatch, svc: Services = Depends(services)
) -> ProviderView:
    try:
        await svc.db.run(svc.provider_settings.update, provider, patch)
    except InvalidSettings as exc:
        raise HTTPException(422, str(exc)) from None
    await svc.providers.invalidate(provider)
    return await _provider_view(svc, provider)


@router.get("/ai/providers/{provider}/models")
async def provider_models(
    provider: ProviderId, refresh: bool = False, svc: Services = Depends(services)
) -> list[ModelView]:
    try:
        models = await svc.providers.models(provider, refresh=refresh)
    except ProviderUnavailable as exc:
        raise HTTPException(409, exc.reason) from None
    except ProviderError as exc:
        raise HTTPException(502, exc.message) from None
    prefs = await svc.providers.prefs(provider)
    out = []
    for m in models:
        billing = resolve_billing(provider, m.id, m, prefs)
        out.append(ModelView(
            id=m.id, name=m.name, context_window=m.context_window, cost_class=billing.cost_class,
            input_per_mtok=billing.pricing.input_per_mtok if billing.pricing else None,
            output_per_mtok=billing.pricing.output_per_mtok if billing.pricing else None,
            billing_note=billing.note,
        ))
    return out


@router.post("/ai/providers/{provider}/test")
async def test_provider(provider: ProviderId, svc: Services = Depends(services)) -> TestResult:
    """Checks the key/connection by listing models. Sends no conversation content."""
    try:
        adapter = await svc.providers.get(provider)
    except ProviderUnavailable as exc:
        return TestResult(status="not_configured", detail=exc.reason)
    result = await adapter.health()
    if result.status == "ok":
        svc.providers.circuit.record_success(provider)
    return TestResult(status=result.status, detail=result.detail)


# --- keys (write-only) -----------------------------------------------------------------------


@router.put("/ai/keys/{provider}")
async def put_key(provider: CloudProviderId, request: Request, svc: Services = Depends(services)) -> KeyStatus:
    body = await request.body()
    if len(body) > MAX_KEY_BODY:
        raise HTTPException(413, "Key is too long")
    try:
        key = body.decode("utf-8")
        await svc.db.run(svc.keys.set, provider, key)
    except (UnicodeDecodeError, InvalidKeyFormat):
        raise HTTPException(422, "Key must be 8-400 printable characters without spaces") from None
    except KeyStoreError as exc:
        raise HTTPException(503, str(exc)) from None
    await svc.providers.invalidate(provider)
    status: KeyStatus = await svc.db.run(svc.keys.status, provider)
    return status


@router.delete("/ai/keys/{provider}")
async def delete_key(provider: CloudProviderId, svc: Services = Depends(services)) -> dict[str, Any]:
    deleted = await svc.db.run(svc.keys.delete, provider)
    await svc.providers.invalidate(provider)
    status: KeyStatus = await svc.db.run(svc.keys.status, provider)
    return {"deleted": deleted, "status": status.model_dump()}


# --- consent + usage -------------------------------------------------------------------------


class ConsentBody(BaseModel):
    accept: Literal[True]


@router.post("/ai/cloud-consent")
async def give_consent(body: ConsentBody, svc: Services = Depends(services)) -> dict[str, Any]:
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    settings = await svc.db.run(svc.settings.set_internal, "cloud_consent_at", stamp)
    return {"cloud_consent_at": settings.cloud_consent_at}


@router.delete("/ai/cloud-consent")
async def revoke_consent(svc: Services = Depends(services)) -> dict[str, Any]:
    from zoro.memory.settings_store import SettingsPatch

    await svc.db.run(svc.settings.set_internal, "cloud_consent_at", None)
    settings = await svc.db.run(svc.settings.update, SettingsPatch(ai_mode="local_only"))
    return {"cloud_consent_at": None, "ai_mode": settings.ai_mode}


class UsageView(BaseModel):
    usage: MonthUsage
    monthly_budget_usd: float
    remaining_usd: float
    limit_inr: float
    spent_inr: float  # at the configured rate plus a margin for tax and bank charges
    remaining_inr: float
    allow_paid: bool


@router.get("/ai/usage")
async def usage(month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
                svc: Services = Depends(services)) -> UsageView:
    summary = await svc.db.run(svc.usage.month_summary, month)
    settings = await svc.db.run(svc.settings.get)
    limit, spent = limit_inr(settings), summary.paid_usd * inr_per_usd(settings)
    return UsageView(
        usage=summary,
        monthly_budget_usd=settings.monthly_budget_usd,
        remaining_usd=max(0.0, settings.monthly_budget_usd - summary.paid_usd),
        limit_inr=limit,
        spent_inr=spent,
        remaining_inr=max(0.0, limit - spent),
        allow_paid=settings.allow_paid,
    )
