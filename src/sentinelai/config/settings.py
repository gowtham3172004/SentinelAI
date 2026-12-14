"""Process settings, validated at startup (fail fast). Secrets are never part of ``repr``."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import platformdirs
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_NAME = "sentinelai"


def default_data_dir() -> Path:
    """Per-user data directory (repository mirrors, caches)."""
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))


def default_config_dir() -> Path:
    """Per-user configuration directory.

    ``%APPDATA%`` on Windows, XDG on Linux, ``~/Library/Application Support`` on macOS.
    """
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False))


class Settings(BaseSettings):
    # Empty variables mean "not set" (compose passes optional settings as empty strings).
    model_config = SettingsConfigDict(
        env_prefix="SENTINELAI_", extra="ignore", env_ignore_empty=True
    )

    config_dir: Path = Field(default_factory=default_config_dir)
    data_dir: Path = Field(default_factory=default_data_dir)
    secrets_file: Path | None = None
    providers_file: Path | None = None
    database_url: SecretStr | None = None
    # Migrations and audit verification: an owner/administrator connection, never a service's.
    admin_database_url: SecretStr | None = None
    tenant: str = "default"
    ingest_token: SecretStr | None = None  # bearer token for the HTTP ingest endpoints
    release_webhook_secret: SecretStr | None = None  # HMAC secret for release events
    http_timeout_s: float = Field(default=60.0, gt=0, le=600)

    # Investigation model. Unset: reports are deterministic and no data leaves the deployment.
    llm_provider: str | None = None  # e.g. anthropic, openai, gemini, groq, ollama
    llm_model: str | None = None  # e.g. claude-sonnet-5-5
    llm_max_prompt_chars: int = Field(default=24_000, ge=2_000, le=400_000)
    llm_max_output_tokens: int = Field(default=4096, ge=512, le=64_000)

    # One outgoing webhook (Slack, Discord or generic JSON) for incidents and reports.
    webhook_url: SecretStr | None = None
    webhook_secret: SecretStr | None = None  # HMAC-signs generic webhooks
    webhook_format: Literal["auto", "slack", "discord", "generic"] = "auto"

    # Email (SMTP): full reports with evidence and suggested fixes.
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    smtp_to: str | None = None  # comma-separated recipients

    # Sandbox (reproduction and fix verification; enable in sentinel.yaml `sandbox.enabled`).
    sandbox_docker: str = "docker"  # the docker command, e.g. "wsl.exe -d Ubuntu -- docker"
    sandbox_docker_host: str | None = None  # e.g. ssh://user@sandbox-vm (recommended)
    sandbox_runtime: str | None = None  # e.g. runsc (gVisor)

    # Token for cloning a private https repository (sent as a header, never in a URL or argv).
    git_token: SecretStr | None = None

    @property
    def resolved_secrets_file(self) -> Path:
        return self.secrets_file or self.config_dir / "secrets.env"

    @property
    def resolved_providers_file(self) -> Path:
        return self.providers_file or self.config_dir / "providers.yaml"

    @property
    def mirrors_dir(self) -> Path:
        return self.data_dir / "mirrors"
