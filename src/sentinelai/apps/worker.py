"""The Sentinel worker: investigates new incidents and sends notifications.

Two loops share one process:
- **Investigations.** Claims ``investigate`` jobs that detection enqueues and writes the
  report. Retryable provider errors fail the job, so it is retried later.
- **Notifications.** Publishes outbox events (``incident.created``,
  ``investigation.completed``) to the configured webhook, at least once.

Both are safe to run in several processes: jobs are claimed with leases (SKIP LOCKED) and
outbox batches are locked per row.
"""

from __future__ import annotations

import asyncio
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
from sentinelai.adapters.notify.webhook import Webhook
from sentinelai.apps.wiring import Context
from sentinelai.config.settings import Settings
from sentinelai.config.target import TargetConfig
from sentinelai.domain.codeintel import CodeIntelError
from sentinelai.domain.investigation import FinalReport, render_markdown
from sentinelai.domain.llm import ModelCapabilities
from sentinelai.services.codeintel import CodeIntel
from sentinelai.services.investigation import ModelChoice, Outcome, investigate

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
    spec = next((m for m in ctx.registry.models_for(settings.llm_provider)
                 if m.model == settings.llm_model), None)  # fmt: skip
    caps = spec.capabilities if spec else ModelCapabilities()
    provider = ctx.provider(settings.llm_provider)
    choice = ModelChoice(provider, settings.llm_model, caps,
                         settings.llm_max_prompt_chars, settings.llm_max_output_tokens)  # fmt: skip
    return choice, provider.aclose


def run_investigation(settings: Settings, target: TargetConfig, tenant: UUID, ref: str,
                      *, conn: psycopg.Connection) -> Result:  # fmt: skip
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
    ctx = Context(settings)
    model, close = model_choice(ctx)
    try:
        outcome: Outcome = asyncio.run(investigate(facts, codeintel=codeintel, model=model))
    finally:
        if close is not None:
            asyncio.run(close())
    report = outcome.report
    if note and codeintel is None:
        report = _with_warning(report, note)

    usage = {"input_tokens": outcome.usage.input_tokens,
             "output_tokens": outcome.usage.output_tokens}  # fmt: skip
    with tenant_transaction(conn, tenant, role=store.ROLE):
        investigation = store.start(conn, tenant, incident_id, outcome.bundle, mode=report.mode,
                                    provider=settings.llm_provider if model else None,
                                    model=settings.llm_model if model else None)  # fmt: skip
        store.finish(conn, tenant, investigation, incident_id, report=report, usage=usage)
        store.advance(conn, incident_id, "awaiting_human", report.outcome)
    return Result(public_id, report.outcome, report.mode, report.to_json(),
                  render_markdown(report))  # fmt: skip


def _with_warning(report: FinalReport, note: str) -> FinalReport:
    return replace(report, warnings=(*report.warnings, note))


# --------------------------------------------------------------------------- notifications


def make_webhook(settings: Settings) -> Webhook | None:
    if settings.webhook_url is None:
        return None
    return Webhook(settings.webhook_url, secret=settings.webhook_secret,
                   fmt=settings.webhook_format)  # fmt: skip


def deliver_notifications(conn: psycopg.Connection, webhook: Webhook | None) -> int:
    """Publish pending outbox events. Without a webhook they are just marked delivered."""

    def publish(event: queue.OutboxEvent) -> None:
        if webhook is not None and event.event_type in NOTIFY:
            webhook.send(str(event.event_id), event.event_type, dict(event.payload))

    return queue.dispatch_batch(conn, publish)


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
    webhook = make_webhook(settings)
    processed = 0
    with connect(url) as jobs_conn, connect(url) as work_conn, connect(url) as outbox_conn:
        jobs_conn.autocommit = True
        while not stop.is_set():
            busy = False
            job = queue.claim(jobs_conn, INVESTIGATION_QUEUE, worker_id, lease_s=600)
            if job is not None:
                busy = True
                try:
                    if job.tenant_id is None:
                        raise InvestigationError("job has no tenant")
                    run_investigation(settings, target, job.tenant_id,
                                      str(job.payload["incident_id"]), conn=work_conn)  # fmt: skip
                    queue.complete(jobs_conn, job.id, worker_id)
                    processed += 1
                except Exception as exc:
                    work_conn.rollback()
                    log.warning("investigation job %s failed: %s", job.id, exc)
                    queue.fail(jobs_conn, job.id, worker_id, f"{type(exc).__name__}: {exc}",
                               retry_in_s=120)  # fmt: skip
            try:
                busy = deliver_notifications(outbox_conn, webhook) > 0 or busy
            except Exception as exc:
                outbox_conn.rollback()
                log.warning("notification delivery failed, will retry: %s", exc)
            if once and not busy:
                break
            if not busy:
                stop.wait(poll_s)
    return processed
