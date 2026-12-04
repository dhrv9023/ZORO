"""Tool registry: typed arguments, strict JSON schemas, a risk gate, timeouts and audit logging.

Phase 2 allows only `routine` tools (read-only, or writing ZORO's own memory). The registry
refuses to register anything else, so a riskier tool cannot be exposed to a model by mistake.
There is no shell, Python, file or computer-control tool.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from zoro.intelligence.types import ToolSpec

if TYPE_CHECKING:
    from zoro.services import Services

log = logging.getLogger(__name__)

Risk = Literal["routine", "sensitive", "dangerous"]
ALLOWED_RISKS: frozenset[Risk] = frozenset({"routine"})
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


Handler = Callable[[ToolContext, Any], Awaitable[str]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[ToolArgs]
    handler: Handler
    risk: Risk = "routine"
    timeout_s: float = 5.0


@dataclass(frozen=True)
class ToolResult:
    name: str
    ok: bool
    content: str
    duration_ms: int


class ToolRegistrationError(ValueError):
    pass


class ToolUserError(Exception):
    """Raised by a handler for an expected failure whose message is safe to return to the model."""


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
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._specs: dict[str, ToolSpec] = {}

    def register(self, tool: Tool) -> None:
        if tool.risk not in ALLOWED_RISKS:
            raise ToolRegistrationError(f"{tool.name}: risk '{tool.risk}' is not allowed in this phase")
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

    async def execute(self, name: str, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
        started = time.perf_counter()

        def done(ok: bool, content: str) -> ToolResult:
            duration = int((time.perf_counter() - started) * 1000)
            log.info("Tool %s %s in %d ms", name, "ok" if ok else "failed", duration)
            if len(content) > MAX_RESULT_CHARS:
                content = content[: MAX_RESULT_CHARS - 20] + "\n…(truncated)"
            return ToolResult(name=name, ok=ok, content=content, duration_ms=duration)

        tool = self._tools.get(name)
        if tool is None:
            return done(False, f"Unknown tool '{name[:64]}'. Available: {', '.join(self._tools)}")
        try:
            # A tool with no parameters cannot be affected by arguments, and small local models
            # often invent one; discard them instead of failing the call over and over.
            args = tool.args.model_validate(arguments if tool.args.model_fields else {})
        except ValidationError as exc:
            return done(False, _validation_message(exc))
        try:
            content = await asyncio.wait_for(tool.handler(ctx, args), timeout=tool.timeout_s)
        except TimeoutError:
            return done(False, f"Tool timed out after {tool.timeout_s:g}s")
        except ToolUserError as exc:
            return done(False, str(exc))
        except Exception:
            log.exception("Tool %s raised", name)
            return done(False, "The tool failed unexpectedly")
        return done(True, content)
