"""Uses the real Windows, with Calculator only. Run it on purpose, on a desktop you are sitting at:

    pytest -m live tests/test_desktop_windows.py

It is skipped if Calculator is already open, and ends only the Calculator process it started.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator

import psutil
import pytest

from zoro.desktop.catalog import App, AppCatalog
from zoro.desktop.control import DesktopControl
from zoro.desktop.winapi import Win32
from zoro.execution.registry import VerificationStatus as V

pytestmark = [pytest.mark.live, pytest.mark.skipif(sys.platform != "win32", reason="Windows only")]


@pytest.fixture
def desktop() -> Iterator[tuple[DesktopControl, App]]:
    api = Win32()
    control = DesktopControl(api, AppCatalog(api))
    app = control.catalog.resolve("Calculator")
    if control.status(app).running:
        pytest.skip("Calculator is already open")
    yield control, app
    for process in api.processes(frozenset({app.spec.exe})):
        if app.owns_process(process):
            psutil.Process(process.pid).terminate()


def test_calculator_from_start_to_restore(desktop: tuple[DesktopControl, App]) -> None:
    control, app = desktop
    seen = []
    control.open(app)
    seen.append(("open", control.check(app, "open")))
    assert len(control.status(app).windows) == 1
    for operation in ("minimize", "restore", "maximize", "restore", "minimize", "focus"):
        control.arrange(app, operation)
        seen.append((operation, control.check(app, operation)))
        time.sleep(0.3)
    control.open(app)
    seen.append(("open again", control.check(app, "open")))
    for operation, result in seen:
        print(f"{operation:11} {result.status.value:12} {result.detail}")
    assert len(control.status(app).windows) == 1  # no second instance
    assert all(r.status == V.VERIFIED for _, r in seen)
