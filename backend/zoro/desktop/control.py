"""Starting approved applications and arranging their windows, and checking what really happened.

Each operation has two halves. `open`, `focus`, ... ask Windows and note what they aimed at.
`check` looks at Windows again, knowing only that note, and is what decides the recorded outcome.
All methods block, so they are called from worker threads.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from zoro.desktop.catalog import App, AppCatalog
from zoro.desktop.requests import Operation
from zoro.desktop.winapi import DesktopApi, DesktopError, Window
from zoro.execution.registry import Verification, VerificationStatus

V = VerificationStatus

LAUNCH_WAIT_S = 15.0  # a cold start from disk can be slow
SETTLE_WAIT_S = 2.5  # window animations and slow applications
POLL_S = 0.1
_WORDING: dict[Operation, tuple[str, str]] = {
    "focus": ("is now in front", "Windows did not bring it to the front."),
    "minimize": ("is now minimized", "Its window did not minimize."),
    "maximize": ("is now maximized", "Its window did not maximize."),
    "restore": ("is back to its earlier size", "Its window did not change."),
}


class CannotDo(Exception):
    """Nothing was changed, and why. The message is safe to show."""


@dataclass(frozen=True)
class Status:
    """An application as it is at this moment."""

    app: App
    processes: int
    windows: tuple[Window, ...]  # front to back

    @property
    def running(self) -> bool:
        return bool(self.windows) if self.app.spec.shell else bool(self.processes or self.windows)

    def describe(self, front: int = 0) -> str:
        name, count = self.app.name, len(self.windows)
        if not self.running:
            return f"{name} is installed but not running."
        if not count:
            return f"{name} is running in the background, with no open window."
        hidden = sum(w.minimized for w in self.windows)
        state = f" ({'minimized' if hidden == count else f'{hidden} minimized'})" if hidden else ""
        in_front = any(w.handle == front and not w.minimized for w in self.windows)
        focus = " It is in front." if in_front else ""
        return (
            f"{name} is running with {count} open window{'s' if count > 1 else ''}{state}.{focus}"
        )


@dataclass(frozen=True)
class _Aim:
    """What an operation was directed at, for `check`."""

    operation: Operation
    app_id: str
    handle: int | None  # None: a window that was still to appear
    existing: bool  # it was open before
    windows: int = 0
    already: bool = False  # it was like this before, so nothing had to change
    was: Window | None = None


class DesktopControl:
    def __init__(
        self,
        api: DesktopApi,
        catalog: AppCatalog,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api = api
        self.catalog = catalog
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()  # one operation at a time
        self._aims: dict[tuple[Operation, str], _Aim] = {}
        self._last: str | None = None

    # --- looking -----------------------------------------------------------------------------

    def status(self, app: App) -> Status:
        processes = self._api.processes(frozenset({app.spec.exe}))
        pids = frozenset(p.pid for p in processes if app.owns_process(p))
        windows = tuple(w for w in self._api.windows() if app.owns_window(w, pids))
        return Status(app, len(pids), windows)

    def running(self) -> list[Status]:
        apps = self.catalog.apps()
        processes = self._api.processes(frozenset(a.spec.exe for a in apps))
        windows = self._api.windows()
        found = []
        for app in apps:
            pids = frozenset(p.pid for p in processes if app.owns_process(p))
            own = tuple(w for w in windows if app.owns_window(w, pids))
            found.append(Status(app, len(pids), own))
        return [s for s in found if s.running]

    def observe(self, app: App) -> str:
        """What can be seen of one application at this moment."""
        return self.status(app).describe(self._api.foreground())

    @property
    def last_app(self) -> str | None:
        """The application ZORO last arranged, for "the previous window"."""
        return self._last

    # --- acting ------------------------------------------------------------------------------

    def open(self, app: App) -> str:
        """Start it, or bring it forward if it already has a window."""
        with self._lock:
            before = self.status(app)
            if before.windows:
                window = self._choose(before.windows, "focus")
                self._note(_Aim("open", app.id, window.handle, True, len(before.windows)))
                self._bring_forward(app, window)
                return f"{app.name} was already open."
            found = self.catalog.locate(app)
            if found is None:
                raise CannotDo(f"{app.name} doesn't seem to be installed any more.")
            self._note(_Aim("open", app.id, None, False))
            try:
                if found.app_id is not None:
                    self._api.activate(found.app_id)
                else:
                    assert found.path is not None
                    self._api.start(found.path)
            except DesktopError as exc:
                raise CannotDo(f"{app.name} did not start. {exc}") from None
            self._wait(lambda: bool(self.status(app).windows), LAUNCH_WAIT_S)
            return f"Asked Windows to start {app.name}."

    def arrange(self, app: App, operation: Operation) -> str:
        """Focus, minimize, maximize or restore one existing window."""
        with self._lock:
            before = self.status(app)
            if not before.running:
                raise CannotDo(f"{app.name} isn't running.")
            if not before.windows:
                raise CannotDo(f"{app.name} is running, but it has no open window.")
            window = self._choose(before.windows, operation)
            already = self._reached(operation, window, window)
            aim = _Aim(operation, app.id, window.handle, True, len(before.windows), already, window)
            self._note(aim)
            if already:
                return f"{app.name} was already like that."
            if operation == "focus":
                self._bring_forward(app, window)
            elif operation in ("minimize", "maximize", "restore"):
                self._api.show(window.handle, operation)
                self._wait(lambda: self._done(app, operation, window), SETTLE_WAIT_S)
            return f"Asked Windows to {operation} {app.name}."

    def _note(self, aim: _Aim) -> None:
        self._aims[(aim.operation, aim.app_id)] = aim
        self._last = aim.app_id

    def _bring_forward(self, app: App, window: Window) -> None:
        if window.minimized:
            self._api.show(window.handle, "restore")
            self._wait(lambda: not self._now(app, window, True).minimized, SETTLE_WAIT_S)
        self._api.focus(window.handle)
        self._wait(lambda: self._api.foreground() == window.handle, SETTLE_WAIT_S)

    @staticmethod
    def _choose(windows: tuple[Window, ...], operation: Operation) -> Window:
        """Windows come front to back, so this is the one used most recently that fits."""
        if operation == "restore":
            fits = [w for w in windows if w.minimized] or [w for w in windows if w.maximized]
        else:
            fits = [w for w in windows if not w.minimized]
        return (fits or list(windows))[0]

    # --- checking ----------------------------------------------------------------------------

    def check(self, app: App, operation: Operation) -> Verification:
        """Look at Windows now. This, not what was asked of it, is the outcome."""
        aim = self._aims.get((operation, app.id))
        if aim is None:  # for example after ZORO restarted
            return Verification(V.INCONCLUSIVE)
        status = self.status(app)
        if operation == "open":
            return self._check_open(aim, status)
        window = next((w for w in status.windows if w.handle == aim.handle), None)
        if window is None:
            return Verification(V.INCONCLUSIVE, "Its window is no longer there.")
        done, not_done = _WORDING[operation]
        if not self._reached(
            operation, window, aim.was or window, changed=True, already=aim.already
        ):
            blocked = " It may be running as administrator." if operation != "focus" else ""
            return Verification(V.CONTRADICTED, not_done + blocked)
        if aim.already:
            done = done.replace("is now", "was already").replace("is back to", "was already at")
        which = f" (the most recent of its {aim.windows} windows)" if aim.windows > 1 else ""
        return Verification(V.VERIFIED, f"{app.name} {done}{which}.")

    def _check_open(self, aim: _Aim, status: Status) -> Verification:
        name = status.app.name
        if aim.existing:
            if not status.windows:
                return Verification(V.INCONCLUSIVE, "Its window is no longer there.")
            front = self._api.foreground()
            if any(w.handle == front for w in status.windows):
                return Verification(
                    V.VERIFIED, f"{name} was already open, so I brought it to the front."
                )
            return Verification(
                V.PARTIAL, f"{name} was already open, but Windows did not bring it to the front."
            )
        if status.windows:
            return Verification(V.VERIFIED, f"{name} started and its window is open.")
        if status.running:
            return Verification(V.PARTIAL, f"{name} started, but no window has appeared yet.")
        return Verification(
            V.INCONCLUSIVE, f"I saw no sign of {name} after asking Windows to start it."
        )

    def _reached(
        self,
        operation: Operation,
        window: Window,
        was: Window,
        changed: bool = False,
        already: bool = False,
    ) -> bool:
        if operation == "focus":
            return not window.minimized and self._api.foreground() == window.handle
        if operation == "minimize":
            return window.minimized
        if operation == "maximize":
            return window.maximized and not window.minimized
        if not changed or already:  # nothing to undo: an ordinary window
            return not window.minimized and not window.maximized
        # Out of the taskbar; or, if it was showing maximized, back to an ordinary window.
        return not window.minimized if was.minimized else not window.maximized

    def _done(self, app: App, operation: Operation, was: Window) -> bool:
        return self._reached(operation, self._now(app, was, False), was, changed=True)

    def _now(self, app: App, window: Window, default_minimized: bool) -> Window:
        current = next((w for w in self.status(app).windows if w.handle == window.handle), None)
        return current or replace(window, minimized=default_minimized or window.minimized)

    def _wait(self, reached: Callable[[], bool], limit: float) -> bool:
        deadline = self._clock() + limit
        while not reached():
            if self._clock() >= deadline:
                return False
            self._sleep(POLL_S)
        return True
