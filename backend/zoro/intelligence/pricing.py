"""Billing classification and cost estimation.

Rule: a call is only made when its cost class is known. Unknown pricing is treated as paid at
an unknown price, which the budget guard always blocks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from zoro.intelligence.catalog import ProviderId
from zoro.intelligence.types import ModelInfo, Pricing, Usage
from zoro.memory.provider_settings import ProviderPrefs

# Anthropic list prices, USD per million tokens, checked against
# https://platform.claude.com/docs/en/about-claude/models/overview on 2026-12-02.
# Haiku 5.5's price applies to prompts up to 100K tokens; ZORO's requests stay far below that.
CLAUDE_PRICES: dict[str, Pricing] = {
    "claude-fable-5-2": Pricing(input_per_mtok=8.00, output_per_mtok=40.00),
    "claude-opus-5-5": Pricing(input_per_mtok=4.00, output_per_mtok=20.00),
    "claude-sonnet-5-5": Pricing(input_per_mtok=2.00, output_per_mtok=10.00),
    "claude-haiku-5-5": Pricing(input_per_mtok=0.10, output_per_mtok=0.50),
}
CLAUDE_PRICES_CHECKED = "2026-12-02"

# Google list prices for the paid tier, USD per million tokens; output includes thinking.
# Checked against https://aistudio.google.com/docs/pricing on 2026-12-13.
GEMINI_PRICES: dict[str, Pricing] = {
    "gemini-3.5-flash-lite": Pricing(input_per_mtok=0.30, output_per_mtok=2.50),
}

CostClass = Literal["free", "paid", "unknown"]


@dataclass(frozen=True)
class BillingDecision:
    cost_class: CostClass
    pricing: Pricing | None
    note: str


def _declared_prices(prefs: ProviderPrefs) -> Pricing | None:
    if prefs.input_price_per_mtok is None or prefs.output_price_per_mtok is None:
        return None
    return Pricing(input_per_mtok=prefs.input_price_per_mtok, output_per_mtok=prefs.output_price_per_mtok)


def _paid(pricing: Pricing | None, source: str) -> BillingDecision:
    if pricing is None:
        return BillingDecision("unknown", None, f"Paid model with unknown price ({source})")
    return BillingDecision("paid", pricing, f"Paid ({source})")


def resolve_billing(
    provider: ProviderId, model_id: str, model: ModelInfo | None, prefs: ProviderPrefs
) -> BillingDecision:
    if provider == "ollama":
        return BillingDecision("free", Pricing(input_per_mtok=0, output_per_mtok=0), "Local")

    if provider == "claude":
        pricing = CLAUDE_PRICES.get(model_id) or _declared_prices(prefs)
        return _paid(pricing, "Anthropic list price" if model_id in CLAUDE_PRICES else "your prices")

    if provider == "openrouter":
        if model is None or model.pricing is None:
            return BillingDecision("unknown", None, "OpenRouter price unavailable for this model")
        if model.pricing.input_per_mtok == 0 and model.pricing.output_per_mtok == 0:
            return BillingDecision("free", model.pricing, "OpenRouter free model")
        return _paid(model.pricing, "OpenRouter live price")

    if provider == "gemini":
        # ZORO cannot see whether the key's project has billing enabled, so a declared free tier
        # is not believed. The user's own price counts only if it is a real one.
        own = _declared_prices(prefs)
        if own is not None and own.input_per_mtok > 0 and own.output_per_mtok > 0:
            return _paid(own, "your prices")
        return _paid(GEMINI_PRICES.get(model_id), "Google list price")

    declared = prefs.billing
    if declared is None:
        declared = "free_tier" if provider == "groq" else None
    if declared in ("free", "free_tier"):
        note = "Free tier (declared)" if declared == "free_tier" else "Free (declared)"
        return BillingDecision("free", Pricing(input_per_mtok=0, output_per_mtok=0), note)
    if declared == "paid":
        return _paid(_declared_prices(prefs), "your prices")
    return BillingDecision("unknown", None, "Billing not declared")


def cost_usd(pricing: Pricing, usage: Usage) -> float:
    # Cache writes cost 1.25x input and cache reads 0.1x input (Anthropic); other providers
    # report no cache tokens, so this reduces to plain input/output pricing.
    weighted_input = usage.input_tokens + 1.25 * usage.cache_write_tokens + 0.1 * usage.cache_read_tokens
    return (weighted_input * pricing.input_per_mtok + usage.output_tokens * pricing.output_per_mtok) / 1e6


def worst_case_cost(pricing: Pricing, input_tokens: int, max_output_tokens: int) -> float:
    return cost_usd(pricing, Usage(input_tokens=input_tokens, output_tokens=max_output_tokens))
