"""Investigation: evidence bundles, the report contract and its checks (D2 §7.8, 06 A.3/A.8).

Pure. Services gather evidence, ask a model (or not), then use these functions to freeze the
bundle, validate every citation, run deterministic checks and render the report.

Rules that make a report trustworthy:
- **Citations.** The model may cite only evidence IDs that exist in the frozen bundle (``E-n``).
  Every hypothesis cites at least one item, and so does the conclusion.
- **Rivals.** At least two hypotheses, at least one of them a non-code alternative. Rejected
  rivals stay in the report.
- **Precedence.** A cause must start before its effect. The timeline check rejects rivals whose
  onset comes after the first error (D2 §7.7).
- **No patch for non-code faults.** A non-code conclusion never recommends a code patch.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from sentinelai.domain.enums import IncidentClass, RemediationCategory

MAX_ITEMS = 200
MAX_ITEM_CHARS = 32 * 1024
MAX_BUNDLE_CHARS = 2 * 1024 * 1024
_EVIDENCE_REF = re.compile(r"\bE-\d{1,4}\b")
NON_CODE_CLASSES = frozenset({
    IncidentClass.CONFIGURATION, IncidentClass.INFRASTRUCTURE,
    IncidentClass.EXTERNAL_DEPENDENCY, IncidentClass.RESOURCE_EXHAUSTION,
    IncidentClass.DEPENDENCY_CHANGE, IncidentClass.DATA_ISSUE,
})  # fmt: skip
CODE_CLASSES = frozenset({IncidentClass.CODE_DEFECT, IncidentClass.REGRESSION_FROM_RELEASE})

Trust = Literal["system", "untrusted_app", "untrusted_repo"]


# --------------------------------------------------------------------------- evidence


@dataclass(frozen=True)
class EvidenceItem:
    id: str
    kind: str  # incident_summary | signal | log_group | stack_trace | timeline | release | ...
    title: str
    content: str
    trust: Trust
    source: str = ""

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EvidenceBundle:
    items: tuple[EvidenceItem, ...]
    notes: tuple[str, ...] = ()

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(i.id for i in self.items)

    def manifest(self) -> dict[str, object]:
        return {"version": 1, "notes": list(self.notes),
                "items": [{"id": i.id, "kind": i.kind, "title": i.title, "trust": i.trust,
                           "source": i.source, "sha256": i.sha256}
                          for i in self.items]}  # fmt: skip

    @property
    def sha256(self) -> str:
        canonical = json.dumps(self.manifest(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_json(self) -> dict[str, object]:
        return {**self.manifest(), "contents": {i.id: i.content for i in self.items}}


class BundleBuilder:
    """Assigns ``E-n`` IDs in insertion order and enforces the size caps (D2 §7.8)."""

    def __init__(self) -> None:
        self._items: list[EvidenceItem] = []
        self._chars = 0
        self._notes: list[str] = []

    def add(self, kind: str, title: str, content: str, trust: Trust,
            source: str = "") -> str | None:  # fmt: skip
        if len(self._items) >= MAX_ITEMS:
            self._notes.append(f"dropped {kind} '{title}': bundle item limit reached")
            return None
        if len(content) > MAX_ITEM_CHARS:
            content = content[: MAX_ITEM_CHARS - 40] + "\n[truncated: item size limit]"
        if self._chars + len(content) > MAX_BUNDLE_CHARS:
            self._notes.append(f"dropped {kind} '{title}': bundle size limit reached")
            return None
        evidence_id = f"E-{len(self._items) + 1}"
        self._items.append(EvidenceItem(evidence_id, kind, title, content, trust, source))
        self._chars += len(content)
        return evidence_id

    def note(self, text: str) -> None:
        self._notes.append(text)

    def freeze(self) -> EvidenceBundle:
        return EvidenceBundle(tuple(self._items), tuple(self._notes))


# --------------------------------------------------------------------------- model contract

EvidenceId = Annotated[str, StringConstraints(pattern=r"^E-\d{1,4}$")]


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: EvidenceId
    stance: Literal["supports", "contradicts", "context"]


class Hypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: Annotated[str, StringConstraints(pattern=r"^H[1-9]$")]
    statement: Annotated[str, StringConstraints(max_length=400)]
    incident_class: IncidentClass
    remediation: RemediationCategory
    is_non_code_alternative: bool
    verdict: Literal["supported", "rejected", "inconclusive"]
    citations: list[Citation] = Field(min_length=1)
    rationale: Annotated[str, StringConstraints(max_length=1200)]
    location: str | None = Field(default=None, max_length=300)  # path:symbol when code


class ModelReport(BaseModel):
    """What the model must return (06 A.3 + A.8, lean single-call form)."""

    model_config = ConfigDict(extra="forbid")

    summary: Annotated[str, StringConstraints(max_length=2000)]
    impact: Annotated[str, StringConstraints(max_length=1000)]
    hypotheses: list[Hypothesis] = Field(min_length=2, max_length=5)
    conclusion_key: Annotated[str, StringConstraints(pattern=r"^H[1-9]$")] | None
    root_cause_explanation: Annotated[str, StringConstraints(max_length=2000)]
    recommended_action: Annotated[str, StringConstraints(max_length=1200)]
    confidence: Literal["low", "medium", "high"]
    citations: list[Citation] = Field(min_length=1)


# --------------------------------------------------------------------------- checks


@dataclass(frozen=True)
class Onset:
    """When a candidate cause started, for the precedence check (D2 §7.7)."""

    label: str
    at: datetime


@dataclass
class CheckResult:
    errors: list[str] = field(default_factory=list)  # report is rejected
    warnings: list[str] = field(default_factory=list)  # kept, shown to the reader


def _cited(ids: Iterable[str], bundle_ids: frozenset[str]) -> list[str]:
    return sorted({i for i in ids if i not in bundle_ids})


def check_report(report: ModelReport, bundle: EvidenceBundle,
                 prior: IncidentClass | None) -> CheckResult:  # fmt: skip
    """Citation validity and consistency. Errors reject the report; warnings annotate it."""
    result = CheckResult()
    ids = bundle.ids
    keys = [h.key for h in report.hypotheses]
    if len(set(keys)) != len(keys):
        result.errors.append("hypothesis keys must be unique")
    if not any(h.is_non_code_alternative for h in report.hypotheses):
        result.errors.append("at least one hypothesis must be a non-code alternative")
    cited = [c.evidence_id for c in report.citations]
    for h in report.hypotheses:
        cited += [c.evidence_id for c in h.citations]
        cited += _EVIDENCE_REF.findall(h.rationale)
    for text in (report.summary, report.impact, report.root_cause_explanation,
                 report.recommended_action):  # fmt: skip
        cited += _EVIDENCE_REF.findall(text)
    unknown = _cited(cited, ids)
    if unknown:
        result.errors.append(f"cites evidence that does not exist: {', '.join(unknown)}")

    chosen = next((h for h in report.hypotheses if h.key == report.conclusion_key), None)
    if report.conclusion_key is not None and chosen is None:
        result.errors.append(f"conclusion {report.conclusion_key} is not one of the hypotheses")
    if chosen is not None:
        if chosen.verdict != "supported":
            result.errors.append(f"conclusion {chosen.key} is not marked supported")
        if not any(c.stance == "supports" for c in chosen.citations):
            result.errors.append(f"conclusion {chosen.key} cites no supporting evidence")
        if chosen.incident_class in NON_CODE_CLASSES and \
                chosen.remediation == RemediationCategory.CODE_PATCH:  # fmt: skip
            result.errors.append("a non-code cause cannot recommend a code patch")
        if (
            prior is not None
            and chosen.incident_class != prior
            and not ({chosen.incident_class, prior} <= CODE_CLASSES)
        ):
            result.warnings.append(
                f"the conclusion ({chosen.incident_class.value}) differs from the deterministic "
                f"classification ({prior.value}); review the cited evidence"
            )
    supported = [h for h in report.hypotheses if h.verdict == "supported"]
    if len(supported) > 1:
        result.warnings.append("more than one hypothesis is marked supported")
    return result


def precedence_violations(onsets: Sequence[Onset], first_error: datetime | None) -> list[str]:
    """Candidate causes whose onset is after the first error cannot have caused it."""
    if first_error is None:
        return []
    return [f"{o.label} began at {o.at:%H:%M:%S}, after the first error at "
            f"{first_error:%H:%M:%S}, so it cannot be the cause" for o in onsets
            if o.at > first_error]  # fmt: skip


# --------------------------------------------------------------------------- report


@dataclass(frozen=True)
class Candidate:
    """A ranked code location from code intelligence, for the report."""

    location: str
    score: float
    why: str


@dataclass(frozen=True)
class FinalReport:
    incident: str
    title: str
    mode: Literal["llm", "deterministic"]
    outcome: str  # root_cause_identified | inconclusive | report_only
    incident_class: str
    remediation: str
    code_patch_appropriate: bool
    confidence: str
    summary: str
    impact: str
    root_cause: str
    recommended_action: str
    hypotheses: tuple[Hypothesis, ...]
    conclusion_key: str | None
    candidates: tuple[Candidate, ...]
    warnings: tuple[str, ...]
    bundle_sha256: str
    evidence: tuple[tuple[str, str, str], ...]  # (id, kind, title)
    # Sandbox reproduction and suggested fix (plain dicts; see domain.remediation).
    reproduction: dict[str, object] | None = None
    fix: dict[str, object] | None = None
    # System prediction battery (03 §6.4) and each hypothesis's evidence level (03 §6.5).
    battery: tuple[dict[str, str], ...] = ()
    levels: dict[str, dict[str, object]] | None = None
    evidence_level: str | None = None  # of the conclusion: hypothesis..supported..verified
    # Set from battery v2 on; None for v1 runs, whose reports stay identical for replay.
    battery_version: int | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "incident": self.incident, "title": self.title, "mode": self.mode,
            "outcome": self.outcome, "incident_class": self.incident_class,
            "remediation": self.remediation,
            "code_patch_appropriate": self.code_patch_appropriate,
            "confidence": self.confidence, "summary": self.summary, "impact": self.impact,
            "root_cause": self.root_cause, "recommended_action": self.recommended_action,
            "conclusion": self.conclusion_key,
            "hypotheses": [h.model_dump(mode="json") for h in self.hypotheses],
            "candidates": [{"location": c.location, "score": c.score, "why": c.why}
                           for c in self.candidates],
            "warnings": list(self.warnings), "bundle_sha256": self.bundle_sha256,
            "evidence": [{"id": i, "kind": k, "title": t} for i, k, t in self.evidence],
            "reproduction": self.reproduction, "fix": self.fix,
            "battery": list(self.battery), "levels": self.levels,
            "evidence_level": self.evidence_level,
        } | ({"battery_version": self.battery_version}
             if self.battery_version is not None else {})  # fmt: skip


def render_markdown(report: FinalReport) -> str:
    lines = [
        f"# {report.incident}: {report.title}",
        "",
        f"**Classification:** {report.incident_class} · **Remediation:** {report.remediation} · "
        f"**Code patch appropriate:** {'yes' if report.code_patch_appropriate else 'no'} · "
        f"**Confidence:** {report.confidence} · **Mode:** {report.mode}",
        "",
        "## Summary",
        report.summary,
        "",
        "## Impact",
        report.impact,
        "",
        "## Root cause",
        report.root_cause,
        "",
        "## Recommended action",
        report.recommended_action,
    ]
    if report.candidates:
        lines += ["", "## Likely code locations", "", "| # | Location | Score | Why |",
                  "|---|---|---|---|"]  # fmt: skip
        lines += [f"| {n} | `{c.location}` | {c.score:g} | {c.why} |"
                  for n, c in enumerate(report.candidates, 1)]  # fmt: skip
    if report.hypotheses:
        lines += ["", "## Hypotheses considered", ""]
        for h in report.hypotheses:
            mark = " (conclusion)" if h.key == report.conclusion_key else ""
            cites = ", ".join(f"{c.evidence_id} ({c.stance})" for c in h.citations)
            lines.append(f"- **{h.key} [{h.verdict}]{mark}** {h.statement}  ")
            lines.append(f"  {h.incident_class.value} → {h.remediation.value}. {h.rationale}  ")
            lines.append(f"  Evidence: {cites}")
    lines += _battery_lines(report)
    lines += _reproduction_lines(report.reproduction) + _fix_lines(report.fix)
    if report.warnings:
        lines += ["", "## Checks and caveats", ""] + [f"- {w}" for w in report.warnings]
    lines += ["", "## Evidence", "", "| ID | Kind | Title |", "|---|---|---|"]
    lines += [f"| {i} | {k} | {t} |" for i, k, t in report.evidence]
    lines += ["", f"Evidence bundle SHA-256: `{report.bundle_sha256}`", ""]
    return "\n".join(lines)


_REPRO_TEXT = {
    "reproduced": "Reproduced in the sandbox: the test fails the same way production fails.",
    "not_reproduced": "Not reproduced: the test did not fail the way production fails.",
    "skipped": "Not attempted.",
    "error": "The sandbox could not run the test.",
}
_FIX_TEXT = {
    "verified": "Verified in the sandbox: the reproduction test now passes.",
    "failed_verification": "NOT verified: the tests still fail with this change.",
    "unverified": "Not verified (no sandbox reproduction). Review and test it before use.",
    "rejected": "No acceptable fix was produced.",
    "skipped": "Not attempted.",
}


def _fence(text: str, lang: str = "") -> list[str]:
    body = text.rstrip() or "(empty)"
    fence = "````" if "```" in body else "```"  # a longer fence keeps embedded fences literal
    return [f"{fence}{lang}", body, fence]


def _reproduction_lines(repro: dict[str, object] | None) -> list[str]:
    if not repro:
        return []
    status = str(repro.get("status"))
    lines = [
        "",
        "## Reproduction",
        "",
        f"**{_REPRO_TEXT.get(status, status)}** {repro.get('detail') or ''}",
    ]
    if repro.get("test_code"):
        lines += ["", f"Test `{repro.get('test_path')}`:", "", *_fence(str(repro["test_code"]))]
    if repro.get("output"):
        lines += ["", "Sandbox output (excerpt):", "", *_fence(str(repro["output"])[-3000:])]
    return lines


def _fix_lines(fix: dict[str, object] | None) -> list[str]:
    if not fix:
        return []
    status = str(fix.get("status"))
    lines = ["", "## Suggested fix", "", f"**{_FIX_TEXT.get(status, status)}**"]
    if fix.get("summary"):
        lines += ["", str(fix["summary"])]
    if fix.get("rationale"):
        lines += ["", str(fix["rationale"])]
    if fix.get("diff"):
        lines += ["", *_fence(str(fix["diff"]), "diff")]
    if fix.get("detail"):
        lines += ["", str(fix["detail"])]
    if fix.get("output"):
        lines += ["", "Verification output (excerpt):", "", *_fence(str(fix["output"])[-2000:])]
    lines += ["", "Sentinel never changes your code. Apply the fix yourself after review."]
    return lines


def _battery_lines(report: FinalReport) -> list[str]:
    if not report.battery:
        return []
    lines = ["", "## Hypothesis tests (system-evaluated)", ""]
    if report.battery_version is not None:
        lines += [
            f"Prediction battery v{report.battery_version}. A prediction without data "
            "(insufficient_data) tests nothing: it neither supports nor contradicts.",
            "",
        ]
    if report.evidence_level:
        lines.append(f"Evidence level of the conclusion: **{report.evidence_level}**.")
        lines.append("")
    lines += ["| Prediction | Result | Detail |", "|---|---|---|"]
    lines += [f"| `{r['query']}` | {r['result']} | {r['detail']} |" for r in report.battery]
    for key, level in (report.levels or {}).items():
        refutations = level.get("refutations")
        items = [str(r) for r in refutations] if isinstance(refutations, list) else []
        suffix = f"; refuted by {'; '.join(items)}" if items else ""
        lines.append(f"- **{key}** ({level.get('class')}): {level.get('level')}{suffix}")
        if report.battery_version is not None:  # v2: supported, contradicted and untested
            for label, field in (("supported by", "confirmations"), ("untested", "untested")):
                values = level.get(field)
                if isinstance(values, list) and values:
                    lines.append(f"  - {label}: {'; '.join(str(v) for v in values)}")
    return lines
