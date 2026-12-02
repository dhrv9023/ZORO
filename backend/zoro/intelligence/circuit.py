"""Per-provider circuit breaker: stop sending requests to a provider that keeps failing."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from zoro.intelligence.catalog import ProviderId
from zoro.intelligence.errors import AuthError, ProviderError, RateLimited

FAILURE_THRESHOLD = 3
OPEN_SECONDS = 60.0
MAX_RATE_LIMIT_WAIT = 300.0


@dataclass
class _State:
    failures: int = 0
    open_until: float = 0.0
    reason: str = ""
    auth_failed: bool = False


class CircuitBreaker:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._states: dict[ProviderId, _State] = {}

    def _state(self, provider: ProviderId) -> _State:
        return self._states.setdefault(provider, _State())

    def available(self, provider: ProviderId) -> tuple[bool, str]:
        state = self._state(provider)
        if state.auth_failed:
            return False, "API key was rejected; update it in Settings"
        remaining = state.open_until - self._clock()
        if remaining > 0:
            return False, f"{state.reason}; retrying in {int(remaining) + 1}s"
        return True, ""

    def record_success(self, provider: ProviderId) -> None:
        self._states[provider] = _State()

    def record_failure(self, provider: ProviderId, error: ProviderError) -> None:
        state = self._state(provider)
        if isinstance(error, AuthError):
            state.auth_failed = True
            return
        if isinstance(error, RateLimited):
            wait = min(error.retry_after if error.retry_after is not None else OPEN_SECONDS, MAX_RATE_LIMIT_WAIT)
            state.open_until = self._clock() + wait
            state.reason = "Rate limited"
            return
        if not error.retryable:
            return  # bad request / unknown model: the provider itself is fine
        state.failures += 1
        if state.failures >= FAILURE_THRESHOLD:
            state.open_until = self._clock() + OPEN_SECONDS
            state.reason = f"{state.failures} failures in a row ({error.code})"
            state.failures = 0

    def reset(self, provider: ProviderId) -> None:
        """Called when the user changes a provider's key or settings."""
        self._states.pop(provider, None)
