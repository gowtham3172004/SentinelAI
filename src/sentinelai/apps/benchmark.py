"""The Sentinel benchmark: real code, real failures, a real model, scored against hidden truth.

For every scenario in ``benchmarks/scenarios``:
1. Build a git repository with the release history: v1, then v2 with the fault. For a latent
   defect the bug already ships in v1.
2. Run the scenario's traffic at the deployed revision in the sandbox, producing **real** logs
   and stack traces.
3. Turn the logs into incident facts with the same parser, normaliser and deterministic
   classifier that production uses.
4. Run the full investigation graph with the configured model and the sandbox. After rate
   limits it waits and resumes from the transcript.
5. Score against the scenario's ground truth, which the model never sees. That includes a
   **hidden test** applied to the suggested fix: a fix is *correct* only if a test Sentinel did
   not write passes, and the same test fails without the fix.

Results are written as JSON (every number) and Markdown (the table to publish). Nothing in a
result is estimated: if a step did not run, it is reported as not run.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess  # nosec B404 - fixed git argv
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from sentinelai import __version__
from sentinelai.adapters.git.mirror import GitMirror
from sentinelai.adapters.sandbox.docker import DockerSandbox
from sentinelai.apps.wiring import Context
from sentinelai.config.settings import Settings
from sentinelai.domain.codeintel import FingerprintFrames, FrameRef
from sentinelai.domain.detection import (
    ChangeEvent,
    FingerprintEvidence,
    IncidentEvidence,
    Signal,
    classify,
)
from sentinelai.domain.enums import IncidentClass
from sentinelai.domain.investigation import CODE_CLASSES, ModelReport, check_report
from sentinelai.domain.llm import (
    ModelCapabilities,
    ProviderUnavailableError,
    RateLimitedError,
)
from sentinelai.domain.plaintext import parse_lines
from sentinelai.domain.predictions import (
    BATTERY_CLASSES,
    BATTERY_VERSION,
    VERSIONS,
    QueryResult,
    assess,
    evaluate,
)
from sentinelai.domain.remediation import FileEdit, RemediationError, Scope, apply_edits
from sentinelai.domain.telemetry import FieldMapping, LogRecord, SourceDefaults, normalise
from sentinelai.services.codeintel import CodeIntel
from sentinelai.services.graph import InvestigationInterrupted, SandboxSettings, investigate
from sentinelai.services.investigation import (
    FingerprintFact,
    HistoryFacts,
    IncidentFacts,
    ModelChoice,
    Outcome,
    ReleaseFact,
    SignalFact,
    battery_input,
    localize,
)
from sentinelai.services.recording import Transcript


class BenchmarkError(RuntimeError):
    pass


# --------------------------------------------------------------------------- scenarios


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    search: str
    replace: str


class Location(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    symbol: str


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["config_change"] = "config_change"
    minutes_before: float = 2.0
    changed_keys: list[str] = Field(default_factory=list)


class SandboxSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    image: str
    setup: str
    test_command: str
    tests_root: str = "tests/"


class HiddenTest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    code: str
    command: str


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[A-Z]{2,3}-\d{2}$")
    title: str
    language: Literal["python", "javascript", "typescript", "go"]
    category: Literal["code", "configuration", "infrastructure"]
    truth_class: IncidentClass
    acceptable_classes: list[IncidentClass]
    root_cause: str
    locations: list[Location] = Field(default_factory=list)
    latent: bool = False  # the bug already ships in the long-deployed release
    service: str = "app"
    source_roots: list[str]
    app_root: str = "/work"
    files: dict[str, str]
    fault: list[Edit] = Field(default_factory=list)
    trigger: str  # shell command run at the deployed revision; its output is the log
    changes: list[Change] = Field(default_factory=list)
    sandbox: SandboxSpec
    hidden_test: HiddenTest | None = None
    reference_fix: list[Edit] = Field(default_factory=list)  # proves the hidden test is fair


def load_scenarios(directory: Path, only: Sequence[str] = ()) -> list[Scenario]:
    scenarios = []
    for path in sorted(directory.glob("*.yaml")):
        scenario = Scenario.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if not only or scenario.id in only:
            scenarios.append(scenario)
    if not scenarios:
        raise BenchmarkError(f"no scenarios found in {directory}")
    return scenarios


# --------------------------------------------------------------------------- repository


def _git(cwd: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise BenchmarkError("git is not installed")
    env = {
        "GIT_AUTHOR_NAME": "bench",
        "GIT_AUTHOR_EMAIL": "bench@example.invalid",
        "GIT_COMMITTER_NAME": "bench",
        "GIT_COMMITTER_EMAIL": "bench@example.invalid",
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
    }
    out = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv
        [git, "-c", "core.autocrlf=false", "-c", "init.defaultBranch=main", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


@dataclass(frozen=True)
class Repo:
    mirror: GitMirror
    v1: str
    deployed: str  # v2, or v1 for a latent defect
    files_deployed: dict[str, str]


def build_repo(scenario: Scenario, root: Path) -> Repo:
    work = root / "work"
    work.mkdir(parents=True)
    _git(work, "init", "-q")
    baseline = dict(scenario.files)
    faulty = (
        apply_edits(baseline, [FileEdit(**e.model_dump()) for e in scenario.fault])
        if scenario.fault
        else {}
    )
    v1_files = {**baseline, **faulty} if scenario.latent else baseline
    for path, text in v1_files.items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_bytes(text.encode())
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "release v1")
    v1 = _git(work, "rev-parse", "HEAD")
    deployed, files = v1, v1_files
    if not scenario.latent and faulty:
        for path, text in faulty.items():
            (work / path).write_bytes(text.encode())
        _git(work, "commit", "-q", "-am", "release v2")
        deployed, files = _git(work, "rev-parse", "HEAD"), {**baseline, **faulty}
    mirror = GitMirror.create(str(work), root / "mirror.git")
    return Repo(mirror, v1, deployed, files)


# --------------------------------------------------------------------------- facts


def facts_from_logs(scenario: Scenario, output: str, repo: Repo) -> IncidentFacts:
    """Real logs -> incident facts, through the production parser, normaliser and classifier."""
    received = datetime.now(UTC)
    defaults = SourceDefaults(
        service=scenario.service,
        source_roots=tuple(scenario.source_roots),
        app_roots=(scenario.app_root,),
    )
    records: list[LogRecord] = []
    for raw in parse_lines(output.splitlines(), service=scenario.service):
        try:
            records.append(
                normalise(raw, mapping=FieldMapping(), defaults=defaults, received=received)
            )
        except Exception:  # noqa: S112 - malformed lines are skipped, as in production
            continue
    errors = [r for r in records if r.fingerprint is not None]
    if not errors:
        raise BenchmarkError(f"{scenario.id}: the trigger produced no error with a stack trace")
    groups: dict[str, list[LogRecord]] = defaultdict(list)
    for record in errors:
        assert record.fingerprint is not None  # noqa: S101
        groups[record.fingerprint.value].append(record)
    first_error = min(r.ts for r in errors)
    v2_at = first_error - timedelta(minutes=3)
    v1_at = first_error - timedelta(days=3)
    v1 = ReleaseFact("deploy", "v1", v1_at, repo.v1)
    v2 = ReleaseFact("deploy", "v2", v2_at, repo.deployed) if repo.deployed != repo.v1 else None
    changes = [
        ReleaseFact(
            "config_change",
            "v1" if v2 is None else "v2",
            first_error - timedelta(minutes=c.minutes_before),
            None,
            tuple(c.changed_keys),
        )
        for c in scenario.changes
    ]
    releases = tuple(sorted([v1, *([v2] if v2 else []), *changes], key=lambda r: r.at))

    fingerprints: list[FingerprintFact] = []
    frames: list[FingerprintFrames] = []
    evidence: list[FingerprintEvidence] = []
    for value, group in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        sample = group[-1]
        fp = sample.fingerprint
        assert fp is not None  # noqa: S101
        first = min(r.ts for r in group)
        stack = "\n".join(
            f"  [{'app' if f.in_app else 'lib'}] {f.path}:{f.line} in {f.function}"
            for f in sample.frames[-15:]
        )
        fingerprints.append(
            FingerprintFact(
                value,
                sample.exception_type or "Error",
                sample.exception_message or sample.message,
                len(group),
                first,
                fp.library_only,
                stack,
            )
        )
        frames.append(
            FingerprintFrames(
                value,
                len(group),
                first,
                fp.library_only,
                tuple(FrameRef(f.path, f.function, f.line, f.in_app) for f in sample.frames),
            )
        )
        evidence.append(
            FingerprintEvidence(
                value,
                sample.exception_type or "Error",
                sample.message,
                sample.innermost_in_app,
                fp.library_only,
                first,
                len(group),
                (),
            )
        )
    total = len(records) or 1
    signal = Signal(
        "ERROR_RATE",
        scenario.service,
        "all",
        first_error,
        first_error,
        len(errors) / total,
        0.0,
        {},
    )
    change_events = [
        ChangeEvent("deploy", r.version, r.at, (), r.git_sha)
        if r.kind == "deploy"
        else ChangeEvent("config_change", r.version, r.at, r.changed_keys)
        for r in releases
    ]
    prior = classify(IncidentEvidence(first_error, [signal], evidence, change_events))
    suspected = None
    if prior.suspected_change is not None and prior.suspected_change.kind == "deploy":
        suspected = next(
            (
                r
                for r in releases
                if r.kind == "deploy" and r.version == prior.suspected_change.version
            ),
            None,
        )
    title = f"{fingerprints[0].exception_type} in {scenario.service}"
    return IncidentFacts(
        incident_id=scenario.id,
        public_id=scenario.id,
        service=scenario.service,
        title=title,
        severity="sev2",
        routes=(),
        first_seen=first_error,
        detected_at=first_error + timedelta(seconds=30),
        class_prior=IncidentClass(prior.incident_class),
        prior_rule=prior.rule,
        prior_reasons=prior.reasons,
        code_patch_candidate=prior.code_patch_candidate,
        suspected_release=suspected,
        previous_release=v1 if suspected and v2 else None,
        releases=releases,
        signals=(SignalFact("ERROR_RATE", "all", first_error, len(errors) / total, 0.0),),
        fingerprints=tuple(fingerprints),
        frames=tuple(frames),
        history=_history(records, releases, first_error, first_error + timedelta(seconds=30)),
    )


def _history(
    records: Sequence[LogRecord],
    releases: Sequence[ReleaseFact],
    first_error: datetime,
    detected_at: datetime,
) -> HistoryFacts:
    """What the database loader computes (ADR-0026), from the scenario's own history."""
    timed = [r.ts for r in records if r.duration_ms is not None]
    return HistoryFacts(
        deploys_recorded=any(
            r.kind in ("deploy", "rollback") and r.at <= detected_at for r in releases
        ),
        config_changes_recorded=any(
            r.kind == "config_change" and r.at <= detected_at for r in releases
        ),
        latency_baseline_samples=sum(
            1 for t in timed if first_error - timedelta(hours=1) <= t < first_error
        ),
        latency_incident_samples=sum(1 for t in timed if first_error <= t <= detected_at),
    )


def battery_comparison(
    scenario: Scenario, facts: IncidentFacts, localization: Any
) -> dict[str, dict[str, Any]]:
    """Every battery version on the same facts, scored against the hidden truth (ADR-0026).

    - ``truth_level``: the true class against every other battery class as rivals.
    - ``wrong_refuted``: battery classes that are *not* acceptable answers and that the
      battery refutes, which measures its power to rule causes out.
    - ``truth_untested``: predictions the true class makes that lacked data.
    """
    data = battery_input(facts, localization)
    truth = scenario.truth_class
    wrong = [c for c in BATTERY_CLASSES if c not in scenario.acceptable_classes]
    comparison: dict[str, dict[str, Any]] = {}
    for version in VERSIONS:
        results = evaluate(data, version)

        def verdict(cls: IncidentClass, results: Any = results, version: int = version) -> Any:
            rivals = [c for c in BATTERY_CLASSES if c != cls]
            return assess(cls, rivals, results, version)

        truth_verdict = verdict(truth)
        comparison[f"v{version}"] = {
            "truth_class": truth.value,
            "truth_level": truth_verdict.level,
            "truth_refutations": list(truth_verdict.refutations),
            "truth_confirmations": list(truth_verdict.confirmations),
            "truth_untested": list(truth_verdict.untested),
            "wrong_refuted": [c.value for c in wrong if verdict(c).level == "refuted"],
            "wrong_total": len(wrong),
            "results": {r.query: r.result for r in results},
        }
    return comparison


# --------------------------------------------------------------------------- scoring


@dataclass
class Result:
    id: str
    language: str
    category: str
    title: str
    status: str = "ok"  # ok | error
    error: str = ""
    mode: str = ""
    predicted_class: str = ""
    class_correct: bool = False
    root_cause_correct: bool = False
    top1: bool | None = None
    top3: bool | None = None
    model_location_correct: bool | None = None
    evidence_level: str | None = None
    reproduction: str | None = None
    fix_status: str | None = None
    fix_correct: bool | None = None  # hidden test passes with the fix
    hidden_test_valid: bool | None = None  # hidden test fails without the fix
    citations_total: int = 0
    citations_invalid: int = 0
    model_reports: int = 0
    model_reports_rejected: int = 0
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    resumes: int = 0
    notes: list[str] = field(default_factory=list)
    # Both battery versions on this scenario's facts (ADR-0026): {"v1": {...}, "v2": {...}}.
    battery: dict[str, dict[str, Any]] = field(default_factory=dict)


def _path_matches(location: str | None, truth: Sequence[Location]) -> bool:
    if not location:
        return False
    path = location.split(":", 1)[0].strip().lstrip("./")
    return any(path == t.path or path.endswith("/" + t.path) for t in truth)


def _citation_stats(transcript: Transcript, outcome: Outcome) -> tuple[int, int, int, int]:
    """(citations, invalid citations, model reports, rejected reports) over every model output."""
    ids = outcome.bundle.ids
    battery = [QueryResult(r["query"], r["result"], r["detail"]) for r in outcome.report.battery]  # type: ignore[arg-type]
    total = invalid = reports = rejected = 0
    for call in transcript.model_calls:
        content = str(call.get("result", {}).get("content", ""))
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            continue
        cited = [c.get("evidence_id") for c in data.get("citations", []) if isinstance(c, dict)]
        for h in data.get("hypotheses", []) if isinstance(data.get("hypotheses"), list) else []:
            cited += [c.get("evidence_id") for c in h.get("citations", []) if isinstance(c, dict)]
        total += len(cited)
        invalid += sum(1 for c in cited if c not in ids)
        if "hypotheses" in data:
            reports += 1
            try:
                report = ModelReport.model_validate(data)
            except ValueError:
                rejected += 1
                continue
            if check_report(report, outcome.bundle, None).errors:
                rejected += 1
                continue
            chosen = next((h for h in report.hypotheses if h.key == report.conclusion_key), None)
            if chosen is not None:
                rivals = [h.incident_class for h in report.hypotheses if h.key != chosen.key]
                if assess(chosen.incident_class, rivals, battery).level == "refuted":
                    rejected += 1  # the graph rejects a conclusion the battery refutes
    return total, invalid, reports, rejected


def score(
    scenario: Scenario,
    outcome: Outcome,
    result: Result,
    hidden: Callable[[dict[str, str]], bool] | None,
    deployed_files: dict[str, str],
) -> None:
    report = outcome.report
    result.mode = report.mode
    result.predicted_class = report.incident_class
    result.class_correct = IncidentClass(report.incident_class) in scenario.acceptable_classes
    candidates = [c.location for c in report.candidates]
    if scenario.locations:
        result.top1 = bool(candidates) and _path_matches(candidates[0], scenario.locations)
        result.top3 = any(_path_matches(c, scenario.locations) for c in candidates[:3])
        chosen = next((h for h in report.hypotheses if h.key == report.conclusion_key), None)
        if chosen is not None and chosen.location:
            result.model_location_correct = _path_matches(chosen.location, scenario.locations)
    location_ok = (
        result.model_location_correct
        if result.model_location_correct is not None
        else bool(result.top1)
    )
    is_code = scenario.truth_class in CODE_CLASSES
    result.root_cause_correct = result.class_correct and (location_ok if is_code else True)
    result.evidence_level = report.evidence_level
    result.reproduction = (report.reproduction or {}).get("status") if report.reproduction else None  # type: ignore[assignment]
    fix = report.fix or {}
    result.fix_status = str(fix["status"]) if fix else None
    edits = fix.get("edits") if fix else None
    if hidden is not None and is_code:
        result.hidden_test_valid = not hidden({})
        if isinstance(edits, (list, tuple)) and edits:
            try:
                changed = apply_edits(deployed_files, [FileEdit(**e) for e in edits])
                result.fix_correct = hidden(changed)
            except RemediationError as exc:
                result.fix_correct = False
                result.notes.append(f"fix did not apply: {exc}")
    total, invalid, reports, rejected = _citation_stats(outcome.transcript, outcome)
    result.citations_total, result.citations_invalid = total, invalid
    result.model_reports, result.model_reports_rejected = reports, rejected
    result.model_calls = len(outcome.transcript.model_calls)
    result.input_tokens = outcome.usage.input_tokens
    result.output_tokens = outcome.usage.output_tokens


# --------------------------------------------------------------------------- run


@dataclass(frozen=True)
class RunConfig:
    provider: str | None
    model: str | None
    sandbox: bool = True
    max_prompt_chars: int = 24_000
    max_waits: int = 12


def _model(settings: Settings, config: RunConfig) -> tuple[ModelChoice | None, Any]:
    if not config.provider or not config.model:
        return None, None
    ctx = Context(settings)
    spec = next(
        (m for m in ctx.registry.models_for(config.provider) if m.model == config.model), None
    )
    provider = ctx.provider(config.provider)
    choice = ModelChoice(
        provider,
        config.model,
        spec.capabilities if spec else ModelCapabilities(),
        config.max_prompt_chars,
        settings.llm_max_output_tokens,
    )
    return choice, provider


def run_scenario(
    scenario: Scenario, settings: Settings, config: RunConfig, log: Callable[[str], None] = print
) -> Result:
    result = Result(scenario.id, scenario.language, scenario.category, scenario.title)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"sentinel-bench-{scenario.id}-") as tmp:
        try:
            repo = build_repo(scenario, Path(tmp))
            box = DockerSandbox.from_command(
                scenario.sandbox.image,
                settings.sandbox_docker,
                docker_host=settings.sandbox_docker_host,
                runtime=settings.sandbox_runtime,
            )
            archive, _ = repo.mirror.archive(repo.deployed)
            environment = box.prepare(repo.deployed, archive, scenario.sandbox.setup)
            traffic = box.run(environment, {}, scenario.trigger, timeout_s=180)
            facts = facts_from_logs(scenario, traffic.output, repo)
            result.battery = battery_comparison(
                scenario, facts, localize(facts, CodeIntel(repo.mirror))
            )
            log(
                f"  {scenario.id}: {len(facts.fingerprints)} fingerprint(s), prior "
                f"{facts.class_prior.value} ({facts.prior_rule})"
            )

            def hidden(changed: dict[str, str]) -> bool:
                test = scenario.hidden_test
                assert test is not None  # noqa: S101
                files = {p: t.encode() for p, t in changed.items()}
                files[test.path] = test.code.encode()
                return box.run(environment, files, test.command, timeout_s=180).exit_code == 0

            sandbox = None
            if config.sandbox:
                sandbox = SandboxSettings(
                    box,
                    scenario.sandbox.setup,
                    scenario.sandbox.test_command,
                    None,
                    scenario.sandbox.tests_root,
                    180.0,
                    Scope(),
                )
            outcome = asyncio.run(
                _investigate(
                    facts,
                    CodeIntel(repo.mirror),
                    settings=settings,
                    config=config,
                    sandbox=sandbox,
                    result=result,
                    log=log,
                )
            )
            score(
                scenario,
                outcome,
                result,
                hidden if scenario.hidden_test else None,
                repo.files_deployed,
            )
        except Exception as exc:
            result.status, result.error = "error", f"{type(exc).__name__}: {exc}"[:500]
    result.seconds = round(time.monotonic() - started, 1)
    return result


async def _investigate(
    facts: IncidentFacts,
    codeintel: CodeIntel,
    *,
    settings: Settings,
    config: RunConfig,
    sandbox: SandboxSettings | None,
    result: Result,
    log: Callable[[str], None],
) -> Outcome:
    model, provider = _model(settings, config)
    partial: Transcript | None = None
    try:
        for attempt in range(config.max_waits + 1):
            try:
                return await investigate(
                    facts, codeintel=codeintel, model=model, sandbox=sandbox, replay=partial
                )
            except InvestigationInterrupted as stopped:
                cause = stopped.cause
                if not isinstance(cause, RateLimitedError | ProviderUnavailableError):
                    raise
                hint = getattr(cause, "retry_after_s", None)  # Gemini sends none: back off
                wait = min(max(hint or 30.0 * 2 ** min(attempt, 4), 5.0), 300.0)
                log(f"  {facts.public_id}: {type(cause).__name__}; resuming in {wait:.0f}s")
                result.resumes += 1
                partial = stopped.transcript
                await asyncio.sleep(wait)
        raise BenchmarkError("gave up after repeated rate limits")
    finally:
        if provider is not None:
            await provider.aclose()


# --------------------------------------------------------------------------- report


def _rate(values: Sequence[bool | None]) -> str:
    known = [v for v in values if v is not None]
    return f"{sum(known)}/{len(known)} ({100 * sum(known) / len(known):.0f}%)" if known else "n/a"


def summarize(results: Sequence[Result], config: RunConfig) -> dict[str, Any]:
    ok = [r for r in results if r.status == "ok"]
    code = [r for r in ok if r.category == "code"]
    citations = sum(r.citations_total for r in ok)
    return {
        "scenarios": len(results),
        "completed": len(ok),
        "errors": [f"{r.id}: {r.error}" for r in results if r.status != "ok"],
        "root_cause_accuracy": _rate([r.root_cause_correct for r in ok]),
        "class_accuracy": _rate([r.class_correct for r in ok]),
        "localization_top1": _rate([r.top1 for r in code]),
        "localization_top3": _rate([r.top3 for r in code]),
        "model_location_accuracy": _rate([r.model_location_correct for r in code]),
        "reproduction_success": _rate(
            [r.reproduction == "reproduced" if r.reproduction else None for r in code]
        )
        if config.sandbox
        else "not run",
        "fix_verified_by_sentinel": _rate(
            [r.fix_status == "verified" if r.fix_status else False for r in code]
        )
        if config.sandbox
        else "not run",
        "fix_correct_hidden_test": _rate(
            [
                r.fix_correct if r.fix_correct is not None else False
                for r in code
                if r.hidden_test_valid
            ]
        ),
        "citation_validity": (
            f"{citations - sum(r.citations_invalid for r in ok)}/{citations} "
            f"({100 * (citations - sum(r.citations_invalid for r in ok)) / citations:.1f}%)"
            if citations
            else "n/a"
        ),
        "model_reports_rejected": f"{sum(r.model_reports_rejected for r in ok)}/"
        f"{sum(r.model_reports for r in ok)}",
        "deterministic_fallbacks": sum(1 for r in ok if r.mode != "llm"),
        "median_seconds": sorted(r.seconds for r in ok)[len(ok) // 2] if ok else None,
        "tokens_in": sum(r.input_tokens for r in ok),
        "tokens_out": sum(r.output_tokens for r in ok),
        "model_calls": sum(r.model_calls for r in ok),
        "rate_limit_resumes": sum(r.resumes for r in ok),
        **_battery_summary(results),
    }


def _battery_summary(results: Sequence[Result]) -> dict[str, str]:
    """Battery v1 vs v2 on the same facts. Model-independent, so it covers every scenario
    whose real failure was triggered, even when the model run itself did not complete."""
    scored = [r for r in results if r.battery]
    summary: dict[str, str] = {}
    for version in (f"v{v}" for v in VERSIONS):
        rows = [r.battery[version] for r in scored if version in r.battery]
        if not rows:
            continue
        wrong = sum(len(b["wrong_refuted"]) for b in rows)
        wrong_total = sum(b["wrong_total"] for b in rows)
        summary[f"battery_{version}_true_cause_refuted"] = (
            f"{sum(b['truth_level'] == 'refuted' for b in rows)}/{len(rows)}"
        )
        summary[f"battery_{version}_true_cause_supported"] = (
            f"{sum(b['truth_level'] == 'supported' for b in rows)}/{len(rows)}"
        )
        summary[f"battery_{version}_wrong_classes_refuted"] = (
            f"{wrong}/{wrong_total} ({100 * wrong / wrong_total:.0f}%)" if wrong_total else "n/a"
        )
        summary[f"battery_{version}_true_cause_untested_predictions"] = (
            f"{sum(len(b['truth_untested']) for b in rows)} across {len(rows)} scenarios"
        )
    return summary


def result_name(config: RunConfig) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return (
        f"{stamp}-{config.provider or 'deterministic'}-{(config.model or 'none').replace('/', '_')}"
    )


def load_results(path: Path) -> list[Result]:
    """Results of an earlier (possibly interrupted) run, to resume it."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return [Result(**r) for r in data.get("results", [])]


def write_results(results: Sequence[Result], config: RunConfig, out: Path,
                  name: str | None = None) -> tuple[Path, Path]:  # fmt: skip
    """Write (or rewrite) the JSON and Markdown results; safe to call after every scenario."""
    out.mkdir(parents=True, exist_ok=True)
    name = name or result_name(config)
    stamp = name.split("-", 1)[0]
    summary = summarize(results, config)
    meta = {
        "sentinel_version": __version__,
        "battery_version": BATTERY_VERSION,
        "provider": config.provider,
        "model": config.model,
        "sandbox": config.sandbox,
        "max_prompt_chars": config.max_prompt_chars,
        "finished_at": stamp,
    }
    json_path = out / f"{name}.json"
    json_path.write_text(
        json.dumps(
            {"meta": meta, "summary": summary, "results": [asdict(r) for r in results]}, indent=2
        ),
        encoding="utf-8",
    )
    lines = [
        f"# Sentinel benchmark: {config.provider or 'no model'} {config.model or ''}",
        "",
        f"Sentinel {__version__}, battery v{BATTERY_VERSION}, sandbox "
        f"{'on' if config.sandbox else 'off'}, {stamp}. Raw data: `{json_path.name}`.",
        "",
        "| Metric | Result |",
        "|---|---|",
    ]
    lines += [f"| {k.replace('_', ' ')} | {v} |" for k, v in summary.items() if k != "errors"]
    if summary["errors"]:
        lines += ["", "Errors:", *[f"- {e}" for e in summary["errors"]]]
    lines += [
        "",
        "| Scenario | Lang | Kind | Class | Root cause | Top-3 | Repro | Fix (Sentinel) "
        "| Fix (hidden test) | Level | Calls | Tokens in/out | s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    def mark(value: bool | None) -> str:
        return "n/a" if value is None else ("yes" if value else "no")

    for r in results:
        if r.status != "ok":
            lines.append(
                f"| {r.id} | {r.language} | {r.category} | error: {r.error[:60]} "
                "| | | | | | | | | |"
            )
            continue
        lines.append(
            f"| {r.id} | {r.language} | {r.category} | {r.predicted_class} | "
            f"{mark(r.root_cause_correct)} | {mark(r.top3)} | {r.reproduction or '-'} | "
            f"{r.fix_status or '-'} | {mark(r.fix_correct)} | {r.evidence_level or '-'} | "
            f"{r.model_calls} | {r.input_tokens}/{r.output_tokens} | {r.seconds:.0f} |"
        )
    lines += _battery_table(results)
    md_path = out / f"{name}.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path


def _battery_table(results: Sequence[Result]) -> list[str]:
    scored = [r for r in results if r.battery]
    if not scored:
        return []
    lines = [
        "",
        "## Prediction battery v1 vs v2 (same facts)",
        "",
        "Level of the true cause against all other causes; wrong causes ruled out; "
        "predictions the true cause makes that lacked data.",
        "",
        "| Scenario | True cause | v1 level | v2 level | v1 wrong refuted | v2 wrong refuted "
        "| v2 untested |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in scored:
        one, two = r.battery.get("v1", {}), r.battery.get("v2", {})
        truth = next(iter(r.battery.values())).get("truth_class", "")
        lines.append(
            f"| {r.id} | {truth} | {one.get('truth_level', '-')} | {two.get('truth_level', '-')} "
            f"| {len(one.get('wrong_refuted', []))}/{one.get('wrong_total', 0)} "
            f"| {len(two.get('wrong_refuted', []))}/{two.get('wrong_total', 0)} "
            f"| {len(two.get('truth_untested', []))} |"
        )
    return lines


def validate_scenario(scenario: Scenario, settings: Settings) -> list[str]:
    """Problems with a scenario itself (empty list: the scenario is sound).

    The traffic must produce an error with a stack trace. For code defects, the ground-truth
    function must appear in it, and the hidden test must fail on the deployed code and pass
    with the reference fix.
    """
    problems: list[str] = []
    with tempfile.TemporaryDirectory(prefix=f"sentinel-validate-{scenario.id}-") as tmp:
        repo = build_repo(scenario, Path(tmp))
        box = DockerSandbox.from_command(
            scenario.sandbox.image,
            settings.sandbox_docker,
            docker_host=settings.sandbox_docker_host,
            runtime=settings.sandbox_runtime,
        )
        archive, _ = repo.mirror.archive(repo.deployed)
        environment = box.prepare(repo.deployed, archive, scenario.sandbox.setup)
        traffic = box.run(environment, {}, scenario.trigger, timeout_s=180)
        try:
            facts = facts_from_logs(scenario, traffic.output, repo)
        except BenchmarkError as exc:
            return [f"{exc}; output: {traffic.output[-800:]}"]
        functions = {f.function.rsplit(".", 1)[-1] for fp in facts.frames for f in fp.frames}
        # Locations are alternatives (where a correct fix may go). At least one must be on the
        # stack, or the failure would not point at the code at all.
        symbols = [loc.symbol.rsplit(".", 1)[-1] for loc in scenario.locations]
        if symbols and not any(symbol in functions for symbol in symbols):
            problems.append(f"none of {symbols} is in a stack trace ({sorted(functions)})")
        test = scenario.hidden_test
        if scenario.truth_class in CODE_CLASSES:
            if test is None or not scenario.reference_fix:
                return [*problems, "a code scenario needs hidden_test and reference_fix"]
            files = {test.path: test.code.encode()}
            if box.run(environment, files, test.command, timeout_s=180).exit_code == 0:
                problems.append("the hidden test passes without a fix")
            fixed = apply_edits(
                repo.files_deployed, [FileEdit(**e.model_dump()) for e in scenario.reference_fix]
            )
            files.update({p: t.encode() for p, t in fixed.items()})
            run = box.run(environment, files, test.command, timeout_s=180)
            if run.exit_code != 0:
                problems.append(
                    f"the hidden test fails with the reference fix: {run.output[-600:]}"
                )
    return problems
