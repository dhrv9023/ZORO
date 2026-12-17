"""Built-in tools. Read-only, except `remember`, which writes only ZORO's own memory, and the
desktop tools, which open approved applications and arrange their windows."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from zoro.execution.desktop_tools import register_desktop_tools
from zoro.execution.registry import (
    Permission,
    Tool,
    ToolArgs,
    ToolContext,
    ToolRegistry,
    ToolUserError,
    Verification,
    VerificationStatus,
)
from zoro.intelligence.intent import Intent
from zoro.memory.memories import MemoryRejected
from zoro.security.credential_guard import REFUSAL


class NoArgs(ToolArgs):
    pass


class RememberArgs(ToolArgs):
    content: str = Field(
        min_length=1,
        max_length=500,
        description="One short, self-contained fact about the user, written in the third person.",
    )
    kind: Literal["fact", "preference", "note"] = Field(description="What sort of memory this is.")


class SearchArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=200, description="Words to look for in saved memories.")


class RecentArgs(ToolArgs):
    limit: int = Field(ge=1, le=10, description="How many conversations to list (1-10).")


def _gb(value: float) -> str:
    return f"{value / 1024**3:.1f} GB"


async def get_system_status(ctx: ToolContext, _: NoArgs) -> str:
    m = ctx.services.metrics.latest or await ctx.services.metrics.sample()
    lines = [
        f"CPU: {m.cpu_percent:.0f}% of {m.cpu_count} threads",
        # State free memory outright: small models misread "X of Y used" as X free.
        f"RAM free: {_gb(m.memory.available)}",
        f"RAM used: {_gb(m.memory.used)} of {_gb(m.memory.total)} total ({m.memory.percent:.0f}%)",
        f"Disk {m.disk.path}: {_gb(m.disk.free)} free of {_gb(m.disk.total)}",
    ]
    if m.gpu is not None:
        temp = f", {m.gpu.temperature_c:.0f}°C" if m.gpu.temperature_c is not None else ""
        lines.append(
            f"GPU {m.gpu.name}: {m.gpu.utilization_percent:.0f}% busy, "
            f"{m.gpu.memory_used_mb:.0f}/{m.gpu.memory_total_mb:.0f} MB VRAM{temp}"
        )
    if m.battery is not None:
        plugged = "charging" if m.battery.plugged_in else "on battery"
        lines.append(f"Battery: {m.battery.percent:.0f}% ({plugged})")
    hours, rest = divmod(m.uptime_s, 3600)
    lines.append(f"PC uptime: {hours}h {rest // 60}m")
    return "\n".join(lines)


async def get_datetime(ctx: ToolContext, _: NoArgs) -> str:
    now = datetime.now().astimezone()
    return now.strftime("%A, %d %B %Y, %H:%M (%Z, UTC%z)")


async def remember(ctx: ToolContext, args: RememberArgs) -> str:
    svc = ctx.services
    if ctx.user_request is None:  # without it the content cannot be judged
        raise ToolUserError(REFUSAL)
    try:
        memory = await svc.db.run(
            svc.memories.add, args.content, args.kind, "assistant", request=ctx.user_request
        )
    except MemoryRejected as exc:
        raise ToolUserError(str(exc)) from None
    return f"Saved memory #{memory.id}: {memory.content}"


async def verify_remember(ctx: ToolContext, args: RememberArgs) -> Verification:
    svc = ctx.services
    if await svc.db.run(svc.memories.contains, args.content):
        return Verification(VerificationStatus.VERIFIED, "It is in ZORO's memory.")
    return Verification(VerificationStatus.CONTRADICTED, "It is not in ZORO's memory.")


async def search_memory(ctx: ToolContext, args: SearchArgs) -> str:
    svc = ctx.services
    found = await svc.db.run(svc.memories.search, args.query, 8)
    if not found:
        return "No matching memories."
    await svc.db.run(svc.memories.touch, [m.id for m in found])
    return "\n".join(f"#{m.id} ({m.kind}): {m.content}" for m in found)


async def list_recent_conversations(ctx: ToolContext, args: RecentArgs) -> str:
    svc = ctx.services
    items = await svc.db.run(svc.conversations.page, args.limit + 1)
    items = [c for c in items if c.id != ctx.conversation_id][: args.limit]
    if not items:
        return "No earlier conversations."
    return "\n".join(f"{c.updated_at[:16].replace('T', ' ')} UTC: {c.title or '(untitled)'}" for c in items)


def build_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(Tool(
        "get_system_status",
        "Current CPU, RAM, disk, GPU and battery status of this PC.",
        NoArgs, get_system_status, timeout_s=8.0,
        permission=Permission.READ_ONLY, idempotent=True,
    ))
    registry.register(Tool(
        "get_datetime", "The current local date, time, weekday and timezone.", NoArgs, get_datetime,
        permission=Permission.READ_ONLY, idempotent=True,
    ))
    registry.register(Tool(
        "remember",
        "Save a lasting fact or preference the user shared, so it can be recalled in later "
        "conversations. Only use when the user states something worth keeping or asks you to "
        "remember. Never save passwords, keys, PINs or ID numbers.",
        RememberArgs, remember,
        permission=Permission.REVERSIBLE,
        idempotent=True,  # the store merges exact duplicates
        title="Save to memory", verify=verify_remember, private=True,
        # Facts come up in conversation, but a question or a command is never a reason to save one.
        intents=frozenset({Intent.CONVERSATION, Intent.MEMORY_REQUEST}),
    ))
    registry.register(Tool(
        "search_memory",
        "Search facts and preferences saved in earlier conversations.",
        SearchArgs, search_memory,
        permission=Permission.READ_ONLY, idempotent=True, private=True,
    ))
    registry.register(Tool(
        "list_recent_conversations",
        "Titles and times of the user's most recent earlier conversations.",
        RecentArgs, list_recent_conversations,
        permission=Permission.READ_ONLY, idempotent=True, private=True,
    ))
    register_desktop_tools(registry)
    return registry
