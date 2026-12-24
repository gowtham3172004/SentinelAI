"""Investigation persistence: facts in, frozen bundle and report out (runs as ``r_orch``)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from sentinelai.adapters.db import queue
from sentinelai.adapters.db.incident_code import load_incident_code
from sentinelai.domain.enums import IncidentClass
from sentinelai.domain.investigation import EvidenceBundle, FinalReport, render_markdown
from sentinelai.domain.predictions import WITHIN
from sentinelai.services.investigation import (
    FingerprintFact,
    HistoryFacts,
    IncidentFacts,
    ReleaseFact,
    SignalFact,
)

ROLE = "r_orch"
RELEASE_WINDOW = "2 hours"


def _stack(frames: Any) -> str:
    if not isinstance(frames, list):
        return "(no stack trace)"
    lines = []
    for f in frames[-15:]:
        if isinstance(f, dict):
            mark = "app" if f.get("in_app") else "lib"
            lines.append(f"  [{mark}] {f.get('path')}:{f.get('line')} in {f.get('function')}")
    return "\n".join(lines) or "(no stack trace)"


def find_incident(conn: psycopg.Connection, ref: str) -> tuple[UUID, str] | None:
    """Accepts a public id (INC-1000) or the database id."""
    try:
        by_id = UUID(ref)
    except ValueError:
        by_id = None
    row = conn.execute(
        "SELECT id, public_id FROM incidents WHERE public_id = %s OR id = %s",
        (ref, by_id),
    ).fetchone()
    return (row[0], row[1]) if row else None


def load_facts(conn: psycopg.Connection, incident_id: UUID) -> IncidentFacts | None:
    """Must run inside a tenant transaction."""
    row = conn.execute(
        "SELECT i.public_id, s.name, i.title, i.severity::text, i.routes, i.first_seen, "
        "i.detected_at, i.class_prior::text, i.class_prior_rule, i.class_prior_reasons, "
        "i.code_patch_candidate, i.service_id FROM incidents i "
        "JOIN services s ON s.id = i.service_id WHERE i.id = %s",
        (incident_id,),
    ).fetchone()
    if row is None:
        return None
    (
        public_id,
        service,
        title,
        severity,
        routes,
        first_seen,
        detected_at,
        prior,
        rule,
        reasons,
        candidate,
        service_id,
    ) = row
    code = load_incident_code(conn, public_id)
    releases = [
        ReleaseFact(
            kind,
            version,
            at,
            (details or {}).get("git_sha"),
            tuple((details or {}).get("changed_keys") or ()),
        )
        for kind, version, at, details in conn.execute(
            "SELECT kind, version, occurred_at, details FROM release_events "
            "WHERE service_id = %s AND occurred_at BETWEEN %s - %s::interval AND %s "
            "ORDER BY occurred_at",
            (service_id, first_seen, RELEASE_WINDOW, detected_at),
        ).fetchall()
    ]
    # Existence of evidence at all (ADR-0026): the whole release history, not RELEASE_WINDOW,
    # and request durations in the baseline hour and the incident window.
    recorded = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM release_events WHERE service_id = %(s)s "
        "  AND kind IN ('deploy', 'rollback') AND occurred_at <= %(d)s), "
        "EXISTS (SELECT 1 FROM release_events WHERE service_id = %(s)s "
        "  AND kind = 'config_change' AND occurred_at <= %(d)s)",
        {"s": service_id, "d": detected_at},
    ).fetchone() or (False, False)
    samples = conn.execute(
        "SELECT COALESCE(SUM(n) FILTER (WHERE window_start < %(f)s), 0), "
        "COALESCE(SUM(n) FILTER (WHERE window_start >= %(f)s), 0) "
        "FROM (SELECT window_start, (SELECT SUM(x) FROM unnest(latency) x) AS n "
        "      FROM request_windows WHERE service_id = %(s)s "
        "      AND window_start >= %(f)s - interval '1 hour' AND window_start <= %(d)s) w",
        {"s": service_id, "d": detected_at, "f": first_seen},
    ).fetchone() or (0, 0)
    history = HistoryFacts(bool(recorded[0]), bool(recorded[1]), int(samples[0]), int(samples[1]))
    signals = [
        SignalFact(*r)
        for r in conn.execute(
            "SELECT kind, key, fired_at, observed, baseline FROM incident_signals "
            "WHERE incident_id = %s ORDER BY fired_at LIMIT 20",
            (incident_id,),
        ).fetchall()
    ]
    fingerprints = [
        FingerprintFact(fp, et, msg, int(n), first, bool(lib), _stack(frames))
        for fp, et, msg, n, first, lib, frames in conn.execute(
            "SELECT f.fingerprint, f.exception_type, f.sample_message, f.occurrences, "
            "f.first_seen, f.library_only, (SELECT e.frames FROM log_events e "
            " WHERE e.service_id = f.service_id AND e.fingerprint = f.fingerprint "
            " AND e.frames IS NOT NULL ORDER BY e.ts DESC LIMIT 1) "
            "FROM incident_fingerprints i JOIN fingerprints f ON f.fingerprint = i.fingerprint "
            "AND f.service_id = %s WHERE i.incident_id = %s "
            "ORDER BY f.occurrences DESC, f.fingerprint LIMIT 10",
            (service_id, incident_id),
        ).fetchall()
    ]

    # The most frequent fingerprint can predate the incident timeline by days.
    # Freeze its correlation evidence separately, without changing the timeline or suspect.
    primary_deploy_at = None
    if fingerprints and history.deploys_recorded:
        first = fingerprints[0].first_seen
        match = conn.execute(
            "SELECT occurred_at FROM release_events WHERE service_id = %s "
            "AND kind IN ('deploy', 'rollback') AND occurred_at BETWEEN %s AND %s "
            "ORDER BY occurred_at DESC LIMIT 1",
            (service_id, first - WITHIN, min(first, detected_at)),
        ).fetchone()
        if match:
            primary_deploy_at = match[0]

    def fact(r: Any, kind: str = "deploy") -> ReleaseFact | None:
        return ReleaseFact(kind, r.version, r.occurred_at, r.git_sha) if r else None

    suspected = fact(code.deployed) if code and code.suspected else None
    return IncidentFacts(
        incident_id=str(incident_id),
        public_id=public_id,
        service=service,
        title=title,
        severity=severity,
        routes=tuple(routes or ()),
        first_seen=first_seen,
        detected_at=detected_at,
        class_prior=IncidentClass(prior),
        prior_rule=rule or "",
        prior_reasons=tuple(str(r) for r in (reasons or [])),
        code_patch_candidate=candidate,
        suspected_release=suspected,
        previous_release=fact(code.previous) if code and suspected else None,
        releases=tuple(releases),
        signals=tuple(signals),
        fingerprints=tuple(fingerprints),
        frames=code.fingerprints if code else (),
        history=history,
        primary_deploy_at=primary_deploy_at,
    )


def status_of(conn: psycopg.Connection, incident_id: UUID) -> str:
    row = conn.execute(
        "SELECT status::text FROM incidents WHERE id = %s", (incident_id,)
    ).fetchone()
    return str(row[0]) if row else ""


def advance(conn: psycopg.Connection, incident_id: UUID, to: str, reason: str) -> None:
    """Move along detected -> triaging -> investigating -> awaiting_human, skipping done steps.

    ``reason`` is a short code (``[a-z_]{1,40}``), as ``incident_transition()`` requires.
    """
    path = ["detected", "triaging", "investigating", "awaiting_human"]
    current = status_of(conn, incident_id)
    if current not in path or path.index(current) >= path.index(to):
        return  # resolved, suppressed or already further along: leave it
    for step in path[path.index(current) + 1 : path.index(to) + 1]:
        conn.execute(
            "SELECT incident_transition(%s, %s::incident_status, %s)", (incident_id, step, reason)
        )


def start(
    conn: psycopg.Connection,
    tenant: UUID,
    incident_id: UUID,
    bundle: EvidenceBundle,
    *,
    mode: str,
    provider: str | None,
    model: str | None,
    transcript: dict[str, Any] | None = None,
) -> UUID:
    row = conn.execute(
        "INSERT INTO investigations (tenant_id, incident_id, mode, provider, model, bundle, "
        "bundle_sha256, transcript) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            tenant,
            incident_id,
            mode,
            provider,
            model,
            Jsonb(bundle.to_json()),
            bundle.sha256,
            Jsonb(transcript or {}),
        ),
    ).fetchone()
    assert row is not None  # noqa: S101 - INSERT ... RETURNING always returns a row
    return UUID(str(row[0]))


def finish(
    conn: psycopg.Connection,
    tenant: UUID,
    investigation: UUID,
    incident_id: UUID,
    *,
    report: FinalReport,
    usage: dict[str, int],
    severity: str | None = None,
) -> None:
    conn.execute(
        "UPDATE investigations SET status = 'completed', outcome = %s, mode = %s, report = %s, "
        "report_md = %s, usage = %s, finished_at = now() WHERE id = %s",
        (
            report.outcome,
            report.mode,
            Jsonb(report.to_json()),
            render_markdown(report),
            Jsonb(usage),
            investigation,
        ),
    )
    summary = {
        "public_id": report.incident,
        "outcome": report.outcome,
        "incident_class": report.incident_class,
        "mode": report.mode,
        "bundle_sha256": report.bundle_sha256,
    }
    conn.execute(
        "SELECT audit_append('service', 'sentinel-orchestrator', 'investigation.completed', "
        "'incident', %s, %s)",
        (report.incident, Jsonb(summary)),
    )
    queue.emit(
        conn,
        "investigation.completed",
        "incident",
        str(incident_id),
        {
            **summary,
            "investigation_id": str(investigation),
            "title": report.title,
            "summary": report.summary,
            "recommended_action": report.recommended_action,
            "code_patch_appropriate": report.code_patch_appropriate,
            "top_location": report.candidates[0].location if report.candidates else None,
            "severity": severity,
            "fix_status": (report.fix or {}).get("status"),
            "reproduced": (report.reproduction or {}).get("status") == "reproduced",
        },
        tenant_id=tenant,
    )


def mark_failed(conn: psycopg.Connection, investigation: UUID, error: str) -> None:
    conn.execute(
        "UPDATE investigations SET status = 'failed', error = %s, finished_at = now() "
        "WHERE id = %s",
        (error[:2000], investigation),
    )


def latest_report(conn: psycopg.Connection, incident_id: UUID) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, status, outcome, mode, provider, model, report, report_md, bundle_sha256, "
        "started_at, finished_at, error FROM investigations WHERE incident_id = %s "
        "ORDER BY started_at DESC LIMIT 1",
        (incident_id,),
    ).fetchone()
    if row is None:
        return None
    keys = (
        "id",
        "status",
        "outcome",
        "mode",
        "provider",
        "model",
        "report",
        "report_md",
        "bundle_sha256",
        "started_at",
        "finished_at",
        "error",
    )
    record: dict[str, Any] = json.loads(json.dumps(dict(zip(keys, row, strict=True)), default=str))
    return record


def report_markdown(conn: psycopg.Connection, investigation: UUID) -> str | None:
    """Must run inside a tenant transaction."""
    row = conn.execute(
        "SELECT report_md FROM investigations WHERE id = %s", (investigation,)
    ).fetchone()
    return str(row[0]) if row and row[0] else None


def record_interrupted(
    conn: psycopg.Connection,
    tenant: UUID,
    incident_id: UUID,
    *,
    bundle: EvidenceBundle | None,
    transcript: dict[str, Any],
    mode: str,
    provider: str | None,
    model: str | None,
    error: str,
) -> UUID:
    """Store a run that stopped part-way, so the retry can resume from its transcript."""
    row = conn.execute(
        "INSERT INTO investigations (tenant_id, incident_id, status, mode, provider, model, "
        "bundle, bundle_sha256, transcript, error, finished_at) "
        "VALUES (%s, %s, 'failed', %s, %s, %s, %s, %s, %s, %s, now()) RETURNING id",
        (
            tenant,
            incident_id,
            mode,
            provider,
            model,
            Jsonb(bundle.to_json()) if bundle else None,
            bundle.sha256 if bundle else None,
            Jsonb(transcript),
            error[:2000],
        ),
    ).fetchone()
    assert row is not None  # noqa: S101 - INSERT ... RETURNING always returns a row
    return UUID(str(row[0]))


def resumable_transcript(conn: psycopg.Connection, incident_id: UUID) -> dict[str, Any] | None:
    """The transcript of the latest run if it was interrupted (to resume from), else None."""
    row = conn.execute(
        "SELECT status, transcript FROM investigations WHERE incident_id = %s "
        "ORDER BY started_at DESC LIMIT 1",
        (incident_id,),
    ).fetchone()
    if row is None or row[0] != "failed" or not row[1]:
        return None
    transcript: dict[str, Any] = row[1]
    return transcript


def latest_completed(conn: psycopg.Connection, incident_id: UUID) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, provider, model, mode, report, transcript, bundle_sha256 FROM investigations "
        "WHERE incident_id = %s AND status = 'completed' ORDER BY started_at DESC LIMIT 1",
        (incident_id,),
    ).fetchone()
    if row is None:
        return None
    keys = ("id", "provider", "model", "mode", "report", "transcript", "bundle_sha256")
    return dict(zip(keys, row, strict=True))
