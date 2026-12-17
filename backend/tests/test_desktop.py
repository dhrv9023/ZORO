"""Phase 4.2: controlling approved applications. Windows is a fake here: nothing real is started,
moved or looked at. See tests/test_desktop_windows.py for the one test that uses the real thing."""

from __future__ import annotations

import asyncio
import itertools
import struct
from dataclasses import replace
from typing import Any

import pytest

from tests.conftest import MemoryKeyring
from tests.test_orchestrator import Env, reply, run
from zoro.actions.engine import ActionRequest, Outcome
from zoro.actions.model import ActionState
from zoro.actions.receipts import receipt
from zoro.config import AppConfig
from zoro.desktop.catalog import SPECS, AppAmbiguous, AppCatalog, AppNotFound
from zoro.desktop.control import CannotDo, DesktopControl
from zoro.desktop.requests import PREVIOUS, mentioned, parse
from zoro.desktop.winapi import (
    DesktopError,
    Process,
    ShowCommand,
    Window,
    clean_environment,
    shortcut_target,
)
from zoro.execution.desktop_tools import DESKTOP_OPERATIONS, AppArgs
from zoro.execution.registry import Permission, ToolContext, VerificationStatus
from zoro.intelligence.intent import Intent, classify
from zoro.intelligence.orchestrator import Orchestrator
from zoro.intelligence.types import Finished, ToolCall

S = ActionState
V = VerificationStatus

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
NOTEPAD = "Microsoft.WindowsNotepad_8wekyb3d8bbwe"
CALCULATOR = "Microsoft.WindowsCalculator_8wekyb3d8bbwe"


class FakeWindows:
    """A small Windows that can also refuse, lie and misbehave."""

    def __init__(self) -> None:
        self.paths: dict[str, list[tuple[Any, bool]]] = {
            "chrome.exe": [(CHROME, True)],
            "msedge.exe": [(EDGE, True)],
        }
        self.shortcuts: dict[str, list[str]] = {}
        self.packages = {NOTEPAD, CALCULATOR}
        self.files = {CHROME.lower(), EDGE.lower()}
        self.procs: list[Process] = []
        self.wins: list[Window] = []  # front to back
        self.front = 0
        self.ids = itertools.count(100)
        self.started: list[str] = []
        self.calls: list[tuple[Any, ...]] = []
        self.start_error: str | None = None
        self.opens_window = True
        self.starts_process = True
        self.obeys = True  # window operations take effect
        self.gives_focus = True
        self.lookups = 0

    # discovery
    def registered_paths(self, exe: str) -> list[tuple[str, bool]]:
        self.lookups += 1
        return self.paths.get(exe, [])

    def shortcut_targets(self, names: tuple[str, ...]) -> list[str]:
        return [t for n in names for t in self.shortcuts.get(n, [])]

    def package_installed(self, family: str) -> bool:
        return family in self.packages

    def is_local_file(self, path: str) -> bool:
        return path.lower() in self.files

    # state
    def processes(self, names: frozenset[str]) -> list[Process]:
        return [p for p in self.procs if p.name.lower() in names]

    def windows(self) -> list[Window]:
        return list(self.wins)

    def foreground(self) -> int:
        return self.front

    def run_app(
        self, path: str, family: str | None = None, windows: int = 1, **look: Any
    ) -> list[int]:
        pid, name = next(self.ids), path.rsplit("\\", 1)[-1]
        self.procs.append(Process(pid, name, path, family))
        new = [Window(next(self.ids), pid, "Main", None, False, False) for _ in range(windows)]
        self.wins[:0] = [replace(w, **look) for w in new]
        return [w.handle for w in new]

    # acting
    def show(self, handle: int, command: ShowCommand) -> None:
        self.calls.append(("show", handle, command))
        if not self.obeys:
            return
        for i, w in enumerate(self.wins):
            if w.handle != handle:
                continue
            if command == "minimize":
                self.wins[i] = replace(w, minimized=True)
            elif command == "maximize":
                self.wins[i] = replace(w, minimized=False, maximized=True)
            else:
                self.wins[i] = replace(w, minimized=False, maximized=w.maximized and w.minimized)

    def focus(self, handle: int) -> None:
        self.calls.append(("focus", handle))
        if self.gives_focus:
            self.front = handle

    def _launch(self, path: str, family: str | None) -> int:
        if self.start_error:
            raise DesktopError(self.start_error)
        self.started.append(family or path)
        if self.starts_process:
            self.run_app(path, family, windows=1 if self.opens_window else 0)
            if self.opens_window:
                self.front = self.wins[0].handle
        return 1

    def start(self, path: str) -> int:
        return self._launch(path, None)

    def activate(self, app_user_model_id: str) -> int:
        family = app_user_model_id.split("!")[0]
        exe = next(s.exe for s in SPECS if s.family == family)
        return self._launch(rf"C:\Program Files\WindowsApps\{family}\{exe}", family)


class Ticker:
    """Time that passes only when someone waits."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def folders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROGRAMFILES", r"C:\Program Files")
    monkeypatch.setenv("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\test\AppData\Local")
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")


@pytest.fixture
def windows() -> FakeWindows:
    return FakeWindows()


@pytest.fixture
def control(windows: FakeWindows) -> DesktopControl:
    time = Ticker()
    return DesktopControl(windows, AppCatalog(windows, clock=time), time.sleep, time)


# --- discovery ---------------------------------------------------------------------------------


def test_installed_applications_are_found_under_their_usual_names(control: DesktopControl) -> None:
    catalog = control.catalog
    assert [a.id for a in catalog.apps()] == ["chrome", "edge", "notepad", "calculator"]
    for name, expected in [
        ("Chrome", "chrome"), ("google chrome", "chrome"), ("the Chrome app", "chrome"),
        ("Edge", "edge"), ("Microsoft Edge", "edge"), ("Windows Notepad", "notepad"),
        ("calc", "calculator"), ("  CALCULATOR! ", "calculator"),
    ]:  # fmt: skip
        assert catalog.resolve(name).id == expected


def test_missing_unknown_and_ambiguous_names_are_told_apart(control: DesktopControl) -> None:
    with pytest.raises(AppNotFound, match="VLC media player doesn't seem to be installed"):
        control.catalog.resolve("vlc")
    with pytest.raises(AppNotFound, match="isn't one of the apps") as unknown:
        control.catalog.resolve("Solitaire")
    assert unknown.value.known is None
    with pytest.raises(AppAmbiguous, match="Google Chrome or Microsoft Edge") as which:
        control.catalog.resolve("browser")
    assert [a.id for a in which.value.options] == ["chrome", "edge"]


def test_a_group_with_one_member_is_not_ambiguous(windows: FakeWindows) -> None:
    windows.paths.pop("msedge.exe")
    assert AppCatalog(windows).resolve("the browser").id == "chrome"


@pytest.mark.parametrize(
    "name",
    [
        r"C:\Windows\System32\cmd.exe", "cmd", "powershell", "chrome.exe --incognito",
        "chrome; calc",
        "..\\chrome", "regedit", "", "chrom", "https://example.com",
    ],
)  # fmt: skip
def test_nothing_outside_the_list_resolves(control: DesktopControl, name: str) -> None:
    with pytest.raises(LookupError):
        control.catalog.resolve(name)


@pytest.mark.parametrize(
    ("path", "trusted", "found"),
    [
        (CHROME, True, True),
        (CHROME, False, True),
        (r"C:\Users\test\AppData\Local\Google\Chrome\Application\chrome.exe", False, True),
        (r"D:\Apps\chrome.exe", True, True),  # registered by an administrator
        (r"D:\Apps\chrome.exe", False, False),  # anyone could have written that
        (r"C:\Users\test\Downloads\chrome.exe", False, False),
        (r"C:\Users\test\AppData\Local\Temp\chrome.exe", False, False),
        (r"C:\Program Files\Google\evil.exe", True, False),  # not the expected program
        (r"C:\Program Files\..\Users\test\chrome.exe", True, False),
        (r"\\server\share\chrome.exe", True, False),
        ("chrome.exe", True, False),
        ("", True, False),
        (None, True, False),
        (12, True, False),
    ],
)
def test_only_a_credible_registration_is_accepted(
    windows: FakeWindows, path: Any, trusted: bool, found: bool
) -> None:
    windows.paths["chrome.exe"] = [(path, trusted)]
    if isinstance(path, str) and not path.startswith("\\\\") and ":" in path:
        windows.files.add(path.lower())
    ids = [a.id for a in AppCatalog(windows).apps()]
    assert ("chrome" in ids) is found and "edge" in ids  # one bad entry never hides the others


def test_a_start_menu_shortcut_is_enough(windows: FakeWindows) -> None:
    windows.paths.pop("chrome.exe")
    windows.shortcuts["Google Chrome"] = [r"C:\nowhere\chrome.exe", CHROME]
    assert AppCatalog(windows).resolve("chrome").path == CHROME


def test_a_failing_lookup_hides_only_that_application(windows: FakeWindows) -> None:
    real = windows.registered_paths

    def broken(exe: str) -> list[tuple[str, bool]]:
        if exe == "chrome.exe":
            raise OSError("registry is corrupt")
        return real(exe)

    windows.registered_paths = broken  # type: ignore[method-assign]
    assert [a.id for a in AppCatalog(windows).apps()] == ["edge", "notepad", "calculator"]


def test_results_are_cached_and_refreshed(windows: FakeWindows) -> None:
    time = Ticker()
    catalog = AppCatalog(windows, clock=time)
    catalog.apps()
    first = windows.lookups
    catalog.resolve("chrome")
    with pytest.raises(AppNotFound):
        catalog.resolve("vlc")
    assert windows.lookups == first  # an immediate miss does not search again
    vlc = r"C:\Program Files\VideoLAN\VLC\vlc.exe"
    windows.paths["vlc.exe"], windows.files = [(vlc, True)], windows.files | {vlc.lower()}
    time.sleep(11)
    assert catalog.resolve("vlc").path == vlc  # newly installed


def _shortcut(path: str, *, unicode: bool = False) -> bytes:
    header = struct.pack("<I", 0x4C) + b"\0" * 16 + struct.pack("<I", 0x2) + b"\0" * 52
    if unicode:
        info = struct.pack("<IIIIIIIII", 0, 0x24, 1, 0, 0, 0, 0, 0x24, 0)
        body = info + path.encode("utf-16-le") + b"\0\0"
    else:
        body = struct.pack("<IIIIIII", 0, 0x1C, 1, 0, 0x1C, 0, 0) + path.encode("ascii") + b"\0"
    return header + struct.pack("<I", len(body)) + body[4:]


def test_shortcuts_are_read_and_damaged_ones_ignored() -> None:
    assert shortcut_target(_shortcut(CHROME)) == CHROME
    assert shortcut_target(_shortcut(CHROME, unicode=True)) == CHROME
    good = _shortcut(CHROME)
    for size in range(0, len(good), 7):
        shortcut_target(good[:size])  # never raises
    for bad in (b"", b"MZ" + b"\0" * 200, b"\xff" * 300, good[:80], good[:76] + b"\xff" * 40):
        assert shortcut_target(bad) is None


def test_started_applications_do_not_inherit_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZORO_DATA_DIR", "x")
    monkeypatch.setenv("GROQ_API_KEY", "fake")
    monkeypatch.setenv("GITHUB_TOKEN", "fake")
    env = clean_environment()
    assert not {"ZORO_DATA_DIR", "GROQ_API_KEY", "GITHUB_TOKEN"} & set(env) and "SYSTEMROOT" in env


# --- what is running ---------------------------------------------------------------------------


def test_running_is_told_apart_from_having_a_window(
    control: DesktopControl, windows: FakeWindows
) -> None:
    chrome = control.catalog.resolve("chrome")
    assert control.status(chrome).describe() == "Google Chrome is installed but not running."
    windows.run_app(CHROME, windows=0)
    assert "running in the background, with no open window" in control.status(chrome).describe()
    windows.run_app(CHROME, windows=2)
    windows.wins[0] = replace(windows.wins[0], minimized=True)
    assert control.status(chrome).describe() == (
        "Google Chrome is running with 2 open windows (1 minimized)."
    )
    assert [s.app.id for s in control.running()] == ["chrome"]


def test_a_look_alike_process_is_not_the_application(
    control: DesktopControl, windows: FakeWindows
) -> None:
    windows.run_app(r"C:\Users\test\Downloads\chrome.exe")  # right name, wrong file
    windows.run_app(r"C:\Temp\notepad.exe", family=None)  # not the Store package
    windows.run_app(r"C:\x\calculatorapp.exe", family="Evil.Calculator_abc")
    for name in ("chrome", "notepad", "calculator"):
        assert not control.status(control.catalog.resolve(name)).running
    assert control.running() == []


def test_a_hosted_window_belongs_to_the_application_it_names(
    control: DesktopControl, windows: FakeWindows
) -> None:
    frame = Window(7, 999, "ApplicationFrameWindow", f"{CALCULATOR}!App", False, False)
    windows.wins = [frame, replace(frame, handle=8, app_id="Other.App_x!App")]
    status = control.status(control.catalog.resolve("calculator"))
    assert [w.handle for w in status.windows] == [7]


def test_explorer_counts_only_when_it_has_a_folder_window(windows: FakeWindows) -> None:
    path = r"C:\Windows\explorer.exe"
    windows.files.add(path.lower())
    control = DesktopControl(windows, AppCatalog(windows))
    explorer = control.catalog.resolve("File Explorer")
    windows.run_app(path, cls="Progman")  # the desktop itself
    assert not control.status(explorer).running
    windows.run_app(path, cls="CabinetWClass")
    assert len(control.status(explorer).windows) == 1


# --- opening -----------------------------------------------------------------------------------


def test_opening_starts_it_once_and_checks_for_its_window(
    control: DesktopControl, windows: FakeWindows
) -> None:
    chrome = control.catalog.resolve("chrome")
    control.open(chrome)
    assert windows.started == [CHROME]
    seen = control.check(chrome, "open")
    assert seen == type(seen)(V.VERIFIED, "Google Chrome started and its window is open.")

    windows.front = 1
    control.open(chrome)  # already open: no second one
    assert windows.started == [CHROME] and windows.front == windows.wins[0].handle
    assert "already open, so I brought it to the front" in control.check(chrome, "open").detail


def test_a_packaged_application_is_started_by_identity(
    control: DesktopControl, windows: FakeWindows
) -> None:
    calculator = control.catalog.resolve("calculator")
    control.open(calculator)
    assert windows.started == [CALCULATOR]
    assert control.check(calculator, "open").status == V.VERIFIED


def test_a_request_to_start_is_not_taken_for_success(
    control: DesktopControl, windows: FakeWindows
) -> None:
    chrome = control.catalog.resolve("chrome")
    windows.starts_process = False  # Windows said yes, and nothing happened
    control.open(chrome)
    assert control.check(chrome, "open").status == V.INCONCLUSIVE
    windows.starts_process, windows.opens_window = True, False
    control.open(chrome)
    assert control.check(chrome, "open").status == V.PARTIAL
    windows.procs.clear()
    windows.run_app(r"C:\evil\chrome.exe")  # only an impostor appeared
    assert control.check(chrome, "open").status == V.INCONCLUSIVE


def test_failing_to_start_is_reported(control: DesktopControl, windows: FakeWindows) -> None:
    chrome = control.catalog.resolve("chrome")
    windows.start_error = "Windows could not start it (error 5)."
    with pytest.raises(CannotDo, match="Google Chrome did not start. Windows could not"):
        control.open(chrome)
    windows.files.clear()  # uninstalled since it was found
    with pytest.raises(CannotDo, match="installed any more"):
        control.open(chrome)
    assert windows.started == []


# --- windows -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("operation", "before", "wording"),
    [
        ("minimize", {}, "is now minimized"),
        ("minimize", {"minimized": True}, "was already minimized"),
        ("maximize", {}, "is now maximized"),
        ("maximize", {"minimized": True}, "is now maximized"),
        ("maximize", {"maximized": True}, "was already maximized"),
        ("restore", {"minimized": True}, "is back to its earlier size"),
        ("restore", {"maximized": True}, "is back to its earlier size"),
        ("restore", {"minimized": True, "maximized": True}, "is back to its earlier size"),
        ("restore", {}, "was already at its earlier size"),
        ("focus", {}, "is now in front"),
        ("focus", {"minimized": True}, "is now in front"),
    ],
)
def test_each_window_operation_is_carried_out_and_checked(
    control: DesktopControl,
    windows: FakeWindows,
    operation: Any,
    before: dict[str, bool],
    wording: str,
) -> None:
    windows.run_app(CHROME, **before)
    chrome = control.catalog.resolve("chrome")
    control.arrange(chrome, operation)
    seen = control.check(chrome, operation)
    assert seen.status == V.VERIFIED and wording in seen.detail


@pytest.mark.parametrize("operation", ["minimize", "maximize", "restore", "focus"])
def test_windows_refusing_is_not_success(
    control: DesktopControl, windows: FakeWindows, operation: Any
) -> None:
    windows.run_app(CHROME, maximized=operation == "restore")
    windows.obeys = windows.gives_focus = False
    chrome = control.catalog.resolve("chrome")
    control.arrange(chrome, operation)
    assert control.check(chrome, operation).status == V.CONTRADICTED


def test_the_choice_among_several_windows_is_predictable(
    control: DesktopControl, windows: FakeWindows
) -> None:
    front, middle, back = windows.run_app(CHROME, windows=3)
    windows.wins[0] = replace(windows.wins[0], minimized=True)
    other = windows.run_app(EDGE)[0]
    windows.front = other
    chrome = control.catalog.resolve("chrome")
    control.arrange(chrome, "minimize")
    assert windows.calls == [("show", middle, "minimize")]  # the frontmost that is not minimized
    assert "most recent of its 3 windows" in control.check(chrome, "minimize").detail
    control.arrange(chrome, "restore")
    assert windows.calls[-1] == ("show", front, "restore")
    assert all(call[1] != other for call in windows.calls)  # never another application's


def test_there_must_be_a_window_to_arrange(control: DesktopControl, windows: FakeWindows) -> None:
    chrome = control.catalog.resolve("chrome")
    with pytest.raises(CannotDo, match="isn't running"):
        control.arrange(chrome, "focus")
    windows.run_app(CHROME, windows=0)
    with pytest.raises(CannotDo, match="no open window"):
        control.arrange(chrome, "minimize")
    windows.run_app(CHROME)
    control.arrange(chrome, "minimize")
    windows.wins.clear()  # closed in the meantime
    assert control.check(chrome, "minimize").status == V.INCONCLUSIVE
    assert windows.started == []


def test_without_a_note_of_the_attempt_nothing_is_confirmed(
    control: DesktopControl, windows: FakeWindows
) -> None:
    windows.run_app(CHROME, minimized=True)
    seen = control.check(control.catalog.resolve("chrome"), "minimize")
    assert seen.status == V.INCONCLUSIVE  # after a restart ZORO cannot know it was its doing


# --- the user's words --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "operation", "target"),
    [
        ("Open Chrome.", "open", "chrome"),
        ("Launch Notepad.", "open", "notepad"),
        ("Start Calculator.", "open", "calculator"),
        ("Open Microsoft Edge", "open", "microsoft edge"),
        ("Could you please open the Calculator app for me?", "open", "calculator"),
        ("Hey Zoro, open up Chrome now please", "open", "chrome"),
        ("Switch to Chrome.", "focus", "chrome"),
        ("focus on Notepad", "focus", "notepad"),
        ("Bring Chrome to the front", "focus", "chrome"),
        ("Minimize Notepad.", "minimize", "notepad"),
        ("minimise the notepad window", "minimize", "notepad"),
        ("Maximize Chrome.", "maximize", "chrome"),
        ("Restore Chrome.", "restore", "chrome"),
        ("Restore the previous window.", "restore", PREVIOUS),
    ],
)
def test_requests_are_understood(text: str, operation: str, target: str) -> None:
    request = parse(text)
    assert request is not None and (request.operation, request.target) == (operation, target)
    intent = classify(text)
    assert intent.intent == Intent.ACTION and not intent.needs_clarification


@pytest.mark.parametrize(
    "text",
    [
        "Chrome is my favourite browser.", "How do I open Chrome?", "Did you open Chrome?",
        "Don't open Chrome.", "Is Calculator running?", "I opened Chrome yesterday.",
        "Why is Chrome so slow?", "Chrome keeps crashing when I open Gmail",
        "Tell me about Notepad",
        "I need to focus on my work", "Please restore my faith in software",
        "We should switch to a better plan",
    ],
)  # fmt: skip
def test_ordinary_talk_is_not_an_operation(text: str) -> None:
    intent = classify(text)
    assert not (intent.wants_action and not intent.needs_clarification)


def test_names_are_found_in_a_sentence() -> None:
    assert mentioned("Is the Calculator running?") == {"calculator"}
    assert mentioned("is chrome or edge open") == {"chrome", "edge"}
    assert mentioned("In a word, excellent knowledge") == {"word"}  # only ever narrows
    assert mentioned("Good morning") == set()


# --- through the action engine -------------------------------------------------------------------


@pytest.fixture
def env(config: AppConfig, keyring: MemoryKeyring, control: DesktopControl) -> Env:
    env = Env(config, keyring)
    env.svc.desktop = control
    return env


_turns = itertools.count()


async def propose(env: Env, text: str, tool: str, **args: Any) -> Outcome:
    request = ActionRequest(f"r{next(_turns)}", None, text, classify(text))
    planned = await env.svc.actions.plan(request)
    ctx = ToolContext(env.svc, None)
    return await env.svc.actions.submit(request, "c1", tool, args, ctx, planned)


def test_an_operation_goes_through_the_whole_life_cycle(env: Env, windows: FakeWindows) -> None:
    done = run(lambda: propose(env, "Open Chrome.", "open_app", app="chrome"))
    action, store = done.action, env.svc.actions.store
    assert done.ok and action.state == S.COMPLETED and action.verification == V.VERIFIED
    assert (
        action.parameters == {"app": "Google Chrome"} and action.description == "Open Google Chrome"
    )
    assert action.permission == Permission.REVERSIBLE
    states = [
        e.to_state for e in store.events(action.id) if e.to_state and e.from_state != e.to_state
    ]
    assert states == [
        "created", "planning", "ready", "running", "verifying", "completed",
    ]  # fmt: skip
    assert receipt(action) == (
        "Done: Open Google Chrome. Google Chrome started and its window is open. "
        "I checked that it worked."
    )
    kept = store.get(action.id).model_dump_json() + "".join(
        e.detail for e in store.events(action.id)
    )
    assert "chrome.exe" not in kept and "Program Files" not in kept


@pytest.mark.parametrize(
    ("text", "tool", "app", "code"),
    [
        ("Open Chrome.", "open_app", "Microsoft Edge", "not_requested"),  # another application
        ("Open Chrome.", "minimize_app", "Chrome", "not_requested"),  # another operation
        ("What is Chrome?", "open_app", "Chrome", "not_requested"),
        ("Chrome is nice.", "open_app", "Chrome", "not_requested"),
        ("Is Chrome running?", "focus_app", "Chrome", "not_requested"),
        ("Remember that I use Chrome", "open_app", "Chrome", "not_requested"),
        ("Delete the file a.txt", "open_app", "Chrome", "not_requested"),
        ("Open Chrome.", "open_app", r"C:\Windows\System32\cmd.exe", "invalid_parameters"),
        ("Open Chrome.", "open_app", "chrome --incognito https://x", "invalid_parameters"),
        ("Open Chrome.", "open_app", "chrome & calc", "invalid_parameters"),
        ("Open Chrome.", "open_app", "x" * 61, "invalid_parameters"),
        ("Open Chrome.", "run_shell", "calc", "unknown_tool"),
        ("Open the browser", "open_app", "Chrome", "app_ambiguous"),
        ("Open VLC", "open_app", "VLC", "app_not_installed"),
        ("Open Solitaire", "open_app", "Chrome", "app_unknown"),
        ("Open PowerShell", "open_app", "Windows Terminal", "app_unknown"),
        ("Restore the previous window", "restore_app", "Chrome", "app_ambiguous"),
    ],
)
def test_a_proposal_that_was_not_asked_for_or_is_not_allowed_never_runs(
    env: Env, windows: FakeWindows, text: str, tool: str, app: str, code: str
) -> None:
    done = run(lambda: propose(env, text, tool, app=app))
    assert done.refused and done.action.state == S.FAILED and done.action.error_code == code
    assert windows.started == [] and windows.calls == []


def test_extra_arguments_are_refused(env: Env, windows: FakeWindows) -> None:
    done = run(lambda: propose(env, "Open Chrome.", "open_app", app="Chrome", args="--incognito"))
    assert done.action.error_code == "invalid_parameters" and windows.started == []
    with pytest.raises(ValueError):
        AppArgs(app="/c calc")


def test_the_policy_and_the_engine_cannot_be_skipped(env: Env, windows: FakeWindows) -> None:
    tools = env.svc.tools
    ctx = ToolContext(env.svc, None, "Open Chrome.")
    result = run(lambda: tools.execute("open_app", {"app": "Google Chrome"}, ctx))
    assert result.outcome == "rejected" and windows.started == []
    for name in DESKTOP_OPERATIONS:
        tool = tools.get(name)
        assert tool is not None and tool.permission == Permission.REVERSIBLE and tool.verify
    env.svc.actions.policy = type(env.svc.actions.policy)()  # nothing reversible is allowed
    done = run(lambda: propose(env, "Open Chrome.", "open_app", app="Chrome"))
    assert done.action.error_code == "not_allowed" and windows.started == []


def test_each_failure_is_recorded_as_what_it_is(env: Env, windows: FakeWindows) -> None:
    def end(text: str, tool: str) -> tuple[str, str]:
        action = run(lambda: propose(env, text, tool, app="Chrome")).action
        return action.state.value, receipt(action)

    state, said = end("Switch to Chrome", "focus_app")
    assert state == "failed" and "Google Chrome isn't running." in said

    windows.start_error = "Windows could not start it (error 5)."
    state, said = end("Open Chrome", "open_app")
    assert state == "failed" and "did not start" in said and not said.startswith("Done")

    windows.start_error, windows.starts_process = None, False
    state, said = end("Open Chrome", "open_app")
    assert state == "unknown" and "can't confirm" in said and "no sign of Google Chrome" in said

    windows.starts_process, windows.opens_window = True, False
    state, said = end("Open Chrome", "open_app")
    assert state == "partially_completed" and "no window has appeared" in said

    windows.run_app(CHROME)
    windows.gives_focus = False
    state, said = end("Switch to Chrome", "focus_app")
    assert state == "failed" and said.startswith("Not done") and "did not bring it" in said


def test_the_previous_window_is_the_one_zoro_arranged_last(env: Env, windows: FakeWindows) -> None:
    windows.run_app(CHROME)
    run(lambda: propose(env, "Minimize Chrome", "minimize_app", app="Chrome"))
    done = run(lambda: propose(env, "Restore the previous window", "restore_app", app="window"))
    assert done.ok and done.action.description == "Restore Google Chrome"


def test_asking_again_soon_is_a_new_wish(env: Env, windows: FakeWindows) -> None:
    windows.run_app(CHROME)
    for text, tool in [("Minimize Chrome", "minimize_app"), ("Restore Chrome", "restore_app")] * 2:
        assert run(lambda t=text, n=tool: propose(env, t, n, app="Chrome")).ok


# --- whole turns -------------------------------------------------------------------------------


def call(tool: str, app: str | None = None) -> list[Any]:
    return [
        ToolCall(id="c1", name=tool, arguments={"app": app} if app else {}),
        Finished("tool_use"),
    ]


def say(env: Env, text: str, *scripts: Any) -> tuple[str, list[dict[str, Any]]]:
    model = env.fakes["ollama"]
    model.requests.clear()
    model.scripts = list(scripts)

    async def go() -> list[dict[str, Any]]:
        queue, orchestrator = env.svc.bus.subscribe(), Orchestrator(env.svc)
        await orchestrator.start(f"turn{next(_turns)}", text, None)
        await orchestrator.aclose()
        env.svc.bus.unsubscribe(queue)
        return [queue.get_nowait() for _ in range(queue.qsize())]

    events = asyncio.run(go())
    return "".join(e["data"]["text"] for e in events if e["type"] == "chat.delta"), events


@pytest.mark.parametrize(
    ("text", "tool"),
    [
        ("Open Chrome.", "open_app"),
        ("Switch to Chrome.", "focus_app"),
        ("Minimize Chrome.", "minimize_app"),
        ("Maximize Chrome.", "maximize_app"),
        ("Restore Chrome.", "restore_app"),
    ],
)
def test_the_model_is_offered_exactly_the_operation_asked_for(
    env: Env, windows: FakeWindows, text: str, tool: str
) -> None:
    windows.run_app(CHROME, maximized=tool == "restore_app")
    shown, events = say(env, text, call(tool, "Chrome"), reply("I did something else entirely."))
    offered = {t.name for t in env.fakes["ollama"].requests[0].tools}
    assert offered & DESKTOP_OPERATIONS == {tool}
    assert shown.startswith("Done: ") and "something else" not in shown
    states = [e["data"]["state"] for e in events if e["type"] == "action.updated"]
    assert states[0] == "planning" and states[-1] == "completed"


def test_a_question_is_answered_from_a_look_not_from_a_model(
    env: Env, windows: FakeWindows
) -> None:
    shown, events = say(env, "Is Calculator running?", reply("Calculator is running."))
    assert shown == "Calculator is installed but not running."
    assert env.fakes["ollama"].requests == []
    assert not [e for e in events if e["type"] == "action.updated"]
    looked = env.svc.actions.store.recent()[0]
    assert (looked.tool, looked.state, looked.permission) == (
        "is_app_running", S.COMPLETED, Permission.READ_ONLY,
    )  # fmt: skip
    assert windows.started == []


def test_a_model_that_looks_is_not_left_to_word_what_it_saw(
    env: Env, windows: FakeWindows
) -> None:
    windows.run_app(CHROME)
    shown, _ = say(
        env, "Tell me about my Chrome", call("is_app_running", "Chrome"), reply("Chrome is closed.")
    )
    assert shown.startswith("Google Chrome is running with 1 open window.")
    assert len(env.fakes["ollama"].requests) == 1


def test_looking_tools_stay_out_of_unrelated_conversation(env: Env) -> None:
    say(env, "What is the capital of France?", reply("Paris."))
    names = {t.name for t in env.fakes["ollama"].requests[0].tools}
    assert "get_datetime" in names and not any("app" in n for n in names)


def test_a_failed_model_cannot_claim_an_operation(env: Env, windows: FakeWindows) -> None:
    shown, _ = say(
        env, "Open Chrome.", reply("Done: Open Google Chrome. I checked that it worked.")
    )
    assert shown.startswith("I haven't done that") and windows.started == []


def test_an_ambiguous_target_gets_a_question(env: Env, windows: FakeWindows) -> None:
    shown, events = say(env, "Open the browser", call("open_app", "browser"), reply("Opened!"))
    assert "Which one do you mean: Google Chrome or Microsoft Edge?" in shown
    last = [e["data"] for e in events if e["type"] == "action.updated"][-1]
    assert (last["state"], last["error_code"]) == ("failed", "app_ambiguous")
    assert windows.started == [] and len(env.fakes["ollama"].requests) == 1


def test_a_model_that_names_the_wrong_application_gets_another_try(
    env: Env, windows: FakeWindows
) -> None:
    shown, _ = say(env, "Open Chrome", call("open_app", "Edge"), call("open_app", "Chrome"))
    assert windows.started == [CHROME] and shown.startswith("Done: Open Google Chrome")


@pytest.mark.parametrize(
    "text",
    [
        "Close Chrome",
        "Delete report.pdf",
        "Type hello in Notepad",
        "Run the command dir",
        "Shut down the PC",
    ],
)
def test_other_operations_are_still_refused_without_a_model(
    env: Env, windows: FakeWindows, text: str
) -> None:
    shown, _ = say(env, text, call("open_app", "Chrome"), reply("Done!"))
    assert "Done" not in shown and windows.started == [] and windows.calls == []


def test_a_computer_without_desktop_control_says_so(
    config: AppConfig, keyring: MemoryKeyring
) -> None:
    env = Env(config, keyring)
    assert env.svc.desktop is None  # the test suite never touches the real one
    shown, _ = say(env, "Open Chrome", call("open_app", "Chrome"))
    assert "isn't available on this computer" in shown
