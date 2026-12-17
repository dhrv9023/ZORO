"""Provider-neutral conversation and streaming types. Every provider adapter maps to these."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


class TextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ToolCallPart(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    id: str
    name: str
    arguments: dict[str, Any]
    # Opaque data a provider needs echoed back within the same turn (e.g. Gemini thought signatures).
    provider_meta: dict[str, Any] = Field(default_factory=dict)


class ToolResultPart(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    call_id: str
    name: str
    content: str
    is_error: bool = False


Part = Annotated[TextPart | ToolCallPart | ToolResultPart, Field(discriminator="type")]


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "tool"]
    parts: list[Part]
    # Provider-native replay data, only valid within the turn that produced it.
    provider_meta: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def user(cls, text: str) -> ChatMessage:
        return cls(role="user", parts=[TextPart(text=text)])

    @classmethod
    def assistant(cls, text: str) -> ChatMessage:
        return cls(role="assistant", parts=[TextPart(text=text)] if text else [])

    def text(self) -> str:
        return "".join(p.text for p in self.parts if isinstance(p, TextPart))

    def tool_calls(self) -> list[ToolCallPart]:
        return [p for p in self.parts if isinstance(p, ToolCallPart)]

    def tool_results(self) -> list[ToolResultPart]:
        return [p for p in self.parts if isinstance(p, ToolResultPart)]


class ToolSpec(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]


Effort = Literal["low", "medium", "high"]


class ChatRequest(BaseModel):
    model: str
    system: str  # stable prefix (cacheable)
    context: str = ""  # per-turn dynamic block (time, memories)
    messages: list[ChatMessage]
    tools: list[ToolSpec] = Field(default_factory=list)
    max_output_tokens: int = 2048
    effort: Effort | None = None
    output_schema: dict[str, Any] | None = None  # ask for JSON of this form instead of prose


class Pricing(BaseModel):
    input_per_mtok: float
    output_per_mtok: float


class ModelInfo(BaseModel):
    id: str
    name: str | None = None
    context_window: int | None = None
    pricing: Pricing | None = None
    created: int | None = None


HealthStatus = Literal["ok", "unavailable", "not_configured", "invalid_key", "error"]


class ProviderHealth(BaseModel):
    status: HealthStatus
    detail: str


# --- stream events -----------------------------------------------------------------------

StopReason = Literal["end", "tool_use", "max_tokens", "refusal"]


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    error: str | None = None  # set when the model produced unparseable arguments
    provider_meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    estimated: bool = False  # provider reported no usage; counts were estimated from text length


def estimate_tokens(text: str) -> int:
    """Rough token count (about 4 characters per token), used only when a provider reports none."""
    return max(1, len(text) // 4)


@dataclass(frozen=True)
class Finished:
    stop_reason: StopReason
    provider_meta: dict[str, Any] = field(default_factory=dict)


StreamEvent = TextDelta | ToolCall | Usage | Finished
