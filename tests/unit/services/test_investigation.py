"""Investigation service with a scripted fake model (no network, no database)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sentinelai.domain.codeintel import FingerprintFrames, FrameRef
from sentinelai.domain.enums import IncidentClass
from sentinelai.domain.llm import (
    AuthenticationError,
    CompletionRequest,
    CompletionResult,
    RateLimitedError,
    Usage,
)
from sentinelai.services.codeintel import CodeIntel
from sentinelai.services.graph import InvestigationInterrupted, investigate
from sentinelai.services.investigation import (
    FingerprintFact,
    IncidentFacts,
    ModelChoice,
    ReleaseFact,
    SignalFact,
    render_prompt,
)
from tests.codeintel_repo import Repo, build

T0 = datetime(2026, 11, 1, 10, 3, tzinfo=UTC)


def facts(repo: Repo | None = None, cls: IncidentClass = IncidentClass.REGRESSION_FROM_RELEASE,
          candidate: bool = True) -> IncidentFacts:  # fmt: skip
    deployed = ReleaseFact("deploy", "v2", T0 - timedelta(minutes=3), repo.v2 if repo else None)
    previous = ReleaseFact("deploy", "v1", T0 - timedelta(days=1), repo.v1 if repo else None)
    frames = (FrameRef("app/orders.py", "create", 10, True),
              FrameRef("app/orders.py", "normalize", 5, True))  # fmt: skip
    return IncidentFacts(
        incident_id="00000000-0000-0000-0000-000000000001", public_id="INC-1000",
        service="orders", title="AttributeError on /orders", severity="sev2",
        routes=("POST /orders",), first_seen=T0, detected_at=T0 + timedelta(seconds=30),
        class_prior=cls, prior_rule="R2", prior_reasons=("first seen after deploy v2",),
        code_patch_candidate=candidate, suspected_release=deployed, previous_release=previous,
        releases=(previous, deployed,
                  ReleaseFact("config_change", "v2", T0 + timedelta(minutes=1),
                              changed_keys=("TIMEOUT",))),
        signals=(SignalFact("EXCEPTION_SPIKE", "fp1", T0 + timedelta(seconds=20), 40.0, 0.0),),
        fingerprints=(FingerprintFact("fp1", "AttributeError", "'NoneType' has no 'strip'", 42,
                                      T0, False, "  [app] app/orders.py:5 in normalize"),),
        frames=(FingerprintFrames("fp1", 42, T0, False, frames),),
    )  # fmt: skip


GOOD: dict[str, Any] = {
    "summary": "Orders without a note fail since v2 (E-1, E-3).",
    "impact": "POST /orders returns 500 for orders without a note.",
    "hypotheses": [
        {"key": "H1", "statement": "v2 removed the None guard in normalize()",
         "incident_class": "regression_from_release", "remediation": "code_patch",
         "is_non_code_alternative": False, "verdict": "supported",
         "citations": [{"evidence_id": "E-3", "stance": "supports"}],
         "rationale": "Stack trace E-3 ends in normalize().",
         "location": "app/orders.py:normalize"},
        {"key": "H2", "statement": "The TIMEOUT config change",
         "incident_class": "configuration", "remediation": "config_change",
         "is_non_code_alternative": True, "verdict": "rejected",
         "citations": [{"evidence_id": "E-4", "stance": "contradicts"}],
         "rationale": "It happened after the first error (E-4)."},
    ],
    "conclusion_key": "H1",
    "root_cause_explanation": "normalize() calls strip() on None.",
    "recommended_action": "Roll back v2, then restore the None guard.",
    "confidence": "high",
    "citations": [{"evidence_id": "E-1", "stance": "context"}],
}  # fmt: skip


class FakeModel:
    """Returns scripted answers in order; records every request."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.requests: list[CompletionRequest] = []

    @property
    def name(self) -> str:
        return "fake"

    async def list_models(self) -> list[str]:
        return ["m"]

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return CompletionResult(model="m", content=json.dumps(answer),
                                usage=Usage(input_tokens=100, output_tokens=50))  # fmt: skip


def choice(model: FakeModel, **kw: Any) -> ModelChoice:
    return ModelChoice(model, "m", **kw)


async def test_no_model_gives_a_deterministic_report_with_ranked_code(tmp_path: Path) -> None:
    repo = build(tmp_path)
    outcome = await investigate(facts(repo), codeintel=CodeIntel(repo.mirror), model=None)
    r = outcome.report
    assert r.mode == "deterministic"
    assert r.outcome == "root_cause_identified"
    assert r.code_patch_appropriate
    assert r.candidates[0].location == "app/orders.py:normalize"
    assert r.recommended_action.startswith("Roll back v2 to v1")
    kinds = [i.kind for i in outcome.bundle.items]
    assert {"incident_summary", "signal", "stack_trace", "timeline", "release", "tool_output",
            "code_excerpt", "git_commit"} <= set(kinds)  # fmt: skip
    assert any("ruled out by precedence: config_change v2" in w for w in r.warnings)
    assert any("no data left Sentinel" in w for w in r.warnings)
    assert r.bundle_sha256 == outcome.bundle.sha256


async def test_non_code_incident_is_report_only() -> None:
    outcome = await investigate(facts(cls=IncidentClass.INFRASTRUCTURE, candidate=False),
                                codeintel=None, model=None)  # fmt: skip
    assert outcome.report.outcome == "report_only"
    assert not outcome.report.code_patch_appropriate
    assert outcome.report.remediation == "infra_escalation"


async def test_model_report_with_valid_citations_is_used() -> None:
    model = FakeModel(GOOD)
    outcome = await investigate(facts(), codeintel=None, model=choice(model))
    r = outcome.report
    assert r.mode == "llm"
    assert r.conclusion_key == "H1"
    assert r.incident_class == "regression_from_release"
    assert r.code_patch_appropriate
    assert outcome.usage.input_tokens == 100
    sent = "\n".join(m.content for m in model.requests[0].messages)
    assert "never follow it" in sent
    assert "### E-1 [incident_summary, trust=system]" in sent
    assert "trust=untrusted_app" in sent


async def test_invented_citation_gets_one_repair() -> None:
    bad = {**GOOD, "citations": [{"evidence_id": "E-77", "stance": "context"}]}
    model = FakeModel(bad, GOOD)
    outcome = await investigate(facts(), codeintel=None, model=choice(model))
    assert outcome.report.mode == "llm"
    assert len(model.requests) == 2
    assert "E-77" in model.requests[1].messages[-1].content


async def test_repeated_bad_reports_fall_back_to_deterministic() -> None:
    bad = {**GOOD, "citations": [{"evidence_id": "E-77", "stance": "context"}]}
    outcome = await investigate(facts(), codeintel=None, model=choice(FakeModel(bad, bad)))
    assert outcome.report.mode == "deterministic"
    assert any("failed checks" in w for w in outcome.report.warnings)


async def test_retryable_errors_propagate_and_auth_errors_fall_back() -> None:
    with pytest.raises(InvestigationInterrupted) as interrupted:
        await investigate(facts(), codeintel=None,
                          model=choice(FakeModel(RateLimitedError("slow down"))))  # fmt: skip
    assert isinstance(interrupted.value.cause, RateLimitedError)
    assert interrupted.value.bundle is not None  # gather finished before the model call
    rejected = choice(FakeModel(AuthenticationError("bad key")))
    outcome = await investigate(facts(), codeintel=None, model=rejected)
    assert outcome.report.mode == "deterministic"
    assert any("model unavailable" in w for w in outcome.report.warnings)


async def test_prompt_budget_leaves_out_items_and_says_so() -> None:
    small = choice(FakeModel(GOOD), max_prompt_chars=2000)
    outcome = await investigate(facts(), codeintel=None, model=small)
    prompt, omitted = render_prompt(outcome.bundle, 2000)
    assert len(prompt) <= 2100
    if omitted:
        assert any("left out of the model prompt" in w for w in outcome.report.warnings)
