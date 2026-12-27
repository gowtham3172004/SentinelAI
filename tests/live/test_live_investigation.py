"""Live: the investigation path against a real provider. Opt-in only.

Run with:  SENTINELAI_LIVE_TESTS=1 uv run pytest -m live tests/live/test_live_investigation.py
Provider and model: ``SENTINELAI_LIVE_INVESTIGATION_PROVIDER`` / ``_MODEL`` (default gemini).

What these prove, with a real model:
- **Leaks.** Secrets in logs never reach the provider, nor do they appear in the report or in
  logs. The provider's own key never appears either.
- **Model failures.** A nonexistent model, a timeout and truncated output end in safe outcomes:
  a deterministic report, or a retryable interruption. Never a crash, a hang or an invented
  report.

They do not measure quality; the benchmark does (benchmarks/README.md).
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

import pytest

from sentinelai.apps.benchmark import Scenario, build_repo, facts_from_logs
from sentinelai.apps.wiring import Context
from sentinelai.config.settings import Settings
from sentinelai.domain.llm import CompletionRequest, CompletionResult, ModelCapabilities
from sentinelai.services.codeintel import CodeIntel
from sentinelai.services.graph import InvestigationInterrupted, investigate
from sentinelai.services.investigation import ModelChoice

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("SENTINELAI_LIVE_TESTS") != "1",
                       reason="live provider tests are opt-in: set SENTINELAI_LIVE_TESTS=1"),
]  # fmt: skip
PROVIDER = os.environ.get("SENTINELAI_LIVE_INVESTIGATION_PROVIDER", "gemini")
MODEL = os.environ.get("SENTINELAI_LIVE_INVESTIGATION_MODEL", "gemini-3.6-flash")

# Fake secrets, assembled at runtime so the repository holds no secret-shaped literal (the
# secret scanner stays meaningful: anything it finds in the tree is a real problem).
SECRETS = ("Hunter2-" + "Super-Secret", "abcdef" + "0123456789" + "xyzABCDEF",
           "jane.doe" + "@example.com", "4111 1111 " + "1111 1111")  # fmt: skip
LOG = f"""2026-12-15 10:00:01 INFO POST /login 200
2026-12-15 10:00:05 ERROR POST /login 500 user=jane.doe@example.com password={SECRETS[0]}
Traceback (most recent call last):
  File "/work/app/auth.py", line 5, in login
    return check(user["token"].strip(), "Authorization: Bearer {SECRETS[1]}")
AttributeError: 'NoneType' object has no attribute 'strip' (card 4111 1111 1111 1111)
2026-12-15 10:00:06 ERROR POST /login 500 user=jane.doe@example.com password={SECRETS[0]}
Traceback (most recent call last):
  File "/work/app/auth.py", line 5, in login
    return check(user["token"].strip(), "Authorization: Bearer {SECRETS[1]}")
AttributeError: 'NoneType' object has no attribute 'strip' (card 4111 1111 1111 1111)
"""
SCENARIO = Scenario.model_validate({
    "id": "LV-01", "title": "live", "language": "python", "category": "code",
    "truth_class": "code_defect", "acceptable_classes": ["code_defect"], "root_cause": "x",
    "service": "auth", "source_roots": ["app/"], "latent": True,
    "files": {"app/__init__.py": "", "app/auth.py": (
        "def check(token, header):\n    return bool(token)\n\n\n"
        "def login(user):\n    return check(user[\"token\"].strip(), \"\")\n")},
    "trigger": "true",
    "sandbox": {"image": "python:3.12-slim", "setup": "true", "test_command": "true"},
})  # fmt: skip


class Capturing:
    """Wraps the real provider and keeps every request it sends."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.sent: list[str] = []

    @property
    def name(self) -> str:
        return str(self.inner.name)

    async def list_models(self) -> list[str]:
        return list(await self.inner.list_models())

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        self.sent.append("\n".join(m.content for m in request.messages))
        result: CompletionResult = await self.inner.complete(request)
        return result


def _context() -> tuple[Context, Any]:
    ctx = Context(Settings())
    spec = ctx.registry.provider(PROVIDER)
    if spec.api_key_env and ctx.secrets.get(spec.api_key_env) is None:
        pytest.skip(f"{spec.api_key_env} not configured")
    key = ctx.secrets.get(spec.api_key_env) if spec.api_key_env else None
    return ctx, key


def _caps(ctx: Context, model: str) -> ModelCapabilities:
    spec = next((m for m in ctx.registry.models_for(PROVIDER) if m.model == model), None)
    return spec.capabilities if spec else ModelCapabilities()


async def resilient(facts: Any, codeintel: CodeIntel, model: ModelChoice) -> Any:
    """Like the worker: on a transient provider error, wait and resume from the transcript."""
    partial = None
    for _ in range(6):
        try:
            return await investigate(facts, codeintel=codeintel, model=model, replay=partial)
        except InvestigationInterrupted as stopped:
            if type(stopped.cause).__name__ not in ("ProviderUnavailableError", "RateLimitedError"):
                raise
            partial = stopped.transcript
            await asyncio.sleep(20)
    pytest.skip(f"{PROVIDER} stayed unavailable (transient errors); not a Sentinel failure")


@pytest.fixture
def facts_and_code(tmp_path: Path) -> tuple[Any, CodeIntel]:
    repo = build_repo(SCENARIO, tmp_path)
    return facts_from_logs(SCENARIO, LOG, repo), CodeIntel(repo.mirror)


async def test_real_model_never_receives_or_reports_secrets(
    facts_and_code: tuple[Any, CodeIntel], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ctx, key = _context()
    facts, codeintel = facts_and_code
    provider = Capturing(ctx.provider(PROVIDER))
    try:
        model = ModelChoice(provider, MODEL, _caps(ctx, MODEL))
        outcome = await resilient(facts, codeintel, model)
    finally:
        await provider.inner.aclose()
    assert provider.sent, "the model was never called"
    sent = "\n".join(provider.sent)
    for secret in SECRETS:
        assert secret not in sent, f"{secret!r} reached the provider"
    assert "[REDACTED" in sent
    report = str(outcome.report.to_json())
    assert all(secret not in report for secret in SECRETS)
    if key is not None:
        raw = key.get_secret_value()
        assert raw not in report
        assert raw not in caplog.text
    # The citation contract held on a real model's output (or the report fell back safely).
    assert outcome.report.mode in ("llm", "deterministic")
    if outcome.report.mode == "llm":
        cited = {c.evidence_id for h in outcome.report.hypotheses for c in h.citations}
        assert cited <= outcome.bundle.ids


async def test_nonexistent_model_falls_back_to_a_deterministic_report(
    facts_and_code: tuple[Any, CodeIntel],
) -> None:
    ctx, _ = _context()
    facts, codeintel = facts_and_code
    provider = ctx.provider(PROVIDER)
    try:
        missing = ModelChoice(provider, "no-such-model-sentinel-test")
        outcome = await investigate(facts, codeintel=codeintel, model=missing)
    finally:
        await provider.aclose()
    assert outcome.report.mode == "deterministic"
    assert any("model unavailable" in w for w in outcome.report.warnings)


async def test_timeout_is_a_retryable_interruption_not_a_crash(
    facts_and_code: tuple[Any, CodeIntel],
) -> None:
    ctx, _ = _context()
    facts, codeintel = facts_and_code
    impatient = Context(Settings(http_timeout_s=0.001))
    provider = impatient.provider(PROVIDER)
    try:
        with pytest.raises(InvestigationInterrupted) as stopped:
            await investigate(facts, codeintel=codeintel,
                              model=ModelChoice(provider, MODEL, _caps(ctx, MODEL)))  # fmt: skip
    finally:
        await provider.aclose()
    assert stopped.value.cause.__class__.__name__ == "ProviderUnavailableError"
    assert stopped.value.bundle is not None  # evidence was frozen before the call


async def test_truncated_output_falls_back_safely(facts_and_code: tuple[Any, CodeIntel]) -> None:
    ctx, _ = _context()
    facts, codeintel = facts_and_code
    provider = ctx.provider(PROVIDER)
    try:
        short = ModelChoice(provider, MODEL, _caps(ctx, MODEL), max_output_tokens=512)
        outcome = await resilient(facts, codeintel, short)
    finally:
        await provider.aclose()
    # 512 tokens cannot hold a full report: either the model was brief enough to pass every
    # check, or Sentinel fell back to the deterministic report. Never a half-parsed report.
    if outcome.report.mode == "deterministic":
        assert any("model" in w for w in outcome.report.warnings)
    else:
        assert outcome.report.hypotheses
