"""The investigation graph end to end: scripted model, real code, fake sandbox."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from sentinelai.apps.benchmark import _citation_stats
from sentinelai.domain.enums import IncidentClass
from sentinelai.domain.remediation import SandboxError, SandboxResult
from sentinelai.services.codeintel import CodeIntel
from sentinelai.services.graph import InvestigationInterrupted, SandboxSettings, investigate
from sentinelai.services.investigation import facts_from_json
from sentinelai.services.recording import ReplayDivergence, Transcript
from tests.codeintel_repo import build
from tests.unit.services.test_investigation import GOOD, FakeModel, choice, facts

REPRO = {"test_path": "tests/test_repro.py",
         "test_code": "from app.orders import normalize\n\ndef test_none():\n    normalize(None)\n",
         "expected_exception": "AttributeError", "rationale": "Orders without a note."}  # fmt: skip
FIX = {"summary": "Restore the None guard",
       "edits": [{"path": "app/orders.py", "search": "def normalize(note):\n",
                  "replace": "def normalize(note):\n    if note is None:\n        return None\n"}],
       "rationale": "None notes are valid (E-3).",
       "citations": [{"evidence_id": "E-3", "stance": "supports"}]}  # fmt: skip
FAILING = "E   AttributeError: 'NoneType' object has no attribute 'strip'\n  in normalize"


class FakeSandbox:
    """Fails the reproduction test until the fix is present; records every run."""

    def __init__(self, *, prepare_error: bool = False, fix_works: bool = True) -> None:
        self.prepared: list[str] = []
        self.runs: list[tuple[dict[str, bytes], str]] = []
        self.prepare_error = prepare_error
        self.fix_works = fix_works

    def prepare(self, revision: str, archive: bytes, setup: str) -> str:
        if self.prepare_error:
            raise SandboxError("pip install failed")
        assert archive[:100]  # a real tar from the mirror
        self.prepared.append(revision)
        return "env-1"

    def run(self, environment: str, files: Mapping[str, bytes], command: str, *,
            timeout_s: float) -> SandboxResult:  # fmt: skip
        self.runs.append((dict(files), command))
        fixed = b"if note is None" in files.get("app/orders.py", b"") and self.fix_works
        return SandboxResult(0, "1 passed", seconds=0.5) if fixed else \
            SandboxResult(1, FAILING, seconds=0.4)  # fmt: skip


class AlwaysPasses(FakeSandbox):
    """A test that never fails, so the failure is never reproduced."""

    def run(self, environment: str, files: Mapping[str, bytes], command: str, *,
            timeout_s: float) -> SandboxResult:  # fmt: skip
        self.runs.append((dict(files), command))
        return SandboxResult(0, "1 passed")


def settings(sandbox: Any, **kw: Any) -> SandboxSettings:
    return SandboxSettings(sandbox, "pip install pytest", "python -m pytest {test}", **kw)


@pytest.fixture
def repo(tmp_path: Path) -> Any:
    return build(tmp_path)


async def test_full_path_reproduces_fixes_and_verifies(repo: Any) -> None:
    model = FakeModel(GOOD, REPRO, FIX)
    sandbox = FakeSandbox()
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(model), sandbox=settings(sandbox))  # fmt: skip
    report = outcome.report
    assert report.reproduction is not None
    assert report.reproduction["status"] == "reproduced"
    assert report.fix is not None
    assert report.fix["status"] == "verified"
    assert "+    if note is None:" in str(report.fix["diff"])
    assert sandbox.prepared == [repo.v2]
    repro_run, verify_run = sandbox.runs
    assert set(repro_run[0]) == {"tests/test_repro.py"}
    assert set(verify_run[0]) == {"tests/test_repro.py", "app/orders.py"}
    assert repro_run[1] == "python -m pytest tests/test_repro.py"
    assert outcome.usage.input_tokens == 300  # three model calls


async def test_regression_command_runs_with_verification(repo: Any) -> None:
    sandbox = FakeSandbox()
    regression = settings(sandbox, regression_command="python -m pytest -q")
    await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                      model=choice(FakeModel(GOOD, REPRO, FIX)), sandbox=regression)  # fmt: skip
    assert sandbox.runs[-1][1].endswith("&& python -m pytest -q")


async def test_failed_reproduction_retries_once_then_suggests_unverified_fix(repo: Any) -> None:
    wrong = {**REPRO, "test_path": "app/test_bad.py"}  # outside tests/: rejected
    model = FakeModel(GOOD, wrong, {**REPRO, "test_path": "tests/test_other.py"}, FIX)
    sandbox = AlwaysPasses()
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(model), sandbox=settings(sandbox))  # fmt: skip
    assert outcome.report.reproduction is not None
    assert outcome.report.reproduction["status"] == "not_reproduced"
    assert outcome.report.fix is not None
    assert outcome.report.fix["status"] == "unverified"
    assert any("reproduction: not_reproduced" in w for w in outcome.report.warnings)


async def test_bad_fix_is_retried_and_failed_verification_reported(repo: Any) -> None:
    bad = {**FIX, "edits": [{"path": "app/orders.py", "search": "nope", "replace": "x"}]}
    sandbox = FakeSandbox(fix_works=False)
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(FakeModel(GOOD, REPRO, bad, FIX)),
                                sandbox=settings(sandbox))  # fmt: skip
    fix = outcome.report.fix
    assert fix is not None
    assert fix["status"] == "failed_verification"
    assert "still fails" in str(fix["detail"])


async def test_sandbox_setup_failure_still_suggests_a_fix(repo: Any) -> None:
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(FakeModel(GOOD, FIX)),
                                sandbox=settings(FakeSandbox(prepare_error=True)))  # fmt: skip
    assert outcome.report.reproduction is not None
    assert outcome.report.reproduction["status"] == "error"
    assert outcome.report.fix is not None
    assert outcome.report.fix["status"] == "unverified"


async def test_without_sandbox_the_fix_is_unverified(repo: Any) -> None:
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(FakeModel(GOOD, FIX)))  # fmt: skip
    assert outcome.report.reproduction is None
    assert outcome.report.fix is not None
    assert outcome.report.fix["status"] == "unverified"


INFRA = {**GOOD, "conclusion_key": "H2", "hypotheses": [
    {**GOOD["hypotheses"][0], "verdict": "rejected"},
    {**GOOD["hypotheses"][1], "verdict": "supported", "incident_class": "infrastructure",
     "remediation": "infra_escalation",
     "citations": [{"evidence_id": "E-4", "stance": "supports"}]},
]}  # fmt: skip


def outage(repo: Any) -> Any:
    """A database outage: connection errors in library code, no recent deploy."""
    base = facts(repo, cls=IncidentClass.INFRASTRUCTURE, candidate=False)
    old = replace(base.releases[0], at=base.first_seen - timedelta(days=2))
    fp = replace(base.fingerprints[0], exception_type="psycopg.OperationalError",
                 message="connection refused", library_only=True,
                 stack="  [lib] site-packages/psycopg/connection.py:90 in connect")  # fmt: skip
    return replace(base, releases=(old,), suspected_release=None, fingerprints=(fp,), frames=())


async def test_non_code_cause_gets_no_code_fix(repo: Any) -> None:
    model = FakeModel(INFRA)
    sandbox = FakeSandbox()
    outcome = await investigate(outage(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(model), sandbox=settings(sandbox))  # fmt: skip
    assert outcome.report.outcome == "report_only"
    assert outcome.report.fix is None
    assert sandbox.runs == []
    assert len(model.requests) == 1
    assert outcome.report.evidence_level == "supported"  # multi_service_errors(connection) is true


async def test_conclusion_refuted_by_the_battery_is_rejected(repo: Any) -> None:
    """Infrastructure contradicts a fresh deploy and changed code: one repair, then fallback."""
    model = FakeModel(INFRA, INFRA)
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(model))  # fmt: skip
    assert len(model.requests) == 2
    assert outcome.report.mode == "deterministic"
    assert any("refuted by the system prediction battery" in w for w in outcome.report.warnings)
    results = {r["query"]: r["result"] for r in outcome.report.battery}
    assert results["release_correlated(primary_fp)"] == "true"
    assert results["in_suspect_range(top_in_app_frame)"] == "true"
    # The benchmark counts battery-refuted reports as rejected, like the graph does.
    _, _, reports, rejected = _citation_stats(outcome.transcript, outcome)
    assert (reports, rejected) == (2, 2)


async def test_report_carries_battery_and_levels(repo: Any) -> None:
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(FakeModel(GOOD, REPRO, FIX)),
                                sandbox=settings(FakeSandbox()))  # fmt: skip
    report = outcome.report
    assert report.levels is not None
    assert report.levels["H1"]["level"] == "supported"
    assert report.levels["H2"]["level"] == "refuted"  # configuration: change came after onset
    assert report.evidence_level == "verified"
    assert any(i.kind == "prediction_result" for i in outcome.bundle.items)


async def test_fix_citing_unknown_evidence_is_rejected(repo: Any) -> None:
    invented = {**FIX, "citations": [{"evidence_id": "E-99", "stance": "supports"}]}
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(FakeModel(GOOD, invented, invented)))  # fmt: skip
    assert outcome.report.fix is not None
    assert outcome.report.fix["status"] == "rejected"
    assert "E-99" in str(outcome.report.fix["detail"])


class NoSandbox(FakeSandbox):
    """Fails the test if a strict replay ever reaches the real sandbox."""

    def prepare(self, revision: str, archive: bytes, setup: str) -> str:
        raise AssertionError("strict replay must not prepare a sandbox")

    def run(self, environment: str, files: Mapping[str, bytes], command: str, *,
            timeout_s: float) -> SandboxResult:  # fmt: skip
        raise AssertionError("strict replay must not run the sandbox")


@pytest.mark.at("AT-WF-06")
async def test_strict_replay_reproduces_the_report_exactly(repo: Any) -> None:
    original = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                 model=choice(FakeModel(GOOD, REPRO, FIX)),
                                 sandbox=settings(FakeSandbox()))  # fmt: skip
    transcript = Transcript.from_json(original.transcript.to_json())
    assert len(transcript.model_calls) == 3
    assert len(transcript.sandbox_calls) == 3  # prepare, reproduce, verify
    replayed = await investigate(facts_from_json(transcript.facts),
                                 codeintel=CodeIntel(repo.mirror),
                                 model=choice(FakeModel()), sandbox=settings(NoSandbox()),
                                 replay=transcript, strict=True)  # fmt: skip
    assert replayed.report.to_json() == original.report.to_json()
    assert replayed.bundle.sha256 == original.bundle.sha256


async def test_strict_replay_detects_divergence(repo: Any) -> None:
    original = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                 model=choice(FakeModel(GOOD, FIX)))  # fmt: skip
    changed = replace(facts(repo), title="something else")
    with pytest.raises(InvestigationInterrupted) as stopped:
        await investigate(changed, codeintel=CodeIntel(repo.mirror), model=choice(FakeModel()),
                          replay=original.transcript, strict=True)  # fmt: skip
    assert isinstance(stopped.value.cause, ReplayDivergence)


@pytest.mark.at("AT-WF-03")
async def test_resume_does_not_repeat_model_calls(repo: Any) -> None:
    from sentinelai.domain.llm import RateLimitedError  # noqa: PLC0415

    first = FakeModel(GOOD, RateLimitedError("slow down"))  # report ok, then rate-limited
    with pytest.raises(InvestigationInterrupted) as stopped:
        await investigate(facts(repo), codeintel=CodeIntel(repo.mirror), model=choice(first),
                          sandbox=settings(FakeSandbox()))  # fmt: skip
    partial = stopped.value.transcript
    assert len(partial.model_calls) == 1
    second = FakeModel(REPRO, FIX)  # only what is left
    sandbox = FakeSandbox()
    resumed = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(second), sandbox=settings(sandbox),
                                replay=partial)  # fmt: skip
    assert len(second.requests) == 2  # the first (report) call was not paid for again
    assert resumed.report.fix is not None
    assert resumed.report.fix["status"] == "verified"
    assert len(resumed.transcript.model_calls) == 3


async def test_tracing_cannot_be_switched_on_by_the_environment(
    repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Evidence and code must never reach LangSmith, even if the environment asks for it."""
    import langsmith  # noqa: PLC0415

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a LangSmith client was created")

    monkeypatch.setattr(langsmith.Client, "__init__", refuse)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2-not-a-real-key")
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(FakeModel(GOOD, FIX)))  # fmt: skip
    assert outcome.report.mode == "llm"
    import os  # noqa: PLC0415

    assert os.environ["LANGSMITH_TRACING"] == "false"


# --------------------------------------------------------------- battery versions (ADR-0026)


def _as_recorded_before_v2(transcript: Transcript) -> Transcript:
    """A transcript as 0.2.0-dev recorded it: facts without battery_version or history."""
    data = transcript.to_json()
    data["facts"] = {
        k: v for k, v in data["facts"].items() if k not in ("battery_version", "history")
    }
    return Transcript.from_json(data)


async def test_v1_transcript_replays_identically_under_v1(repo: Any) -> None:
    original = await investigate(replace(facts(repo), battery_version=1),
                                 codeintel=CodeIntel(repo.mirror),
                                 model=choice(FakeModel(GOOD, REPRO, FIX)),
                                 sandbox=settings(FakeSandbox()))  # fmt: skip
    old = _as_recorded_before_v2(original.transcript)
    restored = facts_from_json(old.facts)
    assert restored.battery_version == 1  # no version field: recorded before v2
    replayed = await investigate(restored, codeintel=CodeIntel(repo.mirror),
                                 model=choice(FakeModel()), sandbox=settings(NoSandbox()),
                                 replay=old, strict=True)  # fmt: skip
    assert replayed.report.to_json() == original.report.to_json()
    # A v1 report has exactly the pre-v2 shape: no version key, no "untested" lists.
    assert "battery_version" not in replayed.report.to_json()
    assert all("untested" not in level for level in (replayed.report.levels or {}).values())


async def test_v1_transcript_cannot_replay_under_v2(repo: Any) -> None:
    """Why the version is kept: the battery text is part of the model prompt."""
    original = await investigate(replace(facts(repo), battery_version=1),
                                 codeintel=CodeIntel(repo.mirror),
                                 model=choice(FakeModel(GOOD, FIX)))  # fmt: skip
    old = _as_recorded_before_v2(original.transcript)
    as_v2 = replace(facts_from_json(old.facts), battery_version=2)
    with pytest.raises(InvestigationInterrupted) as stopped:
        await investigate(as_v2, codeintel=CodeIntel(repo.mirror), model=choice(FakeModel()),
                          replay=old, strict=True)  # fmt: skip
    assert isinstance(stopped.value.cause, ReplayDivergence)
    assert "recorded v1, requested v2" in str(stopped.value.cause)


async def test_v2_report_states_its_version_and_untested_predictions(repo: Any) -> None:
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(FakeModel(GOOD, REPRO, FIX)),
                                sandbox=settings(FakeSandbox()))  # fmt: skip
    report = outcome.report
    assert report.battery_version == 2
    assert outcome.transcript.facts["battery_version"] == 2
    assert all("untested" in level for level in (report.levels or {}).values())
    replayed = await investigate(facts_from_json(outcome.transcript.facts),
                                 codeintel=CodeIntel(repo.mirror),
                                 model=choice(FakeModel()), sandbox=settings(NoSandbox()),
                                 replay=outcome.transcript, strict=True)  # fmt: skip
    assert replayed.report.to_json() == report.to_json()
