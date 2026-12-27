"""``sentinelai investigate | report | worker | notify-test``."""

from __future__ import annotations

import json
import logging
import signal
import threading
from pathlib import Path
from typing import Annotated, Any

import psycopg
import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape

from sentinelai.adapters.db import investigations as store
from sentinelai.adapters.db.session import connect, tenant_transaction
from sentinelai.adapters.db.telemetry_store import resolve_tenant
from sentinelai.adapters.notify.email import incident_mail
from sentinelai.adapters.notify.webhook import DeliveryError
from sentinelai.adapters.redaction import redact
from sentinelai.apps.worker import (
    InvestigationError,
    make_email,
    make_webhook,
    replay_investigation,
    run_investigation,
    run_worker,
)
from sentinelai.cli.setup import run_in_deployment
from sentinelai.config.settings import Settings
from sentinelai.config.target import TargetConfig, load_target_config
from sentinelai.domain.llm import ProviderError
from sentinelai.domain.predictions import BATTERY_VERSION

console = Console(highlight=False, soft_wrap=True)
err_console = Console(stderr=True, highlight=False, soft_wrap=True)

TargetOption = Annotated[
    Path | None,
    typer.Option(
        "--target-config", envvar="SENTINELAI_TARGET_CONFIG", help="The project's sentinel.yaml."
    ),
]
JsonOption = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output.")]


def _fail(message: str, code: int = 1) -> typer.Exit:
    err_console.print(f"[red]error:[/red] {escape(redact(message))}")
    return typer.Exit(code)


def _settings() -> Settings:
    settings = Settings()
    if settings.database_url is None:
        run_in_deployment()
        raise _fail("set SENTINELAI_DATABASE_URL", 2)
    return settings


def _target(path: Path | None) -> TargetConfig:
    try:
        return load_target_config(path)
    except (OSError, ValueError) as exc:
        raise _fail(f"invalid target config: {exc}", 2) from None


def _connect(settings: Settings) -> tuple[psycopg.Connection, Any]:
    assert settings.database_url is not None  # noqa: S101 - checked by _settings
    try:
        conn = connect(settings.database_url)
        return conn, resolve_tenant(conn, settings.tenant)
    except (psycopg.Error, LookupError) as exc:
        raise _fail(str(exc).splitlines()[0]) from None


def investigate_cmd(
    incident: Annotated[str, typer.Argument(help="Incident id, e.g. INC-1000.")],
    target_config: TargetOption = None,
    json_output: JsonOption = False,
) -> None:
    """Investigate an incident now and print the report.

    Uses the model set in SENTINELAI_LLM_PROVIDER / SENTINELAI_LLM_MODEL, or writes a
    deterministic report when none is set.
    """
    settings = _settings()
    target = _target(target_config)
    conn, tenant = _connect(settings)
    try:
        with conn:
            result = run_investigation(settings, target, tenant, incident, conn=conn)
    except InvestigationError as exc:
        raise _fail(str(exc)) from None
    except ProviderError as exc:
        raise _fail(f"model provider: {exc} (try again later, or unset the model)") from None
    if json_output:
        typer.echo(json.dumps(result.report, indent=2, default=str))
    else:
        console.print(Markdown(result.report_md))


def report_cmd(
    incident: Annotated[str, typer.Argument(help="Incident id, e.g. INC-1000.")],
    json_output: JsonOption = False,
    markdown: Annotated[bool, typer.Option("--markdown", help="Print raw Markdown.")] = False,
) -> None:
    """Show the latest investigation report for an incident."""
    settings = _settings()
    conn, tenant = _connect(settings)
    with conn, tenant_transaction(conn, tenant, role=store.ROLE):
        found = store.find_incident(conn, incident)
        record = store.latest_report(conn, found[0]) if found else None
    if found is None:
        raise _fail(f"no incident {incident}")
    if record is None:
        raise _fail(
            f"no investigation for {incident} yet (run `sentinelai investigate "
            f"{incident}` or start `sentinelai worker`)"
        )
    if json_output:
        typer.echo(json.dumps(record, indent=2, default=str))
    elif record["status"] != "completed":
        raise _fail(f"investigation {record['status']}: {record.get('error') or ''}")
    elif markdown:
        typer.echo(record["report_md"])
    else:
        console.print(Markdown(record["report_md"]))


def worker_cmd(
    target_config: TargetOption = None,
    once: Annotated[bool, typer.Option(help="Process what is pending, then exit.")] = False,
) -> None:
    """Investigate new incidents and send notifications (runs until stopped)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = _settings()
    target = _target(target_config)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    model = (
        f"{settings.llm_provider}/{settings.llm_model}"
        if settings.llm_model
        else "none (deterministic reports)"
    )
    webhook = "on" if settings.webhook_url else "off"
    console.print(f"worker started: model {model}, webhook {webhook}")
    try:
        processed = run_worker(settings, target, stop, once=once)
    except (InvestigationError, psycopg.Error) as exc:
        raise _fail(str(exc)) from None
    console.print(f"worker stopped after {processed} investigation(s)")


def notify_test_cmd() -> None:
    """Send a test notification to every configured channel (webhook and email)."""
    settings = Settings()
    try:
        webhook, email = make_webhook(settings), make_email(settings)
    except ValueError as exc:
        raise _fail(str(exc), 2) from None
    if webhook is None and email is None:
        raise _fail("set SENTINELAI_WEBHOOK_URL or SENTINELAI_SMTP_HOST and SENTINELAI_SMTP_TO", 2)
    payload = {
        "public_id": "INC-TEST",
        "severity": "sev4",
        "class_prior": "unknown",
        "title": "Sentinel AI test notification",
    }
    if webhook is not None:
        try:
            delivered = webhook.send("test", "incident.created", payload)
        except DeliveryError as exc:
            raise _fail(f"webhook: {exc}") from None
        if not delivered:
            raise _fail("the webhook rejected the message (check the URL)")
        console.print(f"sent a test message to the webhook ({webhook.format} format)")
    if email is not None:
        subject, text, severity, headline = incident_mail(payload)
        try:
            email.send(email.compose(subject, text, severity=severity, headline=headline))
        except DeliveryError as exc:
            raise _fail(f"email: {exc}") from None
        console.print(f"sent a test email to {', '.join(email.recipients)}")


def replay_cmd(
    incident: Annotated[str, typer.Argument(help="Incident id, e.g. INC-1000.")],
    target_config: TargetOption = None,
) -> None:
    """Re-run the latest investigation from its recorded transcript and check it is identical.

    No model and no sandbox are called. Every answer comes from the transcript (AT-WF-06).
    """
    settings = _settings()
    target = _target(target_config)
    conn, tenant = _connect(settings)
    try:
        with conn:
            identical, differences, version = replay_investigation(
                settings, target, tenant, incident, conn=conn
            )
    except InvestigationError as exc:
        raise _fail(str(exc)) from None
    battery = f"prediction battery v{version} (as recorded)"
    if version != BATTERY_VERSION:
        battery += f"; new investigations use v{BATTERY_VERSION}"
    console.print(battery)
    if identical:
        console.print(f"[green]identical[/green]: replaying {incident} reproduced the report")
        return
    raise _fail(f"replay differs from the stored report: {', '.join(differences)}")
