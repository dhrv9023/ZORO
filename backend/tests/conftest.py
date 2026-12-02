from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from zoro.app import create_app
from zoro.config import AppConfig

TOKEN = "test-token-0123456789abcdef"
ORIGIN = "http://tauri.localhost"


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path / "zoro",
        metrics_interval_s=0.05,
        ollama_url="http://127.0.0.1:9",  # nothing listens on the discard port
    )


@pytest.fixture
def client(config: AppConfig) -> Iterator[TestClient]:
    app = create_app(config, TOKEN)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}
