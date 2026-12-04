"""Pick a default model per provider and tier from the provider's *live* model list.

Nothing here hardcodes a model ID: an explicit user choice wins, otherwise the newest/most
suitable model actually offered by the provider is chosen. OpenRouter defaults to ':free'
models only, so a paid model is used only when the user selects it.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Literal

from zoro.intelligence.catalog import ProviderId
from zoro.intelligence.types import ModelInfo
from zoro.memory.provider_settings import ProviderPrefs

Tier = Literal["fast", "deep"]

_NON_CHAT = re.compile(
    r"(whisper|tts|embed|guard|moderation|playai|orpheus|compound|aqa|imagen|image|vision-only|"
    r"native-audio|live|veo|learnlm|gemma|rerank|transcribe|audio|realtime|search)",
    re.IGNORECASE,
)
_UNSTABLE = re.compile(r"(preview|exp|experimental|beta)", re.IGNORECASE)
_PARAMS = re.compile(r"(\d+(?:\.\d+)?)b\b", re.IGNORECASE)
_VERSION = re.compile(r"(\d+(?:\.\d+)?)")


def _param_billions(model_id: str) -> float:
    found = _PARAMS.findall(model_id)
    return max((float(x) for x in found), default=0.0)


def _version(model_id: str) -> float:
    found = _VERSION.findall(model_id)
    return float(found[0]) if found else 0.0


def is_chat_model(model_id: str) -> bool:
    return not _NON_CHAT.search(model_id)


def choose_model(
    provider: ProviderId,
    tier: Tier,
    models: list[ModelInfo],
    prefs: ProviderPrefs,
    local_model: str,
) -> str | None:
    if provider == "ollama":
        return local_model
    explicit = prefs.fast_model if tier == "fast" else prefs.deep_model
    if explicit:
        return explicit
    chat = [m for m in models if is_chat_model(m.id)]
    if not chat:
        return None
    pickers: dict[str, Callable[[list[ModelInfo], Tier], str | None]] = {
        "claude": _pick_claude,
        "gemini": _pick_gemini,
        "groq": _pick_groq,
        "openrouter": _pick_openrouter,
        "custom": lambda ms, t: ms[0].id,
    }
    return pickers[provider](chat, tier)


def _pick_claude(models: list[ModelInfo], tier: Tier) -> str | None:
    family = "haiku" if tier == "fast" else "opus"
    matching = [m for m in models if family in m.id]
    if not matching:
        return None
    return max(matching, key=lambda m: (m.created or 0, m.id)).id


def _pick_gemini(models: list[ModelInfo], tier: Tier) -> str | None:
    stable = [m for m in models if not _UNSTABLE.search(m.id)]
    prefs: list[Callable[[str], bool]]
    if tier == "fast":
        prefs = [lambda i: "flash-lite" in i, lambda i: "flash" in i]
    else:
        prefs = [lambda i: "pro" in i, lambda i: "flash" in i and "lite" not in i]
    for wanted in prefs:
        matching = [m for m in stable if wanted(m.id)]
        if matching:
            return max(matching, key=lambda m: (_version(m.id), m.id)).id
    return None


def _pick_groq(models: list[ModelInfo], tier: Tier) -> str | None:
    if tier == "fast":
        instant = [m for m in models if "instant" in m.id]
        if instant:
            return instant[0].id
        return min(models, key=lambda m: (_param_billions(m.id) or 1e9, m.id)).id
    return max(models, key=lambda m: (_param_billions(m.id), m.id)).id


def _pick_openrouter(models: list[ModelInfo], tier: Tier) -> str | None:
    free = [
        m
        for m in models
        if m.id.endswith(":free")
        and m.pricing is not None
        and m.pricing.input_per_mtok == 0
        and m.pricing.output_per_mtok == 0
    ]
    if not free:
        return None
    if tier == "fast":
        sized = [m for m in free if _param_billions(m.id) >= 7] or free
        return min(sized, key=lambda m: (_param_billions(m.id) or 1e9, m.id)).id
    return max(free, key=lambda m: (_param_billions(m.id), m.id)).id
