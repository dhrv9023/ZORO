"""Choose which providers to try, in order, for one turn.

Rules (from the Phase 2 decisions):
- `local_only` never contacts a cloud provider.
- Cloud needs recorded consent *and* the provider switched on; a key alone never enables it.
- `hybrid` answers locally and offers a request to Gemini only when it is `hard` (see cloud.py).
- A message that must `stay_local` is never offered to any cloud provider, whatever the mode.
- Unknown pricing is never a candidate.
- A paid model is only ever the *first* choice, and only with `allow_paid`. Fallbacks are free
  or local, so a failure never silently moves the user onto a paid provider. If any free
  provider was skipped because it was failing, no paid candidate is offered at all.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from zoro.intelligence.catalog import CATALOG, ProviderId
from zoro.intelligence.model_select import Tier
from zoro.intelligence.registry import ProviderRegistry, ProviderUnavailable, ResolvedModel
from zoro.intelligence.types import ChatMessage
from zoro.memory.settings_store import UserSettings

DEEP_LENGTH = 400
_DEEP_WORDS = re.compile(
    r"\b(explain|analy[sz]e|compare|plan|write|draft|code|debug|essay|summari[sz]e|in detail|"
    r"step by step|step-by-step|pros and cons|why does|how does|samjhao|vistar se|detail mein|"
    r"समझाओ|विस्तार)\b",
    re.IGNORECASE,
)


def classify_tier(text: str) -> Tier:
    if len(text) >= DEEP_LENGTH or _DEEP_WORDS.search(text):
        return "deep"
    return "fast"


@dataclass(frozen=True)
class Skip:
    provider: ProviderId
    reason: str


@dataclass
class RoutePlan:
    tier: Tier
    candidates: list[ResolvedModel] = field(default_factory=list)
    skipped: list[Skip] = field(default_factory=list)
    wanted_cloud: bool = False  # hybrid mode thought this request worth a cloud model
    earlier: list[ChatMessage] = field(default_factory=list)  # what a cloud follow-up may carry

    def explain(self) -> str:
        return "; ".join(f"{CATALOG[s.provider].name}: {s.reason}" for s in self.skipped)


def provider_order(
    settings: UserSettings, tier: Tier, hard: bool = False
) -> Sequence[ProviderId]:
    cloud: list[ProviderId] = list(settings.fast_order if tier == "fast" else settings.deep_order)
    mode = settings.ai_mode
    if mode == "local_only":
        return ["ollama"]
    if mode == "hybrid":
        return ["gemini", "ollama"] if hard else ["ollama"]
    if mode == "pinned":
        pinned = settings.pinned_provider
        return [pinned, "ollama"] if pinned and pinned != "ollama" else ["ollama"]
    if mode == "auto":
        return ["ollama", *cloud] if tier == "fast" else [*cloud, "ollama"]
    return [*cloud, "ollama"]  # cloud_preferred


async def plan_route(
    settings: UserSettings,
    tier: Tier,
    registry: ProviderRegistry,
    *,
    stay_local: str | None = None,
    hard: bool = False,
) -> RoutePlan:
    plan = RoutePlan(tier=tier, wanted_cloud=settings.ai_mode == "hybrid" and hard)
    cloud_allowed = settings.ai_mode != "local_only" and settings.cloud_consent_at is not None
    free_provider_failing = False

    for provider in provider_order(settings, tier, hard):
        if CATALOG[provider].location == "cloud":
            if not cloud_allowed:
                plan.skipped.append(Skip(provider, "cloud use not enabled"))
                continue
            if stay_local is not None:
                plan.skipped.append(Skip(provider, f"kept on this PC because {stay_local}"))
                continue
            if not (await registry.prefs(provider)).enabled:
                plan.skipped.append(Skip(provider, "switched off"))
                continue
        ok, why = registry.circuit.available(provider)
        if not ok:
            plan.skipped.append(Skip(provider, why))
            free_provider_failing = True
            continue
        try:
            resolved = await registry.resolve(provider, tier)
        except ProviderUnavailable as exc:
            plan.skipped.append(Skip(provider, exc.reason))
            free_provider_failing = free_provider_failing or exc.kind == "health"
            continue

        if settings.ai_mode == "pinned" and provider == settings.pinned_provider and settings.pinned_model:
            resolved = await _pinned(registry, resolved, settings.pinned_model)

        billing = resolved.billing
        if billing.cost_class == "unknown":
            plan.skipped.append(Skip(provider, f"{billing.note}; blocked until a price is known"))
            continue
        if billing.cost_class == "paid":
            if not settings.allow_paid:
                plan.skipped.append(Skip(provider, "paid model and paid use is off"))
                continue
            if plan.candidates or free_provider_failing:
                plan.skipped.append(Skip(provider, "paid model not used as a fallback"))
                continue
        plan.candidates.append(resolved)
    return plan


async def _pinned(registry: ProviderRegistry, resolved: ResolvedModel, model: str) -> ResolvedModel:
    from zoro.intelligence.pricing import resolve_billing

    prefs = await registry.prefs(resolved.provider)
    try:
        models = await registry.models(resolved.provider)
    except Exception:
        models = []
    info = next((m for m in models if m.id == model), None)
    billing = resolve_billing(resolved.provider, model, info, prefs)
    return ResolvedModel(resolved.provider, model, info, billing, resolved.location)
