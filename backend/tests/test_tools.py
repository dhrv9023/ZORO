"""Phase 2.4: tool registry (schemas, risk gate, validation, timeouts) and the built-in tools."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from pydantic import Field

from tests.conftest import MemoryKeyring
from zoro.config import AppConfig
from zoro.execution.builtin_tools import RememberArgs
from zoro.execution.registry import (
    Permission,
    Permit,
    Tool,
    ToolArgs,
    ToolContext,
    ToolRegistrationError,
    ToolRegistry,
    ToolUserError,
    operation_key,
    strict_schema,
)
from zoro.services import Services
from zoro.system.telemetry import DiskInfo, MemoryInfo, SystemMetrics


class EchoArgs(ToolArgs):
    text: str = Field(max_length=10)


async def echo(ctx: ToolContext, args: EchoArgs) -> str:
    return args.text


async def slow(ctx: ToolContext, args: EchoArgs) -> str:
    await asyncio.sleep(1)
    return "late"


async def broken(ctx: ToolContext, args: EchoArgs) -> str:
    raise RuntimeError("internal detail /secret/path")


async def refusing(ctx: ToolContext, args: EchoArgs) -> str:
    raise ToolUserError("Nothing to do")


READ: dict[str, Any] = {"permission": Permission.READ_ONLY, "idempotent": True}


@pytest.fixture
def svc(config: AppConfig, keyring: MemoryKeyring) -> Services:
    return Services.create(config, keyring)


def ctx_for(svc: Services, conversation_id: str | None = None) -> ToolContext:
    return ToolContext(services=svc, conversation_id=conversation_id)


def test_strict_schema() -> None:
    schema = strict_schema(RememberArgs)
    assert schema["required"] == ["content", "kind"]
    assert schema["additionalProperties"] is False
    assert "maxLength" not in schema["properties"]["content"]
    assert "title" not in schema["properties"]["content"]
    assert schema["properties"]["kind"]["enum"] == ["fact", "preference", "note"]


def test_registry_rejects_unsafe_definitions() -> None:
    class OptionalArgs(ToolArgs):
        text: str = "x"

    registry = ToolRegistry()
    with pytest.raises(ToolRegistrationError):
        registry.register(
            Tool("run_shell", "no", EchoArgs, echo,
                 permission=Permission.SENSITIVE, idempotent=False)
        )
    with pytest.raises(TypeError):  # what a tool may do must be declared, never assumed
        Tool("undeclared", "no", EchoArgs, echo)  # type: ignore[call-arg]
    with pytest.raises(ToolRegistrationError):  # the user could not see what they approve
        ToolRegistry(allow_sensitive=True).register(
            Tool("hidden", "no", EchoArgs, echo, permission=Permission.SENSITIVE, idempotent=False,
                 private=True)
        )
    with pytest.raises(ToolRegistrationError):
        registry.register(Tool("opt", "no", OptionalArgs, echo, **READ))
    with pytest.raises(ToolRegistrationError):
        registry.register(Tool("bad name!", "no", EchoArgs, echo, **READ))
    registry.register(Tool("echo", "ok", EchoArgs, echo, **READ))
    with pytest.raises(ToolRegistrationError):
        registry.register(Tool("echo", "dup", EchoArgs, echo, **READ))


def test_execute_validation_timeouts_and_errors(svc: Services) -> None:
    registry = ToolRegistry()
    registry.register(Tool("echo", "e", EchoArgs, echo, **READ))
    registry.register(Tool("slow", "s", EchoArgs, slow, timeout_s=0.05, **READ))
    registry.register(Tool("broken", "b", EchoArgs, broken, **READ))
    registry.register(Tool("refusing", "r", EchoArgs, refusing, **READ))
    ctx = ctx_for(svc)

    def call(name: str, args: dict[str, Any]) -> Any:
        return asyncio.run(registry.execute(name, args, ctx))

    assert call("echo", {"text": "hi"}).ok
    unknown = call("rm_rf", {})
    assert not unknown.ok and "echo" in unknown.content

    private = "PRIVATEVALUE-too-long"
    invalid = call("echo", {"text": private})
    assert not invalid.ok and "text" in invalid.content and private not in invalid.content
    assert not call("echo", {"text": "a", "extra": 1}).ok

    timed_out = call("slow", {"text": "a"})
    assert not timed_out.ok and "timed out" in timed_out.content
    crashed = call("broken", {"text": "a"})
    assert not crashed.ok and "/secret/path" not in crashed.content
    assert call("refusing", {"text": "a"}).content == "Nothing to do"


def test_builtin_tools_are_routine_and_strict(svc: Services) -> None:
    names = set(svc.tools.names())
    assert names == {
        "get_system_status", "get_datetime", "remember", "search_memory", "list_recent_conversations",
        "open_app", "focus_app", "minimize_app", "maximize_app", "restore_app",
        "is_app_running", "list_running_apps", "list_available_apps",
    }
    for spec in svc.tools.specs():
        assert spec.parameters["additionalProperties"] is False
        assert set(spec.parameters["required"]) == set(spec.parameters["properties"])


def test_memory_tools(svc: Services) -> None:
    # The action engine always says what the user asked; `remember` refuses to write without it.
    ctx = replace(ctx_for(svc), user_request="Remember my favourite cricket team")

    def call(name: str, args: dict[str, Any], allowed: bool = True) -> Any:
        permit = Permit("test", operation_key(name, args)) if allowed else None
        return asyncio.run(svc.tools.execute(name, args, ctx, permit))

    refused = call("remember", {"content": "User likes tea", "kind": "fact"}, allowed=False)
    assert refused.outcome == "rejected" and svc.memories.count() == 0  # only the engine may run it
    saved = call("remember", {"content": "User's favourite cricket team is CSK", "kind": "preference"})
    assert saved.ok and "#" in saved.content
    refused = call("remember", {"content": "my password is hunter22", "kind": "fact"})
    assert not refused.ok and "password" in refused.content.lower()
    assert svc.memories.count() == 1

    found = call("search_memory", {"query": "cricket"})
    assert found.ok and "CSK" in found.content
    assert call("search_memory", {"query": "football"}).content == "No matching memories."


def test_datetime_status_and_recent(svc: Services) -> None:
    current = svc.conversations.create("current chat")
    svc.conversations.create("planning a Goa trip")
    ctx = ctx_for(svc, current)

    def call(name: str, args: dict[str, Any]) -> Any:
        return asyncio.run(svc.tools.execute(name, args, ctx))

    assert call("get_datetime", {}).ok
    recent = call("list_recent_conversations", {"limit": 5})
    assert "Goa" in recent.content and "current chat" not in recent.content
    assert not call("list_recent_conversations", {"limit": 50}).ok

    svc.metrics._latest = SystemMetrics(  # avoid sampling the real machine in tests
        timestamp=0, cpu_percent=12.0, cpu_count=12,
        memory=MemoryInfo(total=16 * 1024**3, used=8 * 1024**3, available=8 * 1024**3, percent=50.0),
        disk=DiskInfo(path="C:\\", total=512 * 1024**3, used=256 * 1024**3, free=256 * 1024**3, percent=50.0),
        battery=None, gpu=None, uptime_s=3700, process_rss=0,
    )
    status = call("get_system_status", {})
    assert status.ok and "CPU: 12%" in status.content and "1h 1m" in status.content


def test_tool_without_parameters_ignores_invented_arguments(svc: Services) -> None:
    """Small local models add arguments to no-argument tools; nothing can come of them."""
    registry = svc.tools

    def call(name: str, args: dict[str, Any]) -> Any:
        return asyncio.run(registry.execute(name, args, ctx_for(svc)))

    assert call("get_datetime", {"object": "system_status"}).ok
    # A tool that does take arguments stays strict.
    assert not call("search_memory", {"query": "chai", "extra": 1}).ok
