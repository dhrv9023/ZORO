from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any, Literal

from zoro.intelligence.catalog import ProviderId
from zoro.intelligence.errors import AuthError, ProviderError
from zoro.intelligence.types import ChatRequest, ModelInfo, ProviderHealth, StreamEvent


class Provider(ABC):
    id: ProviderId
    location: Literal["local", "cloud"]

    @abstractmethod
    def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        """Stream a completion. Raises ProviderError subclasses only."""

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]: ...

    async def health(self) -> ProviderHealth:
        try:
            models = await self.list_models()
        except AuthError as exc:
            return ProviderHealth(status="invalid_key", detail=exc.message)
        except ProviderError as exc:
            return ProviderHealth(status="unavailable", detail=exc.message)
        return ProviderHealth(status="ok", detail=f"{len(models)} models available")

    async def aclose(self) -> None:
        return None


def parse_arguments(raw: str | dict[str, Any] | None) -> tuple[dict[str, Any], str | None]:
    """Tool-call arguments as a dict, or an error message when they aren't a JSON object."""
    if raw is None or raw == "":
        return {}, None
    if isinstance(raw, dict):
        return raw, None
    try:
        value = json.loads(raw)
    except ValueError:
        return {}, "Arguments were not valid JSON"
    if not isinstance(value, dict):
        return {}, "Arguments must be a JSON object"
    return value, None


def system_text(request: ChatRequest) -> str:
    return f"{request.system}\n\n{request.context}" if request.context else request.system
