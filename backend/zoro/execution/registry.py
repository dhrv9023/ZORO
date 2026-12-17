"""Tool registry: typed arguments, strict JSON schemas, declared permissions, timeouts and logging.

Every tool declares what it may do (`Permission`), whether repeating it is harmless, and optionally
how its effect can be checked. A registry refuses SENSITIVE tools unless it was created to accept
them, so one cannot be exposed to a model by mistake. There is no shell, Python, file or
computer-control tool.

Tools with side effects run only with a `Permit`, which the action engine (zoro/actions) issues
after its permission checks. Nothing a model outputs can create one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from dataclasses import field as dc_field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from zoro.intelligence.intent import Intent
from zoro.intelligence.types import ToolSpec

if TYPE_CHECKING:
    from zoro.desktop.requests import DesktopRequest
    from zoro.services import Services

log = logging.getLogger(__name__)


class Permission(StrEnum):
    READ_ONLY = "read_only"  # changes nothing
    REVERSIBLE = "reversible"  # changes something that can be undone
    SENSITIVE = "sensitive"  # irreversible, or acts towards other people: always needs approval


# rejected: never ran. failed: ran, and changed nothing. unknown: may have taken effect.
Outcome = Literal["rejected", "succeeded", "failed", "unknown"]
MAX_RESULT_CHARS = 4000
# Keywords some providers' strict modes reject; values are still validated by Pydantic.
_UNSUPPORTED_KEYWORDS = {
    "title", "default", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "minLength", "maxLength", "pattern", "minItems", "maxItems", "format",
}


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class ToolContext:
    services: Services
    conversation_id: str | None
    user_request: str | None = None  # set by the action engine, not by a model
    # The operation and application the backend resolved ("it" already replaced), if any.
    desktop: DesktopRequest | None = None


class VerificationStatus(StrEnum):
    PENDING = "pending"  # not checked yet
    VERIFIED = "verified"  # an independent check saw the effect
    CONTRADICTED = "contradicted"  # an independent check saw that it did not happen
    PARTIAL = "partial"  # only part of the effect was seen
    INCONCLUSIVE = "inconclusive"  # the check ran but could not tell, or failed
    UNAVAILABLE = "unavailable"  # this tool has no independent check


@dataclass(frozen=True)
class Verification:
    status: VerificationStatus
    detail: str = ""  # shown to the user: no private values


Handler = Callable[[ToolContext, Any], Awaitable[str]]
# Looks at the world, not at what the tool returned, to see whether the effect is there.
Verifier = Callable[[ToolContext, Any], Awaitable[Verification]]


@dataclass(frozen=True)
class Permit:
    """Proof that the action engine authorised one exact call."""

    action_id: str
    operation_key: str


@dataclass(frozen=True)
class Prepared:
    """A proposal settled into one definite operation, before it is recorded or authorised."""

    args: ToolArgs  # canonical: this is what is recorded, keyed and run
    description: str  # how the user is told about it


class ToolRefused(Exception):
    """The proposal cannot become an operation. The message is safe to show the user.

    `final` means another proposal would not help: the request itself is the problem.
    """

    def __init__(self, code: str, message: str, final: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.final = final


def operation_key(tool: str, arguments: dict[str, Any]) -> str:
    """Identifies one exact operation: the tool and every validated argument."""
    canonical = json.dumps([tool, arguments], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[ToolArgs]
    handler: Handler
    timeout_s: float = 5.0
    permission: Permission = dc_field(kw_only=True)
    idempotent: bool = dc_field(kw_only=True)  # running it twice leaves the same result as once
    title: str = dc_field(default="", kw_only=True)  # how the operation is named to the user
    verify: Verifier | None = dc_field(default=None, kw_only=True)
    # The arguments and result are personal: they are never written to the action log.
    private: bool = dc_field(default=False, kw_only=True)
    # What the user must be asking for. None means the default for the permission class.
    intents: frozenset[Intent] | None = dc_field(default=None, kw_only=True)
    # Narrows further, by the user's words. The tool is neither offered nor accepted otherwise.
    relevant: Callable[[str], bool] | None = dc_field(default=None, kw_only=True)
    # Settles the arguments against the user's words, or raises ToolRefused. Changes nothing.
    prepare: Callable[[ToolContext, Any], Awaitable[Prepared]] | None = dc_field(
        default=None, kw_only=True
    )

    def suits(self, user_request: str | None) -> bool:
        return self.relevant is None or self.relevant(user_request or "")


@dataclass(frozen=True)
class ToolResult:
    name: str
    content: str
    duration_ms: int
    outcome: Outcome

    @property
    def ok(self) -> bool:
        return self.outcome == "succeeded"


class ToolRegistrationError(ValueError):
    pass


class InvalidCall(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ToolUserError(Exception):
    """Raised by a handler for an expected failure whose message is safe to return to the model.

    Only raise it when nothing was changed: the action is then reported as not done.
    """


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Flat object schema: every property required, no extra properties, no unsupported keywords."""
    schema = model.model_json_schema()
    if "$defs" in schema:
        raise ToolRegistrationError(f"{model.__name__}: nested models are not supported")
    properties = {
        name: {k: v for k, v in prop.items() if k not in _UNSUPPORTED_KEYWORDS}
        for name, prop in schema.get("properties", {}).items()
    }
    for name, field in model.model_fields.items():
        if not field.is_required():
            raise ToolRegistrationError(f"{model.__name__}.{name}: every argument must be required")
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _validation_message(exc: ValidationError) -> str:
    # Field locations and messages only: never echo the (possibly private) input values.
    parts = [f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}" for e in exc.errors()]
    return "Invalid arguments. " + "; ".join(parts[:5])


class ToolRegistry:
    def __init__(self, allow_sensitive: bool = False) -> None:
        self._allow_sensitive = allow_sensitive
        self._tools: dict[str, Tool] = {}
        self._specs: dict[str, ToolSpec] = {}

    def register(self, tool: Tool) -> None:
        if tool.permission == Permission.SENSITIVE and not self._allow_sensitive:
            raise ToolRegistrationError(f"{tool.name}: sensitive tools are not allowed here")
        if tool.permission == Permission.SENSITIVE and tool.private:
            # The user must see exactly what they approve.
            raise ToolRegistrationError(f"{tool.name}: a sensitive tool cannot hide its arguments")
        if tool.name in self._tools:
            raise ToolRegistrationError(f"{tool.name}: already registered")
        if not tool.name.replace("_", "").isalnum() or len(tool.name) > 64:
            raise ToolRegistrationError(f"{tool.name}: invalid name")
        self._specs[tool.name] = ToolSpec(
            name=tool.name, description=tool.description, parameters=strict_schema(tool.args)
        )
        self._tools[tool.name] = tool

    def specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def validate(self, name: str, arguments: dict[str, Any]) -> tuple[Tool, ToolArgs]:
        """The tool and its validated arguments. Raises InvalidCall with a message for the model."""
        tool = self._tools.get(name)
        if tool is None:
            raise InvalidCall(
                "unknown_tool", f"Unknown tool '{name[:64]}'. Available: {', '.join(self._tools)}"
            )
        try:
            # A tool with no parameters cannot be affected by arguments, and small local models
            # often invent one; discard them instead of failing the call over and over.
            return tool, tool.args.model_validate(arguments if tool.args.model_fields else {})
        except ValidationError as exc:
            raise InvalidCall("invalid_parameters", _validation_message(exc)) from None

    async def execute(
        self, name: str, arguments: dict[str, Any], ctx: ToolContext, permit: Permit | None = None
    ) -> ToolResult:
        started = time.perf_counter()

        def done(outcome: Outcome, content: str) -> ToolResult:
            duration = int((time.perf_counter() - started) * 1000)
            log.info("Tool %s %s in %d ms", name, outcome, duration)
            if len(content) > MAX_RESULT_CHARS:
                content = content[: MAX_RESULT_CHARS - 20] + "\n…(truncated)"
            return ToolResult(name=name, content=content, duration_ms=duration, outcome=outcome)

        try:
            tool, args = self.validate(name, arguments)
        except InvalidCall as exc:
            return done("rejected", str(exc))
        if tool.permission != Permission.READ_ONLY and (
            permit is None or permit.operation_key != operation_key(name, args.model_dump())
        ):
            return done("rejected", "This operation was not authorised.")
        try:
            content = await asyncio.wait_for(tool.handler(ctx, args), timeout=tool.timeout_s)
        except TimeoutError:
            return done("unknown", f"Tool timed out after {tool.timeout_s:g}s")
        except ToolUserError as exc:
            return done("failed", str(exc))
        except Exception:
            if tool.private:  # the exception could quote personal arguments
                log.error("Tool %s raised %s", name, sys.exc_info()[0].__name__)  # type: ignore[union-attr]
            else:
                log.exception("Tool %s raised", name)
            return done("unknown", "The tool failed unexpectedly")
        return done("succeeded", content)
