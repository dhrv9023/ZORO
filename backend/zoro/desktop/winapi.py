"""The only module that talks to Windows about applications and windows.

Everything is a direct API call through ctypes. There is no shell, no command line, no synthetic
keyboard or mouse input, and nothing here can close a window or end a process. Window titles are
never read: they can hold document names and web page titles.
"""

from __future__ import annotations

import ctypes
import logging
import os
import struct
import subprocess
import sys
from collections.abc import Iterator
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import psutil

log = logging.getLogger(__name__)

APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
MAX_SHORTCUTS = 2000
MAX_SHORTCUT_BYTES = 64 * 1024

ShowCommand = Literal["minimize", "maximize", "restore"]
_SHOW = {"maximize": 3, "minimize": 6, "restore": 9}


class DesktopError(Exception):
    """A Windows call failed. The message is safe to show."""


@dataclass(frozen=True)
class Process:
    pid: int
    name: str
    path: str  # full image path, as Windows reports it
    family: str | None  # package family, for Store-style applications


@dataclass(frozen=True)
class Window:
    handle: int
    pid: int
    cls: str
    app_id: str | None  # AppUserModelID, read only for frames hosted on an app's behalf
    minimized: bool
    maximized: bool


class DesktopApi(Protocol):
    """What the catalog and the controller need from Windows. Tests provide a fake."""

    def registered_paths(self, exe: str) -> list[tuple[str, bool]]: ...
    def shortcut_targets(self, names: tuple[str, ...]) -> list[str]: ...
    def package_installed(self, family: str) -> bool: ...
    def is_local_file(self, path: str) -> bool: ...
    def processes(self, names: frozenset[str]) -> list[Process]: ...
    def windows(self) -> list[Window]: ...
    def foreground(self) -> int: ...
    def show(self, handle: int, command: ShowCommand) -> None: ...
    def focus(self, handle: int) -> None: ...
    def start(self, path: str) -> int: ...
    def activate(self, app_user_model_id: str) -> int: ...


def shortcut_target(data: bytes) -> str | None:
    """The local path a .lnk file points to ([MS-SHLLINK]), or None if it has none or is malformed.

    Its arguments, working directory and icon are ignored.
    """
    try:
        size, flags = struct.unpack_from("<I", data, 0)[0], struct.unpack_from("<I", data, 20)[0]
        if size != 0x4C or not flags & 0x2:  # HasLinkInfo
            return None
        at = size
        if flags & 0x1:  # HasLinkTargetIDList
            at += 2 + struct.unpack_from("<H", data, at)[0]
        info_size, header, info_flags = struct.unpack_from("<III", data, at)
        if not info_flags & 0x1 or at + info_size > len(data):  # VolumeIDAndLocalBasePath
            return None
        info = data[at : at + info_size]
        if header >= 0x24:
            start = struct.unpack_from("<I", info, 28)[0]
            end = start
            while info[end : end + 2] != b"\0\0":
                if end + 2 > len(info):
                    return None
                end += 2
            return info[start:end].decode("utf-16-le") or None
        start = struct.unpack_from("<I", info, 16)[0]
        return info[start : info.index(b"\0", start)].decode("mbcs") or None
    except (struct.error, ValueError, IndexError, LookupError):
        return None


class _Guid(ctypes.Structure):
    _fields_ = [
        ("a", ctypes.c_uint32),
        ("b", ctypes.c_uint16),
        ("c", ctypes.c_uint16),
        ("d", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def of(cls, text: str) -> _Guid:
        import uuid

        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _PropertyKey(ctypes.Structure):
    _fields_ = [("fmtid", _Guid), ("pid", ctypes.c_uint32)]


class _PropVariant(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("r1", ctypes.c_ushort),
        ("r2", ctypes.c_ushort),
        ("r3", ctypes.c_ushort),
        ("text", ctypes.c_wchar_p),
        ("more", ctypes.c_void_p),
    ]


def _method(obj: ctypes.c_void_p, index: int, result: Any, *args: Any) -> Any:
    """A COM method by its position in the object's table."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *args)(table[index])


class Win32:
    """The real thing. Creating it makes no Windows calls beyond loading system libraries."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise DesktopError("Controlling applications needs Windows.")
        self._user = user = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel = kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._dwm = ctypes.WinDLL("dwmapi")
        self._shell = ctypes.WinDLL("shell32")
        self._ole = ctypes.WinDLL("ole32")
        self._started: list[subprocess.Popen[bytes]] = []
        self._enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.EnumWindows.argtypes = [self._enum_proc, wintypes.LPARAM]
        for name in (
            "IsWindow", "IsWindowVisible", "IsIconic", "IsZoomed", "IsHungAppWindow",
            "SetForegroundWindow", "BringWindowToTop", "GetWindowTextLengthW",
        ):  # fmt: skip
            getattr(user, name).argtypes = [wintypes.HWND]
        user.GetForegroundWindow.restype = wintypes.HWND
        user.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        user.GetWindow.restype = wintypes.HWND
        user.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
        user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetWindowThreadProcessId.restype = wintypes.DWORD
        user.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
        kernel.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]  # fmt: skip
        kernel.GetPackageFamilyName.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(ctypes.c_uint32), wintypes.LPWSTR,
        ]  # fmt: skip
        self._dwm.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ]  # fmt: skip

    # --- discovery ---------------------------------------------------------------------------

    def registered_paths(self, exe: str) -> list[tuple[str, bool]]:
        """(path, registered for the whole machine) from the App Paths keys."""
        import winreg

        found: list[tuple[str, bool]] = []
        for root, machine in ((winreg.HKEY_LOCAL_MACHINE, True), (winreg.HKEY_CURRENT_USER, False)):
            try:
                with winreg.OpenKey(root, rf"{APP_PATHS}\{exe}") as key:
                    value, kind = winreg.QueryValueEx(key, "")
            except OSError:
                continue
            if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and isinstance(value, str):
                found.append((os.path.expandvars(value).strip().strip('"'), machine))
        return found

    def shortcut_targets(self, names: tuple[str, ...]) -> list[str]:
        """Targets of Start Menu shortcuts with exactly one of these names."""
        wanted = {f"{n.lower()}.lnk" for n in names}
        targets: list[str] = []
        seen = 0
        for base in (os.environ.get("PROGRAMDATA"), os.environ.get("APPDATA")):
            if not base:
                continue
            menu = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            for folder, _, files in os.walk(menu):
                for file in files:
                    seen += 1
                    if seen > MAX_SHORTCUTS:
                        return targets
                    if file.lower() not in wanted:
                        continue
                    try:
                        with open(os.path.join(folder, file), "rb") as handle:
                            target = shortcut_target(handle.read(MAX_SHORTCUT_BYTES))
                    except OSError:
                        continue
                    if target:
                        targets.append(target)
        return targets

    def package_installed(self, family: str) -> bool:
        """Is this package registered for the current user?"""
        count, length = ctypes.c_uint32(0), ctypes.c_uint32(0)
        self._kernel.GetPackagesByPackageFamily(
            ctypes.c_wchar_p(family), ctypes.byref(count), None, ctypes.byref(length), None
        )
        return count.value > 0

    def is_local_file(self, path: str) -> bool:
        drive = os.path.splitdrive(path)[0]
        if len(drive) != 2 or drive[1] != ":":
            return False
        return self._kernel.GetDriveTypeW(drive + "\\") == 3 and os.path.isfile(path)  # fixed disk

    # --- running applications ----------------------------------------------------------------

    def processes(self, names: frozenset[str]) -> list[Process]:
        """Processes whose image has one of these names, with the identity Windows vouches for."""
        found: list[Process] = []
        for proc in psutil.process_iter(["name"]):
            name = proc.info.get("name") or ""
            if name.lower() in names:
                identity = self._identity(proc.pid)
                if identity is not None:
                    found.append(Process(proc.pid, name, *identity))
        return found

    def _identity(self, pid: int) -> tuple[str, str | None] | None:
        handle = self._kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            buffer, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if not self._kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return None
            path = buffer.value
            family, length = ctypes.create_unicode_buffer(256), ctypes.c_uint32(256)
            packaged = self._kernel.GetPackageFamilyName(handle, ctypes.byref(length), family) == 0
            return path, family.value if packaged else None
        finally:
            self._kernel.CloseHandle(handle)

    def windows(self) -> list[Window]:
        """Top-level application windows, front to back. Hidden and helper windows are left out."""
        handles: list[int] = []

        def collect(handle: int, _: int) -> bool:
            handles.append(handle)
            return True

        self._user.EnumWindows(self._enum_proc(collect), 0)
        return [w for w in map(self._window, handles) if w is not None]

    def _window(self, handle: int) -> Window | None:
        user = self._user
        if not user.IsWindowVisible(handle) or user.GetWindow(handle, 4):  # GW_OWNER
            return None
        if user.GetWindowLongW(handle, -20) & 0x80:  # WS_EX_TOOLWINDOW
            return None
        if user.GetWindowTextLengthW(handle) == 0:
            return None
        cloaked = wintypes.DWORD(0)
        self._dwm.DwmGetWindowAttribute(handle, 14, ctypes.byref(cloaked), 4)
        if cloaked.value:  # suspended, or on another virtual desktop
            return None
        name = ctypes.create_unicode_buffer(256)
        user.GetClassNameW(handle, name, 256)
        pid = wintypes.DWORD(0)
        user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        hosted = name.value == "ApplicationFrameWindow"
        return Window(
            handle=handle,
            pid=pid.value,
            cls=name.value,
            app_id=self._window_app_id(handle) if hosted else None,
            minimized=bool(user.IsIconic(handle)),
            maximized=bool(user.IsZoomed(handle)),
        )

    def _window_app_id(self, handle: int) -> str | None:
        with self._com():
            store = ctypes.c_void_p()
            iid = _Guid.of("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99")  # IPropertyStore
            result = self._shell.SHGetPropertyStoreForWindow(
                wintypes.HWND(handle), ctypes.byref(iid), ctypes.byref(store)
            )
            if result != 0 or not store:
                return None
            try:
                key = _PropertyKey(_Guid.of("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3"), 5)
                value = _PropVariant()
                read = _method(
                    store, 5, ctypes.c_long,
                    ctypes.POINTER(_PropertyKey), ctypes.POINTER(_PropVariant),
                )  # fmt: skip
                if read(store, ctypes.byref(key), ctypes.byref(value)) != 0:
                    return None
                text = value.text if value.vt == 31 else None  # VT_LPWSTR
                self._ole.PropVariantClear(ctypes.byref(value))
                return text
            finally:
                _method(store, 2, ctypes.c_ulong)(store)

    def foreground(self) -> int:
        return int(self._user.GetForegroundWindow() or 0)

    # --- acting ------------------------------------------------------------------------------

    def show(self, handle: int, command: ShowCommand) -> None:
        # The asynchronous form never waits for a window that has stopped responding.
        self._user.ShowWindowAsync(handle, _SHOW[command])

    def focus(self, handle: int) -> None:
        """Ask for the foreground. Windows may refuse, so callers must look at the result."""
        user = self._user
        if user.SetForegroundWindow(handle) and user.GetForegroundWindow() == handle:
            return
        # Windows lets a thread that shares the foreground window's input state hand it on.
        front = user.GetForegroundWindow()
        if not front or user.IsHungAppWindow(front) or user.IsHungAppWindow(handle):
            return
        mine = self._kernel.GetCurrentThreadId()
        theirs = user.GetWindowThreadProcessId(front, None)
        if not theirs or theirs == mine or not user.AttachThreadInput(mine, theirs, True):
            return
        try:
            user.BringWindowToTop(handle)
            user.SetForegroundWindow(handle)
        finally:
            user.AttachThreadInput(mine, theirs, False)

    def start(self, path: str) -> int:
        """Start one executable, with no arguments, outside any shell."""
        self._started = [p for p in self._started if p.poll() is None]
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            process = subprocess.Popen(
                [path],
                executable=path,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                cwd=os.path.expanduser("~"),
                env=clean_environment(),
                creationflags=flags,
            )
        except OSError as exc:
            raise DesktopError(f"Windows could not start it (error {exc.winerror}).") from None
        self._started.append(process)
        return process.pid

    def activate(self, app_user_model_id: str) -> int:
        """Start a packaged application by its registered identity, with no arguments."""
        with self._com():
            manager, pid = ctypes.c_void_p(), wintypes.DWORD(0)
            clsid = _Guid.of("45ba127d-10a8-46ea-8ab7-56ea9078943c")
            iid = _Guid.of("2e941141-7f97-4756-ba1d-9decde894a3d")
            result = self._ole.CoCreateInstance(
                ctypes.byref(clsid), None, 0x4, ctypes.byref(iid), ctypes.byref(manager)
            )
            if result != 0 or not manager:
                raise DesktopError("Windows' application launcher is not available.")
            try:
                launch = _method(
                    manager, 3, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_wchar_p,
                    ctypes.c_int, ctypes.POINTER(wintypes.DWORD),
                )  # fmt: skip
                result = launch(manager, app_user_model_id, None, 0, ctypes.byref(pid))
            finally:
                _method(manager, 2, ctypes.c_ulong)(manager)
            if result != 0:
                code = result & 0xFFFFFFFF
                raise DesktopError(f"Windows could not start it (error 0x{code:08X}).")
            return pid.value

    def _com(self) -> _Com:
        return _Com(self._ole)


class _Com:
    """COM for the length of a block, on whatever worker thread is running it."""

    def __init__(self, ole: Any) -> None:
        self._ole = ole
        self._ready = False

    def __enter__(self) -> None:
        self._ready = self._ole.CoInitializeEx(None, 0) in (0, 1)

    def __exit__(self, *_: object) -> None:
        if self._ready:
            self._ole.CoUninitialize()


def clean_environment() -> dict[str, str]:
    """The environment for a started application, without ZORO's own settings or any API key."""
    return dict(_public(os.environ.items()))


def _public(items: Any) -> Iterator[tuple[str, str]]:
    for name, value in items:
        upper = name.upper()
        private = upper.startswith(("ZORO_", "WEBVIEW2_")) or upper.endswith(
            ("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD")
        )
        if not private:
            yield name, value
