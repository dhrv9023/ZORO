"""Desktop tools: open an approved application, look at what is running, arrange its windows.

A model supplies one thing, an application name. Before anything runs, `prepare` finds the
operation and the application in the user's own words and refuses a proposal that differs, so the
recorded action always names an application ZORO approved and the user asked for.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from pydantic import Field

from zoro.desktop.catalog import App, AppAmbiguous, AppNotFound
from zoro.desktop.control import CannotDo, DesktopControl
from zoro.desktop.requests import (
    PREVIOUS,
    REFERENCE,
    Operation,
    about_applications,
    mentioned,
    parse,
)
from zoro.execution.registry import (
    Permission,
    Prepared,
    Tool,
    ToolArgs,
    ToolContext,
    ToolRefused,
    ToolRegistry,
    ToolUserError,
    Verification,
    VerificationStatus,
)

if TYPE_CHECKING:
    from zoro.services import Services

NOT_AVAILABLE = "Controlling applications isn't available on this computer."


class NoArgs(ToolArgs):
    pass


class AppArgs(ToolArgs):
    app: str = Field(
        min_length=1,
        max_length=60,
        pattern=r"^[A-Za-z0-9 .+'-]+$",  # a name: never a path, a switch or a command
        description="The application's name, such as Chrome, Notepad or Calculator. "
        'Write "previous window" if the user says the previous or last window.',
    )


_TOOLS: dict[Operation, tuple[str, str, str]] = {
    "open": (
        "open_app",
        "Open",
        "Open an installed application, or bring it to the front if it is already open.",
    ),
    "focus": (
        "focus_app",
        "Switch to",
        "Switch to an application that is already open: bring its window to the front.",
    ),
    "minimize": ("minimize_app", "Minimize", "Minimize the window of an open application."),
    "maximize": ("maximize_app", "Maximize", "Maximize the window of an open application."),
    "restore": (
        "restore_app",
        "Restore",
        "Restore the window of an application after it was minimized or maximized.",
    ),
}
DESKTOP_OPERATIONS = frozenset(name for name, _, _ in _TOOLS.values())


def _control(services: Services) -> DesktopControl:
    if services.desktop is None:
        raise ToolUserError(NOT_AVAILABLE)
    return services.desktop


def _find(control: DesktopControl, name: str) -> App:
    try:
        return control.catalog.resolve(name)
    except AppAmbiguous as exc:
        raise ToolRefused("app_ambiguous", str(exc)) from None
    except AppNotFound as exc:
        if exc.known is not None:
            raise ToolRefused("app_not_installed", str(exc)) from None
        can = ", ".join(a.name for a in control.catalog.apps())
        raise ToolRefused("app_unknown", f"{exc} I can control: {can}.") from None


def _asks_for(operation: Operation) -> Callable[[str], bool]:
    def asks(text: str) -> bool:
        request = parse(text)
        return request is not None and request.operation == operation

    return asks


def _prepare(
    operation: Operation, verb: str
) -> Callable[[ToolContext, AppArgs], Awaitable[Prepared]]:
    async def prepare(ctx: ToolContext, args: AppArgs) -> Prepared:
        request = ctx.desktop or parse(ctx.user_request or "")
        if request is None or request.operation != operation:
            raise ToolRefused(
                "not_requested", "The user did not ask for this operation.", final=False
            )
        if ctx.services.desktop is None:
            raise ToolRefused("unavailable", NOT_AVAILABLE)
        control = ctx.services.desktop
        wanted = request.target
        if wanted in (PREVIOUS, REFERENCE):
            if control.last_app is None:
                raise ToolRefused("app_ambiguous", "Which application's window do you mean?")
            app = await asyncio.to_thread(_find, control, control.last_app)
        else:
            app = await asyncio.to_thread(_find, control, wanted)
            # The user's words decide. A model that names another application is refused.
            try:
                proposed = await asyncio.to_thread(control.catalog.resolve, args.app)
            except LookupError:
                proposed = None
            if proposed is None or proposed.id != app.id:
                why = f"The user asked for {app.name}, not for that application."
                raise ToolRefused("not_requested", why, final=False)
        return Prepared(AppArgs(app=app.name), f"{verb} {app.name}")

    return prepare


def _operation_tool(operation: Operation) -> Tool:
    name, verb, description = _TOOLS[operation]

    async def run(ctx: ToolContext, args: AppArgs) -> str:
        control = _control(ctx.services)
        try:
            app = await asyncio.to_thread(control.catalog.resolve, args.app)
            if operation == "open":
                return await asyncio.to_thread(control.open, app)
            return await asyncio.to_thread(control.arrange, app, operation)
        except (CannotDo, LookupError) as exc:
            raise ToolUserError(str(exc)) from None

    async def verify(ctx: ToolContext, args: AppArgs) -> Verification:
        if ctx.services.desktop is None:
            return Verification(VerificationStatus.INCONCLUSIVE)
        control = ctx.services.desktop
        app = await asyncio.to_thread(control.catalog.resolve, args.app)
        return await asyncio.to_thread(control.check, app, operation)

    return Tool(
        name,
        description,
        AppArgs,
        run,
        timeout_s=25.0 if operation == "open" else 10.0,
        permission=Permission.REVERSIBLE,
        # Asking again soon is a new wish, not an accident, and repeating it does no harm.
        idempotent=True,
        title=verb,
        verify=verify,
        relevant=_asks_for(operation),
        prepare=_prepare(operation, verb),
    )


# --- looking --------------------------------------------------------------------------------------


async def is_app_running(ctx: ToolContext, args: AppArgs) -> str:
    control = _control(ctx.services)
    named = mentioned(ctx.user_request or "")
    try:
        app = await asyncio.to_thread(control.catalog.resolve, args.app)
    except LookupError as exc:
        raise ToolUserError(str(exc)) from None
    if len(named) == 1 and app.id not in named and ctx.desktop is None:
        raise ToolUserError("The user asked about a different application.")
    return await asyncio.to_thread(control.observe, app)


async def list_running_apps(ctx: ToolContext, _: NoArgs) -> str:
    found = await asyncio.to_thread(_control(ctx.services).running)
    if not found:
        return "None of the applications ZORO can control is running."
    lines = "\n".join(f"- {s.describe()}" for s in found)
    return f"Of the applications ZORO can control, these are running:\n{lines}"


async def list_available_apps(ctx: ToolContext, _: NoArgs) -> str:
    apps = await asyncio.to_thread(_control(ctx.services).catalog.apps)
    if not apps:
        return "ZORO found no application it can control."
    return (
        "Installed applications ZORO can open and arrange: " + ", ".join(a.name for a in apps) + "."
    )


def register_desktop_tools(registry: ToolRegistry) -> None:
    for operation in _TOOLS:
        registry.register(_operation_tool(operation))
    registry.register(
        Tool(
            "is_app_running",
            "Check whether one application, such as Chrome or Calculator, is running right now.",
            AppArgs,
            is_app_running,
            timeout_s=8.0,
            permission=Permission.READ_ONLY,
            idempotent=True,
            relevant=about_applications,
        )
    )
    registry.register(
        Tool(
            "list_running_apps",
            "List which applications are running or open right now.",
            NoArgs,
            list_running_apps,
            timeout_s=8.0,
            permission=Permission.READ_ONLY,
            idempotent=True,
            relevant=about_applications,
        )
    )
    registry.register(
        Tool(
            "list_available_apps",
            "List the installed applications that can be opened.",
            NoArgs,
            list_available_apps,
            timeout_s=8.0,
            permission=Permission.READ_ONLY,
            idempotent=True,
            relevant=about_applications,
        )
    )
