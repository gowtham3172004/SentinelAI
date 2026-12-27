"""The system prediction battery (docs/design/03 §6.3-6.5, ADR-013, ADR-0026).

Each query is a predicate over the incident's facts. It is evaluated deterministically, never
by the model, and results in ``true``, ``false`` or ``insufficient_data``.

The class expectation table says what each kind of cause predicts. A hypothesis is:
- **refuted** when a definite result contradicts what its class expects;
- **supported** only with at least one *confirmed discriminating* prediction (a result that
  matches its expectation where some rival expects the opposite) and no refutation.

This is what makes "supported" mean "a test that could have failed didn't", not "the model
cited plausible evidence". Changing the table requires a new ADR (03 §6.4).

Two versions exist. Investigations record the version they ran with, and replay uses it:
- **v1** (03 §6.4 as first written) is kept byte-for-byte, so v1 investigations replay exactly.
- **v2** (ADR-0026, current) changes three things:
  - It separates ``code_defect`` from ``regression_from_release``: only a regression predicts
    a preceding deploy.
  - It adds a *soft* expectation ``t``: a ``true`` result supports the hypothesis, a ``false``
    result does not contradict it. This is used for "the crashing code changed in the
    release", because a release that renames a field crashes an *unchanged* caller.
  - It treats missing history as ``insufficient_data`` rather than ``false``:
    - no deploy or config change ever recorded for the service;
    - too few request durations to compare latency.

Adaptations in both versions, documented here so they are never silent:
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

BATTERY_VERSION = 2  # used by new investigations; 1 is kept for replay (ADR-0026)
VERSIONS = (1, 2)
Result = Literal["true", "false", "insufficient_data"]
Expect = Literal["T", "F", "t", "."]  # t: soft (true supports, false is not evidence against)
WITHIN = timedelta(minutes=30)
# A latency comparison needs this many request durations in each window: the detector's own
# floor (DetectionConfig.latency_min_requests), so "no shift" never rests on less data than
# the detector needs to report one.
MIN_LATENCY_SAMPLES = 50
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
# v1 columns: code, configuration, dependency_change, external_dependency, infrastructure,
# resource_exhaustion, performance (03 §6.4). Rows follow QUERIES. Never edit: replay needs it.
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


# v2 columns (ADR-0026): code_defect, regression_from_release, configuration,
# dependency_change, external_dependency, infrastructure, resource_exhaustion, performance.
_TABLE_V2: dict[str, tuple[Expect, ...]] = {
    "release_correlated(primary_fp)": (".", "T", ".", ".", "F", "F", ".", "."),
    "in_suspect_range(top_in_app_frame)": ("t", "t", "F", "F", "F", "F", ".", "."),
    "precedes(error_onset, resource_onset)": ("T", "T", ".", ".", ".", ".", "F", "."),
    "config_change_precedes(30)": (".", ".", "T", ".", "F", "F", ".", "."),
    "downstream_error_share>=0.5": ("F", "F", ".", ".", "T", ".", ".", "."),
    "multi_service_errors(connection)": ("F", "F", ".", ".", ".", "T", ".", "."),
    "dependency_diff_nonempty": (".", ".", ".", "T", ".", ".", ".", "."),
    "metric_shift(p95_latency, x2)": (".", ".", ".", ".", ".", ".", ".", "T"),
}
_COLUMN_V2 = {
    _C.CODE_DEFECT: 0,
    _C.REGRESSION_FROM_RELEASE: 1,
    _C.CONFIGURATION: 2,
    _C.DEPENDENCY_CHANGE: 3,
    _C.EXTERNAL_DEPENDENCY: 4,
    _C.INFRASTRUCTURE: 5,
    _C.RESOURCE_EXHAUSTION: 6,
    _C.PERFORMANCE: 7,
}
_TABLES = {1: (_TABLE, _COLUMN), 2: (_TABLE_V2, _COLUMN_V2)}
# The classes the battery has expectations for (benchmark: wrong-class refutations).
BATTERY_CLASSES = tuple(_COLUMN_V2)


def _version(version: int) -> int:
    if version not in _TABLES:
        raise ValueError(f"unknown battery version {version}")
    return version


def expectation(query: str, cls: IncidentClass, version: int = BATTERY_VERSION) -> Expect:
    table, columns = _TABLES[_version(version)]
    column = columns.get(cls)
    return "." if column is None else table[query][column]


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
    # History, for v2 (ADR-0026). None: unknown (facts from older code); see evaluate().
    deploys_recorded: bool | None = None  # any deploy/rollback ever recorded for the service
    config_changes_recorded: bool | None = None  # any config change ever recorded
    latency_samples: tuple[int, int] | None = None  # durations: (baseline hour, incident)


@dataclass(frozen=True)
class QueryResult:
    query: str
    result: Result
    detail: str


def evaluate(facts: BatteryInput, version: int = BATTERY_VERSION) -> tuple[QueryResult, ...]:
    if _version(version) == 1:
        return _evaluate_v1(facts)
    return _evaluate_v2(facts)


def _evaluate_v1(facts: BatteryInput) -> tuple[QueryResult, ...]:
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


def _evaluate_v2(facts: BatteryInput) -> tuple[QueryResult, ...]:
    """v1, except that missing history is ``insufficient_data`` (ADR-0026 §2)."""
    v1 = {r.query: r for r in _evaluate_v1(facts)}
    deploy_history = (
        facts.deploys_recorded if facts.deploys_recorded is not None else bool(facts.deploys)
    )
    config_history = (
        facts.config_changes_recorded
        if facts.config_changes_recorded is not None
        else bool(facts.config_changes)
    )
    release, config, latency = QUERIES[0], QUERIES[3], QUERIES[7]
    if v1[release].result == "false" and not deploy_history:
        v1[release] = QueryResult(
            release, "insufficient_data", "no deploy has ever been recorded for this service"
        )
    elif v1[release].result == "false":
        v1[release] = QueryResult(
            release,
            "false",
            "no deploy in the 30 min before it was first seen (this service has deploy history)",
        )
    if v1[config].result == "false" and not config_history:
        v1[config] = QueryResult(
            config, "insufficient_data", "no config change has ever been recorded for this service"
        )
    elif v1[config].result == "false":
        v1[config] = QueryResult(
            config,
            "false",
            "no config change in the 30 min before onset (this service has config-change history)",
        )
    if facts.latency_ratio is None:
        samples = facts.latency_samples
        if samples is not None and min(samples) >= MIN_LATENCY_SAMPLES:
            v1[latency] = QueryResult(
                latency,
                "false",
                f"no latency signal fired ({samples[0]} baseline and {samples[1]} incident "
                "request durations)",
            )
        else:
            counts = (
                "request-duration counts unknown"
                if samples is None
                else f"{samples[0]} baseline and {samples[1]} incident request durations"
            )
            v1[latency] = QueryResult(
                latency,
                "insufficient_data",
                f"too few request durations to compare ({counts}; "
                f"need {MIN_LATENCY_SAMPLES} in each window)",
            )
    return tuple(v1[query] for query in QUERIES)


Level = Literal["supported", "hypothesis", "refuted"]


@dataclass(frozen=True)
class Assessment:
    level: Level
    refutations: tuple[str, ...]
    confirmations: tuple[str, ...]  # confirmed discriminating predictions
    untested: tuple[str, ...] = ()  # predictions this hypothesis makes that lacked data


def assess(
    cls: IncidentClass,
    rivals: Sequence[IncidentClass],
    results: Sequence[QueryResult],
    version: int = BATTERY_VERSION,
) -> Assessment:
    """Evidence level of one hypothesis against the battery (03 §6.5).

    - **Refutation:** a definite result opposite to a *hard* expectation (T or F). A soft
      ``t`` is never refuted.
    - **Confirmation:** a result consistent with the hypothesis that refutes at least one
      rival (the query discriminates between them).
    - **Untested:** the hypothesis expects something, but the data is missing.
    """
    refuted: list[str] = []
    confirmed: list[str] = []
    untested: list[str] = []

    def contradicts(expected: Expect, actual: str) -> bool:
        return expected in ("T", "F") and expected != actual

    for r in results:
        expected = expectation(r.query, cls, version)
        if expected == ".":
            continue
        if r.result == "insufficient_data":
            untested.append(f"{r.query} ({r.detail})")
            continue
        actual = "T" if r.result == "true" else "F"
        if contradicts(expected, actual):
            refuted.append(f"{r.query} is {r.result} ({r.detail})")
            continue
        if expected == "t" and actual == "F":
            continue  # soft: absence is not evidence either way
        if any(
            contradicts(expectation(r.query, rival, version), actual)
            for rival in rivals
            if rival != cls
        ):
            confirmed.append(f"{r.query} is {r.result} ({r.detail})")
    level: Level = "refuted" if refuted else ("supported" if confirmed else "hypothesis")
    return Assessment(level, tuple(refuted), tuple(confirmed), tuple(untested))


def render(results: Sequence[QueryResult], version: int = BATTERY_VERSION) -> str:
    if _version(version) == 2:
        return _render_v2(results)
    lines = ["battery_version 1 (system-evaluated; the model cannot change it)"]
    lines += [f"- {r.query}: {r.result} ({r.detail})" for r in results]
    lines.append(
        "Expectations by cause (T/F, . = indifferent): "
        "code, configuration, dependency_change, external_dependency, infrastructure, "
        "resource_exhaustion, performance"
    )
    lines += [f"  {query}: {' '.join(_TABLE[query])}" for query in QUERIES]
    return "\n".join(lines)


def _render_v2(results: Sequence[QueryResult]) -> str:
    lines = ["battery_version 2 (system-evaluated; the model cannot change it)"]
    lines += [f"- {r.query}: {r.result} ({r.detail})" for r in results]
    lines.append(
        "Expectations by cause (T/F = must hold, t = true supports but false does not "
        "contradict, . = indifferent; insufficient_data tests nothing): "
        "code_defect, regression_from_release, configuration, dependency_change, "
        "external_dependency, infrastructure, resource_exhaustion, performance"
    )
    lines += [f"  {query}: {' '.join(_TABLE_V2[query])}" for query in QUERIES]
    return "\n".join(lines)
