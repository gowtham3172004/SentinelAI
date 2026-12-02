from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sentinelai.domain.enums import IncidentClass
from sentinelai.domain.investigation import (
    MAX_ITEM_CHARS,
    MAX_ITEMS,
    BundleBuilder,
    Candidate,
    FinalReport,
    ModelReport,
    Onset,
    check_report,
    precedence_violations,
    render_markdown,
)


def bundle(n: int = 3) -> Any:
    b = BundleBuilder()
    for i in range(n):
        b.add("signal", f"s{i}", f"content {i}", "system")
    return b.freeze()


def report(**overrides: Any) -> ModelReport:
    base: dict[str, Any] = {
        "summary": "Orders without a note fail (E-1).",
        "impact": "POST /orders returns 500.",
        "hypotheses": [
            {"key": "H1", "statement": "Release removed a None guard",
             "incident_class": "regression_from_release", "remediation": "code_patch",
             "is_non_code_alternative": False, "verdict": "supported",
             "citations": [{"evidence_id": "E-2", "stance": "supports"}],
             "rationale": "The stack trace E-2 points at strip()."},
            {"key": "H2", "statement": "Database outage",
             "incident_class": "infrastructure", "remediation": "infra_escalation",
             "is_non_code_alternative": True, "verdict": "rejected",
             "citations": [{"evidence_id": "E-3", "stance": "contradicts"}],
             "rationale": "No connection errors."},
        ],
        "conclusion_key": "H1",
        "root_cause_explanation": "normalize() calls strip() on None.",
        "recommended_action": "Restore the None guard.",
        "confidence": "high",
        "citations": [{"evidence_id": "E-1", "stance": "context"}],
    }  # fmt: skip
    base.update(overrides)
    return ModelReport.model_validate(base)


def test_bundle_ids_hash_and_caps() -> None:
    b = BundleBuilder()
    assert b.add("signal", "a", "x", "system") == "E-1"
    assert b.add("stack_trace", "b", "y" * (MAX_ITEM_CHARS + 100), "untrusted_app") == "E-2"
    frozen = b.freeze()
    assert frozen.ids == {"E-1", "E-2"}
    assert len(frozen.items[1].content) <= MAX_ITEM_CHARS
    assert frozen.sha256 == b.freeze().sha256  # stable
    other = BundleBuilder()
    other.add("signal", "a", "x!", "system")
    assert other.freeze().sha256 != BundleBuilder().freeze().sha256
    assert frozen.to_json()["contents"] == {"E-1": "x", "E-2": frozen.items[1].content}

    full = BundleBuilder()
    for i in range(MAX_ITEMS + 3):
        full.add("signal", str(i), "c", "system")
    capped = full.freeze()
    assert len(capped.items) == MAX_ITEMS
    assert any("item limit" in n for n in capped.notes)


@pytest.mark.at("AT-RPT-01")
def test_valid_report_passes() -> None:
    result = check_report(report(), bundle(), IncidentClass.REGRESSION_FROM_RELEASE)
    assert result.errors == []
    assert result.warnings == []


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"citations": [{"evidence_id": "E-99", "stance": "context"}]}, "E-99"),
        ({"summary": "See E-42."}, "E-42"),
        ({"conclusion_key": "H7"}, "not one of the hypotheses"),
    ],
)
def test_invented_citations_and_bad_conclusions_are_rejected(change: dict[str, Any],
                                                             error: str) -> None:  # fmt: skip
    result = check_report(report(**change), bundle(), None)
    assert any(error in e for e in result.errors)


def test_structural_rules() -> None:
    r = report()
    hyps = [h.model_dump() for h in r.hypotheses]
    no_alt = [dict(h, is_non_code_alternative=False) for h in hyps]
    assert any("non-code alternative" in e for e in
               check_report(report(hypotheses=no_alt), bundle(), None).errors)  # fmt: skip
    unsupported = [dict(hyps[0], verdict="inconclusive"), hyps[1]]
    assert any("not marked supported" in e for e in
               check_report(report(hypotheses=unsupported), bundle(), None).errors)  # fmt: skip
    supports = [{"evidence_id": "E-3", "stance": "supports"}]
    infra_patch = [hyps[0], dict(hyps[1], verdict="supported", remediation="code_patch",
                                 citations=supports)]  # fmt: skip
    errors = check_report(report(hypotheses=infra_patch, conclusion_key="H2"), bundle(),
                          None).errors  # fmt: skip
    assert any("non-code cause cannot recommend a code patch" in e for e in errors)
    context_only = [dict(hyps[0], citations=[{"evidence_id": "E-2", "stance": "context"}]),
                    hyps[1]]  # fmt: skip
    assert any("no supporting evidence" in e for e in
               check_report(report(hypotheses=context_only), bundle(), None).errors)  # fmt: skip


def test_disagreement_with_the_deterministic_prior_is_a_warning() -> None:
    result = check_report(report(), bundle(), IncidentClass.INFRASTRUCTURE)
    assert result.errors == []
    assert any("differs from the deterministic" in w for w in result.warnings)
    same_family = check_report(report(), bundle(), IncidentClass.CODE_DEFECT)
    assert same_family.warnings == []


def test_precedence_rules_out_later_causes() -> None:
    first = datetime(2026, 12, 1, 12, tzinfo=UTC)
    onsets = [Onset("deploy v2", first - timedelta(minutes=3)),
              Onset("config_change v2", first + timedelta(minutes=1))]  # fmt: skip
    violations = precedence_violations(onsets, first)
    assert len(violations) == 1
    assert "config_change v2" in violations[0]
    assert precedence_violations(onsets, None) == []


def test_markdown_rendering_has_every_section() -> None:
    final = FinalReport(
        incident="INC-1", title="AttributeError on /orders", mode="llm",
        outcome="root_cause_identified", incident_class="regression_from_release",
        remediation="code_patch", code_patch_appropriate=True, confidence="high",
        summary="S", impact="I", root_cause="R", recommended_action="A",
        hypotheses=tuple(report().hypotheses), conclusion_key="H1",
        candidates=(Candidate("shop/x.py:f", 11.8, "innermost_in_app +3"),),
        warnings=("w1",), bundle_sha256="a" * 64, evidence=(("E-1", "signal", "s"),),
    )  # fmt: skip
    md = render_markdown(final)
    for heading in (
        "# INC-1",
        "## Root cause",
        "## Likely code locations",
        "## Hypotheses considered",
        "## Checks and caveats",
        "## Evidence",
    ):
        assert heading in md
    assert "**H1 [supported] (conclusion)**" in md
    assert final.to_json()["candidates"] == [{"location": "shop/x.py:f", "score": 11.8,
                                              "why": "innermost_in_app +3"}]  # fmt: skip
