"""The investigation graph end to end: scripted model, real code, fake sandbox."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from sentinelai.domain.enums import IncidentClass
from sentinelai.domain.remediation import SandboxError, SandboxResult
from sentinelai.services.codeintel import CodeIntel
from sentinelai.services.graph import SandboxSettings, investigate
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


async def test_non_code_cause_gets_no_code_fix(repo: Any) -> None:
    infra = {**GOOD, "conclusion_key": "H2", "hypotheses": [
        {**GOOD["hypotheses"][0], "verdict": "rejected"},
        {**GOOD["hypotheses"][1], "verdict": "supported", "incident_class": "infrastructure",
         "remediation": "infra_escalation",
         "citations": [{"evidence_id": "E-4", "stance": "supports"}]},
    ]}  # fmt: skip
    model = FakeModel(infra)
    sandbox = FakeSandbox()
    outcome = await investigate(facts(repo, cls=IncidentClass.INFRASTRUCTURE),
                                codeintel=CodeIntel(repo.mirror), model=choice(model),
                                sandbox=settings(sandbox))  # fmt: skip
    assert outcome.report.outcome == "report_only"
    assert outcome.report.fix is None
    assert sandbox.runs == []
    assert len(model.requests) == 1


async def test_fix_citing_unknown_evidence_is_rejected(repo: Any) -> None:
    invented = {**FIX, "citations": [{"evidence_id": "E-99", "stance": "supports"}]}
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror),
                                model=choice(FakeModel(GOOD, invented, invented)))  # fmt: skip
    assert outcome.report.fix is not None
    assert outcome.report.fix["status"] == "rejected"
    assert "E-99" in str(outcome.report.fix["detail"])
