"""Read model for code localisation: an incident's fingerprints, real frames and releases."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from sentinelai.domain.codeintel import FingerprintFrames, FrameRef

MAX_FINGERPRINTS = 10


@dataclass(frozen=True)
class Release:
    version: str
    git_sha: str | None
    occurred_at: datetime


@dataclass(frozen=True)
class IncidentCode:
    public_id: str
    service: str
    first_seen: datetime
    deployed: Release | None
    previous: Release | None
    suspected: bool  # deployed came from the incident's suspected release (not a fallback)
    fingerprints: tuple[FingerprintFrames, ...]


def _frames(raw: Any) -> tuple[FrameRef, ...]:
    if not isinstance(raw, list):
        return ()
    frames = []
    for item in raw:
        if isinstance(item, dict) and item.get("path") and item.get("function"):
            line = item.get("line")
            frames.append(FrameRef(str(item["path"]), str(item["function"]),
                                   int(line) if isinstance(line, int) else None,
                                   bool(item.get("in_app"))))  # fmt: skip
    return tuple(frames)


def load_incident_code(conn: psycopg.Connection, public_id: str) -> IncidentCode | None:
    """Must run inside a tenant transaction (row-level security scopes every query)."""
    row = conn.execute(
        "SELECT i.id, i.service_id, s.name, i.first_seen, r.version, r.details->>'git_sha', "
        "r.occurred_at FROM incidents i JOIN services s ON s.id = i.service_id "
        "LEFT JOIN release_events r ON r.id = i.suspected_release_id WHERE i.public_id = %s",
        (public_id,),
    ).fetchone()
    if row is None:
        return None
    incident_id, service_id, service, first_seen, version, sha, released = row

    deploys = conn.execute(
        "SELECT version, details->>'git_sha', occurred_at FROM release_events "
        "WHERE service_id = %s AND kind IN ('deploy', 'rollback') AND occurred_at <= %s "
        "ORDER BY occurred_at DESC LIMIT 50",
        (service_id, released or first_seen),
    ).fetchall()
    history = [Release(v, s, at) for v, s, at in deploys]
    if version is not None:
        deployed: Release | None = Release(version, sha, released)
        earlier = [r for r in history if r.occurred_at < released and r.version != version]
    else:  # no suspected release: the deploy running when the incident began
        deployed = history[0] if history else None
        earlier = history[1:]
    previous = next((r for r in earlier if r.git_sha), None)

    fps = conn.execute(
        "SELECT f.fingerprint, f.occurrences, f.first_seen, f.library_only, "
        "(SELECT e.frames FROM log_events e WHERE e.service_id = f.service_id "
        " AND e.fingerprint = f.fingerprint AND e.frames IS NOT NULL ORDER BY e.ts DESC LIMIT 1) "
        "FROM incident_fingerprints i JOIN fingerprints f "
        "ON f.fingerprint = i.fingerprint AND f.service_id = %s "
        "WHERE i.incident_id = %s ORDER BY f.occurrences DESC LIMIT %s",
        (service_id, incident_id, MAX_FINGERPRINTS),
    ).fetchall()
    fingerprints = tuple(
        FingerprintFrames(fp, int(n), first, bool(lib), _frames(frames))
        for fp, n, first, lib, frames in fps
    )
    return IncidentCode(public_id, service, first_seen, deployed, previous,
                        version is not None, fingerprints)  # fmt: skip
