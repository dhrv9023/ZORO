from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from zoro.app import create_app
from zoro.config import AppConfig

TOKEN = "test-token-0123456789abcdef"
ORIGIN = "http://tauri.localhost"

KEY_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "ZORO_ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
    "ZORO_GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "ZORO_OPENROUTER_API_KEY",
    "ZORO_CUSTOM_API_KEY",
)


class MemoryKeyring:
    """In-memory stand-in for Windows Credential Manager."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.store:
            raise KeyError(username)
        del self.store[(service, username)]


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # A developer's real keys in the environment must never leak into tests.
    for name in KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_real_desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    # A test must never open a real application or move the user's windows.
    monkeypatch.setattr("zoro.services._desktop", lambda: None)


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path / "zoro",
        metrics_interval_s=0.05,
        ollama_url="http://127.0.0.1:9",  # nothing listens on the discard port
    )


@pytest.fixture
def keyring() -> MemoryKeyring:
    return MemoryKeyring()


@pytest.fixture
def client(config: AppConfig, keyring: MemoryKeyring) -> Iterator[TestClient]:
    app = create_app(config, TOKEN, keyring_backend=keyring)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}
