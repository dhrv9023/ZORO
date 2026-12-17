"""Provider error taxonomy. Messages are redacted on construction so they are safe to show."""

from __future__ import annotations

from zoro.security.redaction import redactor


class ProviderError(Exception):
    code = "provider_error"
    retryable = False

    def __init__(self, provider: str, message: str) -> None:
        self.provider = provider
        self.message = redactor.redact(message)[:500]
        super().__init__(self.message)


class AuthError(ProviderError):
    code = "auth"


class RateLimited(ProviderError):
    code = "rate_limited"
    retryable = True

    def __init__(self, provider: str, message: str, retry_after: float | None = None) -> None:
        super().__init__(provider, message)
        self.retry_after = retry_after


class Overloaded(ProviderError):
    code = "overloaded"
    retryable = True


class ProviderTimeout(ProviderError):
    code = "timeout"
    retryable = True


class Offline(ProviderError):
    code = "offline"
    retryable = True


class ConnectionLost(Offline):
    """The connection broke after the request was sent: the provider may have charged for it."""


class InvalidRequest(ProviderError):
    code = "invalid_request"


class ModelNotFound(InvalidRequest):
    code = "model_not_found"


class Refused(ProviderError):
    code = "refused"


class EmptyResponse(ProviderError):
    """The model produced nothing usable; the router may escalate to the next candidate."""

    code = "empty_response"
    retryable = True


class MalformedOutput(ProviderError):
    """A structured reply that does not fit its schema."""

    code = "malformed_output"


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None
