"""The Sentinel worker: investigates new incidents and sends notifications.

Two loops share one process:
- **Investigations.** Claims ``investigate`` jobs that detection enqueues and writes the
  report. Retryable provider errors fail the job, so it is retried later.
- **Notifications.** Publishes outbox events (``incident.created``,
  ``investigation.completed``) to the configured webhook and by email, at least once.

Both are safe to run in several processes: jobs are claimed with leases (SKIP LOCKED) and
outbox batches are locked per row.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

import psycopg

from sentinelai.adapters.db import investigations as store
from sentinelai.adapters.db import queue
from sentinelai.adapters.db.session import connect, tenant_transaction
from sentinelai.adapters.db.telemetry_store import INVESTIGATION_QUEUE
from sentinelai.adapters.git.mirror import GitMirror, mirror_path
from sentinelai.adapters.notify.email import Email, incident_mail, report_mail
from sentinelai.adapters.notify.webhook import Webhook
from sentinelai.adapters.sandbox.docker import DockerSandbox
from sentinelai.apps.wiring import Context
from sentinelai.config.settings import Settings
from sentinelai.config.target import TargetConfig
from sentinelai.domain.codeintel import CodeIntelError
from sentinelai.domain.investigation import FinalReport, render_markdown
from sentinelai.domain.llm import ModelCapabilities
from sentinelai.domain.remediation import Scope
from sentinelai.services.codeintel import CodeIntel
from sentinelai.services.graph import InvestigationInterrupted, SandboxSettings, investigate
from sentinelai.services.investigation import ModelChoice, Outcome, facts_from_json
from sentinelai.services.recording import Transcript

log = logging.getLogger(__name__)


class InvestigationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Result:
    public_id: str
    outcome: str
    mode: str
    report: dict[str, Any]
    report_md: str


# --------------------------------------------------------------------------- code access


def open_codeintel(settings: Settings, target: TargetConfig) -> tuple[CodeIntel | None, str]:
    """The repository mirror for ``target``: created or refreshed when a URL is configured."""
    name = target.repository.name or target.service
    if not name:
        return None, "no repository configured (sentinel.yaml: repository.url)"
    try:
        path = mirror_path(settings.mirrors_dir, name)
        token = settings.git_token.get_secret_value() if settings.git_token else None
        url = target.repository.url
        if url and not path.exists():
            GitMirror.create(url, path, token=token)
        elif url:
            try:
                GitMirror.open(path).fetch(token=token)
            except CodeIntelError as exc:  # keep going on the copy we have
                log.warning("mirror refresh failed for %s: %s", name, exc)
        if not path.exists():
            return None, f"no mirror named {name} (set repository.url in sentinel.yaml)"
        return CodeIntel(GitMirror.open(path)), ""
    except CodeIntelError as exc:
        return None, f"code intelligence unavailable: {exc}"


# --------------------------------------------------------------------------- investigation


def model_choice(ctx: Context) -> tuple[ModelChoice | None, Callable[[], Any] | None]:
    """The configured model, or (None, None) for deterministic reports."""
    settings = ctx.settings
    if not settings.llm_provider or not settings.llm_model:
        return None, None
    spec = next(
        (
            m
            for m in ctx.registry.models_for(settings.llm_provider)
            if m.model == settings.llm_model
        ),
        None,
    )
    caps = spec.capabilities if spec else ModelCapabilities()
    provider = ctx.provider(settings.llm_provider)
    choice = ModelChoice(
        provider,
        settings.llm_model,
        caps,
        settings.llm_max_prompt_chars,
        settings.llm_max_output_tokens,
    )
    return choice, provider.aclose


def sandbox_settings(
    settings: Settings, target: TargetConfig
) -> tuple[SandboxSettings | None, str]:
    """The sandbox from ``sentinel.yaml`` (``sandbox.enabled``), or None with the reason."""
    config = target.sandbox
    if not config.enabled:
        return None, ""
    resolved = config.resolved(target.language)
    if resolved is None:
        return None, (
            f"sandbox: no defaults for language '{target.language}'; set sandbox.image, "
            "sandbox.setup and sandbox.test_command in sentinel.yaml"
        )
    sandbox = DockerSandbox.from_command(
        resolved["image"],
        settings.sandbox_docker,
        docker_host=settings.sandbox_docker_host,
        runtime=settings.sandbox_runtime,
    )
    scope = Scope(
        target.scope_policy.max_files_changed,
        target.scope_policy.max_changed_lines,
        tuple(target.sensitive_modules),
    )
    return SandboxSettings(
        sandbox,
        resolved["setup"],
        resolved["test_command"],
        config.regression_command,
        target.tests_root,
        float(config.timeout_s),
        scope,
    ), ""


def run_investigation(
    settings: Settings, target: TargetConfig, tenant: UUID, ref: str, *, conn: psycopg.Connection
) -> Result:
    """Investigate one incident now and store the report. ``ref``: INC-1000 or a UUID."""
    with tenant_transaction(conn, tenant, role=store.ROLE):
        found = store.find_incident(conn, ref)
        if found is None:
            raise InvestigationError(f"no incident {ref}")
        incident_id, public_id = found
        facts = store.load_facts(conn, incident_id)
        store.advance(conn, incident_id, "investigating", "investigation_started")
    assert facts is not None  # noqa: S101 - found a moment ago in the same tenant

    codeintel, note = open_codeintel(settings, target)
    sandbox, sandbox_note = sandbox_settings(settings, target)
    with tenant_transaction(conn, tenant, role=store.ROLE):
        previous = store.resumable_transcript(conn, incident_id)
    resume = Transcript.from_json(previous) if previous else None
    ctx = Context(settings)
    model, close = model_choice(ctx)
    provider_name = settings.llm_provider if model else None
    model_name = settings.llm_model if model else None
    try:
        outcome: Outcome = asyncio.run(
            investigate(facts, codeintel=codeintel, model=model, sandbox=sandbox, replay=resume)
        )
    except InvestigationInterrupted as stopped:
        # Keep what was done, so the retried job resumes without repeating model calls.
        with tenant_transaction(conn, tenant, role=store.ROLE):
            store.record_interrupted(
                conn,
                tenant,
                incident_id,
                bundle=stopped.bundle,
                transcript=stopped.transcript.to_json(),
                mode="llm" if model else "deterministic",
                provider=provider_name,
                model=model_name,
                error=str(stopped),
            )
        raise stopped.cause from None
    finally:
        if close is not None:
            asyncio.run(close())
    report = outcome.report
    if note and codeintel is None:
        report = _with_warning(report, note)
    if sandbox_note:
        report = _with_warning(report, sandbox_note)

    usage = {
        "input_tokens": outcome.usage.input_tokens,
        "output_tokens": outcome.usage.output_tokens,
    }
    with tenant_transaction(conn, tenant, role=store.ROLE):
        investigation = store.start(
            conn,
            tenant,
            incident_id,
            outcome.bundle,
            mode=report.mode,
            provider=provider_name,
            model=model_name,
            transcript=outcome.transcript.to_json() if outcome.transcript else None,
        )
        store.finish(
            conn,
            tenant,
            investigation,
            incident_id,
            report=report,
            usage=usage,
            severity=facts.severity,
        )
        store.advance(conn, incident_id, "awaiting_human", report.outcome)
    return Result(public_id, report.outcome, report.mode, report.to_json(), render_markdown(report))


def _with_warning(report: FinalReport, note: str) -> FinalReport:
    return replace(report, warnings=(*report.warnings, note))


# --------------------------------------------------------------------------- notifications


def make_webhook(settings: Settings) -> Webhook | None:
    if settings.webhook_url is None:
        return None
    return Webhook(
        settings.webhook_url, secret=settings.webhook_secret, fmt=settings.webhook_format
    )


def make_email(settings: Settings) -> Email | None:
    if not settings.smtp_host or not settings.smtp_to:
        return None
    sender = settings.smtp_from or settings.smtp_username or "sentinel@localhost"
    return Email(
        host=settings.smtp_host,
        port=settings.smtp_port,
        sender=sender,
        recipients=settings.smtp_to,
        security=settings.smtp_security,
        username=settings.smtp_username,
        password=settings.smtp_password,
    )


@dataclass(frozen=True)
class Channels:
    webhook: Webhook | None = None
    email: Email | None = None
    # Loads a stored report's Markdown: (tenant id, investigation id) -> text.
    load_report: Callable[[UUID, UUID], str | None] | None = None


def deliver_notifications(conn: psycopg.Connection, channels: Channels) -> int:
    """Publish pending outbox events to every configured channel (at least once).

    Without channels, events are just marked delivered.
    """

    def publish(event: queue.OutboxEvent) -> None:
        if event.event_type not in NOTIFY:
            return
        payload = dict(event.payload)
        if channels.webhook is not None:
            channels.webhook.send(str(event.event_id), event.event_type, payload)
        if channels.email is not None:
            if event.event_type == "incident.created":
                subject, text, severity, headline = incident_mail(payload)
            else:
                report = None
                if channels.load_report and event.tenant_id and payload.get("investigation_id"):
                    report = channels.load_report(
                        event.tenant_id, UUID(str(payload["investigation_id"]))
                    )
                subject, text, severity, headline = report_mail(
                    payload, report or "(the report could not be loaded)"
                )
            channels.email.send(
                channels.email.compose(subject, text, severity=severity, headline=headline)
            )

    return queue.dispatch_batch(conn, publish, limit=10)


NOTIFY = frozenset({"incident.created", "investigation.completed"})


# --------------------------------------------------------------------------- loop


def run_worker(
    settings: Settings,
    target: TargetConfig,
    stop: threading.Event,
    *,
    once: bool = False,
    poll_s: float = 2.0,
    worker_id: str = "worker",
) -> int:
    """Process jobs and notifications until ``stop`` (or until idle, with ``once``)."""
    if settings.database_url is None:
        raise InvestigationError("set SENTINELAI_DATABASE_URL")
    url = settings.database_url
    processed = 0
    with connect(url) as jobs_conn, connect(url) as work_conn, connect(url) as outbox_conn:
        jobs_conn.autocommit = True

        def load_report(tenant: UUID, investigation: UUID) -> str | None:
            with tenant_transaction(work_conn, tenant, role=store.ROLE):
                return store.report_markdown(work_conn, investigation)

        channels = Channels(make_webhook(settings), make_email(settings), load_report)
        while not stop.is_set():
            busy = False
            job = queue.claim(jobs_conn, INVESTIGATION_QUEUE, worker_id, lease_s=600)
            if job is not None:
                busy = True
                try:
                    if job.tenant_id is None:
                        raise InvestigationError("job has no tenant")
                    run_investigation(
                        settings,
                        target,
                        job.tenant_id,
                        str(job.payload["incident_id"]),
                        conn=work_conn,
                    )
                    queue.complete(jobs_conn, job.id, worker_id)
                    processed += 1
                except Exception as exc:
                    work_conn.rollback()
                    log.warning("investigation job %s failed: %s", job.id, exc)
                    queue.fail(
                        jobs_conn, job.id, worker_id, f"{type(exc).__name__}: {exc}", retry_in_s=120
                    )
            try:
                busy = deliver_notifications(outbox_conn, channels) > 0 or busy
            except Exception as exc:
                outbox_conn.rollback()
                log.warning("notification delivery failed, will retry: %s", exc)
            if once and not busy:
                break
            if not busy:
                stop.wait(poll_s)
    return processed


# --------------------------------------------------------------------------- replay


class _NoProvider:
    """Stands in for the model during a strict replay; never called."""

    name = "replay"

    async def list_models(self) -> list[str]:
        return []

    async def complete(self, request: Any) -> Any:
        raise InvestigationError("strict replay reached the live model")


def replay_investigation(
    settings: Settings, target: TargetConfig, tenant: UUID, ref: str, *, conn: psycopg.Connection
) -> tuple[bool, list[str], int]:
    """Re-run the latest investigation strictly from its transcript (AT-WF-06).

    No model or sandbox is called: every answer comes from the transcript. The run uses the
    prediction battery version it was recorded with (ADR-0026). Returns whether the report
    came out identical, the fields that differ, and that battery version.
    """
    with tenant_transaction(conn, tenant, role=store.ROLE):
        found = store.find_incident(conn, ref)
        if found is None:
            raise InvestigationError(f"no incident {ref}")
        record = store.latest_completed(conn, found[0])
    if record is None:
        raise InvestigationError(f"no completed investigation for {ref}")
    transcript = Transcript.from_json(record["transcript"] or {})
    if not transcript.facts:
        raise InvestigationError("this investigation has no transcript (made before 0.2.0)")
    facts = facts_from_json(transcript.facts)
    codeintel, _note = open_codeintel(settings, target)
    model = None
    if record["mode"] == "llm" and record["model"]:
        ctx = Context(settings)
        spec = next(
            (
                m
                for m in ctx.registry.models_for(record["provider"] or "")
                if m.model == record["model"]
            ),
            None,
        )
        model = ModelChoice(
            _NoProvider(),
            record["model"],
            spec.capabilities if spec else ModelCapabilities(),
            settings.llm_max_prompt_chars,
            settings.llm_max_output_tokens,
        )
    sandbox, _ = sandbox_settings(settings, target) if transcript.sandbox_calls else (None, "")
    try:
        outcome = asyncio.run(
            investigate(
                facts,
                codeintel=codeintel,
                model=model,
                sandbox=sandbox,
                replay=transcript,
                strict=True,
            )
        )
    except InvestigationInterrupted as stopped:
        return False, [f"replay diverged: {stopped.cause}"], facts.battery_version
    original: dict[str, Any] = record["report"] or {}
    replayed = json.loads(json.dumps(outcome.report.to_json(), default=str))
    for key in ("warnings",):  # notes about the environment (e.g. mirror refresh) may differ
        original = {k: v for k, v in original.items() if k != key}
        replayed = {k: v for k, v in replayed.items() if k != key}
    differences = sorted(
        k for k in set(original) | set(replayed) if original.get(k) != replayed.get(k)
    )
    return not differences, differences, facts.battery_version
