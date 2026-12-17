"""Static facts about each provider: identity, location, default billing and privacy notes.

Privacy notes summarise the provider's published terms as checked on 2026-12-02 and always
link to the policy itself; the policy, not this summary, is authoritative.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

ProviderId = Literal["ollama", "groq", "gemini", "openrouter", "claude", "custom"]
CloudProviderId = Literal["groq", "gemini", "openrouter", "claude", "custom"]

PROVIDER_IDS: tuple[ProviderId, ...] = ("ollama", "groq", "gemini", "openrouter", "claude", "custom")
CLOUD_PROVIDER_IDS: tuple[CloudProviderId, ...] = ("groq", "gemini", "openrouter", "claude", "custom")

# Used for Gemini unless another model is chosen in settings. Checked 2026-12-13.
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"

DEFAULT_FAST_ORDER: list[CloudProviderId] = ["groq", "gemini", "claude"]
DEFAULT_DEEP_ORDER: list[CloudProviderId] = ["gemini", "openrouter", "claude"]

Billing = Literal["free", "free_tier", "paid", "per_model", "unknown"]


class PrivacyInfo(BaseModel):
    summary: str
    policy_url: str | None


class ProviderInfo(BaseModel):
    id: ProviderId
    name: str
    location: Literal["local", "cloud"]
    needs_key: bool
    default_billing: Billing
    billing_note: str
    privacy: PrivacyInfo


CATALOG: dict[ProviderId, ProviderInfo] = {
    "ollama": ProviderInfo(
        id="ollama",
        name="Ollama (local)",
        location="local",
        needs_key=False,
        default_billing="free",
        billing_note="Runs on this PC. No cost.",
        privacy=PrivacyInfo(
            summary="Everything stays on this computer. Nothing is sent over the internet.",
            policy_url=None,
        ),
    ),
    "groq": ProviderInfo(
        id="groq",
        name="Groq",
        location="cloud",
        needs_key=True,
        default_billing="free_tier",
        billing_note=(
            "Assumed free tier (rate-limited). If you add billing to your Groq account, set "
            "billing to Paid and enter prices so ZORO can enforce your budget."
        ),
        privacy=PrivacyInfo(
            summary="Messages are sent to Groq's servers to generate replies.",
            policy_url="https://groq.com/privacy-policy/",
        ),
    ),
    "gemini": ProviderInfo(
        id="gemini",
        name="Google Gemini",
        location="cloud",
        needs_key=True,
        default_billing="paid",
        billing_note=(
            "Always counted at Google's list price, even if your key is on the free tier, so the "
            "monthly limit holds either way. Needs 'Allow paid models'."
        ),
        privacy=PrivacyInfo(
            summary=(
                "Free tier: Google's Gemini API terms allow Google to use content you submit "
                "to provide, improve and develop its products, and humans may review it. "
                "Paid tier: Google states it does not use prompts to improve its products, but "
                "may keep request logs for up to 55 days unless you switch logging off in AI Studio."
            ),
            policy_url="https://ai.google.dev/gemini-api/terms",
        ),
    ),
    "openrouter": ProviderInfo(
        id="openrouter",
        name="OpenRouter",
        location="cloud",
        needs_key=True,
        default_billing="per_model",
        billing_note=(
            "Price comes from OpenRouter's live model list. ':free' models cost nothing; "
            "other models are paid and need 'Allow paid models'."
        ),
        privacy=PrivacyInfo(
            summary=(
                "Messages go to OpenRouter and then to the company hosting the chosen model. "
                "Free models' hosts may log or train on prompts; check each model's policy."
            ),
            policy_url="https://openrouter.ai/privacy",
        ),
    ),
    "claude": ProviderInfo(
        id="claude",
        name="Claude API (Anthropic)",
        location="cloud",
        needs_key=True,
        default_billing="paid",
        billing_note=(
            "Always paid, per token. Separate from a Claude Pro subscription, which does not "
            "include API access. Needs 'Allow paid models' and a known price."
        ),
        privacy=PrivacyInfo(
            summary="Messages are sent to Anthropic's API to generate replies.",
            policy_url="https://www.anthropic.com/legal/privacy",
        ),
    ),
    "custom": ProviderInfo(
        id="custom",
        name="Custom (OpenAI-compatible)",
        location="cloud",
        needs_key=False,
        default_billing="unknown",
        billing_note=(
            "Billing unknown until you declare it. Unknown pricing blocks every call; mark it "
            "Free (e.g. your own server) or Paid with prices."
        ),
        privacy=PrivacyInfo(
            summary="Messages are sent to the server address you configure.",
            policy_url=None,
        ),
    ),
}
