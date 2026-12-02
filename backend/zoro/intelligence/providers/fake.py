"""Scripted provider for tests and offline development. Never registered in production."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Literal

from zoro.intelligence.base import Provider
from zoro.intelligence.catalog import ProviderId
from zoro.intelligence.errors import ProviderError
from zoro.intelligence.types import (
    ChatRequest,
    Finished,
    ModelInfo,
    StreamEvent,
    TextDelta,
    Usage,
)

Step = StreamEvent | ProviderError | float  # a float is a delay in seconds
Script = Sequence[Step]


def reply(text: str, input_tokens: int = 10, output_tokens: int = 5) -> list[Step]:
    return [TextDelta(text), Usage(input_tokens, output_tokens), Finished("end")]


class FakeProvider(Provider):
    def __init__(
        self,
        provider_id: ProviderId = "ollama",
        scripts: Sequence[Script] = (),
        models: Sequence[str] = ("fake-model",),
        location: Literal["local", "cloud"] = "local",
    ) -> None:
        self.id = provider_id
        self.location = location
        self.scripts = list(scripts)
        self.models = [ModelInfo(id=m) for m in models]
        self.requests: list[ChatRequest] = []
        self.list_error: ProviderError | None = None

    async def list_models(self) -> list[ModelInfo]:
        if self.list_error is not None:
            raise self.list_error
        return list(self.models)

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.requests.append(request)
        if not self.scripts:
            raise ProviderError(self.id, "FakeProvider has no script left")
        for step in self.scripts.pop(0):
            if isinstance(step, ProviderError):
                raise step
            if isinstance(step, float):
                await asyncio.sleep(step)
                continue
            yield step
