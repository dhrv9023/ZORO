from __future__ import annotations

import os
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

DEFAULT_ALLOWED_ORIGINS = [
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
    "http://localhost:1420",
    "http://127.0.0.1:1420",
]


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "ZORO"


class AppConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ZORO_",
        env_file=_BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)
    data_dir: Path = Field(default_factory=default_data_dir)
    log_level: str = "INFO"
    parent_pid: int | None = None
    metrics_interval_s: float = Field(default=2.0, gt=0)
    gpu_interval_s: float = Field(default=5.0, gt=0)
    ollama_url: str = "http://127.0.0.1:11434"
    allowed_origins: list[str] = Field(default_factory=lambda: list(DEFAULT_ALLOWED_ORIGINS))
    api_token: SecretStr | None = None
    # Environment / .env overrides for provider keys. Normally keys live in Windows
    # Credential Manager (see security/keystore.py); these exist for development and CI.
    anthropic_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "ZORO_ANTHROPIC_API_KEY"),
    )
    gemini_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY")
    )
    groq_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GROQ_API_KEY", "ZORO_GROQ_API_KEY")
    )
    openrouter_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENROUTER_API_KEY", "ZORO_OPENROUTER_API_KEY"),
    )
    custom_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("ZORO_CUSTOM_API_KEY")
    )

    @field_validator("host")
    @classmethod
    def loopback_only(cls, value: str) -> str:
        if value not in _LOOPBACK_HOSTS:
            raise ValueError("ZORO only binds to loopback (127.0.0.1, ::1 or localhost)")
        return value

    @field_validator("log_level")
    @classmethod
    def upper_level(cls, value: str) -> str:
        return value.upper()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "data" / "zoro.db"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def runtime_dir(self) -> Path:
        return self.data_dir / "runtime"

    @property
    def runtime_file(self) -> Path:
        return self.runtime_dir / "backend.json"

    def ensure_dirs(self) -> None:
        for path in (self.db_path.parent, self.logs_dir, self.runtime_dir):
            path.mkdir(parents=True, exist_ok=True)
