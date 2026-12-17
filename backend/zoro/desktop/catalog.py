"""Which applications ZORO may control, and where Windows says they are.

The list is fixed here. Windows is asked only whether each one is installed and where, so neither a
user's words nor a model can add an application, a path or an argument.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from zoro.desktop.winapi import DesktopApi, Process, Window

log = logging.getLogger(__name__)

REFRESH_AFTER_S = 300.0
# After a miss, look again (it may just have been installed), but not on every request.
RETRY_AFTER_S = 10.0


@dataclass(frozen=True)
class AppSpec:
    """An application ZORO knows."""

    id: str
    name: str
    aliases: tuple[str, ...]
    exe: str  # image name of its main process
    family: str | None = None  # package family, when it can be a Store-style application
    package_app: str = "App"
    vendor: str | None = None  # folder under LocalAppData it may be installed in
    system: str | None = None  # path under the Windows folder
    window_classes: frozenset[str] | None = None  # only these windows belong to it
    shell: bool = False  # its process always runs, so only a window counts as running


SPECS: tuple[AppSpec, ...] = (
    AppSpec("chrome", "Google Chrome", ("chrome",), "chrome.exe", vendor="Google"),
    AppSpec("edge", "Microsoft Edge", ("edge", "ms edge"), "msedge.exe"),
    AppSpec(
        "firefox",
        "Firefox",
        ("mozilla firefox", "mozilla"),
        "firefox.exe",
        family="Mozilla.Firefox_n80bbvh6b1yt2",
    ),
    AppSpec("brave", "Brave", ("brave browser",), "brave.exe", vendor="BraveSoftware"),
    AppSpec(
        "notepad",
        "Notepad",
        ("windows notepad", "note pad"),
        "notepad.exe",
        family="Microsoft.WindowsNotepad_8wekyb3d8bbwe",
        system=r"System32\notepad.exe",
    ),
    AppSpec(
        "calculator",
        "Calculator",
        ("calc", "windows calculator"),
        "calculatorapp.exe",
        family="Microsoft.WindowsCalculator_8wekyb3d8bbwe",
    ),
    AppSpec(
        "terminal",
        "Windows Terminal",
        ("terminal",),
        "windowsterminal.exe",
        family="Microsoft.WindowsTerminal_8wekyb3d8bbwe",
    ),
    AppSpec(
        "explorer",
        "File Explorer",
        ("explorer", "windows explorer", "file manager"),
        "explorer.exe",
        system="explorer.exe",
        window_classes=frozenset({"CabinetWClass", "ExploreWClass"}),
        shell=True,
    ),
    AppSpec(
        "vscode",
        "Visual Studio Code",
        ("vs code", "vscode"),
        "code.exe",
        vendor="Programs",
    ),
    AppSpec(
        "paint",
        "Paint",
        ("ms paint", "microsoft paint"),
        "mspaint.exe",
        family="Microsoft.Paint_8wekyb3d8bbwe",
    ),
    AppSpec("word", "Microsoft Word", ("word", "ms word"), "winword.exe"),
    AppSpec("excel", "Microsoft Excel", ("excel", "ms excel"), "excel.exe"),
    AppSpec("powerpoint", "Microsoft PowerPoint", ("powerpoint", "power point"), "powerpnt.exe"),
    AppSpec("vlc", "VLC media player", ("vlc", "vlc player"), "vlc.exe"),
)
# Words that stand for any of several applications.
GROUPS: dict[str, tuple[str, ...]] = {
    "browser": ("chrome", "edge", "firefox", "brave"),
    "web browser": ("chrome", "edge", "firefox", "brave"),
    "internet browser": ("chrome", "edge", "firefox", "brave"),
    "microsoft office": ("word", "excel", "powerpoint"),
    "office": ("word", "excel", "powerpoint"),
}


@dataclass(frozen=True)
class App:
    """An installed application. `path` and `app_id` never leave the backend."""

    spec: AppSpec
    path: str | None = None
    app_id: str | None = None  # AppUserModelID of a packaged application

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def name(self) -> str:
        return self.spec.name

    def owns_process(self, process: Process) -> bool:
        """Is this really the application, and not something that shares its file name?"""
        if process.name.lower() != self.spec.exe:
            return False
        if self.app_id is not None:
            return process.family == self.spec.family
        return self.path is not None and _same_path(process.path, self.path)

    def owns_window(self, window: Window, pids: frozenset[int]) -> bool:
        if window.app_id is not None:  # a frame Windows hosts for a packaged application
            return self.app_id is not None and window.app_id.lower() == self.app_id.lower()
        classes = self.spec.window_classes
        return window.pid in pids and (classes is None or window.cls in classes)


class AppNotFound(LookupError):
    """No approved, installed application has this name. The message is safe to show."""

    def __init__(self, message: str, known: AppSpec | None = None) -> None:
        super().__init__(message)
        self.known = known  # it is one ZORO knows, but it is not installed


class AppAmbiguous(LookupError):
    def __init__(self, options: list[App]) -> None:
        self.options = options
        names = [a.name for a in options]
        super().__init__(f"Which one do you mean: {', '.join(names[:-1])} or {names[-1]}?")


def normalise(name: str) -> str:
    """Lower case, without punctuation, articles or a trailing "app"."""
    text = re.sub(r"[^\w\s.+-]", " ", name.lower())
    text = " ".join(text.split()).strip(" .-")
    text = re.sub(r"^(?:the|my|a|an|up)\s+", "", text)
    return re.sub(r"\s+(?:app|application|program|window|windows)$", "", text)


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _under(path: str, folder: str | None) -> bool:
    if not folder:
        return False
    root = os.path.normcase(os.path.normpath(folder))
    return os.path.normcase(os.path.normpath(path)).startswith(root + os.sep)


class AppCatalog:
    """The approved applications that are installed. Safe to use from worker threads."""

    def __init__(
        self,
        api: DesktopApi,
        specs: tuple[AppSpec, ...] = SPECS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api = api
        self._specs = specs
        self._clock = clock
        self._lock = threading.Lock()
        self._apps: dict[str, App] = {}
        self._at: float | None = None

    def apps(self, max_age: float = REFRESH_AFTER_S) -> list[App]:
        with self._lock:
            if self._at is None or self._clock() - self._at >= max_age:
                found = (self._locate(spec) for spec in self._specs)
                self._apps = {app.id: app for app in found if app is not None}
                self._at = self._clock()
                log.info("Found %d approved application(s)", len(self._apps))
            return list(self._apps.values())

    def locate(self, app: App) -> App | None:
        """Find it again now, for use immediately before starting it."""
        return self._locate(app.spec)

    def resolve(self, name: str) -> App:
        """The one installed application meant by `name`, exactly. There is no fuzzy matching."""
        if re.search(r"[\\/:<>|\"*?]", name):  # a path or an address, not a name
            raise AppNotFound("That isn't one of the apps I can control.")
        wanted = normalise(name)
        try:
            return self._pick(wanted, self.apps())
        except AppNotFound:
            return self._pick(wanted, self.apps(RETRY_AFTER_S))

    def _pick(self, wanted: str, installed: list[App]) -> App:
        ids = GROUPS.get(wanted)
        if ids is not None:
            options = [a for a in installed if a.id in ids]
        else:
            options = [a for a in installed if wanted in self._names(a.spec)]
        # "calculators" is how "calculator" is often heard. Only an exact singular counts.
        if not options and wanted.endswith("s") and len(wanted) > 4 and wanted != "words":
            return self._pick(wanted[:-1], installed)
        if len(options) == 1:
            return options[0]
        if options:
            raise AppAmbiguous(options)
        known = next((s for s in self._specs if wanted in self._names(s)), None)
        if known is not None:
            raise AppNotFound(f"{known.name} doesn't seem to be installed on this PC.", known)
        raise AppNotFound("That isn't one of the apps I can control.")

    @staticmethod
    def _names(spec: AppSpec) -> tuple[str, ...]:
        return (normalise(spec.name), spec.id, *map(normalise, spec.aliases))

    # --- discovery ---------------------------------------------------------------------------

    def _locate(self, spec: AppSpec) -> App | None:
        try:
            if spec.family is not None and self._api.package_installed(spec.family):
                return App(spec, app_id=f"{spec.family}!{spec.package_app}")
            for path, trusted in self._candidates(spec):
                if self._acceptable(spec, path, trusted):
                    return App(spec, path=os.path.normpath(path))
        except Exception:  # one broken registration must not hide every other application
            log.warning("Could not look for %s", spec.id, exc_info=True)
        return None

    def _candidates(self, spec: AppSpec) -> list[tuple[str, bool]]:
        found: list[tuple[str, bool]] = []
        if spec.system is not None:
            found.append(
                (os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), spec.system), True)
            )
            return found
        found += self._api.registered_paths(spec.exe)
        found += [(p, False) for p in self._api.shortcut_targets((spec.name, *spec.aliases))]
        return found

    def _acceptable(self, spec: AppSpec, path: str, trusted: bool) -> bool:
        """Registrations under the user's own key, and shortcuts, can be written without
        administrator rights, so they count only if they point to a usual install folder."""
        if not isinstance(path, str) or ".." in path.replace("/", "\\").split("\\"):
            return False
        if os.path.basename(path).lower() != spec.exe or not self._api.is_local_file(path):
            return False
        if trusted:
            return True
        local = os.environ.get("LOCALAPPDATA")
        roots = [os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")]
        if local and spec.vendor:
            roots.append(os.path.join(local, spec.vendor))
        return any(_under(path, root) for root in roots)
