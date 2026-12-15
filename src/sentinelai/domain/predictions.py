"""The system prediction battery (docs/design/03 §6.3-6.5, ADR-013), battery_version 1.

Each query is a predicate over the incident's facts. It is evaluated deterministically, never
by the model, and results in ``true``, ``false`` or ``insufficient_data``.

The class expectation table says what each kind of cause predicts. A hypothesis is:
- **refuted** when a definite result contradicts what its class expects;
- **supported** only with at least one *confirmed discriminating* prediction (a result that
  matches its expectation where some rival expects the opposite) and no refutation.

This is what makes "supported" mean "a test that could have failed didn't", not "the model
cited plausible evidence". Changing the table requires a new ADR (03 §6.4).

Adaptations in version 1, documented here so they are never silent:
- ``multi_service_errors(connection)``: Sentinel investigates one service at a time, so this
  is evaluated as "the dominant error is a connection-class error raised in library code".
- ``downstream_error_share`` and ``precedes(error_onset, resource_onset)`` need trace and
  resource data that the lean ingest path does not store yet: ``insufficient_data``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sentinelai.domain.enums import IncidentClass

BATTERY_VERSION = 1
Result = Literal["true", "false", "insufficient_data"]
Expect = Literal["T", "F", "."]
WITHIN = timedelta(minutes=30)
_CONNECTION = re.compile(
    r"connection|connect|refused|unreachable|timeout|timed ?out|socket|"
    r"operationalerror|econn|dns|resolve|broken ?pipe|reset by peer",
    re.IGNORECASE,
)
_LOCKFILES = (
    "requirements",
    "poetry.lock",
    "pipfile.lock",
    "uv.lock",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "go.sum",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "gemfile.lock",
    "cargo.lock",
    "composer.lock",
    "packages.lock.json",
)

QUERIES = (
    "release_correlated(primary_fp)",
    "in_suspect_range(top_in_app_frame)",
    "precedes(error_onset, resource_onset)",
    "config_change_precedes(30)",
    "downstream_error_share>=0.5",
    "multi_service_errors(connection)",
    "dependency_diff_nonempty",
    "metric_shift(p95_latency, x2)",
)

_C = IncidentClass
# Columns: code, configuration, dependency_change, external_dependency, infrastructure,
# resource_exhaustion, performance (03 §6.4). Rows follow QUERIES.
_TABLE: dict[str, tuple[Expect, ...]] = {
    "release_correlated(primary_fp)": ("T", ".", ".", "F", "F", ".", "."),
    "in_suspect_range(top_in_app_frame)": ("T", "F", "F", "F", "F", ".", "."),
    "precedes(error_onset, resource_onset)": ("T", ".", ".", ".", ".", "F", "."),
    "config_change_precedes(30)": (".", "T", ".", "F", "F", ".", "."),
    "downstream_error_share>=0.5": ("F", ".", ".", "T", ".", ".", "."),
    "multi_service_errors(connection)": ("F", ".", ".", ".", "T", ".", "."),
    "dependency_diff_nonempty": (".", ".", "T", ".", ".", ".", "."),
    "metric_shift(p95_latency, x2)": (".", ".", ".", ".", ".", ".", "T"),
}
_COLUMN = {
    _C.CODE_DEFECT: 0,
    _C.REGRESSION_FROM_RELEASE: 0,
    _C.CONFIGURATION: 1,
    _C.DEPENDENCY_CHANGE: 2,
    _C.EXTERNAL_DEPENDENCY: 3,
    _C.INFRASTRUCTURE: 4,
    _C.RESOURCE_EXHAUSTION: 5,
    _C.PERFORMANCE: 6,
}


def expectation(query: str, cls: IncidentClass) -> Expect:
    column = _COLUMN.get(cls)
    return "." if column is None else _TABLE[query][column]


@dataclass(frozen=True)
class BatteryInput:
    """Facts the battery needs; built by the service from incident facts and localisation."""

    first_error: datetime
    deploys: Sequence[datetime]
    config_changes: Sequence[datetime]
    primary_first_seen: datetime | None
    primary_exception: str | None
    primary_message: str
    primary_library_only: bool | None
    top_frame_in_suspect_range: bool | None  # None: no in-app frame or no suspect range
    changed_paths: Sequence[str] | None  # None: no suspect range
    latency_ratio: float | None  # observed/baseline of the strongest LATENCY signal
    has_signals: bool


@dataclass(frozen=True)
class QueryResult:
    query: str
    result: Result
    detail: str


def evaluate(facts: BatteryInput) -> tuple[QueryResult, ...]:
    def q(query: str, result: Result, detail: str) -> QueryResult:
        return QueryResult(query, result, detail)

    results: list[QueryResult] = []
    if facts.primary_first_seen is None:
        results.append(q(QUERIES[0], "insufficient_data", "no error fingerprint"))
    else:
        after = [d for d in facts.deploys if timedelta(0) <= facts.primary_first_seen - d <= WITHIN]
        results.append(
            q(
                QUERIES[0],
                "true" if after else "false",
                "first seen within 30 min after a deploy"
                if after
                else "no deploy in the 30 min before it was first seen",
            )
        )
    if facts.top_frame_in_suspect_range is None:
        results.append(
            q(
                QUERIES[1],
                "insufficient_data",
                "no in-app frame or no previous release to compare with",
            )
        )
    else:
        results.append(
            q(
                QUERIES[1],
                "true" if facts.top_frame_in_suspect_range else "false",
                "the top in-app frame's code changed in the release"
                if facts.top_frame_in_suspect_range
                else "the top in-app frame's code did not change in the release",
            )
        )
    results.append(q(QUERIES[2], "insufficient_data", "no resource metrics in the bundle"))
    before = [c for c in facts.config_changes if timedelta(0) <= facts.first_error - c <= WITHIN]
    results.append(
        q(
            QUERIES[3],
            "true" if before else "false",
            "a config change in the 30 min before onset"
            if before
            else "no config change in the 30 min before onset",
        )
    )
    results.append(q(QUERIES[4], "insufficient_data", "no downstream span data in the bundle"))
    if facts.primary_exception is None:
        results.append(q(QUERIES[5], "insufficient_data", "no error fingerprint"))
    else:
        text = f"{facts.primary_exception} {facts.primary_message}"
        connection = bool(_CONNECTION.search(text)) and bool(facts.primary_library_only)
        results.append(
            q(
                QUERIES[5],
                "true" if connection else "false",
                "connection-class error raised in library code"
                if connection
                else "not a connection-class error in library code",
            )
        )
    if facts.changed_paths is None:
        results.append(q(QUERIES[6], "insufficient_data", "no previous release to compare with"))
    else:
        locks = [
            p for p in facts.changed_paths if p.rsplit("/", 1)[-1].lower().startswith(_LOCKFILES)
        ]
        results.append(
            q(
                QUERIES[6],
                "true" if locks else "false",
                f"dependency files changed: {', '.join(locks)}"
                if locks
                else "no dependency file changed",
            )
        )
    if facts.latency_ratio is None:
        results.append(
            q(
                QUERIES[7],
                "false" if facts.has_signals else "insufficient_data",
                "no latency signal fired",
            )
        )
    else:
        shifted = facts.latency_ratio >= 2
        results.append(
            q(
                QUERIES[7],
                "true" if shifted else "false",
                f"p95 latency x{facts.latency_ratio:.1f} of baseline",
            )
        )
    return tuple(results)


Level = Literal["supported", "hypothesis", "refuted"]


@dataclass(frozen=True)
class Assessment:
    level: Level
    refutations: tuple[str, ...]
    confirmations: tuple[str, ...]  # confirmed discriminating predictions


def assess(
    cls: IncidentClass, rivals: Sequence[IncidentClass], results: Sequence[QueryResult]
) -> Assessment:
    """Evidence level of one hypothesis against the battery (03 §6.5)."""
    refuted: list[str] = []
    confirmed: list[str] = []
    for r in results:
        expected = expectation(r.query, cls)
        if expected == "." or r.result == "insufficient_data":
            continue
        actual = "T" if r.result == "true" else "F"
        if actual != expected:
            refuted.append(f"{r.query} is {r.result} ({r.detail})")
            continue
        opposite = "F" if expected == "T" else "T"
        if any(expectation(r.query, rival) == opposite for rival in rivals if rival != cls):
            confirmed.append(f"{r.query} is {r.result} ({r.detail})")
    level: Level = "refuted" if refuted else ("supported" if confirmed else "hypothesis")
    return Assessment(level, tuple(refuted), tuple(confirmed))


def render(results: Sequence[QueryResult]) -> str:
    lines = [f"battery_version {BATTERY_VERSION} (system-evaluated; the model cannot change it)"]
    lines += [f"- {r.query}: {r.result} ({r.detail})" for r in results]
    lines.append(
        "Expectations by cause (T/F, . = indifferent): "
        "code, configuration, dependency_change, external_dependency, infrastructure, "
        "resource_exhaustion, performance"
    )
    lines += [f"  {query}: {' '.join(_TABLE[query])}" for query in QUERIES]
    return "\n".join(lines)
