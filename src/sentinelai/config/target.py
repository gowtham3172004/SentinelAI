"""Per-project settings read from the target repository's ``sentinel.yaml`` (06 Appendix C.1).

Only what telemetry and detection need is read here; unknown keys are ignored, so the same
file serves later phases. Every project can describe itself without code changes:
- ``source_roots``: which stack frames are the project's own code (in-app vs library)
- ``telemetry.app_root``: path prefix in production stack traces (e.g. ``/app``, ``/srv/app``)
- ``endpoints``: criticality tier per route (severity)
- ``telemetry.fields``: extra field names for unusual log formats, tried before the defaults
- ``repository``: where the code lives (a git URL or local path) and the local mirror's name
"""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from sentinelai.domain.telemetry import FieldMapping, SourceDefaults


class Endpoint(BaseModel):
    model_config = ConfigDict(extra="ignore")

    method: str = "GET"
    path: str
    tier: int = Field(default=2, ge=0, le=3)


class TelemetrySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app_root: list[str] | str | None = None
    environment: str | None = None
    fields: dict[str, list[str]] = Field(default_factory=dict)
    info_sample_rate: float = Field(default=0.01, ge=0, le=1)


class RepositoryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = None  # https/ssh URL or a local path; cloned as a bare mirror
    name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


PYTHON_SETUP = (
    "set -e; pip install -q --no-cache-dir pytest; "
    "if [ -f requirements.txt ]; then pip install -q --no-cache-dir -r requirements.txt; fi; "
    "if [ -f pyproject.toml ] || [ -f setup.py ]; then "
    "pip install -q --no-cache-dir -e . || true; fi"
)
SANDBOX_DEFAULTS: dict[str, dict[str, str]] = {
    "python": {"image": "python:3.12-slim", "setup": PYTHON_SETUP,
               "test_command": "python -m pytest -x -q -p no:cacheprovider {test}"},
    "javascript": {"image": "node:22-slim", "setup": "npm ci --no-audit --no-fund || npm install",
                   "test_command": "npx --no-install jest {test}"},
}  # fmt: skip


class SandboxConfig(BaseModel):
    """``sandbox:``: reproduce failures and verify suggested fixes in an isolated container."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    image: str | None = None  # default by language (python:3.12-slim, node:22-slim)
    setup: str | None = None  # install dependencies (runs once per revision, with network)
    test_command: str | None = None  # runs one test; {test} is replaced by its path
    regression_command: str | None = None  # optional: your whole suite, run after a fix
    timeout_s: int = Field(default=300, ge=10, le=3600)

    def resolved(self, language: str) -> dict[str, str] | None:
        """Image, setup and test command, filled in from language defaults; None if unknown."""
        base = SANDBOX_DEFAULTS.get(language, {})
        values = {
            "image": self.image or base.get("image"),
            "setup": self.setup or base.get("setup"),
            "test_command": self.test_command or base.get("test_command"),
        }
        if not all(values.values()):
            return None
        return {k: str(v) for k, v in values.items()}


class ScopePolicy(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_files_changed: int = Field(default=3, ge=1, le=20)
    max_changed_lines: int = Field(default=60, ge=1, le=1000)


class TargetConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    service: str | None = None
    language: str = "python"
    repository: RepositoryConfig = Field(default_factory=RepositoryConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    tests_root: str = "tests/"
    scope_policy: ScopePolicy = Field(default_factory=ScopePolicy)
    sensitive_modules: list[str] = Field(default_factory=list)  # never edited by a suggested fix
    source_roots: list[str] = Field(default_factory=list)
    endpoints: list[Endpoint] = Field(default_factory=list)
    telemetry: TelemetrySettings = Field(default_factory=TelemetrySettings)

    def defaults(self, *, service: str | None = None) -> SourceDefaults:
        roots = self.telemetry.app_root
        app_roots = [roots] if isinstance(roots, str) else list(roots or [])
        return SourceDefaults(
            service=service or self.service,
            environment=self.telemetry.environment,
            source_roots=tuple(r.rstrip("/") for r in self.source_roots),
            app_roots=tuple(app_roots),
        )

    def field_mapping(self) -> FieldMapping:
        base = FieldMapping()
        known = {f.name for f in fields(FieldMapping)}
        unknown = set(self.telemetry.fields) - known
        if unknown:
            raise ValueError(f"unknown telemetry.fields keys: {', '.join(sorted(unknown))}")
        overrides = {name: tuple(keys) + getattr(base, name)
                     for name, keys in self.telemetry.fields.items()}  # fmt: skip
        return FieldMapping(**{**{f.name: getattr(base, f.name) for f in fields(FieldMapping)},
                               **overrides})  # fmt: skip

    def route_tiers(self) -> dict[str, int]:
        """Tier per route path; when methods share a path, the most critical tier wins."""
        tiers: dict[str, int] = {}
        for endpoint in self.endpoints:
            tiers[endpoint.path] = min(endpoint.tier, tiers.get(endpoint.path, 3))
        return tiers


def load_target_config(path: Path | None) -> TargetConfig:
    if path is None:
        return TargetConfig()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return TargetConfig.model_validate(raw)
